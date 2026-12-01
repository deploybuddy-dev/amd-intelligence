"""
Groq LLM Client — real LLM backend for DeployBuddy Intelligence.

Wraps the Groq API (OpenAI-compatible) for use as the LLM Core in
the DeployBuddy Intel orchestrator.

Usage:
    from groq_llm_client import groq_chat_completion, parse_blueprint_response, is_groq_available

    if is_groq_available():
        raw = groq_chat_completion(system_prompt, user_prompt)
        structured = parse_blueprint_response(raw)

Environment:
    GROQ_API_KEY  — required
    GROQ_MODEL    — optional (default: llama-3.3-70b-versatile)
    GROQ_BASE_URL — optional (default: https://api.groq.com/openai/v1)
"""

import json
import os
import re
import sys
from typing import Optional


# === Configuration ===

DEFAULT_MODEL = "llama-3.3-70b-versatile"
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_TIMEOUT = 60  # seconds


# === Exceptions ===

class GroqNotConfiguredError(Exception):
    """GROQ_API_KEY not set in env."""
    pass


class GroqAPIError(Exception):
    """Network/transport error talking to Groq."""
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Groq API error: {reason}")


class GroqAuthError(Exception):
    """HTTP 401/403 — bad API key."""
    pass


class GroqRateLimitError(Exception):
    """HTTP 429 — rate limit hit."""
    def __init__(self, retry_after: Optional[int] = None):
        self.retry_after = retry_after
        msg = "Groq rate limit hit"
        if retry_after:
            msg += f" (retry after {retry_after}s)"
        super().__init__(msg)


class GroqServerError(Exception):
    """HTTP 5xx — Groq server error."""
    def __init__(self, status: int, body: str = ""):
        self.status = status
        self.body = body
        super().__init__(f"Groq server error {status}: {body[:200]}")


class LLMResponseParseError(Exception):
    """LLM response was not parseable as the expected JSON schema."""
    def __init__(self, raw_content: str, reason: str):
        self.raw_content = raw_content
        self.reason = reason
        super().__init__(f"Could not parse LLM response: {reason}")


# === Public API ===

def is_groq_available() -> bool:
    """Check if GROQ_API_KEY is set. Does NOT verify the key works."""
    return bool(os.environ.get("GROQ_API_KEY", "").strip())


def get_config() -> dict:
    """Get Groq client config from env."""
    return {
        "api_key": os.environ.get("GROQ_API_KEY", "").strip(),
        "model": os.environ.get("GROQ_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "base_url": os.environ.get("GROQ_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL,
        "timeout": int(os.environ.get("GROQ_TIMEOUT", str(DEFAULT_TIMEOUT))),
    }


def groq_chat_completion(
    system_prompt: str,
    user_prompt: str,
    model: Optional[str] = None,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout: Optional[int] = None,
    json_mode: bool = False,
) -> str:
    """
    Call Groq chat completion API and return the raw response content.

    Args:
        system_prompt: System role content (role + constraints).
        user_prompt: User role content (ComposedContext + task).
        model: Model ID (default from GROQ_MODEL env or llama-3.3-70b-versatile).
        temperature: 0.0–1.0 (default 0.2 for deterministic-ish output).
        max_tokens: Max output tokens (default 4096).
        timeout: Request timeout in seconds.

    Returns:
        Raw response content (string).

    Raises:
        GroqNotConfiguredError: GROQ_API_KEY not set.
        GroqAuthError: 401/403.
        GroqRateLimitError: 429.
        GroqServerError: 5xx.
        GroqAPIError: other network errors.
    """
    config = get_config()
    if not config["api_key"]:
        raise GroqNotConfiguredError("GROQ_API_KEY not set in environment")

    # Use official openai SDK (works with Groq via OpenAI-compatible API)
    try:
        from openai import OpenAI
    except ImportError:
        raise GroqAPIError(
            "openai SDK not installed. Run: pip install openai>=1.30.0"
        )

    client = OpenAI(
        api_key=config["api_key"],
        base_url=config["base_url"],
        timeout=timeout or config["timeout"],
    )

    use_model = model or config["model"]

    response_options = {"response_format": {"type": "json_object"}} if json_mode else {}
    try:
        response = client.chat.completions.create(
            model=use_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            **response_options,
        )
    except Exception as e:
        # Map openai SDK exceptions to our types
        err_str = str(e)
        if "401" in err_str or "403" in err_str or "auth" in err_str.lower():
            raise GroqAuthError(f"Groq auth failed: {err_str[:200]}")
        if "429" in err_str or "rate" in err_str.lower():
            # Try to extract retry_after
            retry_after = None
            m = re.search(r"retry[- ]?after[: ]+(\d+)", err_str, re.IGNORECASE)
            if m:
                retry_after = int(m.group(1))
            raise GroqRateLimitError(retry_after=retry_after)
        if "500" in err_str or "502" in err_str or "503" in err_str or "504" in err_str:
            raise GroqServerError(0, err_str)
        # Generic error
        raise GroqAPIError(err_str)

    if not response.choices:
        raise GroqAPIError("No choices in response")

    return response.choices[0].message.content


def parse_blueprint_response(raw_content: str, *, require_blueprint: bool = True) -> dict:
    """
    Parse raw LLM response text into a Structured Response object.

    Expected fields:
      - chat_response (str)
      - architecture_recommendation (dict)
      - visualization_data (dict)
      - cost_estimation (dict)
      - deploybuddy_blueprint (dict)

    Handles:
      - Markdown code fences (```json ... ```) — strips them
      - Leading/trailing prose
      - Multiple JSON objects — picks the largest
      - Missing fields — raises error

    Raises:
        LLMResponseParseError if response can't be parsed.
    """
    if not raw_content or not raw_content.strip():
        raise LLMResponseParseError(raw_content, "empty response")

    # Strip markdown code fences
    content = raw_content.strip()

    # Try multiple extraction strategies
    candidates = []

    # Strategy 1: strip ```json ... ``` fences
    fence_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", content, re.DOTALL)
    if fence_match:
        candidates.append(fence_match.group(1).strip())

    # Strategy 2: find first { ... } block
    first_brace = content.find("{")
    last_brace = content.rfind("}")
    if first_brace >= 0 and last_brace > first_brace:
        candidates.append(content[first_brace:last_brace + 1])

    # Strategy 3: raw content as-is
    candidates.append(content)

    # Try parsing each candidate
    last_err = None
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return _validate_parsed(parsed, raw_content, require_blueprint)
        except json.JSONDecodeError as e:
            last_err = e
            continue

    raise LLMResponseParseError(
        raw_content,
        f"all parse strategies failed. Last error: {last_err}"
    )


def _validate_parsed(parsed: dict, raw_content: str, require_blueprint: bool) -> dict:
    """Require the shared recommendation fields and the Blueprint in deploy mode."""
    required = [
        "chat_response",
        "architecture_recommendation",
        "visualization_data",
        "cost_estimation",
    ]
    if require_blueprint:
        required.append("deploybuddy_blueprint")
    missing = [f for f in required if f not in parsed]
    if missing:
        raise LLMResponseParseError(
            raw_content,
            f"missing required fields: {missing}. Got: {list(parsed.keys())}"
        )
    return parsed


# === CLI for testing ===

def main():
    import argparse
    p = argparse.ArgumentParser(description="Test Groq LLM client")
    p.add_argument("--prompt", required=True, help="User prompt to send")
    p.add_argument("--system", default="You are a helpful assistant.", help="System prompt")
    p.add_argument("--model", help="Model ID (default: from env or llama-3.3-70b-versatile)")
    p.add_argument("--raw", action="store_true", help="Print raw response only (no parse)")
    p.add_argument("--check", action="store_true", help="Check if Groq is available (env)")
    args = p.parse_args()

    if args.check:
        if is_groq_available():
            config = get_config()
            print(f"✅ Groq available")
            print(f"   model:  {config['model']}")
            print(f"   base_url: {config['base_url']}")
            print(f"   api_key: {config['api_key'][:8]}...{config['api_key'][-4:]}")
            return 0
        else:
            print("❌ GROQ_API_KEY not set in environment")
            return 1

    if not is_groq_available():
        print("❌ GROQ_API_KEY not set", file=sys.stderr)
        print("   Set it: export GROQ_API_KEY=gsk_...", file=sys.stderr)
        return 2

    try:
        raw = groq_chat_completion(
            system_prompt=args.system,
            user_prompt=args.prompt,
            model=args.model,
        )
    except GroqNotConfiguredError as e:
        print(f"❌ Not configured: {e}")
        return 2
    except GroqAuthError as e:
        print(f"❌ Auth failed: {e}")
        return 3
    except GroqRateLimitError as e:
        print(f"❌ Rate limit: {e}")
        return 4
    except GroqServerError as e:
        print(f"❌ Server error: {e}")
        return 5
    except GroqAPIError as e:
        print(f"❌ API error: {e}")
        return 6

    if args.raw:
        print(raw)
        return 0

    try:
        structured = parse_blueprint_response(raw)
        print(json.dumps(structured, indent=2, ensure_ascii=False))
    except LLMResponseParseError as e:
        print(f"⚠️  Parse error: {e.reason}", file=sys.stderr)
        print("--- Raw response ---")
        print(raw)
        return 7

    return 0


if __name__ == "__main__":
    sys.exit(main())

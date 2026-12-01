"""Fireworks AI client for DeployBuddy Intelligence.

Fireworks exposes an OpenAI-compatible chat completions API, so this module
uses the existing ``openai`` dependency and keeps provider credentials in
environment variables.
"""

import os
from typing import Optional


DEFAULT_MODEL = "accounts/fireworks/models/deepseek-v3p1"
DEFAULT_BASE_URL = "https://api.fireworks.ai/inference/v1"
DEFAULT_TIMEOUT = 60
DEFAULT_REASONING_EFFORT = "none"


class FireworksNotConfiguredError(Exception):
    """FIREWORKS_API_KEY is not configured."""


class FireworksAPIError(Exception):
    """Fireworks request failed."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Fireworks API error: {reason}")


def is_fireworks_available() -> bool:
    """Return whether a Fireworks API key is present."""
    return bool(os.environ.get("FIREWORKS_API_KEY", "").strip())


def get_config() -> dict:
    """Read Fireworks configuration from the process environment."""
    return {
        "api_key": os.environ.get("FIREWORKS_API_KEY", "").strip(),
        "model": os.environ.get("FIREWORKS_MODEL", DEFAULT_MODEL).strip()
        or DEFAULT_MODEL,
        "base_url": os.environ.get(
            "FIREWORKS_BASE_URL", DEFAULT_BASE_URL
        ).strip()
        or DEFAULT_BASE_URL,
        "timeout": int(
            os.environ.get("FIREWORKS_TIMEOUT", str(DEFAULT_TIMEOUT))
        ),
        "reasoning_effort": os.environ.get(
            "FIREWORKS_REASONING_EFFORT", DEFAULT_REASONING_EFFORT
        ).strip()
        or DEFAULT_REASONING_EFFORT,
    }


def fireworks_chat_completion(
    system_prompt: str,
    user_prompt: str,
    model: Optional[str] = None,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout: Optional[int] = None,
) -> str:
    """Call Fireworks chat completions and return response text."""
    config = get_config()
    if not config["api_key"]:
        raise FireworksNotConfiguredError(
            "FIREWORKS_API_KEY not set in environment"
        )

    try:
        from openai import OpenAI
    except ImportError as error:
        raise FireworksAPIError(
            "openai SDK not installed. Run: pip install openai>=1.30.0"
        ) from error

    client = OpenAI(
        api_key=config["api_key"],
        base_url=config["base_url"],
        timeout=timeout or config["timeout"],
    )

    try:
        response = client.chat.completions.create(
            model=model or config["model"],
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            extra_body={
                "reasoning_effort": config["reasoning_effort"],
            },
        )
    except Exception as error:
        raise FireworksAPIError(str(error)[:500]) from error

    if not response.choices:
        raise FireworksAPIError("No choices in response")

    content = response.choices[0].message.content
    if not content:
        raise FireworksAPIError("Empty response content")
    return content

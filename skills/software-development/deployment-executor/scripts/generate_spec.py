"""
Generate deployment-executor spec from a Blueprint.

Usage:
  python scripts/generate_spec.py --blueprint ~/.deploybuddy/blueprints/bp_xxx.json
  python scripts/generate_spec.py --blueprint ... --provider Vercel --project my-app

Output: JSON spec written to ~/.deploybuddy/blueprints/spec_xxx.json
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add this skill's dir to path so we can import provider_specs
SCRIPT_DIR = Path(__file__).parent.resolve()
sys.path.insert(0, str(SCRIPT_DIR))

from provider_specs import get_provider_spec, list_providers, PROVIDER_SPECS  # noqa: E402


BLUEPRINTS_DIR = Path.home() / ".deploybuddy/blueprints"


def _detect_project_name(blueprint: dict) -> str:
    """Derive a project name from the blueprint (repo URL > detected_stack)."""
    repo = blueprint.get("repo_context", {}).get("repo_url") or ""
    m = re.search(r"github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?$", repo)
    if m:
        return m.group(2).lower().replace("_", "-").replace(".", "-")
    stack = blueprint.get("repo_context", {}).get("detected_stack", [])
    if stack:
        return f"{stack[0]}-app"
    return "deploybuddy-app"


def _make_env_vars(blueprint: dict) -> list[dict]:
    """Derive required env vars from the blueprint's user_requirement."""
    env_vars = []
    # Common ones per stack
    stack = blueprint.get("repo_context", {}).get("detected_stack", [])
    if any(db in stack for db in ["postgresql", "mysql", "mongodb"]):
        env_vars.append({
            "key": "DATABASE_URL",
            "value_ref": "${USER_DATABASE_URL}",
            "secret": True,
            "how_to_get": "From your managed database provider dashboard",
        })
    if "neondatabase" in stack or "neon" in stack:
        env_vars.append({
            "key": "DATABASE_URL",
            "value_ref": "${USER_NEON_DATABASE_URL}",
            "secret": True,
            "how_to_get": "https://console.neon.tech → your project → Connection string",
        })
    if "supabase" in stack:
        env_vars.append({
            "key": "SUPABASE_URL",
            "value_ref": "${USER_SUPABASE_URL}",
            "secret": True,
            "how_to_get": "Supabase dashboard → Settings → API",
        })
    if "openai" in stack or "ai_model" in blueprint.get("user_requirement", {}).get("service_type", []):
        env_vars.append({
            "key": "OPENAI_API_KEY",
            "value_ref": "${USER_OPENAI_API_KEY}",
            "secret": True,
            "how_to_get": "https://platform.openai.com/api-keys",
        })
    # User-specific additions from chat could be merged here
    return env_vars


def _fill_template(obj, project_name: str, env_vars: list) -> object:
    """Recursively replace ${VAR} placeholders with concrete values."""
    if isinstance(obj, str):
        # Replace known placeholders
        result = obj
        result = result.replace("${PROJECT_NAME}", project_name)
        result = result.replace("${APP_NAME}", project_name)
        result = result.replace("${SERVICE_NAME}", project_name)
        result = result.replace("${SERVICE_ID}", f"<set after first deploy>")
        result = result.replace("${DEPLOYMENT_ID}", "<filled by deploy agent>")
        result = result.replace("${DEPLOY_ID}", "<filled by deploy agent>")
        result = result.replace("${GITHUB_REPO}", "<set from blueprint.repo_url>")
        result = result.replace("${REGION}", "<from blueprint>")
        result = result.replace("${AWS_REGION}", "<from blueprint>")
        result = result.replace("${CLUSTER_NAME}", f"{project_name}-cluster")
        result = result.replace("${APP_ID}", "<from dashboard>")
        result = result.replace("${SERVER_NAME}", f"{project_name}-server")
        result = result.replace("${SERVER_IP}", "<from server list>")
        result = result.replace("${CLOUD_INIT_YAML}", "<from repo>")
        result = result.replace("${ACCOUNT_ID}", "<from dashboard>")
        result = result.replace("${SUBSCRIPTION_ID}", "<from Azure portal>")
        result = result.replace("${RESOURCE_GROUP}", f"{project_name}-rg")
        result = result.replace("${ENV_NAME}", f"{project_name}-env")
        result = result.replace("${IMAGE}", f"{project_name}:latest")
        result = result.replace("${HASH}", "<generated>")
        result = result.replace("${PREVIOUS_REVISION}", "<previous>")
        result = result.replace("${PREVIOUS_TASK_DEF}", "<previous>")
        result = result.replace("${OLD_SERVER_NAME}", "<previous>")
        result = result.replace("${CLIENT_ID}", "<from service principal>")
        result = result.replace("${CLIENT_SECRET}", "<from service principal>")
        result = result.replace("${TENANT_ID}", "<from service principal>")
        result = result.replace("${AZURE_ACCESS_TOKEN}", "<from az cli>")
        result = result.replace("${GCP_ACCESS_TOKEN}", "<from gcloud auth>")
        return result
    elif isinstance(obj, dict):
        return {k: _fill_template(v, project_name, env_vars) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_fill_template(v, project_name, env_vars) for v in obj]
    return obj


def _render_env_in_body(body: object, env_vars: list) -> object:
    """Inject env var list into the request body for providers that support it."""
    if not isinstance(body, dict):
        return body
    # Vercel pattern
    if "env" in body and isinstance(body["env"], list):
        body["env"] = [
            {"key": v["key"], "value": v["value_ref"]}
            for v in env_vars
        ]
    return body


def generate_spec(blueprint: dict, provider_override: str | None = None) -> dict:
    """Generate the deployment executor spec for a Blueprint."""
    provider_name = provider_override or blueprint.get("recommendation", {}).get("primary_provider")
    if not provider_name:
        raise ValueError("No primary_provider in blueprint; cannot generate spec")

    provider_spec = get_provider_spec(provider_name)
    if provider_spec is None:
        raise ValueError(f"Unknown provider: {provider_name}. Known: {list_providers()}")

    project_name = _detect_project_name(blueprint)
    env_vars = _make_env_vars(blueprint)

    # Fill placeholders
    request = _fill_template(provider_spec["request"], project_name, env_vars)
    cli = _fill_template(provider_spec["cli"], project_name, env_vars)
    python_sdk = _fill_template(provider_spec["python_sdk"], project_name, env_vars)
    health_check = _fill_template(provider_spec["health_check"], project_name, env_vars)
    rollback = _fill_template(provider_spec["rollback"], project_name, env_vars)

    # Inject env vars into request body for providers that support it
    if "body" in request and "body_template" in provider_spec["request"]:
        request["body"] = _render_env_in_body(request["body"], env_vars)
        # Remove template reference, keep only filled body
        request["body"] = _fill_template(request["body"], project_name, env_vars)

    spec_id = f"spec_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"

    spec = {
        "deployment_executor_spec": {
            "spec_id": spec_id,
            "blueprint_ref": blueprint.get("blueprint_id"),
            "provider": provider_name,
            "provider_slug": provider_spec["slug"],
            "region": blueprint.get("recommendation", {}).get("region"),
            "architecture": blueprint.get("recommendation", {}).get("architecture"),
            "project_name": project_name,
            "deploy_method": provider_spec["deploy_method"],
            "auth": provider_spec["auth"],
            "request": request,
            "cli": cli,
            "python_sdk": python_sdk,
            "env_vars": env_vars,
            "preflight_checks": provider_spec["preflight_checks"],
            "health_check": health_check,
            "rollback": rollback,
            "estimated_duration_seconds": provider_spec["estimated_duration_seconds"],
            "requires_user_confirmation": True,
            "executable_now": False,  # gate; flipped to True only by explicit user
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    }
    return spec


def save_spec(spec: dict) -> dict:
    """Save spec to disk alongside the blueprint."""
    BLUEPRINTS_DIR.mkdir(parents=True, exist_ok=True)
    spec_id = spec["deployment_executor_spec"]["spec_id"]
    file_path = BLUEPRINTS_DIR / f"{spec_id}.json"
    file_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"save_status": "ok", "spec_id": spec_id, "path": str(file_path)}


def main() -> int:
    p = argparse.ArgumentParser(description="Generate deployment-executor spec from Blueprint")
    p.add_argument("--blueprint", required=True, help="Path to blueprint JSON")
    p.add_argument("--provider", help="Override provider (default: use blueprint.recommendation.primary_provider)")
    p.add_argument("--save", action="store_true", help="Save spec to disk")
    p.add_argument("--json", action="store_true", help="Output JSON only")
    args = p.parse_args()

    bp_path = Path(args.blueprint)
    if not bp_path.exists():
        print(f"❌ Blueprint not found: {bp_path}", file=sys.stderr)
        return 2

    envelope = json.loads(bp_path.read_text(encoding="utf-8"))
    blueprint = envelope.get("blueprint", envelope)

    try:
        spec = generate_spec(blueprint, args.provider)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1

    if args.save:
        result = save_spec(spec)
        spec["_save_result"] = result
        print(f"✅ Saved: {result['path']}", file=sys.stderr)

    if args.json:
        print(json.dumps(spec, indent=2, ensure_ascii=False))
    else:
        s = spec["deployment_executor_spec"]
        print(f"\n{'='*70}")
        print(f"DEPLOYMENT EXECUTOR SPEC: {s['spec_id']}")
        print(f"{'='*70}")
        print(f"  blueprint_ref:  {s['blueprint_ref']}")
        print(f"  provider:       {s['provider']} ({s['provider_slug']})")
        print(f"  region:         {s['region']}")
        print(f"  architecture:   {s['architecture']}")
        print(f"  deploy_method:  {s['deploy_method']}")
        print(f"  project_name:   {s['project_name']}")
        print(f"\n  Auth:")
        print(f"    type:    {s['auth']['type']}")
        print(f"    env_var: {s['auth']['env_var']}")
        print(f"    get it:  {s['auth']['how_to_get']}")
        print(f"\n  CLI command: {s['cli'].get('command', '(none)')}")
        print(f"\n  Env vars needed: {len(s['env_vars'])}")
        for ev in s["env_vars"]:
            print(f"    - {ev['key']} (secret={ev['secret']})")
        print(f"\n  Preflight checks: {len(s['preflight_checks'])}")
        for c in s["preflight_checks"]:
            print(f"    - {c}")
        print(f"\n  Health check: {s['health_check']['method']} {s['health_check']['url_pattern']}")
        print(f"  Rollback: {s['rollback'].get('command', '(none)')}")
        print(f"  Estimated duration: {s['estimated_duration_seconds']}s")
        print(f"\n  executable_now: {s['executable_now']}  (must be flipped to True by user confirmation)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

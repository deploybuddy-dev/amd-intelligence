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
from uuid import uuid4

from blueprint_validation import validate_blueprint
from provider_specs import get_provider_spec, list_providers


BLUEPRINTS_DIR = Path(os.environ.get("DEPLOYBUDDY_HOME") or Path.home() / ".deploybuddy") / "blueprints"


def _detect_project_name(blueprint: dict) -> str:
    """Derive a project name from the blueprint (repo URL > detected_stack)."""
    repo = _github_repo(blueprint)
    source = repo.split("/")[1] if repo else f"{blueprint['repo_context']['detected_stack'][0]}-app"
    return re.sub(r"[^a-z0-9-]+", "-", source.lower()).strip("-") or "deploybuddy-app"


def _github_repo(blueprint: dict) -> str | None:
    repo = blueprint["repo_context"].get("repo_url")
    if not isinstance(repo, str):
        return None
    match = re.fullmatch(
        r"(?:https?://(?:www\.)?github\.com/|git@github\.com:)([a-zA-Z0-9-]+/[a-zA-Z0-9._-]+)/*",
        repo, flags=re.IGNORECASE,
    )
    return match.group(1).removesuffix(".git") if match else None


def _make_env_vars(blueprint: dict) -> list[dict]:
    """Derive required env vars from the blueprint's user_requirement."""
    env_vars = []
    # Common ones per stack
    stack = blueprint.get("repo_context", {}).get("detected_stack", [])
    if "neondatabase" in stack or "neon" in stack:
        env_vars.append({
            "key": "DATABASE_URL",
            "value_ref": "${USER_NEON_DATABASE_URL}",
            "secret": True,
            "how_to_get": "https://console.neon.tech → your project → Connection string",
        })
    elif any(db in stack for db in ["postgresql", "mysql", "mongodb"]):
        env_vars.append({
            "key": "DATABASE_URL",
            "value_ref": "${USER_DATABASE_URL}",
            "secret": True,
            "how_to_get": "From your managed database provider dashboard",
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


def _fill_template(obj, project_name: str, region: str, github_repo: str | None) -> object:
    """Fill Blueprint values and preserve references the Deploy Agent resolves."""
    if isinstance(obj, str):
        # Replace known placeholders
        result = obj
        result = result.replace("${PROJECT_NAME}", project_name)
        result = result.replace("${APP_NAME}", project_name)
        result = result.replace("${SERVICE_NAME}", project_name)
        result = result.replace("${SERVICE_ID}", f"<set after first deploy>")
        result = result.replace("${DEPLOYMENT_ID}", "<filled by deploy agent>")
        result = result.replace("${DEPLOY_ID}", "<filled by deploy agent>")
        if github_repo:
            result = result.replace("${GITHUB_REPO}", github_repo)
        result = result.replace("${REGION}", region)
        result = result.replace("${AWS_REGION}", region)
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
        return {k: _fill_template(v, project_name, region, github_repo) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_fill_template(v, project_name, region, github_repo) for v in obj]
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
    findings = validate_blueprint(blueprint)["validation_result"]["findings"]
    fatal_messages = [item["message"] for item in findings if item["severity"] == "FATAL"]
    if fatal_messages:
        raise ValueError("Blueprint validation failed: " + " | ".join(fatal_messages))

    recommendation = blueprint["recommendation"]
    provider_name = provider_override or recommendation["primary_provider"]
    region = recommendation["region"]
    if not re.fullmatch(r"[A-Za-z0-9-]+", region):
        raise ValueError("Invalid recommendation.region: expected a region code")

    provider_spec = get_provider_spec(provider_name)
    if provider_spec is None:
        raise ValueError(f"Unknown provider: {provider_name}. Known: {list_providers()}")

    project_name = _detect_project_name(blueprint)
    github_repo = _github_repo(blueprint)
    env_vars = _make_env_vars(blueprint)

    template_values = (project_name, region, github_repo)
    request = _fill_template(provider_spec["request"], *template_values)
    cli = _fill_template(provider_spec["cli"], *template_values)
    python_sdk = _fill_template(provider_spec["python_sdk"], *template_values)
    health_check = _fill_template(provider_spec["health_check"], *template_values)
    rollback = _fill_template(provider_spec["rollback"], *template_values)

    if "body_template" in request:
        request["body"] = _render_env_in_body(request.pop("body_template"), env_vars)

    now = datetime.now(timezone.utc)
    spec = {
        "deployment_executor_spec": {
            "spec_id": f"spec_{now:%Y%m%d_%H%M%S}_{uuid4().hex}",
            "blueprint_ref": blueprint.get("blueprint_id"),
            "provider": provider_name,
            "provider_slug": provider_spec["slug"],
            "region": region,
            "architecture": recommendation["architecture"],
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
            "created_at": now.isoformat(),
        }
    }
    return spec


def save_spec(spec: dict) -> dict:
    """Save spec to disk alongside the blueprint."""
    BLUEPRINTS_DIR.mkdir(parents=True, exist_ok=True)
    spec_id = spec["deployment_executor_spec"]["spec_id"]
    file_path = BLUEPRINTS_DIR / f"{spec_id}.json"
    temp_path = BLUEPRINTS_DIR / f".{spec_id}.tmp"
    try:
        temp_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False), encoding="utf-8")
        temp_path.replace(file_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return {"save_status": "ok", "spec_id": spec_id, "path": str(file_path)}


def main() -> int:
    p = argparse.ArgumentParser(description="Generate deployment-executor spec from Blueprint")
    p.add_argument("--blueprint", required=True, help="Path to blueprint JSON")
    p.add_argument("--provider", help="Override provider (default: use blueprint.recommendation.primary_provider)")
    p.add_argument("--save", action="store_true", help="Save spec to disk")
    p.add_argument("--json", action="store_true", help="Output JSON only")
    args = p.parse_args()

    exit_code = 2
    try:
        envelope = json.loads(Path(args.blueprint).read_text(encoding="utf-8"))
        exit_code = 1
        if not isinstance(envelope, dict):
            raise ValueError("Blueprint JSON must contain an object")
        blueprint = envelope.get("blueprint", envelope)
        metadata = envelope.get("_envelope")
        if isinstance(metadata, dict) and metadata.get("status") == "draft":
            raise ValueError("Blueprint validation failed: _envelope.status is draft")
        spec = generate_spec(blueprint, args.provider)
        if args.save:
            exit_code = 2
            result = save_spec(spec)
            spec["_save_result"] = result
            print(f"✅ Saved: {result['path']}", file=sys.stderr)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": "DEPLOYMENT_SPEC_FAILED", "message": str(exc)}))
        else:
            print(f"❌ {exc}", file=sys.stderr)
        return exit_code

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

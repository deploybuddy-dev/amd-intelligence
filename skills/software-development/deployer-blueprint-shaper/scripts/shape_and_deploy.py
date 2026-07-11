"""
Deployer Blueprint Shaper — Intel/DeployBuddy BP → Deployer-compatible JSON + HTTP POST.

This module:
1. Takes a validated Intel Blueprint or a final DeployBuddy Blueprint
2. Shapes it into Deployer's executable schema (services[]/project/apiKeys)
3. Optionally POSTs to Deployer at /api/deployments
4. Returns Deployer response in a normalized format
"""

import json
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Default Deployer endpoint
DEFAULT_DEPLOYER_URL = "http://localhost:8080"

# Service type mapping (Intel layer → Deployer service.type)
SERVICE_TYPE_MAP = {
    "frontend": "frontend",
    "backend": "backend",
    "database": "database",
    "worker": "ai",  # default worker as ai; refine if framework is AI
}

# Provider alignment (Intel → Deployer)
# Note: Deployer only supports 7 providers. Other 10 in Intel are advisory.
DEPLOYER_PROVIDERS = {
    "Vercel": "vercel",
    "Netlify": "netlify",
    "Render": "render",
    "Render.com": "render",
    "Railway": "railway",
    "Neon": "neon",
    "Supabase": "supabase",
    "Modal": "modal",
    "Modal.com": "modal",
    # Advisory (not in Deployer — but Intel can still recommend)
    "Fly.io": "fly-io",  # not deployer-compatible
    "Cloudflare Pages+Workers": "cloudflare",
    "AWS ECS Fargate": "aws",
    "GCP Cloud Run": "gcp",
    "DO App Platform": "do",
    "Hetzner Cloud": "hetzner",
    "Azure Container Apps": "azure",
}

# Framework mapping (Intel detected → Deployer framework string)
FRAMEWORK_MAP = {
    "nextjs": "nextjs",
    "react": "react",
    "vue": "vue",
    "svelte": "svelte",
    "sveltekit": "sveltekit",
    "astro": "astro",
    "express": "express",
    "fastify": "fastify",
    "nestjs": "nestjs",
    "fastapi": "fastapi",
    "flask": "flask",
    "django": "django",
    "starlette": "fastapi",  # close enough
    "gin": "gin",
    "echo": "echo",
    "fiber": "fiber",
    "chi": "go-http",
    "spring-boot": "spring-boot",
    "axum": "rust",
    "actix-web": "rust",
    "rocket": "rust",
    "rails": "rails",
    "laravel": "laravel",
}

# Build/install/output defaults
BUILD_DEFAULTS = {
    "nextjs": {"install": "npm install", "build": "npm run build", "output": ".next"},
    "react": {"install": "npm install", "build": "npm run build", "output": "dist"},
    "vue": {"install": "npm install", "build": "npm run build", "output": "dist"},
    "svelte": {"install": "npm install", "build": "npm run build", "output": "dist"},
    "express": {"install": "npm install", "build": None, "output": None},
    "fastify": {"install": "npm install", "build": None, "output": None},
    "fastapi": {"install": "pip install -r requirements.txt", "build": None, "output": None},
    "flask": {"install": "pip install -r requirements.txt", "build": None, "output": None},
    "django": {"install": "pip install -r requirements.txt", "build": None, "output": None},
    "gin": {"build": "go build -o app .", "output": "app"},
    "spring-boot": {"build": "./mvnw package", "output": "target/*.jar"},
    "axum": {"build": "cargo build --release", "output": "target/release/app"},
}

# Port defaults
PORT_DEFAULTS = {
    "nextjs": 3000, "react": 3000, "vue": 3000, "svelte": 3000, "astro": 3000,
    "express": 3000, "fastify": 3000, "nestjs": 3000,
    "fastapi": 8000, "flask": 5000, "django": 8000,
    "gin": 8080, "echo": 8080, "fiber": 8080, "chi": 8080,
    "spring-boot": 8080,
    "axum": 8080, "actix-web": 8080, "rocket": 8080,
}

# Deployer-known providers
DEPLOYER_VALID_PROVIDERS = {"vercel", "netlify", "render", "railway", "neon", "supabase", "modal"}


def _normalize_provider(intel_provider: str) -> str:
    """Map Intel provider name to Deployer provider key."""
    if not intel_provider:
        return ""
    raw = str(intel_provider).strip()
    if raw in DEPLOYER_PROVIDERS:
        return DEPLOYER_PROVIDERS[raw]

    normalized = raw.lower().strip()
    normalized = normalized.replace("_", "-").replace(" ", "-")
    normalized = normalized.removesuffix(".com")

    aliases = {
        "rendercom": "render",
        "render-com": "render",
        "modalcom": "modal",
        "modal-com": "modal",
        "vercel-app": "vercel",
    }
    return aliases.get(normalized, normalized)


def _is_deployer_compatible(provider: str) -> bool:
    """Check if provider is in Deployer's supported set."""
    return _normalize_provider(provider) in DEPLOYER_VALID_PROVIDERS


def _is_deploybuddy_blueprint(blueprint: dict) -> bool:
    """Detect the final DeployBuddy Blueprint format accepted by Deployer."""
    return isinstance(blueprint, dict) and isinstance(blueprint.get("services"), list)


def _unwrap_blueprint_payload(payload: Any) -> dict:
    """Accept raw blueprint, {blueprint}, {deploybuddy_blueprint}, {deploymentRequest}, or nested variants."""
    current = payload
    for _ in range(5):
        if not isinstance(current, dict):
            break
        if "deploymentRequest" in current and isinstance(current["deploymentRequest"], dict):
            current = current["deploymentRequest"]
            continue
        if (
            "blueprint" in current
            and isinstance(current["blueprint"], dict)
            and not _is_deploybuddy_blueprint(current)
        ):
            current = current["blueprint"]
            continue
        # LLM responses may nest the actual blueprint under "deploybuddy_blueprint"
        if (
            "deploybuddy_blueprint" in current
            and isinstance(current["deploybuddy_blueprint"], dict)
            and not _is_deploybuddy_blueprint(current)
        ):
            current = current["deploybuddy_blueprint"]
            continue
        break

    if not isinstance(current, dict):
        raise ValueError("Blueprint payload must be a JSON object")
    return current


def _derive_project_name(repo_url: str | None = None, project_name: str | None = None,
                         blueprint: dict | None = None) -> str:
    """Pick a stable project name from explicit input, blueprint.project, repo URL, or fallback."""
    if project_name:
        return project_name

    if blueprint:
        project = blueprint.get("project", {})
        if isinstance(project, dict) and project.get("name"):
            return str(project["name"]).strip()

    if repo_url:
        m = re.search(r"github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?$", repo_url)
        if m:
            return m.group(2).lower().replace("_", "-").replace(".", "-")

    return "deploybuddy-app"


def _string_map(value: Any) -> dict:
    """Coerce a dict-like value into map[string]string-compatible JSON."""
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items() if v is not None}


def _detect_services_from_blueprint(blueprint: dict) -> list[dict]:
    """
    Split Intel Blueprint into multiple Deployer services.
    A single Intel BP can have multiple layers (frontend + backend + database).
    Each layer becomes a service.

    Fallback: when repo_context is missing or empty, infer services from
    recommendation, user_requirement, or other top-level fields so that
    shaping never fails with an empty service list.
    """
    services = []
    repo_context = blueprint.get("repo_context") or {}
    layers = repo_context.get("layers") or []
    detected_stack = repo_context.get("detected_stack") or []
    intel_provider = blueprint.get("recommendation", {}).get("primary_provider", "")
    deployer_provider = _normalize_provider(intel_provider)
    frameworks = repo_context.get("frameworks") or []

    # Also look for service_type hints from user_requirement
    user_requirement = blueprint.get("user_requirement") or {}
    service_types = user_requirement.get("service_type") or []
    if isinstance(service_types, str):
        service_types = [service_types]

    # 1. Frontend service
    frontend_frameworks = {"nextjs", "react", "vue", "svelte", "sveltekit", "astro", "nuxt"}
    if (any(fw in frontend_frameworks for fw in detected_stack)
            or "frontend" in layers
            or "web_frontend" in service_types):
        fw_name = next((f for f in detected_stack if f in frontend_frameworks), "nextjs")
        services.append({
            "id": "frontend",
            "type": "frontend",
            "provider": deployer_provider if _is_deployer_compatible(intel_provider) else "vercel",
            "framework": FRAMEWORK_MAP.get(fw_name, "nextjs"),
            "intel_provider_was": intel_provider,
        })

    # 2. Backend service
    backend_frameworks = {"express", "fastify", "nestjs", "fastapi", "flask", "django", "starlette",
                         "gin", "echo", "fiber", "chi", "spring-boot", "rails", "laravel",
                         "axum", "actix-web", "rocket"}
    if (any(fw in backend_frameworks for fw in detected_stack)
            or "backend" in layers
            or "backend" in service_types):
        # For Spring Boot or AI frameworks, prefer Modal if available
        if "spring-boot" in detected_stack or "axum" in detected_stack or "actix-web" in detected_stack:
            # JVM/Rust not ideal for these PaaS; use Render as fallback
            provider = "render"
        elif intel_provider in ("Railway", "Render", "Vercel") and _is_deployer_compatible(intel_provider):
            provider = deployer_provider
        else:
            provider = "render"  # safest default for backend
        fw_name = next((f for f in detected_stack if f in backend_frameworks), "express")
        services.append({
            "id": "backend",
            "type": "backend",
            "provider": provider,
            "framework": FRAMEWORK_MAP.get(fw_name, "express"),
            "intel_provider_was": intel_provider,
        })

    # 3. Database service
    if ("database" in layers
            or "database" in service_types
            or any(db in detected_stack for db in ["postgresql", "mysql", "mongodb"])):
        # Prefer Neon for PostgreSQL
        if "postgresql" in detected_stack:
            services.append({
                "id": "database",
                "type": "database",
                "provider": "neon",
                "engine": "postgres",
                "version": "16",
            })
        elif "mongodb" in detected_stack:
            # MongoDB not in Deployer; use Supabase (which is also Postgres, but API differs)
            services.append({
                "id": "database",
                "type": "database",
                "provider": "supabase",
                "engine": "postgres",
                "version": "16",
            })
        elif "mysql" in detected_stack:
            # MySQL not in Deployer; fallback to Neon Postgres
            services.append({
                "id": "database",
                "type": "database",
                "provider": "neon",
                "engine": "postgres",
                "version": "16",
            })
        else:
            services.append({
                "id": "database",
                "type": "database",
                "provider": "neon",
                "engine": "postgres",
                "version": "16",
            })

    # 4. AI/Worker service
    if "worker" in layers or "ai_model" in service_types or "worker" in service_types:
        services.append({
            "id": "worker",
            "type": "ai",
            "provider": "modal",
            "framework": "python",
        })

    # 5. Fallback: if no services detected from layers/stack/service_type,
    #    infer a minimal service from recommendation or blueprint-level hints
    if not services:
        services = _fallback_services_from_recommendation(blueprint, deployer_provider, intel_provider)

    return services


def _fallback_services_from_recommendation(blueprint: dict, deployer_provider: str,
                                            intel_provider: str) -> list[dict]:
    """
    Last-resort service detection when repo_context.layers and detected_stack
    are both empty or missing. Uses recommendation, architecture, and any
    other available hints to build at least one service.
    """
    services = []
    recommendation = blueprint.get("recommendation") or {}
    architecture = recommendation.get("architecture", "")

    # Determine provider
    provider = deployer_provider if _is_deployer_compatible(intel_provider) else "render"

    # If the blueprint has architecture info, use it to decide service type
    if architecture in ("serverless", "static"):
        # Likely a frontend-oriented app
        services.append({
            "id": "frontend",
            "type": "frontend",
            "provider": deployer_provider if _is_deployer_compatible(intel_provider) else "vercel",
            "framework": "nextjs",
            "intel_provider_was": intel_provider,
        })
    else:
        # Default: create a backend service
        services.append({
            "id": "backend",
            "type": "backend",
            "provider": provider,
            "framework": "express",
            "intel_provider_was": intel_provider,
        })

    return services


def _add_repository_and_build(service: dict, repo_url: str | None) -> None:
    """Add repository + build spec to a service (skip for databases)."""
    if service["type"] == "database":
        return
    if repo_url and not service.get("repository"):
        service["repository"] = {"url": repo_url, "branch": "main", "root": "/"}
    # Add build defaults based on framework
    fw = service.get("framework", "")
    if fw in BUILD_DEFAULTS and not service.get("build"):
        build = BUILD_DEFAULTS[fw]
        service["build"] = {k: v for k, v in build.items() if v is not None}


def _add_runtime(service: dict) -> None:
    """Add runtime port for backend services."""
    if service["type"] in ("backend", "frontend", "ai"):
        if service.get("runtime"):
            return
        fw = service.get("framework", "")
        port = PORT_DEFAULTS.get(fw, 3000)
        if service["type"] == "frontend" and fw in ("nextjs", "react", "vue", "svelte"):
            port = PORT_DEFAULTS.get(fw, 3000)
        service["runtime"] = {"port": port}


def _add_environment(service: dict, user_env: dict | None, all_services: list) -> None:
    """Add environment variables. Cross-service refs use ${serviceId.outputName}."""
    env = _string_map(service.get("environment"))

    # User-provided env vars
    if user_env:
        env.update(_string_map(user_env))

    # Auto cross-service references
    if service["id"] == "backend":
        # Find database service
        db_svc = next((s for s in all_services if s["type"] == "database"), None)
        if db_svc:
            env.setdefault("DATABASE_URL", f"${{{db_svc['id']}.connectionString}}")
        env.setdefault("JWT_SECRET", "YOUR_JWT_SECRET")

    if service["id"] == "frontend":
        # Find backend service
        backend_svc = next((s for s in all_services if s["type"] == "backend"), None)
        if backend_svc:
            fw = service.get("framework", "")
            if fw in ("nextjs",):
                env.setdefault("NEXT_PUBLIC_API_URL", f"${{{backend_svc['id']}.url}}")
            elif fw in ("react", "vite"):
                env.setdefault("VITE_API_URL", f"${{{backend_svc['id']}.url}}")
            elif fw in ("svelte", "sveltekit"):
                env.setdefault("VITE_API_URL", f"${{{backend_svc['id']}.url}}")
            elif fw in ("astro",):
                env.setdefault("PUBLIC_API_URL", f"${{{backend_svc['id']}.url}}")

    if service["id"] == "worker":
        env.setdefault("OPENAI_API_KEY", "YOUR_OPENAI_API_KEY")
        env.setdefault("MODEL_NAME", "gpt-4.1-mini")

    if env:
        service["environment"] = env


def _set_depends_on(services: list) -> None:
    """Wire dependsOn: database → backend → frontend → worker."""
    order = ["database", "backend", "frontend", "ai", "worker"]
    sorted_services = sorted(services, key=lambda s: order.index(s["type"]) if s["type"] in order else 99)

    for i, svc in enumerate(sorted_services):
        if i > 0:
            svc["dependsOn"] = [sorted_services[i - 1]["id"]]


def _set_depends_on_if_absent(services: list) -> None:
    """Only infer dependsOn when the blueprint did not specify dependencies at all."""
    if any(svc.get("dependsOn") for svc in services):
        return
    _set_depends_on(services)


def _build_health_checks(services: list) -> list[dict]:
    """Build verification.healthChecks for backend/AI services."""
    checks = []
    for svc in services:
        if svc["type"] in ("backend", "ai"):
            checks.append({
                "service": svc["id"],
                "path": "/health",
                "expectedStatus": 200,
            })
    return checks


def _build_api_keys(services: list) -> dict:
    """Build apiKeys structure with placeholders for each unique provider."""
    providers = sorted({
        _normalize_provider(s.get("provider", ""))
        for s in services
        if _normalize_provider(s.get("provider", ""))
    })
    api_keys: dict[str, dict] = {}

    for prov in providers:
        if prov == "vercel":
            api_keys[prov] = {"token": "YOUR_VERCEL_TOKEN", "teamId": "OPTIONAL_TEAM_ID"}
        elif prov == "netlify":
            api_keys[prov] = {"token": "YOUR_NETLIFY_TOKEN", "accountId": "YOUR_NETLIFY_ACCOUNT_ID"}
        elif prov == "render":
            api_keys[prov] = {
                "token": "YOUR_RENDER_TOKEN",
                "ownerId": "YOUR_RENDER_WORKSPACE_ID",
                "region": "singapore",
                "plan": "starter",
            }
        elif prov == "railway":
            api_keys[prov] = {"token": "YOUR_RAILWAY_TOKEN"}
        elif prov == "neon":
            api_keys[prov] = {"apiKey": "YOUR_NEON_API_KEY", "region": "aws-ap-southeast-1"}
        elif prov == "supabase":
            api_keys[prov] = {
                "accessToken": "YOUR_SUPABASE_ACCESS_TOKEN",
                "organizationSlug": "YOUR_ORG_SLUG",
                "databasePassword": "YOUR_DATABASE_PASSWORD",
                "region": "us-east-1",
            }
        elif prov == "modal":
            api_keys[prov] = {
                "tokenId": "YOUR_MODAL_TOKEN_ID",
                "tokenSecret": "YOUR_MODAL_TOKEN_SECRET",
                "entrypoint": "app.py",
                "environment": "main",
            }
    return api_keys


def _shape_deploybuddy_blueprint(blueprint: dict, repo_url: str | None = None,
                                 project_name: str | None = None,
                                 user_env: dict | None = None,
                                 dry_run: bool = False) -> dict:
    """
    Normalize an already-final DeployBuddy Blueprint.

    This path is intentionally conservative: it preserves service repository/build/runtime/env/
    dependsOn values produced by Intelligence or edited by the user, then only fills safe
    defaults required by the Deployer.
    """
    services = []
    for index, raw_service in enumerate(blueprint.get("services", []), start=1):
        if not isinstance(raw_service, dict):
            continue

        service = json.loads(json.dumps(raw_service))
        service.setdefault("id", f"service-{index}")
        service.setdefault("type", "backend")
        service["type"] = str(service["type"]).strip().lower()

        provider = _normalize_provider(service.get("provider", ""))
        if provider:
            service["provider"] = provider

        if "environment" in service:
            service["environment"] = _string_map(service.get("environment"))

        _add_repository_and_build(service, repo_url)
        _add_runtime(service)
        services.append(service)

    if not services:
        raise ValueError("DeployBuddy blueprint must contain at least one service in services[]")

    _set_depends_on_if_absent(services)

    for service in services:
        _add_environment(service, user_env, services)

    project = blueprint.get("project", {})
    if not isinstance(project, dict):
        project = {}

    final_project_name = _derive_project_name(repo_url=repo_url, project_name=project_name,
                                              blueprint=blueprint)
    environment = str(project.get("environment") or "production").strip() or "production"

    metadata = blueprint.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.setdefault("generatedBy", "DeployBuddy Intelligence")
    metadata.setdefault("createdAt", datetime.now(timezone.utc).isoformat())

    verification = blueprint.get("verification")
    if not isinstance(verification, dict):
        health_checks = _build_health_checks(services)
        verification = {"healthChecks": health_checks} if health_checks else {}

    deployer_blueprint = {
        "version": str(blueprint.get("version") or "1.0"),
        "metadata": metadata,
        "project": {
            "name": final_project_name,
            "environment": environment,
        },
        "services": services,
    }
    if verification:
        deployer_blueprint["verification"] = verification

    return {
        "blueprint": deployer_blueprint,
        "apiKeys": _build_api_keys(services),
        "options": {"dryRun": dry_run},
    }


def shape(blueprint: dict, repo_url: str | None = None, project_name: str | None = None,
         user_env: dict | None = None, dry_run: bool = False) -> dict:
    """
    Convert Intel Blueprint or final DeployBuddy Blueprint to DeploymentRequest.
    """
    blueprint = _unwrap_blueprint_payload(blueprint)

    if _is_deploybuddy_blueprint(blueprint):
        return _shape_deploybuddy_blueprint(
            blueprint,
            repo_url=repo_url,
            project_name=project_name,
            user_env=user_env,
            dry_run=dry_run,
        )

    services = _detect_services_from_blueprint(blueprint)

    if not services:
        raise ValueError(
            "Could not detect any services from blueprint layers. "
            f"repo_context.layers={blueprint.get('repo_context', {}).get('layers', [])}, "
            f"repo_context.detected_stack={blueprint.get('repo_context', {}).get('detected_stack', [])}, "
            f"user_requirement.service_type={blueprint.get('user_requirement', {}).get('service_type', [])}, "
            f"recommendation={blueprint.get('recommendation', {}).get('primary_provider', 'none')}, "
            f"top-level keys={list(blueprint.keys())}"
        )

    # Add repository + build to each service
    for svc in services:
        _add_repository_and_build(svc, repo_url)
        _add_runtime(svc)

    # Wire dependsOn
    _set_depends_on(services)

    # Add environment vars
    for svc in services:
        _add_environment(svc, user_env, services)

    # Determine project name
    project_name = _derive_project_name(repo_url=repo_url, project_name=project_name)

    # Build health checks
    health_checks = _build_health_checks(services)
    verification = {"healthChecks": health_checks} if health_checks else {}

    # Build apiKeys
    api_keys = _build_api_keys(services)

    # Build final request
    request = {
        "blueprint": {
            "version": "1.0",
            "metadata": {
                "generatedBy": "DeployBuddy Intelligence",
                "createdAt": datetime.now(timezone.utc).isoformat(),
            },
            "project": {
                "name": project_name,
                "environment": "production",
            },
            "services": services,
            **({"verification": verification} if verification else {}),
        },
        "apiKeys": api_keys,
        "options": {"dryRun": dry_run},
    }
    return request


def post_to_deployer(request: dict, deployer_url: str = DEFAULT_DEPLOYER_URL,
                      timeout: int = 60) -> dict:
    """
    POST the shaped request to the Deployer HTTP API.
    Returns the Deployer response (or a normalized error).
    """
    payload = json.dumps(request).encode("utf-8")
    url = f"{deployer_url.rstrip('/')}/api/deployments"

    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return {
                "ok": True,
                "status_code": resp.status,
                "response": json.loads(body),
            }
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8") if e.fp else ""
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"error": body}
        return {
            "ok": False,
            "status_code": e.code,
            "response": parsed,
        }
    except urllib.error.URLError as e:
        return {
            "ok": False,
            "status_code": 0,
            "response": {"error": f"Cannot reach Deployer at {url}: {e.reason}"},
        }
    except (TimeoutError, OSError) as e:
        return {
            "ok": False,
            "status_code": 0,
            "response": {"error": f"Timeout/connection error: {str(e)}"},
        }


def save_request(request: dict, blueprint_id: str | None = None) -> str:
    """Save the shaped request to disk for audit trail."""
    deploybuddy_home = Path.home() / ".deploybuddy" / "blueprints"
    deploybuddy_home.mkdir(parents=True, exist_ok=True)

    bid = blueprint_id or f"req_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    file_path = deploybuddy_home / f"deploy_request_{bid}.json"
    file_path.write_text(json.dumps(request, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(file_path)


def main():
    """CLI for testing."""
    import argparse
    p = argparse.ArgumentParser(description="Shape an Intel Blueprint to Deployer format")
    p.add_argument("--blueprint", required=True, help="Path to Intel Blueprint JSON")
    p.add_argument("--repo", help="Repo URL (required for non-database services)")
    p.add_argument("--project", help="Project name (default: derived from repo)")
    p.add_argument("--deployer-url", default=DEFAULT_DEPLOYER_URL, help="Deployer endpoint")
    p.add_argument("--dry-run", action="store_true", help="Validate without executing")
    p.add_argument("--post", action="store_true", help="POST to Deployer after shaping")
    p.add_argument("--save", action="store_true", help="Save shaped request to disk")
    args = p.parse_args()

    # Load Blueprint
    bp_path = Path(args.blueprint)
    if not bp_path.exists():
        print(f"❌ Blueprint not found: {bp_path}", file=sys.stderr)
        return 2
    envelope = json.loads(bp_path.read_text(encoding="utf-8"))
    blueprint = _unwrap_blueprint_payload(envelope)

    # Shape
    request = shape(blueprint, repo_url=args.repo, project_name=args.project,
                   dry_run=args.dry_run)

    # Save
    if args.save:
        path = save_request(request, blueprint_id=blueprint.get("blueprint_id"))
        print(f"✅ Saved: {path}", file=sys.stderr)

    # Print shaped request
    print(json.dumps(request, indent=2, ensure_ascii=False))

    # Post
    if args.post:
        result = post_to_deployer(request, args.deployer_url)
        print(f"\n--- Deployer response (status={result['status_code']}) ---")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["ok"] else 1

    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())

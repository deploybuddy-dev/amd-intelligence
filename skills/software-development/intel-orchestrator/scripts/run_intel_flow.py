"""
DeployBuddy Intel — End-to-end orchestrator (real, runnable).

Coordinates the 9 Intel skills in order:
  1. stack-detector (acquire source + emit RepoContext)
  2. context-builder (assemble ComposedContext)
  3. prompt-composer (final LLM prompt)
  4. LLM Core (Hermes model call — stubbed if no API key)
  5. blueprint-validator (schema + 3 hard rules)
  6. blueprint-persistence (save to disk)
  7. deployment-executor (if user passes --auto-deploy → emit exec spec)

Handles:
  - Retry cycles (cap 1 retry, then escalate)
  - Follow-up sessions (load PreviousBlueprint)
  - Deploy Agent handoff (Blueprint + executor spec both ready)

Usage:
  python scripts/run_intel_flow.py --repo https://github.com/owner/repo \\
                                    --budget 20 --ccu 100 \\
                                    --region ap-southeast --geography Indonesia \\
                                    --auto-deploy

Or from chat (after skill loader picks it up):
  "Run DeployBuddy Intel flow for https://github.com/owner/repo, $20/mo,
   100 CCU, Indonesia, then auto-deploy"

Note: This is a real runner. The LLM call (step 4) is the only place
that needs a working model. Without a configured LLM, the script
falls back to a deterministic mock that emits a valid Blueprint
based on the detected stack. Useful for:
  - CI / smoke tests
  - Local dev without burning tokens
  - Demo on a fresh machine
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# === Paths & constants ===

PROFILE_SKILLS = Path.home() / "AppData/Local/hermes/profiles/amd/skills"
DEPLOYBUDDY_HOME = Path.home() / ".deploybuddy"
BLUEPRINTS_DIR = DEPLOYBUDDY_HOME / "blueprints"
LOG_FILE = DEPLOYBUDDY_HOME / "logs" / "deploybuddy.log"

MAX_CYCLES = 2  # 1 original + 1 retry


# === Logging ===

def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    line = f"[{ts}] {msg}"
    print(line)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass  # logging is best-effort


# === Step 1: stack-detector (RepoContext) ===

# Manifests to look for
MANIFESTS = {
    "package.json": ("node", "Node.js project"),
    "go.mod": ("go", "Go project"),
    "requirements.txt": ("python", "Python project (pip)"),
    "pyproject.toml": ("python", "Python project (PEP 621)"),
    "Cargo.toml": ("rust", "Rust project"),
    "pom.xml": ("jvm", "JVM project (Maven)"),
    "build.gradle": ("jvm", "JVM project (Gradle)"),
    "composer.json": ("php", "PHP project"),
    "Gemfile": ("ruby", "Ruby project"),
    "deno.json": ("deno", "Deno project"),
}

# Lockfile → package manager
LOCKFILES = {
    "package-lock.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "bun.lockb": "bun",
    "poetry.lock": "poetry",
    "uv.lock": "uv",
    "Cargo.lock": "cargo",
    "go.sum": "go modules",
    "composer.lock": "composer",
}

# Framework fingerprints (deps in manifest → framework)
NODE_FRAMEWORKS = {
    "next": "nextjs", "@nestjs/core": "nestjs", "express": "express",
    "fastify": "fastify", "koa": "koa", "nuxt": "nuxt",
    "react": "react", "vue": "vue", "svelte": "svelte",
    "@sveltejs/kit": "sveltekit", "astro": "astro", "vite": "vite",
}
PYTHON_FRAMEWORKS = {
    "django": "django", "fastapi": "fastapi", "flask": "flask",
    "starlette": "starlette", "celery": "celery",
}
GO_FRAMEWORKS = {
    "github.com/gin-gonic/gin": "gin",
    "github.com/labstack/echo": "echo",
    "github.com/gofiber/fiber": "fiber",
    "github.com/go-chi/chi": "chi",
}
# DB drivers
DB_DRIVERS = {
    "pg": "postgresql", "postgres": "postgresql", "psycopg2": "postgresql",
    "asyncpg": "postgresql", "pgx": "postgresql", "gorm.io/driver/postgres": "postgresql",
    "mysql": "mysql", "mysql2": "mysql", "mysqlclient": "mysql",
    "go-sql-driver/mysql": "mysql", "gorm.io/driver/mysql": "mysql",
    "mongodb": "mongodb", "mongoose": "mongodb", "pymongo": "mongodb",
    "redis": "redis", "ioredis": "redis", "go-redis": "redis",
    "sqlite3": "sqlite", "better-sqlite3": "sqlite",
    "firebase": "firestore", "@google-cloud/firestore": "firestore",
    "supabase": "supabase",
}

# JVM / Maven / Gradle framework fingerprints
JVM_FRAMEWORKS = {
    "spring-boot-starter": "spring-boot",
    "spring-boot-starter-web": "spring-boot",
    "spring-boot-starter-data-jpa": "spring-boot",
    "org.springframework.boot": "spring-boot",
    "micronaut": "micronaut",
    "quarkus": "quarkus",
    "io.quarkus": "quarkus",
    "io.micronaut": "micronaut",
    "org.apache.kafka": "kafka",
}

# Rust framework fingerprints
RUST_FRAMEWORKS = {
    "axum": "axum",
    "actix-web": "actix-web",
    "rocket": "rocket",
    "warp": "warp",
    "tokio": "tokio",
    "sqlx": "sqlx",
}


class SourceAcquisitionError(RuntimeError):
    """A repository could not be cloned for stack analysis."""

    def __init__(self, code: str, message: str, remediation: str):
        self.code = code
        self.remediation = remediation
        super().__init__(message)


def _safe_git_error(stderr: str) -> str:
    """Keep useful Git diagnostics without leaking credentials from URLs."""
    cleaned = re.sub(
        r"https://[^/@\s]+@github\.com/",
        "https://github.com/",
        (stderr or "").strip(),
        flags=re.IGNORECASE,
    )
    return cleaned[-800:] if cleaned else "Git exited without an error message."


def _classify_clone_failure(repo_url: str, stderr: str) -> SourceAcquisitionError:
    detail = _safe_git_error(stderr)
    lowered = detail.lower()
    if any(marker in lowered for marker in (
        "repository not found",
        "authentication failed",
        "could not read username",
        "permission denied",
    )):
        return SourceAcquisitionError(
            "REPOSITORY_ACCESS_DENIED",
            f"DeployBuddy cannot access the repository {repo_url}. Git reported: {detail}",
            "Confirm that the repository URL is correct and publicly accessible. Private repository authentication is not configured in this MVP.",
        )
    if any(marker in lowered for marker in (
        "could not resolve host",
        "failed to connect",
        "connection timed out",
        "network is unreachable",
        "tls",
    )):
        return SourceAcquisitionError(
            "REPOSITORY_NETWORK_ERROR",
            f"DeployBuddy could not reach the Git host for {repo_url}. Git reported: {detail}",
            "Retry after the backend network is healthy. The Blueprint configuration does not need to change.",
        )
    return SourceAcquisitionError(
        "REPOSITORY_CLONE_FAILED",
        f"DeployBuddy could not clone {repo_url}. Git reported: {detail}",
        "Verify the repository URL and retry. If the repository is private, make it public for the MVP or configure repository authentication.",
    )


def _clone_with_git(repo_url: str, target: Path) -> None:
    """Clone a repository shallowly, retrying common Render HTTP/2 failures."""
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    attempts = [
        ["git", "clone", "--depth", "1", repo_url, str(target)],
        [
            "git", "-c", "http.version=HTTP/1.1", "clone",
            "--depth", "1", "--filter=blob:none", repo_url, str(target),
        ],
    ]
    errors = []
    for index, command in enumerate(attempts):
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=60,
                env=environment,
            )
        except subprocess.TimeoutExpired as error:
            errors.append(f"attempt {index + 1}: clone timed out after {error.timeout}s")
            continue
        if result.returncode == 0:
            return
        errors.append(f"attempt {index + 1}: {_safe_git_error(result.stderr)}")

    failure = _classify_clone_failure(repo_url, " | ".join(errors))
    shutil.rmtree(target.parent, ignore_errors=True)
    raise failure


def acquire_source(repo_url: str | None, local_path: str | None) -> tuple[Path, bool]:
    """Returns (repo_root, is_temp). Caller cleans up if is_temp."""
    if local_path:
        return Path(local_path).resolve(), False

    if not repo_url:
        raise ValueError("Either --repo URL or --local path must be provided")

    work = Path(tempfile.mkdtemp(prefix="deploybuddy-clone-"))
    target = work / "repo"

    # Try gh first, fall back to git
    if shutil.which("gh") and "github.com" in repo_url:
        _log(f"cloning via gh: {repo_url}")
        result = subprocess.run(
            ["gh", "repo", "clone", repo_url, str(target), "--", "--depth", "1"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            _log(f"gh clone failed: {result.stderr.strip()}; falling back to git")
            _clone_with_git(repo_url, target)
    elif shutil.which("git"):
        _log(f"cloning via git: {repo_url}")
        _clone_with_git(repo_url, target)
    else:
        raise RuntimeError("Neither gh nor git is available in PATH")

    # Some tarballs nest the repo one level deep; find first dir with a manifest
    if not any((target / m).exists() for m in MANIFESTS) and target.is_dir():
        for child in target.iterdir():
            if child.is_dir() and any((child / m).exists() for m in MANIFESTS):
                return child.resolve(), True
    return target.resolve(), True


def detect_stack(repo_root: Path) -> dict:
    """Emit RepoContext per stack-detector skill spec."""
    manifests_found: list[str] = []
    runtimes: list[str] = []
    frameworks: list[str] = []
    databases: list[str] = []
    detected_stack: list[str] = []
    package_manager = "unknown"
    architecture_pattern = "stateless"  # default
    layers: list[str] = []

    # Walk one level (monorepo awareness)
    candidates = [repo_root] + [d for d in repo_root.iterdir() if d.is_dir()]
    root = repo_root

    for candidate in [root] + [c for c in candidates if c != root]:
        for manifest, (runtime, _) in MANIFESTS.items():
            if (candidate / manifest).exists():
                manifests_found.append(manifest)
                if runtime not in runtimes:
                    runtimes.append(runtime)

        for lock, pm in LOCKFILES.items():
            if (candidate / lock).exists():
                if pm == "go modules" or package_manager == "unknown":
                    package_manager = pm

        # Parse package.json (Node)
        pkg = candidate / "package.json"
        if pkg.exists():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
                deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
                for dep, fw in NODE_FRAMEWORKS.items():
                    if dep in deps:
                        frameworks.append(fw)
                        detected_stack.append(fw)
                for dep, db in DB_DRIVERS.items():
                    if dep in deps:
                        databases.append(db)
                        detected_stack.append(db)
            except (json.JSONDecodeError, OSError) as e:
                _log(f"warn: package.json parse error in {candidate}: {e}")

        # Parse pyproject.toml (Python) — minimal, no full TOML parser
        pyproject = candidate / "pyproject.toml"
        if pyproject.exists():
            try:
                text = pyproject.read_text(encoding="utf-8")
                for dep, fw in PYTHON_FRAMEWORKS.items():
                    if re.search(rf'\b{re.escape(dep)}\b', text):
                        frameworks.append(fw)
                        detected_stack.append(fw)
                for dep, db in DB_DRIVERS.items():
                    if re.search(rf'\b{re.escape(dep)}\b', text):
                        databases.append(db)
                        detected_stack.append(db)
            except OSError:
                pass

        # Parse requirements.txt
        req = candidate / "requirements.txt"
        if req.exists():
            try:
                text = req.read_text(encoding="utf-8").lower()
                for dep, fw in PYTHON_FRAMEWORKS.items():
                    if dep in text:
                        frameworks.append(fw)
                        detected_stack.append(fw)
                for dep, db in DB_DRIVERS.items():
                    if dep in text:
                        databases.append(db)
                        detected_stack.append(db)
            except OSError:
                pass

        # Parse go.mod
        gomod = candidate / "go.mod"
        if gomod.exists():
            try:
                text = gomod.read_text(encoding="utf-8")
                for dep, fw in GO_FRAMEWORKS.items():
                    if dep in text:
                        frameworks.append(fw)
                        detected_stack.append(fw)
                for dep, db in DB_DRIVERS.items():
                    if dep in text:
                        databases.append(db)
                        detected_stack.append(db)
            except OSError:
                pass

        # Parse pom.xml (Maven, JVM)
        pom = candidate / "pom.xml"
        if pom.exists():
            try:
                text = pom.read_text(encoding="utf-8")
                # Match <artifactId>...</artifactId>
                artifacts = re.findall(r"<artifactId>\s*([^<]+?)\s*</artifactId>", text)
                for art in artifacts:
                    for dep, fw in JVM_FRAMEWORKS.items():
                        if dep in art:
                            if fw not in frameworks:
                                frameworks.append(fw)
                            if fw not in detected_stack:
                                detected_stack.append(fw)
                    for dep, db in DB_DRIVERS.items():
                        if dep in art:
                            if db not in databases:
                                databases.append(db)
                            if db not in detected_stack:
                                detected_stack.append(db)
            except OSError:
                pass

        # Parse build.gradle (Gradle, JVM) — basic match
        gradle = candidate / "build.gradle"
        if gradle.exists():
            try:
                text = gradle.read_text(encoding="utf-8")
                for dep, fw in JVM_FRAMEWORKS.items():
                    if dep in text:
                        if fw not in frameworks:
                            frameworks.append(fw)
                        if fw not in detected_stack:
                            detected_stack.append(fw)
            except OSError:
                pass

        # Parse Cargo.toml (Rust)
        cargo = candidate / "Cargo.toml"
        if cargo.exists():
            try:
                text = cargo.read_text(encoding="utf-8")
                for dep, fw in RUST_FRAMEWORKS.items():
                    if re.search(rf'\b{re.escape(dep)}\b', text):
                        if fw not in frameworks:
                            frameworks.append(fw)
                        if fw not in detected_stack:
                            detected_stack.append(fw)
                for dep, db in DB_DRIVERS.items():
                    if dep in text:
                        if db not in databases:
                            databases.append(db)
                        if db not in detected_stack:
                            detected_stack.append(db)
            except OSError:
                pass

    # Dedupe
    detected_stack = list(dict.fromkeys(detected_stack))
    frameworks = list(dict.fromkeys(frameworks))
    databases = list(dict.fromkeys(databases))

    # Architecture pattern (stateful detection)
    for f in ["uploads", "media", "static", "data"]:
        if (repo_root / f).is_dir() and any((repo_root / f).iterdir() if (repo_root / f).exists() else []):
            architecture_pattern = "stateful"
            break
    if "celery" in detected_stack or "bullmq" in frameworks or "sidekiq" in detected_stack:
        architecture_pattern = "stateful"

    # Layer detection
    if any(fw in detected_stack for fw in ["nextjs", "react", "vue", "svelte", "sveltekit", "astro", "nuxt"]):
        layers.append("frontend")
    if any(fw in detected_stack for fw in ["express", "fastify", "nestjs", "django", "fastapi", "flask", "starlette", "gin", "echo", "fiber", "chi", "rails", "laravel"]):
        layers.append("backend")
    if databases:
        layers.append("database")
    if architecture_pattern == "stateful":
        layers.append("worker")

    # Confidence
    if not manifests_found:
        confidence = "low"
        incomplete = True
    elif not databases and any(fw in detected_stack for fw in ["django", "rails", "laravel", "nestjs"]):
        confidence = "medium"
        incomplete = True
    else:
        confidence = "high"
        incomplete = False

    return {
        "repo_url": None,  # filled by caller
        "manifest_files_found": manifests_found,
        "detected_stack": detected_stack,
        "frameworks": frameworks,
        "runtimes": runtimes,
        "databases": databases,
        "layers": layers,
        "architecture_pattern": architecture_pattern,
        "package_manager": package_manager,
        "build_signals": {
            "has_dockerfile": (repo_root / "Dockerfile").exists(),
            "has_docker_compose": (repo_root / "docker-compose.yml").exists() or (repo_root / "docker-compose.yaml").exists(),
            "has_ci_workflow": (repo_root / ".github" / "workflows").exists(),
            "has_buildpacks_compatible": bool(detected_stack),
        },
        "detection_confidence": confidence,
        "incomplete": incomplete,
        "missing_info_for": ["database"] if incomplete else [],
    }


# === Step 2: context-builder (ComposedContext) ===

def _infer_service_type(repo_context: dict) -> list[str]:
    """Infer service_type from layers detected in repo_context."""
    layers = repo_context.get("layers", [])
    types = []
    if "frontend" in layers: types.append("web_frontend")
    if "backend" in layers: types.append("backend")
    if "database" in layers: types.append("database")
    if "worker" in layers: types.append("worker")
    return types or ["backend"]


def _traffic_tier(ccu: int) -> str:
    """Map CCU to traffic tier."""
    if ccu < 50: return "low"
    if ccu < 500: return "expected"
    return "high"


# Stack → compatible providers (subset; full table in cloud-provider-matrix skill)
STACK_COMPAT = {
    "nextjs": [("Vercel", 0, 20, 60, True), ("Railway", 5, 35, 80, True),
               ("Render", 7, 28, 70, True), ("Fly.io", 0, 5, 30, True),
               ("Cloudflare Pages+Workers", 0, 0, 20, True)],
    "fastapi": [("Railway", 5, 35, 80, True), ("Render", 7, 28, 70, True),
                ("Fly.io", 0, 5, 30, True), ("DO App Platform", 5, 15, 50, True),
                ("Hetzner Cloud", 4, 8, 25, True)],
    "django": [("Railway", 5, 35, 80, True), ("Render", 7, 28, 70, True),
               ("Fly.io", 0, 5, 30, True), ("DO App Platform", 5, 15, 50, True),
               ("Hetzner Cloud", 4, 8, 25, True)],
    "express": [("Railway", 5, 35, 80, True), ("Render", 7, 28, 70, True),
                ("Fly.io", 0, 5, 30, True), ("DO App Platform", 5, 15, 50, True),
                ("Hetzner Cloud", 4, 8, 25, True)],
    "gin": [("Fly.io", 0, 5, 30, True), ("Railway", 5, 35, 80, True),
            ("Render", 7, 28, 70, True), ("Hetzner Cloud", 4, 8, 25, True),
            ("AWS ECS Fargate", 30, 80, 200, True)],
    "react": [("Vercel", 0, 0, 20, True), ("Cloudflare Pages+Workers", 0, 0, 5, True),
              ("Netlify", 0, 0, 20, True), ("Render", 7, 28, 70, True),
              ("Railway", 5, 35, 80, True)],
    "spring-boot": [("AWS ECS Fargate", 30, 80, 200, True), ("GCP Cloud Run", 5, 50, 150, True),
                    ("Render", 7, 28, 70, True), ("Railway", 5, 35, 80, True),
                    ("Hetzner Cloud", 4, 8, 25, True)],
}
DEFAULT_PROVIDERS = [
    ("Railway", 5, 35, 80, True), ("Render", 7, 28, 70, True),
    ("Fly.io", 0, 5, 30, True), ("DO App Platform", 5, 15, 50, True),
    ("Hetzner Cloud", 4, 8, 25, True),
]


def build_composed_context(repo_context: dict, user_requirement: dict, previous: dict | None = None) -> dict:
    """Aggregate into ComposedContext per context-builder skill spec."""
    # === Smart defaults intake (Q5=C) ===
    # Per context-builder skill spec, fill in missing fields with sensible defaults.
    cc_u = 100
    if user_requirement.get("target_ccu") is not None:
        cc_u = user_requirement["target_ccu"]
    elif user_requirement.get("expected_budget"):
        # Heavier budget → more ambitious traffic
        b = user_requirement["expected_budget"]
        if b < 10: cc_u = 10
        elif b < 50: cc_u = 100
        else: cc_u = 500
    user_requirement = {
        **user_requirement,
        "expected_budget": user_requirement.get("expected_budget", 20),
        "target_ccu": cc_u,
        "target_region": user_requirement.get("target_region", "ap-southeast"),
        "target_user_geography": user_requirement.get("target_user_geography", "Indonesia"),
        "service_type": user_requirement.get("service_type") or _infer_service_type(repo_context),
        "traffic_tier": _traffic_tier(cc_u),
        "intake_method": "smart_defaults",
    }

    # Pick top stack for provider compat
    top_stack = repo_context["detected_stack"][0] if repo_context["detected_stack"] else "default"
    providers_raw = STACK_COMPAT.get(top_stack, DEFAULT_PROVIDERS)

    # Filter by free tier if budget < 10
    budget = user_requirement.get("expected_budget", 20)
    free_only = budget < 10
    if free_only:
        providers_raw = [p for p in providers_raw if p[4]]  # has_free_tier

    compatible = [
        {
            "provider": name, "stack_compatible": True, "free_tier": has_free,
            "monthly_price_low": lo, "monthly_price_expected": mid, "monthly_price_high": hi,
            "maintenance_effort": "low" if name in ("Vercel", "Railway", "Render", "Cloudflare Pages+Workers") else "medium",
            "scalability": "high",
        }
        for (name, lo, mid, hi, has_free) in providers_raw[:5]
    ]

    # Cost ranges (rough)
    expected = compatible[0]["monthly_price_expected"] if compatible else 25
    cost_ranges = {
        "compute": {"low": 0, "expected": int(expected * 0.4), "high": int(expected * 1.5)},
        "storage": {"low": 0, "expected": 0, "high": 5},
        "egress": {"low": 0, "expected": 5, "high": 30},
        "public_ip": {"low": 0, "expected": 0, "high": 4},
        "database": {"low": 0, "expected": 19, "high": 50},
        "total_monthly": {"low": 0, "expected": expected, "high": int(expected * 3)},
    }

    # Config templates
    templates = []
    if "Dockerfile" not in [t for t in templates] and repo_context.get("build_signals", {}).get("has_dockerfile"):
        templates.append("Dockerfile")
    if repo_context.get("detected_stack"):
        if "nextjs" in repo_context["detected_stack"]:
            templates.extend(["Dockerfile.nextjs-standalone", "github-actions.deploy-vercel"])
        elif any(s in repo_context["detected_stack"] for s in ["fastapi", "django", "flask"]):
            templates.extend(["Dockerfile.python-gunicorn", "github-actions.deploy-railway"])
        elif "gin" in repo_context["detected_stack"]:
            templates.extend(["Dockerfile.go-distroless", "fly.toml"])
        else:
            templates.append("Dockerfile.generic")

    is_followup = previous is not None
    delta = None
    if is_followup and previous.get("user_requirement"):
        delta = {
            "user_requirement": {
                k: {"from": previous["user_requirement"].get(k), "to": user_requirement.get(k)}
                for k in user_requirement if previous["user_requirement"].get(k) != user_requirement.get(k)
            },
            "repo_context": {"unchanged": True},
        }

    return {
        "composed_context": {
            "context_id": f"ctx_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "is_followup": is_followup,
            "previous_blueprint_ref": previous.get("blueprint_id") if is_followup else None,
            "user_requirement": user_requirement,
            "repo_context": repo_context,
            "knowledge_base_slice": {
                "compatible_providers": compatible,
                "incompatible_providers": [],
                "hidden_costs_relevant": ["egress_bandwidth", "build_minutes", "public_ip"],
            },
            "cost_ranges": cost_ranges,
            "available_config_templates": templates,
            "delta": delta,
            "incomplete": repo_context.get("incomplete", False),
            "missing_info_for": repo_context.get("missing_info_for", []),
        }
    }


# === Step 3: prompt-composer ===

def compose_prompt(composed: dict) -> dict:
    """Build the final LLM prompt per prompt-composer skill spec."""
    cc = composed["composed_context"]
    ur = cc["user_requirement"]
    rc = cc["repo_context"]
    kb = cc["knowledge_base_slice"]
    cr = cc["cost_ranges"]

    system_prompt = """You are DeployBuddy Intelligence — an AI deployment assistant for developers.
You produce ONE recommendation per request. You do NOT execute deployments.
You emit a Structured Response as a single JSON object with these 5 fields:
- chat_response (natural architecture advisory explanation in English, 4-6 paragraphs)
- architecture_recommendation (architecture, primary_provider, region, reasoning)
- visualization_data (nodes + edges that can be rendered as a Mermaid architecture diagram)
- cost_estimation (compute, storage, egress_bandwidth, public_ip, total_monthly_estimate)
- deploybuddy_blueprint (full agents.md §4 schema)

HARD CONSTRAINTS:
1. detected_stack is LOCKED — do not invent or substitute.
2. If stack is golang/spring-boot/rails/django-with-workers/websocket/ml-inference, do not pick serverless unless you add a risk_note.
3. provider_comparison must have ≥5 entries.
4. requires_user_confirmation_for_auto_deploy must be true unless user typed deploy-now.
5. cost_estimation components sum ≈ total_monthly_estimate (within 10%).
6. risk_notes must be a non-null array (can be empty).
7. Emit RAW JSON, no markdown fences, no preamble."""

    user_prompt = f"""# COMPOSED CONTEXT

## User Requirement
- expected_budget: USD {ur['expected_budget']}/month
- target_ccu: {ur['target_ccu']} concurrent users
- target_region: {ur['target_region']} (geography: {ur.get('target_user_geography', 'unspecified')})
- service_type: {ur.get('service_type', [])}

## Repository (LOCKED)
- detected_stack: {json.dumps(rc['detected_stack'])}
- frameworks: {json.dumps(rc['frameworks'])}
- runtimes: {json.dumps(rc['runtimes'])}
- databases: {json.dumps(rc['databases'])}
- layers: {json.dumps(rc['layers'])}
- architecture_pattern: {rc['architecture_pattern']}
- detection_confidence: {rc['detection_confidence']}

## Compatible Providers (pre-filtered, top 5)
{json.dumps(kb['compatible_providers'], indent=2)}

## Cost Ranges (validate against these)
{json.dumps(cr, indent=2)}

## Available Config Templates
{cc['available_config_templates']}

# TASK
Emit a Structured Response JSON only. Pick ONE architecture + provider.
Use English for chat_response. 4-6 paragraphs, practical tone.
The chat_response must explain the detected stack, target traffic, budget, geography, chosen provider, key trade-offs, and next steps before the Blueprint is shown by the application.
Do not answer with generic cloud advice only; produce a concrete DeployBuddy architecture recommendation.
Make visualization_data complete enough for the application to render a Mermaid diagram before the Blueprint JSON.
"""

    return {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "schema_reference": "agents.md §4",
        "expected_output_shape": "5-field Structured Response",
    }


# === Step 4: LLM Core (Hermes) ===

def call_llm(prompt: dict, use_mock: bool = True) -> dict:
    """
    Call LLM. Default: mock. With --no-mock, prefer Fireworks and use Groq
    as the fallback real provider.
    """
    if use_mock:
        return _mock_llm_response(prompt)

    provider_errors = []
    if _fireworks_available():
        try:
            return _fireworks_llm_response(prompt)
        except Exception as error:
            provider_errors.append(f"Fireworks: {type(error).__name__}: {error}")
            _log(f"Fireworks LLM call failed ({type(error).__name__}: {error}); trying Groq")
    else:
        provider_errors.append("Fireworks: FIREWORKS_API_KEY not set")

    if _groq_available():
        try:
            return _groq_llm_response(prompt)
        except Exception as error:
            provider_errors.append(f"Groq: {type(error).__name__}: {error}")
            _log(f"Groq LLM call failed ({type(error).__name__}: {error}); falling back to mock")
    else:
        provider_errors.append("Groq: GROQ_API_KEY not set")

    _log("No real LLM provider succeeded: " + " | ".join(provider_errors))
    return _mock_llm_response(prompt)


def _fireworks_available() -> bool:
    """Check if Fireworks is configured (env var set)."""
    return bool(os.environ.get("FIREWORKS_API_KEY", "").strip())


def _groq_available() -> bool:
    """Check if Groq is configured (env var set)."""
    return bool(os.environ.get("GROQ_API_KEY", "").strip())


def _groq_skill_path() -> Path | None:
    """Resolve groq-llm-client from this repo first, then legacy Hermes path."""
    candidates = []
    try:
        candidates.append(Path(__file__).resolve().parents[2] / "groq-llm-client" / "scripts")
    except IndexError:
        pass

    home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home()))
    candidates.append(home / "AppData/Local/hermes/profiles/amd/skills/software-development/groq-llm-client/scripts")

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _groq_llm_response(prompt: dict) -> dict:
    """Call Groq and parse response into Structured Response."""
    import sys as _sys
    groq_skill = _groq_skill_path()
    if not groq_skill:
        raise RuntimeError("groq-llm-client skill not found in repo or Hermes profile")
    _sys.path.insert(0, str(groq_skill))
    try:
        import groq_client
        raw = groq_client.groq_chat_completion(
            system_prompt=prompt["system_prompt"],
            user_prompt=prompt["user_prompt"],
        )
        structured = groq_client.parse_blueprint_response(raw)
        _log(f"Groq LLM response: {list(structured.keys())}")
        return structured
    finally:
        # Clean up import
        if "groq_client" in _sys.modules:
            del _sys.modules["groq_client"]


def _fireworks_llm_response(prompt: dict) -> dict:
    """Call Fireworks and parse response into Structured Response."""
    import sys as _sys
    llm_skill = _groq_skill_path()
    if not llm_skill:
        raise RuntimeError("LLM client skill not found in repo or Hermes profile")
    _sys.path.insert(0, str(llm_skill))
    try:
        import fireworks_client
        import groq_client
        raw = fireworks_client.fireworks_chat_completion(
            system_prompt=prompt["system_prompt"],
            user_prompt=prompt["user_prompt"],
        )
        structured = groq_client.parse_blueprint_response(raw)
        _log(f"Fireworks LLM response: {list(structured.keys())}")
        return structured
    finally:
        for module_name in ("fireworks_client", "groq_client"):
            if module_name in _sys.modules:
                del _sys.modules[module_name]


def _hermes_available() -> bool:
    """Heuristic — actual LLM call happens in chat, not standalone."""
    return False  # Standalone script always uses mock (or Groq via --no-mock)


def _mock_llm_response(prompt: dict) -> dict:
    """Deterministic mock that emits a valid Blueprint based on the prompt."""
    # Extract from the user prompt text
    text = prompt["user_prompt"]

    # Stack — match JSON list with double-quoted strings
    stack_match = re.search(r'detected_stack:\s*(\[\s*"[^]]+\])', text)
    if stack_match:
        try:
            detected_stack = json.loads(stack_match.group(1))
        except json.JSONDecodeError:
            detected_stack = [s.strip().strip('"').strip("'") for s in stack_match.group(1).strip("[]").split(",") if s.strip()]
    else:
        detected_stack = ["unknown"]

    # Region
    region_match = re.search(r"target_region:\s*(\S+)", text)
    target_region = region_match.group(1) if region_match else "us-east"

    # Budget
    budget_match = re.search(r"expected_budget:\s*USD\s*(\d+)", text)
    expected_budget = int(budget_match.group(1)) if budget_match else 20

    # CCU
    ccu_match = re.search(r"target_ccu:\s*(\d+)", text)
    target_ccu = int(ccu_match.group(1)) if ccu_match else 100

    # Provider (pick first compatible)
    prov_match = re.search(r'"provider":\s*"([^"]+)"', text)
    primary_provider = prov_match.group(1) if prov_match else "Render"

    # Architecture decision — Go frameworks imply golang runtime (long-running)
    go_frameworks = {"gin", "echo", "fiber", "chi"}
    has_go = "gin" in detected_stack or "echo" in detected_stack or "fiber" in detected_stack or "chi" in detected_stack
    long_running = (
        has_go
        or bool(set(detected_stack) & {"golang", "spring-boot", "rails", "django", "websocket", "ml-inference", "ai-inference"})
    )
    if long_running:
        architecture = "container"
    else:
        architecture = "serverless" if expected_budget < 50 else "container"

    # Unique blueprint_id (collision-safe)
    ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')  # microsecond precision
    suffix = ""
    i = 1
    while (BLUEPRINTS_DIR / f"bp_{ts}{suffix}.json").exists() if i > 1 else False:
        suffix = f"-{i}"
        i += 1
    blueprint_id = f"bp_{ts}{suffix}"

    # Reasoning — show actual stack names
    stack_display = ", ".join(detected_stack[:3]) if detected_stack else "unknown"
    if has_go and "golang" not in stack_display:
        stack_display = f"Go ({stack_display})"

    # Region code
    region_map = {
        "asia": "sin1", "asia-pacific": "sin1", "apac": "sin1",
        "southeast-asia": "sin1", "south-east-asia": "sin1",
        "ap-southeast": "sin1", "indonesia": "sin1",
        "us-east": "iad1", "us-west": "sfo1",
        "eu-west": "fra1", "ap-northeast": "hnd1",
    }
    region_code = region_map.get(target_region.lower(), "iad1")

    # Build cost estimation
    compute = int(expected_budget * 0.4)
    storage = 0
    egress = 5
    public_ip = 0 if primary_provider in ("Vercel", "Render", "Railway", "Cloudflare Pages+Workers") else 0
    database = 19 if any(db in detected_stack for db in ["postgresql", "mysql", "mongodb"]) else 0
    total = compute + storage + egress + public_ip + database

    # Risk notes
    risk_notes = []
    if architecture == "serverless":
        risk_notes.append("Vercel/Workers cold start may add 100–500ms to first request")
    if primary_provider in ("AWS ECS Fargate", "GCP Cloud Run", "Azure"):
        risk_notes.append("Public IPv4 charges apply: ~$2-4/month per address")
    if long_running and architecture == "serverless":
        risk_notes.append("Serverless imposes timeout limits (Lambda 15min, Workers 10ms CPU free)")
    if expected_budget < 10:
        risk_notes.append("Free tier has limits; growth beyond free quota may need upgrade")
    if not risk_notes:
        risk_notes = ["Standard provider limitations apply"]

    # Provider comparison (5 entries)
    provider_comparison = [
        {"provider": "Vercel", "price": total, "maintenance_effort": "low", "scalability": "high"},
        {"provider": "Railway", "price": total + 5, "maintenance_effort": "low", "scalability": "high"},
        {"provider": "Render", "price": total + 3, "maintenance_effort": "low", "scalability": "high"},
        {"provider": "Fly.io", "price": max(0, total - 10), "maintenance_effort": "medium", "scalability": "high"},
        {"provider": "Cloudflare Pages+Workers", "price": 0 if architecture == "serverless" else total + 2, "maintenance_effort": "low", "scalability": "medium"},
    ]

    # Reasoning
    reasoning = (
        f"Based on the detected stack ({', '.join(detected_stack[:3])}), "
        f"a {architecture} architecture on {primary_provider} in region {region_code} is the best fit. "
        f"The USD {expected_budget}/month budget and {target_ccu} target CCU should fit this tier. "
        f"The estimate includes compute, minimal storage, and standard egress."
    )

    blueprint = {
        "blueprint_id": blueprint_id,
        "repo_context": {
            "detected_stack": detected_stack,
            "layers": ["frontend", "backend"] if architecture == "serverless" else ["frontend", "backend", "database"],
            "architecture_pattern": "stateless" if architecture == "serverless" else "stateful",
        },
        "user_requirement": {
            "expected_budget": expected_budget,
            "target_ccu": target_ccu,
            "target_region": target_region,
            "service_type": ["web_frontend", "backend"],
        },
        "recommendation": {
            "architecture": architecture,
            "primary_provider": primary_provider,
            "region": region_code,
            "reasoning": reasoning,
        },
        "resource_estimation": {
            "cpu": "0.5 vCPU (serverless burst)" if architecture == "serverless" else "1 vCPU shared",
            "ram": "1024 MB" if architecture == "serverless" else "512 MB",
            "storage": "negligible (stateless)" if architecture == "serverless" else "10 GB SSD",
            "database": "Neon free 0.5 GB" if "postgresql" in detected_stack else "managed by provider",
        },
        "cost_estimation": {
            "compute": compute,
            "storage": storage,
            "egress_bandwidth": egress,
            "public_ip": public_ip,
            "total_monthly_estimate": total,
        },
        "provider_comparison": provider_comparison,
        "deployment_config_refs": ["Dockerfile", ".dockerignore", "github-actions.yml"],
        "risk_notes": risk_notes,
        "requires_user_confirmation_for_auto_deploy": True,
    }

    chat_response = (
        f"Hi! I analyzed the repository and detected this stack: {', '.join(detected_stack)}.\n\n"
        f"Given a ${expected_budget}/month budget, {target_ccu} concurrent users, and the target geography {target_region}, "
        f"the main constraint is choosing a provider that keeps latency low while still being simple enough to operate.\n\n"
        f"I recommend **{primary_provider}** with a **{architecture}** architecture in region {region_code}. "
        f"This gives the application a practical path for production deployment without overcomplicating the initial infrastructure.\n\n"
        f"The estimated cost is around **${total}/month**, including compute, storage, egress, and database needs. "
        f"Key risk to keep in mind: {risk_notes[0] if risk_notes else 'no significant risk identified'}.\n\n"
        f"The diagram section below shows the recommended request flow before the Blueprint JSON. "
        f"Other suitable providers include: " + ", ".join(p["provider"] for p in provider_comparison[1:4]) + ".\n\n"
        f"After you review the architecture, the generated DeployBuddy Blueprint can be used as the handoff contract for deployment."
    )

    architecture_recommendation = {
        "architecture": architecture,
        "primary_provider": primary_provider,
        "region": region_code,
        "reasoning": reasoning,
    }

    visualization_data = {
        "nodes": [
            {"id": "user", "label": "User (Indonesia)", "type": "client"},
            {"id": "edge", "label": f"{primary_provider} Edge / CDN ({region_code})", "type": "edge"},
            {"id": "app", "label": f"{architecture.title()} ({primary_provider})", "type": "compute"},
            {"id": "db", "label": "Database (managed)", "type": "data"},
        ],
        "edges": [
            {"from": "user", "to": "edge", "label": "HTTPS"},
            {"from": "edge", "to": "app", "label": "proxy"},
            {"from": "app", "to": "db", "label": "SQL/TLS"},
        ],
    }

    cost_estimation = blueprint["cost_estimation"]

    return {
        "chat_response": chat_response,
        "architecture_recommendation": architecture_recommendation,
        "visualization_data": visualization_data,
        "cost_estimation": cost_estimation,
        "deploybuddy_blueprint": blueprint,
    }


# === Step 5: blueprint-validator ===

def validate_blueprint(blueprint: dict) -> dict:
    """Per blueprint-validator skill spec — schema + 3 hard rules."""
    findings: list[dict] = []

    # Rule 1 (2a): detected_stack non-empty
    stack = blueprint.get("repo_context", {}).get("detected_stack", [])
    if not stack:
        findings.append({
            "severity": "FATAL", "code": "STACK_EMPTY",
            "field": "repo_context.detected_stack",
            "message": "Blueprint has empty detected_stack",
            "remediation": "Run stack-detector first",
        })

    # Rule 2 (2b): architecture consistent with stack
    arch = blueprint.get("recommendation", {}).get("architecture")
    go_frameworks = {"gin", "echo", "fiber", "chi"}
    has_go = any(fw in stack for fw in go_frameworks)
    long_running_stacks = {"golang", "spring-boot", "rails", "django", "websocket", "ml-inference", "ai-inference"}
    long_running = has_go or bool(set(stack) & long_running_stacks)
    risk_notes = blueprint.get("risk_notes", [])
    if long_running and arch == "serverless" and not any(
        "timeout" in r.lower() or "limit" in r.lower() or "long" in r.lower() or "gpu" in r.lower() or "constraint" in r.lower() or "stateful" in r.lower()
        for r in risk_notes
    ):
        findings.append({
            "severity": "FATAL", "code": "INCONSISTENT_ARCH",
            "field": "recommendation.architecture",
            "message": f"Stack {stack} is long-running; serverless needs explicit risk note",
            "remediation": "Switch to container, or add risk note about serverless limits",
        })

    # Rule 3 (2c): auto-deploy default
    if blueprint.get("requires_user_confirmation_for_auto_deploy") is False:
        findings.append({
            "severity": "FATAL", "code": "AUTO_DEPLOY_UNCONFIRMED",
            "field": "requires_user_confirmation_for_auto_deploy",
            "message": "auto_deploy=false without user confirmation",
            "remediation": "Set to true (default)",
        })

    # Schema: ≥5 providers
    if len(blueprint.get("provider_comparison", [])) < 5:
        findings.append({
            "severity": "FATAL", "code": "TOO_FEW_PROVIDERS",
            "field": "provider_comparison",
            "message": f"Need ≥5 providers, got {len(blueprint.get('provider_comparison', []))}",
            "remediation": "Add more providers to comparison",
        })

    # Sum check
    ce = blueprint.get("cost_estimation", {})
    components = (ce.get("compute", 0) + ce.get("storage", 0) + ce.get("egress_bandwidth", 0)
                  + ce.get("public_ip", 0))
    if "database" in ce:
        components += ce["database"]
    total = ce.get("total_monthly_estimate", 0)
    if abs(components - total) > max(1, total * 0.1):
        findings.append({
            "severity": "WARN", "code": "COMPONENT_SUM_MISMATCH",
            "field": "cost_estimation.total_monthly_estimate",
            "message": f"Components sum {components} != total {total}",
            "remediation": "Recompute total",
        })

    fatal = [f for f in findings if f["severity"] == "FATAL"]
    return {
        "validation_result": {
            "status": "PASS" if not fatal else "FAIL",
            "blueprint_id": blueprint.get("blueprint_id"),
            "findings": findings,
            "ready_for_deploy_agent": not fatal,
            "canonicalized_blueprint": blueprint,
        }
    }


# === Step 6: blueprint-persistence ===

def save_blueprint(blueprint: dict, status: str = "final") -> dict:
    """Per blueprint-persistence skill spec."""
    BLUEPRINTS_DIR.mkdir(parents=True, exist_ok=True)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

    bid = blueprint.get("blueprint_id") or f"bp_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    blueprint["blueprint_id"] = bid

    envelope = {
        "_envelope": {
            "schema_version": 1,
            "blueprint_id": bid,
            "status": status,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "validator_pass_count": 1 if status == "final" else 0,
            "blueprint_version": 1,
        },
        "blueprint": blueprint,
    }

    file_path = BLUEPRINTS_DIR / f"{bid}.json"
    file_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    _log(f"saved blueprint {bid} as {status} to {file_path}")

    # Update index
    index_path = BLUEPRINTS_DIR / "index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        index = {"schema_version": 1, "last_updated": "", "blueprints": []}

    # Superseed previous
    fingerprint = _fingerprint(blueprint)
    for entry in index["blueprints"]:
        if entry.get("repo_fingerprint") == fingerprint and entry.get("status") == "final":
            entry["status"] = "superseded"
            entry["superseded_by"] = bid

    new_entry = {
        "blueprint_id": bid,
        "status": status,
        "created_at": envelope["_envelope"]["created_at"],
        "updated_at": envelope["_envelope"]["updated_at"],
        "repo_fingerprint": fingerprint,
        "primary_provider": blueprint.get("recommendation", {}).get("primary_provider"),
        "architecture": blueprint.get("recommendation", {}).get("architecture"),
        "monthly_estimate": blueprint.get("cost_estimation", {}).get("total_monthly_estimate"),
        "supersedes": None,
        "superseded_by": None,
    }
    index["blueprints"].insert(0, new_entry)
    index["last_updated"] = envelope["_envelope"]["created_at"]
    index_path.write_text(json.dumps(index, indent=2), encoding="utf-8")

    return {"save_status": "ok", "blueprint_id": bid, "path": str(file_path)}


def _fingerprint(blueprint: dict) -> str:
    stack = sorted(blueprint.get("repo_context", {}).get("detected_stack", []))
    return f"{'-'.join(stack)[:50]}"


def load_latest_blueprint() -> dict | None:
    """Load most recent final blueprint (for follow-up sessions)."""
    index_path = BLUEPRINTS_DIR / "index.json"
    if not index_path.exists():
        return None
    index = json.loads(index_path.read_text(encoding="utf-8"))
    for entry in index.get("blueprints", []):
        if entry.get("status") == "final":
            bid = entry["blueprint_id"]
            fp = BLUEPRINTS_DIR / f"{bid}.json"
            if fp.exists():
                envelope = json.loads(fp.read_text(encoding="utf-8"))
                return envelope.get("blueprint")
    return None


# === Chat mode (general Q&A, no Blueprint generated) ===

def _run_chat_mode(args, user_prompt: str = "") -> dict:
    """
    Chat mode: respond to user question without generating Blueprint.
    Uses Fireworks first, then Groq, then the friendly mock response.
    """
    user_prompt = user_prompt or (args.prompt or "halo").strip()
    _log(f"=== CHAT MODE ===")
    _log(f"User prompt: {user_prompt}")

    provider = "mock"
    provider_errors = []
    force_real_llm = bool(getattr(args, "no_mock", False))
    config_context = f"\n[User Configuration Context]\n- Budget: USD {getattr(args, 'budget', 20)}\n- CCU: {getattr(args, 'ccu', 100)}\n- Region: {getattr(args, 'region', 'ap-southeast')}\n- Geography: {getattr(args, 'geography', 'Indonesia')}\n- Service Type: {getattr(args, 'service_type', 'Not specified')}\n- Provider Target: {getattr(args, 'provider', 'Not specified')}\n- Project: {getattr(args, 'project', 'Not specified')}\n- Repo: {getattr(args, 'repo', getattr(args, 'local', 'Not specified'))}\n"
    system_prompt = (
        "You are DeployBuddy Intelligence, a helpful and friendly AI deployment assistant. "
        "The user is chatting, not requesting an actual deployment. Answer in English, max 2-3 paragraphs, "
        "with a friendly and practical tone. Always consider [User Configuration Context] if the user asks about cost, specs, or recommendations. "
        "Return only the final user-facing answer. Never reveal analysis, chain-of-thought, hidden reasoning, drafting notes, self-checks, or instruction checklists. "
        "Start the user-facing answer with the exact marker FINAL_RESPONSE:. Do not write anything before that marker. "
        "Never expose or recommend internal Python scripts, CLI flags, terminal commands, or local runner paths to the end user. "
        "If the user asks something you can help with "
        "(for example, 'what is Vercel?'), answer it. If the user actually wants to deploy, remind them "
        "to paste their repository URL in DeployBuddy, choose Architecture Advisor or Direct Deployment, review the generated Blueprint, then continue from the chat UI."
        + config_context
    )

    response = None
    if _fireworks_available():
        try:
            import sys as _sys
            llm_skill = _groq_skill_path()
            if not llm_skill:
                raise RuntimeError("LLM client skill not found in repo or Hermes profile")
            _sys.path.insert(0, str(llm_skill))
            import fireworks_client
            response = fireworks_client.fireworks_chat_completion(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.7,
            )
            provider = "fireworks"
        except Exception as error:
            provider_errors.append(f"Fireworks: {type(error).__name__}: {error}")
            _log(f"Fireworks chat failed: {error}; trying Groq")
        finally:
            if "fireworks_client" in _sys.modules:
                del _sys.modules["fireworks_client"]
    else:
        provider_errors.append("Fireworks: FIREWORKS_API_KEY not set")

    if response is None and _groq_available():
        try:
            import sys as _sys
            llm_skill = _groq_skill_path()
            if not llm_skill:
                raise RuntimeError("LLM client skill not found in repo or Hermes profile")
            _sys.path.insert(0, str(llm_skill))
            import groq_client
            response = groq_client.groq_chat_completion(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.7,
            )
            provider = "groq"
        except Exception as error:
            provider_errors.append(f"Groq: {type(error).__name__}: {error}")
            _log(f"Groq chat failed: {error}")
        finally:
            if "groq_client" in _sys.modules:
                del _sys.modules["groq_client"]
    elif response is None:
        provider_errors.append("Groq: GROQ_API_KEY not set")

    if response is None and force_real_llm:
        message = "No real LLM provider succeeded. " + " | ".join(provider_errors)
        return {
            "ok": False,
            "mode": "chat",
            "provider": "none",
            "user_prompt": user_prompt,
            "error": "LLM_CALL_FAILED",
            "message": message,
        }

    if response is None:
        response = _mock_chat_response(user_prompt)

    response = _sanitize_chat_response(response)

    _log(f"Chat response: {response[:100]}...")
    if not getattr(args, "json", False):
        print(f"\n{'='*70}")
        print(f"💬 CHAT MODE (no Blueprint generated)")
        print(f"{'='*70}")
        print(f"\n{response}\n")
        print(f"{'='*70}")
        print(f"💡 Want to deploy? Paste a repository URL in DeployBuddy and choose Architecture Advisor or Direct Deployment.")
        print(f"   The Python runner is an internal implementation detail and should not be shown to app users.")
        print(f"{'='*70}")

    result = {
        "ok": True,
        "mode": "chat",
        "provider": provider,
        "user_prompt": user_prompt,
        "response": response,
    }
    if provider_errors:
        result["fallback_reason"] = " | ".join(provider_errors)
    return result


def _sanitize_chat_response(response: str) -> str:
    """Remove accidental reasoning traces from user-facing chat output."""
    cleaned = (response or "").strip()
    cleaned = re.sub(
        r"<think>.*?</think>",
        "",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()

    for marker in ("FINAL_RESPONSE:", "Final Answer:", "Final Response:"):
        marker_index = cleaned.lower().rfind(marker.lower())
        if marker_index >= 0:
            cleaned = cleaned[marker_index + len(marker):].strip()
            break

    reasoning_headers = (
        "here's a thinking process",
        "here is a thinking process",
        "thinking process:",
        "analysis:",
    )
    if any(cleaned.lower().startswith(header) for header in reasoning_headers):
        # Some reasoning models ignore reasoning_effort=none and put their
        # private scratchpad in message.content. Their final answer normally
        # follows the last completed checklist marker. Only use the suffix
        # when it contains actual text so a malformed response is not erased.
        completion_marker = cleaned.rfind("✅")
        suffix = cleaned[completion_marker + 1:].strip()
        if completion_marker >= 0 and suffix:
            cleaned = suffix

    return cleaned.lstrip("✅ ").strip()


def _mock_chat_response(user_prompt: str) -> str:
    """Friendly chat response when no LLM available."""
    p = user_prompt.lower()
    if "halo" in p or "hi" in p or "hello" in p:
        return (
            "Hi! 👋 I am DeployBuddy Intelligence, an AI deployment assistant.\n\n"
            "I can help you:\n"
            "• **Detect your application stack** (Next.js, Go, Python, etc.)\n"
            "• **Recommend deployment providers** (Vercel, Render, Railway, etc.)\n"
            "• **Generate a deploy-ready Blueprint JSON**\n"
            "• **Trigger auto-deploy** through the Deployer when you are ready\n\n"
            "If you already have a repository, paste its GitHub URL into the chat or open Architecture Advisor, fill in the advisor configuration, and I will guide you from recommendation to Blueprint.\n\n"
            "Ask me anything else when you are ready. 😊"
        )
    elif "apa itu" in p or "what is" in p or "jelaskan" in p or "explain" in p:
        # Extract the subject
        subject = p.replace("apa itu", "").replace("what is", "").replace("jelaskan", "").replace("explain", "").strip(" ?")
        return (
            f"About '{subject}' — here is a quick overview.\n\n"
            f"DeployBuddy Intelligence helps developers plan and deploy applications to the cloud. "
            f"It can detect the repository stack, recommend a suitable provider, generate a Blueprint JSON, "
            f"and, when requested, trigger an auto-deploy flow through the Deploy Agent.\n\n"
            f"If your question is deployment-specific, share the stack, target geography, expected traffic, and budget. "
            f"If you want to deploy directly, provide the repository path or URL."
        )
    elif "bandingkan" in p or "compare" in p:
        return (
            "I can help compare providers. For example:\n\n"
            "• **Vercel** vs **Netlify**: Vercel is usually stronger for Next.js, while Netlify is great for static sites.\n"
            "• **Render** vs **Railway**: both work well for backends; Render is often more predictable for long-running services.\n"
            "• **Neon** vs **Supabase**: both provide Postgres; Supabase also adds auth and storage.\n\n"
            "Share your stack and budget, and I will give a more specific recommendation."
        )
    elif "?" in user_prompt or "?" in p:
        return (
            "Good question. I can answer more precisely with a little context.\n\n"
            "For example: 'Does Vercel support WebSocket?' or 'How should I deploy a monorepo?'\n\n"
            "I can reason across the providers I know. If you want a repo-specific deployment plan, paste the repository URL and fill in the Architecture Advisor configuration."
        )
    else:
        return (
            f"I heard you say: '{user_prompt}'\n\n"
            f"I can help with deployment planning for a repository, or answer cloud provider questions. "
            f"For repository analysis, paste the GitHub repository URL and add your budget, target region, and expected traffic in Advisor Configuration. "
            f"For provider questions, ask me something specific."
        )


def classify_intent_rule_based(user_prompt: str) -> str:
    """Simple local intent classifier for --mode auto."""
    text = (user_prompt or "").lower()
    strong_deploy_keywords = [
        "deploy", "deployment", "jalankan", "publish", "rilis", "release",
        "buat blueprint", "generate blueprint", "auto deploy", "deployer",
        "saran", "sarankan", "rekomendasi", "recommend", "recommendation",
    ]
    chat_keywords = [
        "apa itu", "what is", "jelaskan", "explain", "bandingkan",
        "compare", "gimana", "bagaimana", "kenapa", "mengapa", "?",
    ]
    if any(keyword in text for keyword in chat_keywords) and not any(keyword in text for keyword in strong_deploy_keywords):
        return "chat"

    deploy_keywords = [
        *strong_deploy_keywords,
        "repo", "repository", "github",
    ]
    if any(keyword in text for keyword in deploy_keywords):
        return "deploy"
    return "chat"


# === Orchestrator ===

def _generate_deployment_spec(blueprint: dict) -> dict | None:
    """Call deployment-executor skill to generate the executable spec."""
    import subprocess
    spec_script = Path.home() / "AppData/Local/hermes/profiles/amd/skills/software-development/deployment-executor/scripts/generate_spec.py"
    if not spec_script.exists():
        _log(f"deployment-executor not found at {spec_script}; skipping")
        return None

    # Write blueprint to temp file (generate_spec expects --blueprint path)
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"_envelope": {"blueprint_id": blueprint.get("blueprint_id")}, "blueprint": blueprint}, f)
        bp_tmp = f.name

    try:
        r = subprocess.run(
            [sys.executable, str(spec_script), "--blueprint", bp_tmp, "--save", "--json"],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            _log(f"deployment-executor failed: {r.stderr[:200]}")
            return None
        spec = json.loads(r.stdout)
        _log(f"deployment spec generated: {spec['deployment_executor_spec']['spec_id']}")
        return spec
    finally:
        try:
            Path(bp_tmp).unlink()
        except OSError:
            pass


def run(repos: str | None, local: str | None, budget: int, ccu: int,
        region: str, geography: str, service_type: str, provider: str, project: str,
        follow_up: bool, use_mock: bool, auto_deploy: bool = False) -> dict:
    """End-to-end Intel flow."""
    cycle_count = 0
    validator_findings = []
    previous = load_latest_blueprint() if follow_up else None
    if previous:
        _log(f"loaded previous blueprint {previous.get('blueprint_id')} for follow-up")

    repo_root, is_temp = acquire_source(repos, local)
    repo_context = detect_stack(repo_root)
    repo_context["repo_url"] = repos or local
    _log(f"detected stack: {repo_context['detected_stack']} (confidence: {repo_context['detection_confidence']})")

    if repo_context.get("incomplete"):
        _log(f"WARNING: RepoContext incomplete: {repo_context.get('missing_info_for')}")
        if not repo_context.get("detected_stack"):
            return {"error": "STACK_EMPTY", "message": "Repository has no recognizable manifest. Run stack-detector interactively."}

    user_requirement = {
        "expected_budget": budget,
        "target_ccu": ccu,
        "target_region": region,
        "target_user_geography": geography,
        "service_type": [service_type] if service_type else ["web_frontend", "backend"],
        "target_provider": provider if provider and provider != "auto" else None,
        "project_name": project if project else None,
        "traffic_tier": "low" if ccu < 50 else ("expected" if ccu < 500 else "high"),
    }

    while cycle_count < MAX_CYCLES:
        cycle_count += 1
        _log(f"=== CYCLE {cycle_count} ===")

        composed = build_composed_context(repo_context, user_requirement, previous)
        if validator_findings:
            composed["composed_context"]["_retry_findings"] = validator_findings
        prompt = compose_prompt(composed)
        llm_response = call_llm(prompt, use_mock=use_mock)
        blueprint = llm_response["deploybuddy_blueprint"]

        validation = validate_blueprint(blueprint)
        result = validation["validation_result"]
        _log(f"validator: {result['status']} ({len(result['findings'])} findings)")

        if result["status"] == "PASS":
            save = save_blueprint(result["canonicalized_blueprint"], status="final")
            _log(f"SAVED: {save['blueprint_id']}")
            out = {
                "ok": True,
                "cycle_count": cycle_count,
                "blueprint_id": save["blueprint_id"],
                "blueprint": result["canonicalized_blueprint"],
                "chat_response": llm_response["chat_response"],
                "architecture_recommendation": llm_response["architecture_recommendation"],
                "visualization_data": llm_response["visualization_data"],
                "cost_estimation": llm_response["cost_estimation"],
                "validation": result,
                "saved_to": save["path"],
            }
            # Optional: generate deployment-executor spec if user requested
            if use_mock and 'auto_deploy' in dir() and auto_deploy:
                spec = _generate_deployment_spec(result["canonicalized_blueprint"])
                if spec:
                    out["deployment_spec"] = spec
            return out
        else:
            # Save as draft + retry
            save_blueprint(blueprint, status="draft")
            validator_findings = result["findings"]
            fatal_codes = [f["code"] for f in result["findings"] if f["severity"] == "FATAL"]
            _log(f"validator FAILED on cycle {cycle_count}: {fatal_codes}")
            if cycle_count >= MAX_CYCLES:
                return {
                    "ok": False,
                    "cycle_count": cycle_count,
                    "error": "VALIDATOR_FAILED_TWICE",
                    "message": "Blueprint failed validation after 2 cycles. Escalate to user.",
                    "findings": result["findings"],
                    "blueprint": blueprint,
                }

    if is_temp:
        shutil.rmtree(repo_root.parent, ignore_errors=True)
    return {"ok": False, "error": "UNEXPECTED"}


def run_advisor(repos: str | None, local: str | None, budget: int, ccu: int,
                region: str, geography: str, service_type: str, provider: str,
                project: str, use_mock: bool) -> dict:
    """Architecture Advisor flow: analyze + recommend, but do not persist or return a Blueprint."""
    repo_root, is_temp = acquire_source(repos, local)
    try:
        repo_context = detect_stack(repo_root)
        repo_context["repo_url"] = repos or local
        _log(f"advisor detected stack: {repo_context['detected_stack']} (confidence: {repo_context['detection_confidence']})")

        if repo_context.get("incomplete") and not repo_context.get("detected_stack"):
            return {
                "ok": False,
                "mode": "advisor",
                "error": "STACK_EMPTY",
                "message": "Repository has no recognizable manifest. Add a valid repository URL or more project details in Advisor Configuration.",
            }

        user_requirement = {
            "expected_budget": budget,
            "target_ccu": ccu,
            "target_region": region,
            "target_user_geography": geography,
            "service_type": [service_type] if service_type else ["web_frontend", "backend"],
            "target_provider": provider if provider and provider != "auto" else None,
            "project_name": project if project else None,
            "traffic_tier": "low" if ccu < 50 else ("expected" if ccu < 500 else "high"),
        }

        composed = build_composed_context(repo_context, user_requirement, previous=None)
        prompt = compose_prompt(composed)
        prompt["system_prompt"] += (
            "\n\nADVISOR MODE: Do not mention, create, return, save, or ask the user to review a DeployBuddy Blueprint. "
            "Provide architecture advice, a clear recommendation, cost/risk explanation, and visualization data only."
        )
        prompt["user_prompt"] += (
            "\n\n# ADVISOR MODE\n"
            "This request is for Architecture Advisor only. Do not include or refer to a Blueprint in the user-facing explanation.\n"
            "If deployment is needed later, tell the user to switch to Direct Deployment in the DeployBuddy UI.\n"
        )
        llm_response = call_llm(prompt, use_mock=use_mock)
        chat_response = make_advisor_safe_chat_response(llm_response["chat_response"])

        return {
            "ok": True,
            "mode": "advisor",
            "advisor_summary": {
                "detected_stack": repo_context.get("detected_stack", []),
                "service_type": user_requirement["service_type"],
                "expected_budget": budget,
                "target_ccu": ccu,
                "target_region": region,
                "target_user_geography": geography,
            },
            "repo_context": repo_context,
            "user_requirement": user_requirement,
            "chat_response": chat_response,
            "architecture_recommendation": llm_response["architecture_recommendation"],
            "visualization_data": llm_response["visualization_data"],
            "cost_estimation": llm_response["cost_estimation"],
        }
    finally:
        if is_temp:
            shutil.rmtree(repo_root.parent, ignore_errors=True)


def make_advisor_safe_chat_response(chat_response: str) -> str:
    """Remove deployment/Blueprint handoff wording from Architecture Advisor responses."""
    replacements = {
        "The diagram section below shows the recommended request flow before the Blueprint JSON. ": "The diagram section below shows the recommended request flow. ",
        "After you review the architecture, the generated DeployBuddy Blueprint can be used as the handoff contract for deployment.": "After you review the architecture, switch to Direct Deployment in the DeployBuddy UI if you want to generate a deployment-ready handoff.",
        "before the Blueprint JSON": "below",
        "the generated DeployBuddy Blueprint": "the deployment-ready handoff",
        "DeployBuddy Blueprint": "deployment handoff",
        "Blueprint JSON": "deployment handoff",
        "Blueprint": "deployment handoff",
    }
    cleaned = chat_response
    for old, new in replacements.items():
        cleaned = cleaned.replace(old, new)
    return cleaned


# === CLI ===

def main() -> int:
    p = argparse.ArgumentParser(description="DeployBuddy Intel — end-to-end flow")
    p.add_argument("--repo", help="Public GitHub URL")
    p.add_argument("--local", help="Local path to existing repo")
    p.add_argument("--budget", type=int, default=20, help="Monthly budget USD")
    p.add_argument("--ccu", type=int, default=100, help="Target concurrent users")
    p.add_argument("--region", default="ap-southeast", help="Target region")
    p.add_argument("--geography", default="Indonesia", help="Target user geography")
    p.add_argument("--service-type", default="", help="Service type")
    p.add_argument("--provider", default="", help="Target provider")
    p.add_argument("--project", default="", help="Project name")
    p.add_argument("--follow-up", action="store_true", help="Load previous blueprint for delta")
    p.add_argument("--no-mock", action="store_true", help="Disable mock LLM (real LLM only in chat)")
    p.add_argument("--auto-deploy", action="store_true", help="Generate deployment-executor spec after Blueprint saves (PRD P5 Flow B)")
    p.add_argument("--mode", choices=["auto", "advisor", "deploy", "chat"], default="auto",
                   help="Intent mode: 'auto', 'advisor' (recommendation only), 'deploy' (Blueprint flow), 'chat' (general Q&A)")
    p.add_argument("--prompt", help="User prompt for intent classification (used in --mode auto or --mode chat)")
    p.add_argument("--json", action="store_true", help="Output JSON only")
    args = p.parse_args()

    if not args.repo and not args.local and args.mode == "deploy":
        p.error("Either --repo URL or --local path is required for --mode deploy")

    try:
        # Determine intent (chat vs deploy)
        if args.mode == "chat":
            result = _run_chat_mode(args)
            if args.json:
                print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("ok") else 1
        elif args.mode == "advisor":
            if not args.repo and not args.local:
                p.error("Either --repo URL or --local path is required for --mode advisor")
            result = run_advisor(repos=args.repo, local=args.local, budget=args.budget, ccu=args.ccu,
                                 region=args.region, geography=args.geography,
                                 service_type=args.service_type, provider=args.provider, project=args.project,
                                 use_mock=not args.no_mock)
        elif args.mode == "deploy":
            # Force deploy flow
            result = run(repos=args.repo, local=args.local, budget=args.budget, ccu=args.ccu,
                         region=args.region, geography=args.geography,
                         service_type=args.service_type, provider=args.provider, project=args.project,
                         follow_up=args.follow_up, use_mock=not args.no_mock,
                         auto_deploy=args.auto_deploy)
        else:
            # auto mode: classify first
            user_prompt = (args.prompt or "deploy this project").strip() if hasattr(args, 'prompt') else "deploy"
            # Use repo URL or path as the prompt if no explicit prompt given
            if not user_prompt or user_prompt == "deploy this project":
                if args.repo:
                    user_prompt = f"deploy {args.repo}"
                elif args.local:
                    user_prompt = f"deploy {args.local}"
            intent = classify_intent_rule_based(user_prompt)
            if intent == "chat":
                _log(f"Intent detected: chat (user_prompt='{user_prompt}')")
                result = _run_chat_mode(args, user_prompt=user_prompt)
            else:
                if not args.repo and not args.local:
                    p.error("Either --repo URL or --local path is required for deploy intent")
                _log(f"Intent detected: deploy (user_prompt='{user_prompt}')")
                result = run(repos=args.repo, local=args.local, budget=args.budget, ccu=args.ccu,
                             region=args.region, geography=args.geography,
                             service_type=args.service_type, provider=args.provider, project=args.project,
                             follow_up=args.follow_up, use_mock=not args.no_mock,
                             auto_deploy=args.auto_deploy)
    except SourceAcquisitionError as error:
        result = {
            "ok": False,
            "mode": args.mode,
            "error": error.code,
            "message": str(error),
            "remediation": error.remediation,
        }
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"Repository analysis failed: {error}")
            print(f"Remediation: {error.remediation}")
        return 1
    except Exception:
        traceback.print_exc()
        return 2

    if args.json:
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get("ok") else 1
    else:
        if result.get("ok"):
            print(f"\n{'='*70}")
            print(f"✅ BLUEPRINT SAVED: {result['blueprint_id']}")
            print(f"{'='*70}")
            print(f"\n{result['chat_response']}\n")
            print(f"Architecture: {result['architecture_recommendation']['architecture']}")
            print(f"Provider: {result['architecture_recommendation']['primary_provider']}")
            print(f"Region: {result['architecture_recommendation']['region']}")
            print(f"Monthly cost: ${result['cost_estimation']['total_monthly_estimate']}")
            print(f"Saved to: {result['saved_to']}")
            print(f"\nValidator: {result['validation']['status']} "
                  f"({len(result['validation']['findings'])} findings)")
        else:
            print(f"\n❌ FLOW FAILED")
            print(f"Error: {result.get('error')}")
            print(f"Message: {result.get('message')}")
            if result.get("findings"):
                print("\nFindings:")
                for f in result["findings"]:
                    print(f"  [{f['severity']}] {f['code']}: {f['message']}")
        return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

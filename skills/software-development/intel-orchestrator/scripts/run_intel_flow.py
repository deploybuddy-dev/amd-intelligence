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
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import uuid4

from blueprint_validation import LONG_RUNNING, validate_blueprint


# === Paths & constants ===

PROFILE_SKILLS = Path.home() / "AppData/Local/hermes/profiles/amd/skills"
DEPLOYBUDDY_HOME = Path(os.environ.get("DEPLOYBUDDY_HOME") or Path.home() / ".deploybuddy")
BLUEPRINTS_DIR = DEPLOYBUDDY_HOME / "blueprints"
LOG_FILE = DEPLOYBUDDY_HOME / "logs" / "deploybuddy.log"

MAX_CYCLES = 2  # 1 original + 1 retry


# === Logging ===

def _log(msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    line = f"[{ts}] {msg}"
    print(line, file=sys.stderr)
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
        r"(https?://)[^/@\s]+@",
        r"\1",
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
        ["git", "clone", "--depth", "1", "--", repo_url, str(target)],
        [
            "git", "-c", "http.version=HTTP/1.1", "clone",
            "--depth", "1", "--filter=blob:none", "--", repo_url, str(target),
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

    raise _classify_clone_failure(repo_url, " | ".join(errors))


def _check_repo_url(repo_url: str):
    parsed_url = urlsplit(repo_url)
    if parsed_url.scheme in ("http", "https") and (
        parsed_url.username is not None or parsed_url.query or parsed_url.fragment
    ):
        raise ValueError("Use a clean repository URL and configure authentication with Git or gh")
    return parsed_url


@contextmanager
def acquire_source(repo_url: str | None, local_path: str | None):
    """Yield the repo root and clean up clones on every exit path."""
    if local_path:
        path = Path(local_path).resolve()
        if not path.is_dir():
            raise ValueError(f"Local repository directory not found: {path}")
        yield path
        return

    if not repo_url:
        raise ValueError("Either --repo URL or --local path must be provided")
    parsed_url = _check_repo_url(repo_url)

    with tempfile.TemporaryDirectory(prefix="deploybuddy-clone-") as work:
        target = Path(work) / "repo"
        cloned = False
        if shutil.which("gh") and parsed_url.hostname == "github.com":
            _log(f"cloning via gh: {repo_url}")
            result = subprocess.run(
                ["gh", "repo", "clone", repo_url, str(target), "--", "--depth", "1"],
                capture_output=True, text=True, timeout=60,
            )
            cloned = result.returncode == 0
            if not cloned:
                _log("gh clone failed; falling back to git")
                target = Path(work) / "git-repo"
        if not cloned:
            if not shutil.which("git"):
                raise RuntimeError("git is required to clone the repository")
            _log(f"cloning via git: {repo_url}")
            _clone_with_git(repo_url, target)

        if not any((target / manifest).exists() for manifest in MANIFESTS):
            for child in sorted(target.iterdir()):
                if child.is_dir() and any((child / manifest).exists() for manifest in MANIFESTS):
                    yield child
                    return
        yield target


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
    missing_info_for = []
    if not detected_stack:
        confidence = "low"
        incomplete = True
        missing_info_for = ["framework"]
    elif not databases and any(fw in detected_stack for fw in ["django", "rails", "laravel", "nestjs"]):
        confidence = "medium"
        incomplete = True
        missing_info_for = ["database"]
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
        "missing_info_for": missing_info_for,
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
                key: {"from": previous["user_requirement"][key], "to": value}
                for key, value in user_requirement.items()
                if key in previous["user_requirement"] and previous["user_requirement"][key] != value
            },
            "repo_context": {
                "unchanged": all(
                    previous["repo_context"].get(key) == repo_context[key]
                    for key in ("detected_stack", "layers", "architecture_pattern")
                ),
            },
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

def compose_prompt(composed: dict, *, advisor: bool = False) -> dict:
    """Build the final LLM prompt per prompt-composer skill spec."""
    cc = composed["composed_context"]
    ur = cc["user_requirement"]
    rc = cc["repo_context"]
    kb = cc["knowledge_base_slice"]
    cr = cc["cost_ranges"]

    system_prompt = """You are DeployBuddy Intelligence — an AI deployment assistant for developers.
You produce ONE recommendation per request. You do NOT execute deployments.
You emit a Structured Response as a single JSON object with these 5 fields:
- chat_response (natural architecture advice in English, 4-6 paragraphs)
- architecture_recommendation (architecture, primary_provider, region, reasoning)
- visualization_data (nodes + edges for diagram)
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
- target_provider: {ur.get('target_provider')}
- project_name: {ur.get('project_name')}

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

## Follow-up
- previous_blueprint_ref: {cc['previous_blueprint_ref']}
- delta: {json.dumps(cc['delta'], ensure_ascii=False)}

# TASK
Emit a Structured Response JSON only. Pick ONE architecture + provider.
Use English for chat_response. Explain the budget, geography, risks, and deployment next steps.
"""

    if advisor:
        system_prompt = """You are DeployBuddy Intelligence, an architecture advisor.
Reply with one JSON object containing exactly these four fields:
- chat_response: English explanation including the detected stack, budget, risks and next steps.
- architecture_recommendation: object with architecture, primary_provider, region and reasoning.
- visualization_data: object with nodes and edges arrays.
- cost_estimation: object with numeric compute, storage, egress_bandwidth, public_ip
  and total_monthly_estimate. Include database when applicable and make the components add up.
Recommend one approach using only the detected stack. Use the requested geography and budget.
Keep any deployment guidance advisory. Emit only JSON."""
    return {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "composed_context": cc,
        "schema_reference": "agents.md §4",
        "expected_output_shape": "4-field Advisor response" if advisor else "5-field Structured Response",
        "advisor": advisor,
    }


# === Step 4: LLM Core (Hermes) ===

def call_llm(prompt: dict, use_mock: bool = True) -> dict:
    """
    Use the mock by default. In real Advisor mode, use Gemini when configured.
    Other real requests try Fireworks, then Groq, then the mock.
    """
    if use_mock:
        return {**_mock_llm_response(prompt), "provider": "mock"}

    if prompt.get("advisor") and os.environ.get("GEMINI_API_KEY", "").strip():
        return _gemini_advisor_response(prompt)

    provider_errors = []
    if _fireworks_available():
        try:
            return {**_fireworks_llm_response(prompt), "provider": "fireworks"}
        except Exception as error:
            provider_errors.append(f"Fireworks: {type(error).__name__}: {error}")
            _log(f"Fireworks LLM call failed ({type(error).__name__}: {error}); trying Groq")
    else:
        provider_errors.append("Fireworks: FIREWORKS_API_KEY not set")

    if _groq_available():
        try:
            return {**_groq_llm_response(prompt), "provider": "groq"}
        except Exception as error:
            provider_errors.append(f"Groq: {type(error).__name__}: {error}")
            _log(f"Groq LLM call failed ({type(error).__name__}: {error}); falling back to mock")
    else:
        provider_errors.append("Groq: GROQ_API_KEY not set")

    _log("No real LLM provider succeeded: " + " | ".join(provider_errors))
    return {**_mock_llm_response(prompt), "provider": "mock"}


class GeminiAdvisorError(RuntimeError):
    """Gemini could not return a usable Advisor response."""


def _gemini_completion(system_prompt: str, user_prompt: str, *, json_output: bool):
    from openai import APIError, OpenAI

    client = OpenAI(
        api_key=os.environ["GEMINI_API_KEY"].strip(),
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        max_retries=0,
        timeout=45,
    )
    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **({"response_format": {"type": "json_object"}} if json_output else {}),
            max_tokens=4096,
        )
    except APIError as exc:
        status = getattr(exc, "status_code", None)
        detail = f"HTTP {status}" if status else type(exc).__name__
        raise GeminiAdvisorError(f"Gemini request failed ({detail})") from exc
    if not response.choices or not response.id or not response.model:
        raise GeminiAdvisorError("Gemini returned incomplete response metadata")
    return response


def _gemini_advisor_response(prompt: dict) -> dict:
    response = _gemini_completion(prompt["system_prompt"], prompt["user_prompt"], json_output=True)
    try:
        result = json.loads(response.choices[0].message.content or "")
    except ValueError as exc:
        raise GeminiAdvisorError("Gemini did not return valid Advisor JSON") from exc
    required = {
        "chat_response": str, "architecture_recommendation": dict,
        "visualization_data": dict, "cost_estimation": dict,
    }
    if not isinstance(result, dict) or any(
        not isinstance(result.get(key), expected) or not result[key]
        for key, expected in required.items()
    ):
        raise GeminiAdvisorError("Gemini returned an incomplete Advisor recommendation")
    return {**result, "provider": "gemini", "model": response.model, "llm_response_id": response.id}


def _fireworks_available() -> bool:
    """Check if Fireworks is configured (env var set)."""
    return bool(os.environ.get("FIREWORKS_API_KEY", "").strip())


def _groq_available() -> bool:
    """Check if Groq is configured (env var set)."""
    return bool(os.environ.get("GROQ_API_KEY", "").strip())


def _groq_skill_path() -> Path | None:
    """Resolve groq-llm-client from this repo first, then legacy Hermes path."""
    here = Path(__file__).resolve()
    candidates = [here.parent.parent / "skills/software-development/groq-llm-client/scripts"]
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
            json_mode=prompt.get("advisor", False),
        )
        structured = groq_client.parse_blueprint_response(
            raw, require_blueprint=not prompt.get("advisor", False),
        )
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
        structured = groq_client.parse_blueprint_response(
            raw, require_blueprint=not prompt.get("advisor", False),
        )
        _log(f"Fireworks LLM response: {list(structured.keys())}")
        return structured
    finally:
        for module_name in ("fireworks_client", "groq_client"):
            if module_name in _sys.modules:
                del _sys.modules[module_name]


def _mock_llm_response(prompt: dict) -> dict:
    """Deterministic mock that emits a valid Blueprint based on the prompt."""
    cc = prompt["composed_context"]
    rc = cc["repo_context"]
    ur = cc["user_requirement"]
    detected_stack = rc["detected_stack"]
    target_region = ur["target_region"]
    region_key = target_region.lower()
    if region_key in {"asia", "asia-pacific", "apac", "southeast-asia", "south-east-asia", "indonesia"}:
        region_key = "ap-southeast"
    expected_budget = ur["expected_budget"]
    target_ccu = ur["target_ccu"]
    providers = cc["knowledge_base_slice"]["compatible_providers"]
    target_provider = ur.get("target_provider") or ""
    providers = sorted(providers, key=lambda item: item["provider"].casefold() != target_provider.casefold())
    primary_provider = providers[0]["provider"]

    long_running = bool(set(detected_stack) & LONG_RUNNING)
    if long_running:
        architecture = "container"
    else:
        architecture = "serverless" if expected_budget < 50 else "container"

    # Region code
    region_map = {
        "ap-southeast": "sin1", "us-east": "iad1", "us-west": "sfo1",
        "eu-west": "fra1", "ap-northeast": "hnd1",
    }
    provider_regions = {
        "Fly.io": {
            "ap-southeast": "sin", "us-east": "iad", "us-west": "sjc",
            "eu-west": "fra", "ap-northeast": "nrt",
        },
        "AWS ECS Fargate": {
            "ap-southeast": "ap-southeast-1", "us-east": "us-east-1", "us-west": "us-west-2",
            "eu-west": "eu-west-1", "ap-northeast": "ap-northeast-1",
        },
        "GCP Cloud Run": {
            "ap-southeast": "asia-southeast1", "us-east": "us-east4", "us-west": "us-west1",
            "eu-west": "europe-west1", "ap-northeast": "asia-northeast1",
        },
    }
    region_code = provider_regions.get(primary_provider, region_map).get(region_key, target_region)

    # Build cost estimation
    compute = int(expected_budget * 0.4)
    storage = 0
    egress = 5
    public_ip = 0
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

    # Keep comparison entries tied to the stack-compatible knowledge base.
    provider_comparison = [
        {
            "provider": provider["provider"],
            "price": total if index == 0 else provider["monthly_price_expected"],
            "maintenance_effort": provider["maintenance_effort"],
            "scalability": provider["scalability"],
        }
        for index, provider in enumerate(providers)
    ]

    # Reasoning
    budget_status = (
        f"Estimasi USD {total}/bulan melebihi budget USD {expected_budget}/bulan."
        if total > expected_budget
        else f"Estimasi USD {total}/bulan masuk budget USD {expected_budget}/bulan."
    )
    reasoning = (
        f"Berdasarkan stack {', '.join(detected_stack[:3])} yang terdeteksi, "
        f"arsitektur {architecture} di {primary_provider} region {region_code} paling sesuai. "
        f"{budget_status} Target trafik: {target_ccu} CCU."
    )

    blueprint = {
        "blueprint_id": _new_blueprint_id(),
        "repo_context": {
            "repo_url": rc["repo_url"],
            "detected_stack": detected_stack,
            "layers": rc["layers"],
            "architecture_pattern": rc["architecture_pattern"],
        },
        "user_requirement": {
            "expected_budget": expected_budget,
            "target_ccu": target_ccu,
            "target_region": target_region,
            "service_type": ur["service_type"],
            "target_user_geography": ur["target_user_geography"],
            "target_provider": ur.get("target_provider"),
            "project_name": ur.get("project_name"),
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
            "database": "managed database" if "database" in rc["layers"] else "not required",
        },
        "cost_estimation": {
            "compute": compute,
            "storage": storage,
            "egress_bandwidth": egress,
            "public_ip": public_ip,
            "database": database,
            "total_monthly_estimate": total,
        },
        "provider_comparison": provider_comparison,
        "deployment_config_refs": ["Dockerfile", ".dockerignore", "github-actions.yml"],
        "risk_notes": risk_notes,
        "requires_user_confirmation_for_auto_deploy": True,
    }

    previous_budget = (cc["delta"] or {}).get("user_requirement", {}).get("expected_budget")
    follow_up_note = (
        f"Budget sebelumnya USD {previous_budget['from']}/bulan. "
        if previous_budget else ""
    )
    chat_response = (
        f"Halo! Saya sudah menganalisis repo kamu dan menemukan stack: {', '.join(detected_stack)}.\n\n"
        f"Berdasarkan budget ${expected_budget}/bulan, {target_ccu} pengguna bersamaan, dan target region {target_region}, "
        f"saya merekomendasikan **{primary_provider}** dengan arsitektur **{architecture}** di region {region_code}.\n\n"
        f"{follow_up_note}{budget_status} Rincian mencakup compute, storage, egress, IP publik, dan database. "
        f"Ada beberapa risiko yang perlu kamu tahu: {risk_notes[0] if risk_notes else 'tidak ada risiko signifikan'}.\n\n"
        f"Provider lain yang juga cocok: {', '.join(p['provider'] for p in provider_comparison[1:4])}.\n\n"
        f"Blueprint sudah disimpan. Mau saya jelaskan lebih detail soal langkah deployment, atau langsung lanjut ke tim Deploy Agent?"
    )

    architecture_recommendation = {
        "architecture": architecture,
        "primary_provider": primary_provider,
        "region": region_code,
        "reasoning": reasoning,
    }

    nodes = [
        {"id": "user", "label": f"User ({ur['target_user_geography']})", "type": "client"},
        {"id": "edge", "label": f"{primary_provider} Edge / CDN ({region_code})", "type": "edge"},
    ]
    edges = [{"from": "user", "to": "edge", "label": "HTTPS"}]
    layer_labels = {
        "frontend": ("Frontend", "compute"), "backend": ("Backend", "compute"),
        "database": ("Database (managed)", "data"), "worker": ("Worker", "compute"),
    }
    upstream = "edge"
    for layer in rc["layers"]:
        label, node_type = layer_labels[layer]
        nodes.append({"id": layer, "label": label, "type": node_type})
        edges.append({"from": upstream, "to": layer, "label": "Connection" if layer == "database" else "Request"})
        if layer in ("frontend", "backend"):
            upstream = layer
    visualization_data = {"nodes": nodes, "edges": edges}

    cost_estimation = blueprint["cost_estimation"]

    return {
        "chat_response": chat_response,
        "architecture_recommendation": architecture_recommendation,
        "visualization_data": visualization_data,
        "cost_estimation": cost_estimation,
        "deploybuddy_blueprint": blueprint,
    }


# === Step 6: blueprint-persistence ===

def _fingerprint(source: str) -> str:
    github = re.fullmatch(r"(?:https?://(?:www\.)?github\.com/|git@github\.com:)([^/]+/[^/?#]+)/*",
                          source, flags=re.IGNORECASE)
    if github:
        identity = "github:" + github.group(1).lower().removesuffix(".git")
    else:
        url = urlsplit(source) if "://" in source else None
        if url and url.scheme != "file":
            identity = source.rstrip("/")
        else:
            local_path = url2pathname(url.path) if url else source
            if url and url.netloc not in ("", "localhost"):
                local_path = f"//{url.netloc}/{local_path.lstrip('/')}"
            identity = "local:" + os.path.normcase(str(Path(local_path).resolve()))
    return "sha256:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _new_blueprint_id() -> str:
    return f"bp_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}_{uuid4().hex}"


@contextmanager
def _index_lock():
    """Serialize writers without leaving a stale lock after a process exits."""
    with (BLUEPRINTS_DIR / ".index.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write_json(path: Path, value: dict) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(json.dumps(value, indent=2), encoding="utf-8")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _read_index() -> dict:
    path = BLUEPRINTS_DIR / "index.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"schema_version": 1, "last_updated": "", "blueprints": []}


def _read_blueprint(entry: dict) -> dict | None:
    bp_id = entry.get("blueprint_id")
    if not isinstance(bp_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", bp_id):
        return None
    try:
        envelope = json.loads((BLUEPRINTS_DIR / f"{bp_id}.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    if isinstance(envelope, dict) and isinstance(envelope.get("blueprint"), dict):
        return envelope["blueprint"]
    return None


def _matches_repo(entry: dict, fingerprint: str) -> bool:
    saved = entry.get("repo_fingerprint") or ""
    if saved.startswith("sha256:"):
        return saved == fingerprint
    # Legacy fingerprints held only the stack, so require an explicit source in the file.
    previous = _read_blueprint(entry)
    context = previous.get("repo_context") if previous else None
    source = context.get("repo_url") if isinstance(context, dict) else None
    return isinstance(source, str) and bool(source) and _fingerprint(source) == fingerprint


def save_blueprint(blueprint: dict, fingerprint: str, status: str = "final") -> dict:
    """Store a Blueprint and update history as a serialized operation."""
    BLUEPRINTS_DIR.mkdir(parents=True, exist_ok=True)

    with _index_lock():
        index = _read_index()
        bid = blueprint.get("blueprint_id")
        if (not isinstance(bid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", bid)
                or (BLUEPRINTS_DIR / f"{bid}.json").exists()):
            bid = _new_blueprint_id()
        blueprint["blueprint_id"] = bid
        file_path = BLUEPRINTS_DIR / f"{bid}.json"
        now = datetime.now(timezone.utc).isoformat()

        supersedes = None
        if status == "final":
            for entry in index["blueprints"]:
                if entry.get("status") == "final" and _matches_repo(entry, fingerprint):
                    entry["status"] = "superseded"
                    entry["superseded_by"] = bid
                    if supersedes is None:
                        supersedes = entry["blueprint_id"]

        envelope = {
            "_envelope": {
                "schema_version": 1,
                "blueprint_id": bid,
                "status": status,
                "created_at": now,
                "updated_at": now,
                "validator_pass_count": 1 if status == "final" else 0,
                "blueprint_version": 1,
            },
            "blueprint": blueprint,
        }
        index["blueprints"].insert(0, {
            "blueprint_id": bid,
            "status": status,
            "created_at": now,
            "updated_at": now,
            "repo_fingerprint": fingerprint,
            "primary_provider": blueprint.get("recommendation", {}).get("primary_provider") if status == "final" else None,
            "architecture": blueprint.get("recommendation", {}).get("architecture") if status == "final" else None,
            "monthly_estimate": blueprint.get("cost_estimation", {}).get("total_monthly_estimate") if status == "final" else None,
            "supersedes": supersedes,
            "superseded_by": None,
        })
        index["last_updated"] = now
        _write_json(file_path, envelope)
        try:
            _write_json(BLUEPRINTS_DIR / "index.json", index)
        except OSError:
            file_path.unlink(missing_ok=True)
            raise

    _log(f"saved blueprint {bid} as {status} to {file_path}")
    return {"save_status": "ok", "blueprint_id": bid, "path": str(file_path)}


def load_latest_blueprint(fingerprint: str) -> dict | None:
    """Load the latest usable final Blueprint for this repository."""
    if BLUEPRINTS_DIR.is_dir():
        with _index_lock():
            for entry in _read_index().get("blueprints", []):
                if entry.get("status") == "final" and _matches_repo(entry, fingerprint):
                    blueprint = _read_blueprint(entry)
                    if blueprint is not None:
                        return blueprint
    return None


# === Chat mode (general Q&A, no Blueprint generated) ===

def _run_chat_mode(args, user_prompt: str = "") -> dict:
    """
    Chat mode: respond to user question without generating Blueprint.
    Uses Fireworks first, then Groq, then the friendly mock response.
    """
    user_prompt = user_prompt or (args.prompt or "halo").strip()
    _log(f"=== CHAT MODE ===")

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
    metadata = {}
    if os.environ.get("GEMINI_API_KEY", "").strip():
        try:
            completion = _gemini_completion(system_prompt, user_prompt, json_output=False)
            answer = completion.choices[0].message.content
            if not answer or not answer.strip():
                raise GeminiAdvisorError("Gemini returned an empty answer")
            response = answer
            provider = "gemini"
            metadata = {"model": completion.model, "llm_response_id": completion.id}
        except GeminiAdvisorError as error:
            provider_errors.append(str(error))
    if response is None and _fireworks_available():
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
    elif response is None:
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
        **metadata,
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

def _generate_deployment_spec(blueprint_path: str) -> dict:
    """Invoke the executor next to the runner or in its companion skill."""
    script_dir = Path(__file__).resolve().parent
    relative = Path("deployment-executor/scripts/generate_spec.py")
    candidates = (
        script_dir / "generate_spec.py",
        script_dir.parent.parent / relative,
        PROFILE_SKILLS / "software-development" / relative,
    )
    spec_script = next((path for path in candidates if path.is_file()), None)
    if spec_script is None:
        raise ValueError("Deployment executor generate_spec.py was not found")
    result = subprocess.run(
        [sys.executable, str(spec_script), "--blueprint", blueprint_path, "--save", "--json"],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if result.returncode:
        try:
            message = json.loads(result.stdout).get("message")
        except (ValueError, AttributeError):
            message = None
        raise ValueError(message or result.stderr.strip() or f"Deployment executor exited with {result.returncode}")
    spec = json.loads(result.stdout)
    _log(f"deployment spec generated: {spec['deployment_executor_spec']['spec_id']}")
    return spec


def run(repos: str | None, local: str | None, budget: int, ccu: int,
        region: str, geography: str, follow_up: bool, use_mock: bool, auto_deploy: bool = False,
        service_type: str = "", provider: str = "", project: str = "") -> dict:
    """End-to-end Intel flow."""
    if budget < 0 or ccu < 0:
        raise ValueError("Budget and target CCU must be nonnegative")
    if not region.strip():
        raise ValueError("Target region must not be empty")

    with acquire_source(repos, local) as repo_root:
        repo_context = detect_stack(repo_root)
        source = str(repo_root) if local else repos
        repo_context["repo_url"] = source
    _log(f"detected stack: {repo_context['detected_stack']} (confidence: {repo_context['detection_confidence']})")

    if not repo_context["detected_stack"]:
        return {
            "ok": False,
            "error": "STACK_EMPTY",
            "message": "Stack repo belum dikenali. Beri tahu framework yang dipakai atau lengkapi manifest repo.",
        }
    if repo_context["incomplete"]:
        return {
            "ok": False,
            "error": "STACK_INCOMPLETE",
            "message": "Info repo belum lengkap. Beri tahu database yang dipakai atau lengkapi manifest repo.",
            "missing_info_for": repo_context["missing_info_for"],
        }

    fingerprint = _fingerprint(source)
    previous = load_latest_blueprint(fingerprint) if follow_up else None
    if previous:
        _log(f"loaded previous blueprint {previous.get('blueprint_id')} for follow-up")
    elif follow_up:
        _log("no previous blueprint for this repository; starting a new recommendation")

    user_requirement = {
        "expected_budget": budget,
        "target_ccu": ccu,
        "target_region": region,
        "target_user_geography": geography,
        "service_type": [service_type] if service_type else None,
        "target_provider": provider if provider and provider != "auto" else None,
        "project_name": project or None,
    }
    validator_findings = []

    for cycle_count in range(1, MAX_CYCLES + 1):
        _log(f"=== CYCLE {cycle_count} ===")
        composed = build_composed_context(repo_context, user_requirement, previous)
        if validator_findings:
            composed["composed_context"]["_retry_findings"] = validator_findings
        llm_response = call_llm(compose_prompt(composed), use_mock=use_mock)
        blueprint = llm_response["deploybuddy_blueprint"]
        if isinstance(blueprint, dict) and isinstance(blueprint.get("repo_context"), dict):
            blueprint["repo_context"]["repo_url"] = source
        result = validate_blueprint(blueprint)["validation_result"]
        _log(f"validator: {result['status']} ({len(result['findings'])} findings)")

        if result["status"] == "PASS":
            save = save_blueprint(blueprint, fingerprint)
            result["blueprint_id"] = save["blueprint_id"]
            out = {
                "ok": True,
                "cycle_count": cycle_count,
                "blueprint_id": save["blueprint_id"],
                "blueprint": blueprint,
                "chat_response": llm_response["chat_response"],
                "architecture_recommendation": llm_response["architecture_recommendation"],
                "visualization_data": llm_response["visualization_data"],
                "cost_estimation": llm_response["cost_estimation"],
                "validation": result,
                "saved_to": save["path"],
            }
            if auto_deploy:
                try:
                    out["deployment_spec"] = _generate_deployment_spec(save["path"])
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    out.update(ok=False, error="DEPLOYMENT_SPEC_FAILED", message=str(exc))
            return out

        if isinstance(blueprint, dict):
            save_blueprint(blueprint, fingerprint, status="draft")
        validator_findings = result["findings"]
        fatal_codes = [f["code"] for f in validator_findings if f["severity"] == "FATAL"]
        _log(f"validator FAILED on cycle {cycle_count}: {fatal_codes}")

    return {
        "ok": False,
        "cycle_count": cycle_count,
        "error": "VALIDATOR_FAILED_TWICE",
        "message": "Blueprint failed validation after 2 cycles. Escalate to user.",
        "findings": validator_findings,
        "blueprint": blueprint,
    }


def run_advisor(repos: str | None, local: str | None, budget: int, ccu: int,
                region: str, geography: str, service_type: str, provider: str,
                project: str, use_mock: bool) -> dict:
    """Architecture Advisor flow: analyze + recommend, but do not persist or return a Blueprint."""
    with acquire_source(repos, local) as repo_root:
        repo_context = detect_stack(repo_root)
        repo_context["repo_url"] = str(repo_root) if local else repos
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
        prompt = compose_prompt(composed, advisor=True)
        prompt["user_prompt"] += (
            "\n\n# ADVISOR MODE\n"
            "This request is for Architecture Advisor only. Do not include or refer to a Blueprint in the user-facing explanation.\n"
            "If deployment is needed later, tell the user to switch to Direct Deployment in the DeployBuddy UI.\n"
        )
        try:
            llm_response = call_llm(prompt, use_mock=use_mock)
        except GeminiAdvisorError as exc:
            return {
                "ok": False, "mode": "advisor", "provider": "gemini",
                "error": "GEMINI_ADVISOR_FAILED", "message": str(exc),
            }
        chat_response = make_advisor_safe_chat_response(llm_response["chat_response"])

        return {
            "ok": True,
            "mode": "advisor",
            "provider": llm_response["provider"],
            **{key: llm_response[key] for key in ("model", "llm_response_id") if key in llm_response},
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

    exit_code = 1
    try:
        if args.repo:
            _check_repo_url(args.repo)
        # Determine intent (chat vs deploy)
        if args.mode == "chat":
            result = _run_chat_mode(args)
            if args.json:
                print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("ok") else 1
        elif args.mode == "advisor":
            if not args.repo and not args.local:
                raise ValueError("Either --repo URL or --local path is required for --mode advisor")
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
                _log("Intent detected: chat")
                result = _run_chat_mode(args, user_prompt=user_prompt)
            else:
                if not args.repo and not args.local:
                    raise ValueError("Either --repo URL or --local path is required for deploy intent")
                _log("Intent detected: deploy")
                result = run(repos=args.repo, local=args.local, budget=args.budget, ccu=args.ccu,
                             region=args.region, geography=args.geography,
                             service_type=args.service_type, provider=args.provider, project=args.project,
                             follow_up=args.follow_up, use_mock=not args.no_mock,
                             auto_deploy=args.auto_deploy)
    except SourceAcquisitionError as exc:
        result = {"ok": False, "mode": args.mode, "error": exc.code, "message": str(exc),
                  "remediation": exc.remediation}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": "FLOW_ERROR", "message": str(exc)}
        exit_code = 2
    except Exception:
        traceback.print_exc()
        result = {"ok": False, "error": "FLOW_ERROR", "message": "Intel flow failed unexpectedly"}
        exit_code = 2

    if args.json:
        print(json.dumps(result, indent=2, default=str))
    elif result.get("ok") and result.get("mode") == "advisor":
        print(result["chat_response"])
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
            if "deployment_spec" in result:
                print(f"Deployment spec: {result['deployment_spec']['_save_result']['path']}")
            print(f"\nValidator: {result['validation']['status']} "
                  f"({len(result['validation']['findings'])} findings)")
        else:
            print(f"\n❌ FLOW FAILED")
            print(f"Error: {result.get('error')}")
            print(f"Message: {result.get('message')}")
            if result.get("saved_to"):
                print(f"Blueprint saved to: {result['saved_to']}")
            if result.get("findings"):
                print("\nFindings:")
                for f in result["findings"]:
                    print(f"  [{f['severity']}] {f['code']}: {f['message']}")
    return 0 if result.get("ok") else exit_code


if __name__ == "__main__":
    sys.exit(main())

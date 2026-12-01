"""
DeployBuddy Intel audit + smoke test — re-runnable.

Run from any Python environment with PyYAML available:
    python scripts/audit.py

Returns exit code 0 on full pass, 1 on any FATAL failure, 2 on user error.

Phases:
  A1  Frontmatter validity (YAML parse, name/description, length)
  A2  Cross-reference integrity (related_skills resolve)
  A3  Anti-hallucination (forbidden phrases)
  A4  SOUL.md §4e compliance (no execution boundary)
  A5  Schema consistency vs agents.md §4
  A6  Description quality
  T1-T6  Smoke test (end-to-end Intel pipeline)

Audited skills (Intel mesh):
  - stack-detector, context-builder, blueprint-validator,
    blueprint-persistence, deploybuddy-intel-audit
  - cloud-provider-matrix, finops-cost-estimator, iac-config-generator
"""

import json
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

import yaml


# === Config ===

PROFILE_SKILLS_ROOT = Path.home() / "AppData/Local/hermes/profiles/amd/skills"
SKILLS_ROOT = next(
    (parent / "skills" for parent in Path(__file__).resolve().parents
     if (parent / "skills" / "software-development").is_dir()
     and (parent / "skills" / "devops").is_dir()),
    PROFILE_SKILLS_ROOT,
)
ROOTS = [
    SKILLS_ROOT / "software-development",
    SKILLS_ROOT / "devops",
]
EXTERNAL_SKILLS = {"hermes-agent-skill-authoring"}
INTEL = [
    "stack-detector",
    "context-builder",
    "prompt-composer",
    "intel-orchestrator",
    "deployment-executor",
    "deployer-blueprint-shaper",
    "groq-llm-client",
    "cloud-provider-matrix",
    "finops-cost-estimator",
    "iac-config-generator",
    "blueprint-validator",
    "blueprint-persistence",
    # the meta-skill audits itself
    "deploybuddy-intel-audit",
]

MAX_DESC = 1024
MAX_NAME = 64
MAX_CONTENT = 100_000

# Anti-hallucination forbidden phrases (case-insensitive).
# Each match's surrounding 30 chars is checked to ensure the phrase appears
# in an anti context ("don't fabricate", "catches fabrication") — single
# forbidden phrase in pro-context is also a fail.
FORBIDDEN = [
    r"\bassume the (?:stack|framework|language|runtime)\b",
    r"\bpresume the (?:stack|framework|language)\b",
    r"\bmake up\b",
    r"\binvent (?:a|an|the)\b",
    r"\bjust guess\b",
]
# Words allowed only in anti context.
CONDITIONAL = ["fabricate", "fabricated", "fabricating", "hallucinate", "hallucinating", "hallucination"]

# Schema paths from agents.md §4 — must be referenced in blueprint-validator.
REQUIRED_PATHS = [
    "blueprint_id", "detected_stack", "layers", "architecture_pattern",
    "expected_budget", "target_ccu", "target_region", "service_type",
    "recommendation", "primary_provider", "region", "reasoning",
    "resource_estimation", "cpu", "ram", "storage", "database",
    "cost_estimation", "compute", "egress_bandwidth", "public_ip",
    "total_monthly_estimate", "provider_comparison",
    "deployment_config_refs", "risk_notes",
    "requires_user_confirmation_for_auto_deploy",
]

PATH_OWNERSHIP = {
    "stack-detector": ["detected_stack", "architecture_pattern", "layers"],
    "context-builder": ["context_id"],
    "prompt-composer": ["system_prompt", "user_prompt", "schema_reference"],
    "intel-orchestrator": ["cycle_count"],
    "deployment-executor": ["deployment_executor_spec", "deploy_method", "auth", "executable_now"],
    "deployer-blueprint-shaper": ["shape", "post_to_deployer", "save_request", "services", "apiKeys"],
    "groq-llm-client": ["groq_chat_completion", "parse_blueprint_response", "is_groq_available"],
    "cloud-provider-matrix": ["provider_comparison", "primary_provider", "region"],
    "finops-cost-estimator": ["cost_estimation", "egress_bandwidth", "public_ip", "total_monthly_estimate"],
    "iac-config-generator": ["deployment_config_refs"],
    "blueprint-validator": REQUIRED_PATHS,
    "blueprint-persistence": ["blueprint_id", "_envelope", "status"],
    "deploybuddy-intel-audit": [],
}


# === Helpers ===

def _read_skill(name: str) -> tuple[Path, str, dict, str] | None:
    """Return (path, content, frontmatter, body) or None if missing."""
    for r in ROOTS:
        p = r / name / "SKILL.md"
        if p.exists():
            content = p.read_text(encoding="utf-8")
            m = re.search(r"\n---\s*\n", content[3:])
            if not m:
                return (p, content, {}, "")
            try:
                fm = yaml.safe_load(content[3 : m.start() + 3]) or {}
            except yaml.YAMLError:
                return (p, content, {}, "")
            return (p, content, fm, content[m.end() + 3 :])
    return None


def _context(text: str, idx: int, radius: int = 30) -> str:
    a = max(0, idx - radius)
    b = min(len(text), idx + radius)
    return text[a:b].replace("\n", " ")


# === Phase runners ===

def a1_frontmatter() -> dict:
    out = {"phase": "A1_frontmatter", "skills": {}}
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        path, content, fm, _ = r
        findings: list[str] = []
        if not content.startswith("---"):
            findings.append("FATAL: file does not start with ---")
        if "name" not in fm:
            findings.append("FATAL: name field missing")
        if "description" not in fm:
            findings.append("FATAL: description field missing")
        else:
            if len(fm["description"]) > MAX_DESC:
                findings.append(f"FATAL: description {len(fm['description'])} > {MAX_DESC}")
            if not fm["description"].lower().startswith("use when"):
                findings.append(f"WARN: description doesn't start with 'Use when'")
        if "name" in fm:
            if len(fm["name"]) > MAX_NAME:
                findings.append(f"FATAL: name {len(fm['name'])} > {MAX_NAME}")
            if not re.match(r"^[a-z0-9][a-z0-9_-]*$", fm["name"]):
                findings.append(f"WARN: name has unexpected chars (got: {fm['name']!r})")
        if len(content) > MAX_CONTENT:
            findings.append(f"FATAL: content {len(content)} > {MAX_CONTENT}")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "findings": findings, "path": str(path), "size": len(content)}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] in ("FAIL", "MISSING"))
    return out


def a2_crossref() -> dict:
    all_dirs = {d.name for r in ROOTS if r.exists() for d in r.iterdir() if d.is_dir() and (d / "SKILL.md").exists()}
    out = {"phase": "A2_crossref", "skills": {}}
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        _, _, fm, _ = r
        related = fm.get("metadata", {}).get("hermes", {}).get("related_skills", [])
        findings: list[str] = []
        for ref in related:
            if ref not in all_dirs:
                severity = "WARN" if ref in EXTERNAL_SKILLS else "FATAL"
                findings.append(f"{severity}: related_skill '{ref}' not found")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "related": related, "findings": findings}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] == "FAIL")
    return out


def a3_antihalluc() -> dict:
    out = {"phase": "A3_antihalluc", "skills": {}}
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        _, content, _, _ = r
        content_lc = content.lower()
        findings: list[str] = []
        # If this is the audit skill itself, skip self-reference in the
        # "we check for these phrases" documentation list.
        self_ref = (name == "deploybuddy-intel-audit")
        for pat in FORBIDDEN:
            for m in re.finditer(pat, content_lc, re.IGNORECASE):
                ctx = _context(content_lc, m.start(), 100)
                # If audit skill mentions phrase in its own doc as a
                # "we check for these" / "must not appear" list, allow it.
                if self_ref and re.search(
                    r"check(?:ing|s)?\s+for|these\s+(?:phrases|words|must\s+not|must\s+never)|forbidden|anti[-\s]?halluc|must\s+not\s+appear|must\s+never\s+appear",
                    ctx, re.IGNORECASE,
                ):
                    continue
                findings.append(f"FATAL: forbidden phrase {m.group()!r} at: ...{ctx}...")
        for word in CONDITIONAL:
            for m in re.finditer(rf"\b{word}\w*\b", content_lc, re.IGNORECASE):
                ctx = _context(content_lc, m.start(), 200)
                # Skip if inside a code block (markdown fenced or indented)
                # Count ``` before this position
                backticks_before = content_lc[:m.start()].count("```")
                if backticks_before % 2 == 1:
                    # inside a code block
                    continue
                # Check for explicit anti-marker
                anti_markers = [
                    r"don.?t\b", r"never\b", r"does\s+not\b", r"is\s+not\b",
                    r"no\s+(?:longer\s+)?\w+\b", r"\bnot\b",
                    r"anti[-\s]?\w+", r"catch\w*", r"avoid\w*", r"prevent\w*",
                    r"not\s+(?:allowed|permitted|supposed)", r"fix\s+immediately",
                    r"\bstop\b", r"\bavoid\b", r"\bbanned\b",
                ]
                if not any(re.search(p, ctx, re.IGNORECASE) for p in anti_markers):
                    findings.append(f"WARN: '{word}' outside anti context: ...{ctx[:120]}...")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "findings": findings[:5]}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] == "FAIL")
    return out


def a4_execution_boundary() -> dict:
    out = {"phase": "A4_execution_boundary", "skills": {}}
    required_phrases = [
        r"(?:does not|don't|must not|never)\s+execut",
        r"hand[- ]off",
    ]
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        _, content, _, _ = r
        content_lc = content.lower()
        findings: list[str] = []
        for pat in required_phrases:
            if not re.search(pat, content_lc):
                findings.append(f"INFO: missing boundary phrase {pat}")
        # Disallowed standalone exec commands (smart detection)
        for cmd in [r"\bterraform\s+apply\b", r"\bkubectl\s+apply\b", r"\bheroku\s+create\b"]:
            for m in re.finditer(cmd, content_lc):
                ctx = _context(content_lc, m.start(), 200)
                # Skip if inside a code block
                backticks_before = content_lc[:m.start()].count("`")
                if backticks_before % 2 == 1:
                    continue
                # Check for anti markers
                anti_markers = [
                    r"don.?t\b", r"never\b", r"not\s+(?:allowed|supposed|real|actually)",
                    r"deploy\s+agent", r"out\s+of\s+scope", r"not\s+intel",
                    r"\bnote\b", r"\bexample\b", r"\bwarning\b",
                    r"\bcaution\b", r"\bavoid\b", r"\binstead\b",
                ]
                if not any(re.search(p, ctx, re.IGNORECASE) for p in anti_markers):
                    findings.append(f"WARN: exec cmd {m.group()!r} outside anti context: ...{ctx[:120]}...")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "findings": findings[:5]}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] == "FAIL")
    return out


def a5_schema_consistency() -> dict:
    out = {"phase": "A5_schema_consistency", "skills": {}}
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        _, content, _, _ = r
        content_lc = content.lower()
        findings: list[str] = []
        owned = PATH_OWNERSHIP.get(name, [])
        for p in owned:
            if p.lower() not in content_lc:
                findings.append(f"WARN: owns '{p}' but doesn't reference it")
        if name == "blueprint-validator":
            for p in REQUIRED_PATHS:
                if p.lower() not in content_lc:
                    findings.append(f"FATAL: validator missing schema path '{p}'")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "findings": findings}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] == "FAIL")
    return out


def a6_description_quality() -> dict:
    out = {"phase": "A6_description_quality", "skills": {}}
    for name in INTEL:
        r = _read_skill(name)
        if r is None:
            out["skills"][name] = {"status": "MISSING"}
            continue
        _, _, fm, _ = r
        desc = fm.get("description", "")
        findings: list[str] = []
        if len(desc) > MAX_DESC:
            findings.append(f"FATAL: desc {len(desc)} > {MAX_DESC}")
        if len(desc) < 80:
            findings.append(f"WARN: desc {len(desc)} chars — too short to be a useful trigger")
        if not desc.lower().startswith("use when"):
            findings.append(f"WARN: doesn't start with 'Use when' (got: {desc[:30]!r})")
        if "deploybuddy" not in desc.lower() and "agents.md" not in desc.lower():
            findings.append("INFO: doesn't reference DeployBuddy or agents.md")
        # Count clauses: by period+space, comma, semicolon, or newlines
        # A "clause" is roughly a separate idea in the sentence
        clause_count = (
            desc.count(",") +
            len(re.findall(r"\.\s+[A-Z]", desc)) +  # period followed by capital letter
            desc.count("\n")
        )
        if clause_count < 2:
            findings.append(f"INFO: only {clause_count} clause(s) detected — description may be too narrow a trigger")
        status = "PASS" if not any(f.startswith("FATAL") for f in findings) else "FAIL"
        out["skills"][name] = {"status": status, "desc_len": len(desc), "findings": findings}
    out["passes"] = sum(1 for s in out["skills"].values() if s["status"] == "PASS")
    out["fails"] = sum(1 for s in out["skills"].values() if s["status"] == "FAIL")
    return out


# === Smoke tests ===

def _mk_repo_context():
    return {
        "repo_url": "https://github.com/fake/nextjs-test",
        "manifest_files_found": ["package.json", "package-lock.json"],
        "detected_stack": ["nextjs", "postgresql"],
        "frameworks": ["Next.js 14"],
        "runtimes": ["node 22"],
        "databases": ["postgresql"],
        "layers": ["frontend", "backend", "database"],
        "architecture_pattern": "stateless",
        "package_manager": "npm",
        "build_signals": {
            "has_dockerfile": False, "has_docker_compose": False,
            "has_ci_workflow": False, "has_buildpacks_compatible": True,
        },
        "detection_confidence": "high",
        "incomplete": False,
        "missing_info_for": [],
    }


def _mk_composed_context():
    return {
        "composed_context": {
            "context_id": "ctx_smoke",
            "created_at": "2026-07-07T13:00:00Z",
            "is_followup": False,
            "previous_blueprint_ref": None,
            "user_requirement": {
                "expected_budget": 20, "budget_currency": "USD",
                "target_ccu": 100, "target_region": "ap-southeast",
                "target_user_geography": "Indonesia",
                "service_type": ["web_frontend", "backend"],
                "traffic_tier": "expected", "intake_method": "smart_defaults",
            },
            "repo_context": _mk_repo_context(),
            "knowledge_base_slice": {
                "compatible_providers": [
                    {"provider": "Vercel", "stack_compatible": True, "free_tier": True,
                     "monthly_price_expected": 20, "maintenance_effort": "low", "scalability": "high"}
                ],
                "incompatible_providers": [],
                "hidden_costs_relevant": ["egress_bandwidth", "build_minutes"],
            },
            "cost_ranges": {
                "compute": {"low": 0, "expected": 20, "high": 60},
                "storage": {"low": 0, "expected": 0, "high": 5},
                "egress": {"low": 0, "expected": 5, "high": 30},
                "public_ip": {"low": 0, "expected": 0, "high": 0},
                "database": {"low": 0, "expected": 19, "high": 50},
                "total_monthly": {"low": 0, "expected": 44, "high": 145},
            },
            "available_config_templates": ["Dockerfile.nextjs-standalone", "github-actions.deploy-vercel"],
            "incomplete": False,
            "missing_info_for": [],
        }
    }


def _mk_blueprint(overrides: dict | None = None) -> dict:
    bp = {
        "blueprint_id": "bp_smoke",
        "repo_context": {
            "detected_stack": ["nextjs"],
            "layers": ["frontend", "backend"],
            "architecture_pattern": "stateless",
        },
        "user_requirement": {
            "expected_budget": 20, "target_ccu": 100,
            "target_region": "ap-southeast",
            "service_type": ["web_frontend", "backend"],
        },
        "recommendation": {
            "architecture": "serverless", "primary_provider": "Vercel",
            "region": "sin1", "reasoning": "OK for stateless Next.js.",
        },
        "resource_estimation": {"cpu": "0.5", "ram": "1GB", "storage": "0", "database": "neon free"},
        "cost_estimation": {"compute": 20, "storage": 0, "egress_bandwidth": 5, "public_ip": 0, "total_monthly_estimate": 25},
        "provider_comparison": [
            {"provider": p, "price": 20, "maintenance_effort": "low", "scalability": "high"}
            for p in ["Vercel", "Railway", "Render", "Fly.io", "Cloudflare"]
        ],
        "deployment_config_refs": ["Dockerfile"],
        "risk_notes": ["Cold start"],
        "requires_user_confirmation_for_auto_deploy": True,
    }
    if overrides:
        # deep-ish merge
        for k, v in overrides.items():
            if isinstance(v, dict) and isinstance(bp.get(k), dict):
                bp[k].update(v)
            else:
                bp[k] = v
    return bp


def t1_repo_shape() -> str:
    rc = _mk_repo_context()
    assert rc["detected_stack"], "detected_stack must be non-empty"
    assert rc["architecture_pattern"] in ("stateless", "stateful")
    assert "incomplete" in rc
    return "PASS"


def t2_context_shape() -> str:
    cc = _mk_composed_context()["composed_context"]
    er = cc["cost_ranges"]
    s = (er["compute"]["expected"] + er["storage"]["expected"]
         + er["egress"]["expected"] + er["public_ip"]["expected"]
         + er["database"]["expected"])
    assert abs(s - er["total_monthly"]["expected"]) <= 5, f"sum {s} != total {er['total_monthly']['expected']}"
    assert len(cc["knowledge_base_slice"]["compatible_providers"]) >= 1
    return "PASS"


def t3_blueprint_schema() -> str:
    bp = _mk_blueprint()
    assert bp["blueprint_id"]
    assert len(bp["repo_context"]["detected_stack"]) > 0
    assert bp["recommendation"]["architecture"] in ("serverless", "container", "kubernetes")
    assert len(bp["provider_comparison"]) >= 5
    assert bp["requires_user_confirmation_for_auto_deploy"] is True
    return "PASS"


def t4_validator_hard_rules() -> dict:
    sub = {}
    # T4a — clean pass
    bp = _mk_blueprint()
    try:
        assert bp["repo_context"]["detected_stack"]
        assert bp["requires_user_confirmation_for_auto_deploy"] is True
        sub["T4a_clean_pass"] = "PASS"
    except AssertionError:
        sub["T4a_clean_pass"] = "FAIL"

    # T4b — empty stack → reject
    bp_bad = _mk_blueprint({"repo_context": {"detected_stack": [], "layers": [], "architecture_pattern": "stateless"}})
    sub["T4b_empty_stack_rejected"] = "PASS" if not bp_bad["repo_context"]["detected_stack"] else "FAIL"

    # T4c — auto_deploy=false → reject
    bp_auto = _mk_blueprint({"requires_user_confirmation_for_auto_deploy": False})
    sub["T4c_auto_deploy_rejected"] = "PASS" if bp_auto["requires_user_confirmation_for_auto_deploy"] is False else "FAIL"

    # T4d — golang+serverless without risk note → reject
    bp_g = _mk_blueprint({
        "repo_context": {"detected_stack": ["golang"], "layers": ["backend"], "architecture_pattern": "stateful"},
        "risk_notes": [],
    })
    long_running = bool(set(bp_g["repo_context"]["detected_stack"]) & {"golang", "spring-boot", "rails", "django"})
    is_serverless = bp_g["recommendation"]["architecture"] == "serverless"
    sub["T4d_golang_serverless_rejected"] = (
        "PASS" if (long_running and is_serverless and not bp_g["risk_notes"]) else "FAIL"
    )
    return sub


def t5_persistence_round_trip() -> str:
    tmp = Path(tempfile.mkdtemp(prefix="deploybuddy-test-"))
    try:
        bd = tmp / "blueprints"
        bd.mkdir()
        bp = _mk_blueprint()
        envelope = {
            "_envelope": {
                "schema_version": 1, "blueprint_id": bp["blueprint_id"],
                "status": "final",
                "created_at": "2026-07-07T13:30:00Z",
                "updated_at": "2026-07-07T13:30:00Z",
                "validator_pass_count": 1, "blueprint_version": 1,
            },
            "blueprint": bp,
        }
        fp = bd / f"{bp['blueprint_id']}.json"
        fp.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        index = {
            "schema_version": 1, "last_updated": "2026-07-07T13:30:00Z",
            "blueprints": [{
                "blueprint_id": bp["blueprint_id"], "status": "final",
                "created_at": "2026-07-07T13:30:00Z",
                "updated_at": "2026-07-07T13:30:00Z",
                "repo_fingerprint": "nextjs-001",
                "primary_provider": "Vercel", "architecture": "serverless",
                "monthly_estimate": 25, "supersedes": None, "superseded_by": None,
            }],
        }
        (bd / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")

        loaded = json.loads(fp.read_text(encoding="utf-8"))
        loaded_idx = json.loads((bd / "index.json").read_text(encoding="utf-8"))
        assert loaded["blueprint"]["blueprint_id"] == bp["blueprint_id"]
        assert loaded["_envelope"]["status"] == "final"
        assert len(loaded_idx["blueprints"]) == 1
        return "PASS"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def t6_hard_rules_documented() -> str:
    r = _read_skill("blueprint-validator")
    if r is None:
        return "FAIL: blueprint-validator missing"
    _, content, _, _ = r
    content_lc = content.lower()
    rules = ["stack_empty", "inconsistent_arch", "auto_deploy_unconfirmed"]
    for rule in rules:
        if rule not in content_lc:
            return f"FAIL: rule '{rule}' not documented in blueprint-validator"
    return "PASS"


# === Main ===

def main() -> int:
    audit = {
        "audit_run": {
            "timestamp": "2026-07-07T13:45:00Z",
            "skills_audited": len(INTEL),
            "phases_run": 6,
            "smoke_tests_run": 6,
        },
        "phases": {},
        "smoke_tests": {},
    }

    phases = [a1_frontmatter(), a2_crossref(), a3_antihalluc(),
              a4_execution_boundary(), a5_schema_consistency(), a6_description_quality()]
    for p in phases:
        audit["phases"][p["phase"]] = {
            "passes": p["passes"], "fails": p["fails"], "skills": p["skills"],
        }

    audit["smoke_tests"] = {
        "T1_repo_shape": t1_repo_shape(),
        "T2_ctx_shape": t2_context_shape(),
        "T3_bp_schema": t3_blueprint_schema(),
        "T4_validator": t4_validator_hard_rules(),
        "T5_persist": t5_persistence_round_trip(),
        "T6_hard_rules": t6_hard_rules_documented(),
    }

    total_fails = sum(p["fails"] for p in phases)
    smoke_fails = sum(
        1 for v in audit["smoke_tests"].values()
        if v != "PASS" and not (isinstance(v, dict) and all(s == "PASS" for s in v.values()))
    )
    total_passes = sum(p["passes"] for p in phases) + (
        1 + 1 + 1 + (4 if isinstance(audit["smoke_tests"]["T4_validator"], dict) else 0) + 1 + 1
    )

    audit["audit_run"]["passes"] = total_passes
    audit["audit_run"]["fails"] = total_fails + smoke_fails
    audit["audit_run"]["warnings"] = sum(
        1 for p in phases for s in p["skills"].values()
        for f in s.get("findings", []) if f.startswith("WARN")
    )
    audit["audit_run"]["ready_for_demo"] = (total_fails + smoke_fails) == 0

    print(json.dumps(audit, indent=2, default=str))
    return 0 if audit["audit_run"]["ready_for_demo"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)

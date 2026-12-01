"""Validate the v1 Blueprint contract before storage or handoff."""

from math import isfinite


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(value):
    return isinstance(value, list) and all(_text(item) for item in value)


def _number(value):
    return (type(value) is int and value >= 0
            or type(value) is float and isfinite(value) and value >= 0)


REQUIRED_FIELDS = {
    "blueprint_id": _text,
    "repo_context.detected_stack": _strings,
    "repo_context.layers": _strings,
    "repo_context.architecture_pattern": lambda value: value in ("stateless", "stateful"),
    "user_requirement.expected_budget": _number,
    "user_requirement.target_ccu": _number,
    "user_requirement.target_region": _text,
    "user_requirement.service_type": _strings,
    "recommendation.architecture": lambda value: value in ("serverless", "container", "kubernetes"),
    "recommendation.primary_provider": _text,
    "recommendation.region": _text,
    "recommendation.reasoning": _text,
    "resource_estimation.cpu": _text,
    "resource_estimation.ram": _text,
    "resource_estimation.storage": _text,
    "resource_estimation.database": _text,
    "cost_estimation.compute": _number,
    "cost_estimation.storage": _number,
    "cost_estimation.egress_bandwidth": _number,
    "cost_estimation.public_ip": _number,
    "cost_estimation.total_monthly_estimate": _number,
    "provider_comparison": lambda value: isinstance(value, list) and all(
        isinstance(item, dict) and _text(item.get("provider")) for item in value
    ),
    "deployment_config_refs": lambda value: _strings(value) and bool(value),
    "risk_notes": _strings,
    "requires_user_confirmation_for_auto_deploy": lambda value: isinstance(value, bool),
}

MISSING = object()
LONG_RUNNING = {
    "gin", "echo", "fiber", "chi", "golang", "spring-boot", "jvm", "rails",
    "django", "websocket", "ml-inference", "ai-inference",
}


def validate_blueprint(blueprint):
    """Return field-specific findings, including for malformed or partial JSON."""
    findings = []

    def add(code, field, message, remediation, severity="FATAL"):
        findings.append({
            "severity": severity, "code": code, "field": field,
            "message": message, "remediation": remediation,
        })

    def field_value(path):
        value = blueprint
        for key in path.split("."):
            if not isinstance(value, dict):
                return MISSING
            value = value.get(key, MISSING)
        return value

    for path, valid in REQUIRED_FIELDS.items():
        value = field_value(path)
        if path == "repo_context.detected_stack" and (
            value is MISSING or value is None or value == []
            or (_strings(value) and all(item.strip().lower() == "unknown" for item in value))
        ):
            add("STACK_EMPTY", path, "No recognizable stack in repo_context.detected_stack",
                "Run stack-detector and clarify the framework")
        elif value is MISSING:
            add("REQUIRED_FIELD", path, f"Missing required field: {path}", "Supply the field")
        elif not valid(value):
            add("INVALID_FIELD", path, f"Invalid value for {path}", "Use the v1 Blueprint field type")

    stack = field_value("repo_context.detected_stack")
    arch = field_value("recommendation.architecture")
    notes = field_value("risk_notes")
    if arch == "serverless" and _strings(stack) and _strings(notes):
        technologies = set(stack)
        risks = " ".join(notes).lower()
        provider = field_value("recommendation.primary_provider")
        if "websocket" in technologies:
            compatible = provider in ("Cloudflare Pages+Workers", "Vercel", "GCP Cloud Run")
            disclosed = "websocket" in risks or "web socket" in risks
            if not (compatible and disclosed):
                add("INCONSISTENT_ARCH", "recommendation.architecture",
                    "Serverless WebSocket requires a compatible provider and a WebSocket risk note",
                    "Use a compatible provider with a risk note, or switch to container")
        if technologies & {"ml-inference", "ai-inference"} and "gpu" not in risks:
            add("INCONSISTENT_ARCH", "recommendation.architecture",
                "Serverless model inference requires a GPU support note",
                "Document GPU support or switch to container")
        if technologies & (LONG_RUNNING - {"websocket", "ml-inference", "ai-inference"}) and not (
            ("cold start" in risks or "cold-start" in risks) and "timeout" in risks
        ):
            add("INCONSISTENT_ARCH", "recommendation.architecture",
                "Serverless requires cold start and timeout risk notes for this stack",
                "Add both risk notes or switch to container")

    if field_value("requires_user_confirmation_for_auto_deploy") is False:
        add("AUTO_DEPLOY_UNCONFIRMED", "requires_user_confirmation_for_auto_deploy",
            "Blueprint disables confirmation without recorded user approval", "Set this field to true")

    comparison = field_value("provider_comparison")
    if isinstance(comparison, list) and len(comparison) < 5:
        add("TOO_FEW_PROVIDERS", "provider_comparison",
            f"Need at least 5 providers, got {len(comparison)}", "Add more providers to comparison")

    database = field_value("cost_estimation.database")
    if database is MISSING:
        database = 0  # Optional in v1.
    elif not _number(database):
        add("INVALID_FIELD", "cost_estimation.database", "Invalid value for cost_estimation.database",
            "Use a nonnegative number")

    components = [field_value(f"cost_estimation.{key}")
                  for key in ("compute", "storage", "egress_bandwidth", "public_ip")]
    total = field_value("cost_estimation.total_monthly_estimate")
    if not any(f["severity"] == "FATAL" for f in findings):
        if abs(sum(components) + database - total) > max(1, total * 0.1):
            add("COMPONENT_SUM_MISMATCH", "cost_estimation.total_monthly_estimate",
                f"Components sum {sum(components) + database} != total {total}",
                "Recompute total", severity="WARN")

    ready = not any(f["severity"] == "FATAL" for f in findings)
    return {"validation_result": {
        "status": "PASS" if ready else "FAIL",
        "blueprint_id": blueprint.get("blueprint_id") if isinstance(blueprint, dict) else None,
        "findings": findings,
        "ready_for_deploy_agent": ready,
        "canonicalized_blueprint": blueprint,
    }}

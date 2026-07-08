---
name: blueprint-validator
description: Use when DeployBuddy Intelligence must validate a candidate Blueprint against the schema in agents.md §4 before it can be passed to the Deploy Agent. Enforces the three hard rules (detected_stack non-empty, architecture consistent with stack, requires_user_confirmation_for_auto_deploy=true by default), returns either a clean PASS + the canonicalized Blueprint or a structured REJECT with the exact field to fix.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, blueprint, validation, schema, deploy-agent-contract]
    related_skills: [stack-detector, cloud-provider-matrix, finops-cost-estimator, iac-config-generator]
---

# Blueprint Validator

## Overview

This skill implements the **Blueprint Parser** validation step defined in
`agents.md` §3. It is the **gate** between DeployBuddy Intelligence and
DeployBuddy Deploy Agent: no Blueprint reaches the Deploy Agent without
a PASS from this validator.

The validator's job is **mechanical and deterministic**. It does NOT
make architecture decisions. It checks:

1. **Schema compliance** — all required fields present, correct types.
2. **The three hard rules** from `agents.md` §4.
3. **Internal consistency** — fields that reference each other (region
   in user_requirement vs recommendation, etc.) agree.
4. **Safety defaults** — `requires_user_confirmation_for_auto_deploy` is
   `true` unless the user explicitly typed a deploy-now command.

A Blueprint that fails validation is **rejected with structured
feedback** and routed back to Context Builder / LLM Core for fix-up.
It is NEVER silently patched, NEVER forwarded as-is.

## When to Use

- The LLM Core has produced a candidate `deploybuddy_blueprint` and is
  about to be returned to the user.
- The user (or the chat UI) has modified a Blueprint and wants to
  re-validate it before handoff.
- The Deploy Agent requests a Blueprint and the pre-handoff gate fires
  (defense in depth — even if Intelligence already validated, the
  Deploy Agent re-checks).

**Don't use for:** validating the rest of the Structured Response
(chat_response, architecture_recommendation prose). Those are for
human consumption; the Blueprint is for the machine.

## Validation algorithm

Run the checks below in order. Stop at the first **FATAL** failure;
collect all **WARN** findings; return the result.

### 1. Required fields present (FATAL if missing)

| Field path | Type | Required |
|---|---|---|
| `blueprint_id` | string, non-empty | YES |
| `repo_context.detected_stack` | array of string | YES (must be non-empty) |
| `repo_context.layers` | array of string | YES |
| `repo_context.architecture_pattern` | "stateless" \| "stateful" | YES |
| `user_requirement.expected_budget` | number ≥ 0 | YES |
| `user_requirement.target_ccu` | number ≥ 0 | YES |
| `user_requirement.target_region` | string, non-empty | YES |
| `user_requirement.service_type` | array of string | YES |
| `recommendation.architecture` | "serverless" \| "container" \| "kubernetes" | YES |
| `recommendation.primary_provider` | string, non-empty | YES |
| `recommendation.region` | string, non-empty | YES |
| `recommendation.reasoning` | string, non-empty | YES |
| `resource_estimation.cpu` | string, non-empty | YES |
| `resource_estimation.ram` | string, non-empty | YES |
| `resource_estimation.storage` | string, non-empty | YES |
| `resource_estimation.database` | string, non-empty | YES |
| `cost_estimation.compute` | number ≥ 0 | YES |
| `cost_estimation.storage` | number ≥ 0 | YES |
| `cost_estimation.egress_bandwidth` | number ≥ 0 | YES |
| `cost_estimation.public_ip` | number ≥ 0 | YES |
| `cost_estimation.total_monthly_estimate` | number ≥ 0 | YES |
| `provider_comparison` | array, length ≥ 5 (MVP) | YES |
| `deployment_config_refs` | array, length ≥ 1 | YES |
| `risk_notes` | array | YES |
| `requires_user_confirmation_for_auto_deploy` | boolean | YES |

### 2. The three hard rules (FATAL)

**Rule 2a: `detected_stack` non-empty.**

If `repo_context.detected_stack` is `[]`, `null`, or missing, the
Blueprint is invalid. Reject with:

```
code: STACK_EMPTY
message: "Repository Analyzer must lock detected_stack before
          Blueprint generation. Run stack-detector first; if it
          returns incomplete=true, ask the user for the repo URL
          or framework name."
```

**Rule 2b: `architecture` consistent with `detected_stack`.**

Some stacks cannot use some architectures without explicit risk
disclosure. The combinations below are FATAL unless the matching
`risk_notes` entry is present.

| Detected stack contains... | `architecture: serverless` is allowed only if... |
|---|---|
| `golang` (long-running binary) | `risk_notes` includes a note about cold starts AND request timeouts (Lambda max 15min) |
| `spring-boot` / `jvm` | Same — long startup, serverless cold start penalty |
| `rails` (default puma cluster) | Same |
| `django` (with celery workers) | Same — long-running worker not serverless-friendly |
| `websocket` server (any) | **NEVER** `serverless` without WebSocket-capable provider (CF Workers, Vercel edge, Cloud Run with session affinity) AND explicit risk note |
| `ml-inference` / model serving | **NEVER** `serverless` without GPU support note (Lambda/Workers no GPU, Cloud Run CPU-only) |
| `ai-inference` / LLM serving | Same as `ml-inference` — GPU required, no Lambda/Workers/Cloud Run free tier GPU |

**Implementation note (from real-world test):** The validator must check
the *complete* long-running set, including the Go framework
fingerprints (`gin`, `echo`, `fiber`, `chi`) which imply the `golang`
runtime. The full set in code is:

```python
LONG_RUNNING_STACKS = {
    "golang", "spring-boot", "rails", "django",
    "websocket", "ml-inference", "ai-inference",
}
GO_FRAMEWORKS = {"gin", "echo", "fiber", "chi"}
# long_running = has_go_or_jvm_or_ruby_or_python_worker
#             or bool(set(stack) & LONG_RUNNING_STACKS)
```

The **risk-note escape pattern** (regex applied to `risk_notes[]` to
allow serverless for these stacks) must include:
`timeout|limit|long|gpu|constraint|stateful`. Without "gpu" in the
pattern, an LLM explaining "ML inference needs GPU; serverless
platforms have GPU constraints" gets rejected. Without "stateful",
"WebSocket on serverless: needs stateful session affinity" gets
rejected.

If `architecture: "kubernetes"` is chosen but `target_ccu < 100` and
`expected_budget < $200`, **WARN** (not FATAL) — almost always
overspending, but valid edge case for "I have a K8s team."

**Rule 2c: `requires_user_confirmation_for_auto_deploy` default.**

If the field is `false` AND there is no recorded user explicit
"deploy now" command in the session log, REJECT:

```
code: AUTO_DEPLOY_UNCONFIRMED
message: "Blueprint marked auto-deploy but no explicit user
          confirmation found in session. Default must be true;
          only flip to false when the user typed a literal
          'deploy now' / 'jalankan' / etc. message."
```

This is a safety guardrail from SOUL.md §4e. Never auto-deploy on
inference.

### 3. Internal consistency (WARN)

| Check | Why it matters |
|---|---|
| `recommendation.region` ∈ available regions for `recommendation.primary_provider` | Catches "us-east-1" for a Hetzner-only provider |
| `provider_comparison[].provider` is unique | Catches duplicate rows in the matrix |
| `provider_comparison[].price` is a number ≥ 0 | Catches string prices like "free" |
| Sum of `cost_estimation` components ≈ `total_monthly_estimate` (±10%) | Catches the LLM forgetting a component |
| At least one provider in `provider_comparison` has matching `service_type` from `user_requirement.service_type` | Catches the matrix being unrelated to the user's actual need |
| `deployment_config_refs` items match files `iac-config-generator` would have produced (Dockerfile + compose + workflow) | Catches the LLM fabricating fake file paths |

### 4. Risk notes presence (WARN, sometimes FATAL)

| Condition | Required `risk_notes` entry |
|---|---|
| `architecture: serverless` AND any long-running stack | "Serverless cold starts may add 200ms–2s latency to first request" |
| `cost_estimation.egress_bandwidth > 50` | "Egress cost can grow ~linearly with traffic; monitor monthly" |
| `cost_estimation.public_ip > 0` | "Public IPv4 charges apply — ${X}/mo per address" |
| Provider has no permanent free tier (AWS, Azure, GCP free trial) AND user budget tier looks like hobby/portfolio | "12-month free tier expires; ongoing cost = $X/mo" |
| `architecture: kubernetes` AND `target_ccu < 100` | "Kubernetes is significant operational overhead; consider Render/Fly.io for this scale" |
| Stack is stateful AND provider is serverless-only | "Persistent storage on serverless is limited; consider container platform" |
| Region ≠ user's geography | "Region ${X} adds ~${Y}ms latency for users in ${user_geo}" |

### 5. provider_comparison depth (FATAL for MVP, WARN for v1)

Per `agents.md` §6, the MVP must compare **at least 5 providers**.
Length 0–4 = REJECT. Length 5+ = PASS. Length 8+ = PASS with note
("comparison matrix is broader than MVP requirement").

## Output schema (validator result)

```json
{
  "validation_result": {
    "status": "PASS | FAIL",
    "blueprint_id": "string",
    "checks_run": 24,
    "checks_passed": 22,
    "findings": [
      {
        "severity": "FATAL | WARN",
        "code": "STACK_EMPTY | INCONSISTENT_REGION | AUTO_DEPLOY_UNCONFIRMED | ... | OK",
        "field": "json.path.to.field",
        "message": "Human-readable explanation",
        "remediation": "What the LLM Core should change"
      }
    ],
    "canonicalized_blueprint": { ... },
    "ready_for_deploy_agent": true
  }
}
```

`ready_for_deploy_agent` is `true` only when `status == "PASS"`.

## Remediation templates (what to tell the LLM Core to fix)

The validator doesn't fix — it reports. Below are the exact remediation
strings to attach to each common failure so the LLM can patch the
Blueprint and re-submit:

| Code | Remediation hint to LLM |
|---|---|
| `STACK_EMPTY` | "Re-run stack-detector with the repo URL the user provided. If the user didn't provide a URL, ask via `clarify` tool." |
| `AUTO_DEPLOY_UNCONFIRMED` | "Set `requires_user_confirmation_for_auto_deploy: true` and surface the user-confirmation step in `chat_response`." |
| `INCONSISTENT_ARCH` | "The detected stack ${stack} cannot run as pure serverless for ${reason}. Switch `recommendation.architecture` to `container`, OR keep `serverless` and add the corresponding risk note." |
| `MISSING_REGION` | "Set `recommendation.region` to the closest region for `${user_requirement.target_region}` users in the `primary_provider`'s region list." |
| `COMPONENT_SUM_MISMATCH` | "Recompute `cost_estimation.total_monthly_estimate` = compute + storage + egress + ip + database + build + other." |
| `TOO_FEW_PROVIDERS` | "Add providers from `cloud-provider-matrix` that match the stack. Need ≥ 5 for MVP." |
| `MISSING_HEALTHCHECK` | "Add a `/health` endpoint note to `deployment_config_refs` description or chat_response." |
| `NO_FALLBACK` | "Provider ${X} doesn't support stack ${Y}. Remove from `provider_comparison`." |

## Example: passing validation

Input Blueprint → output:

```json
{
  "validation_result": {
    "status": "PASS",
    "blueprint_id": "bp_2026_07_07_a1b2c3",
    "checks_run": 24,
    "checks_passed": 24,
    "findings": [
      { "severity": "INFO", "code": "OK", "field": "*", "message": "All checks passed" }
    ],
    "canonicalized_blueprint": { /* same as input, with defaults filled */ },
    "ready_for_deploy_agent": true
  }
}
```

## Example: failing validation

Input Blueprint (serverless + Go + no risk note) → output:

```json
{
  "validation_result": {
    "status": "FAIL",
    "blueprint_id": "bp_2026_07_07_a1b2c3",
    "checks_run": 24,
    "checks_passed": 21,
    "findings": [
      {
        "severity": "FATAL",
        "code": "INCONSISTENT_ARCH",
        "field": "recommendation.architecture",
        "message": "Detected stack 'golang' is a long-running binary; serverless imposes 15-min hard limit (AWS Lambda) or request-size limits (CF Workers).",
        "remediation": "Switch architecture to 'container' (Fly.io/Railway/Render), OR keep 'serverless' AND add risk_notes entry: 'Go serverless functions have 15-minute hard timeout on Lambda, 10ms CPU limit on Cloudflare Workers free plan'."
      },
      {
        "severity": "WARN",
        "code": "COMPONENT_SUM_MISMATCH",
        "field": "cost_estimation.total_monthly_estimate",
        "message": "Components sum to $4.50 but total is $3.00 — discrepancy of $1.50.",
        "remediation": "Recompute total = compute + storage + egress + ip + database + build + other = $X."
      }
    ],
    "ready_for_deploy_agent": false
  }
}
```

## Common Pitfalls

1. **Treating the schema as advisory.** It is the contract. A Blueprint
   missing `detected_stack` cannot be passed to the Deploy Agent, full
   stop.

2. **Auto-patching instead of rejecting.** The validator's job is to
   REPORT. It must not silently fill in defaults for missing fields,
   except for the three documented default-fill cases
   (`architecture_pattern: "stateless"` when truly stateless,
   `requires_user_confirmation_for_auto_deploy: true` always,
   `risk_notes: []` empty is fine for low-risk).

3. **Letting the LLM "vibe-check" the validation.** The validator
   returns a deterministic `PASS`/`FAIL`. If the LLM Core keeps
   producing FAILs on the same field, the bug is in the LLM Core
   instructions, not the validator. Surface the failure rate to
   the user.

4. **Confusing `risk_notes` with warnings to the user.** `risk_notes`
   is part of the Blueprint — the Deploy Agent reads it. Warnings TO
   the user go in `chat_response` (e.g. "Heads up: I see you're using
   Go but I recommended serverless — make sure you understand the
   15-min Lambda limit.").

5. **Letting the LLM invent `provider_comparison` rows.** Each row's
   `price` must come from `finops-cost-estimator`. If a row has
   `price: 0` with no `free_tier_note`, that's a flag — the LLM may
   be hallucinating.

6. **Skipping the region check.** "us-east-1" is a valid AWS region
   string but it's not on Hetzner, DigitalOcean App Platform has
   limited regions, Fly.io's region codes are city slugs. The
   `INCONSISTENT_REGION` check exists for a reason.

7. **Risk-note regex too narrow.** The escape-hatch that lets
   long-running stacks use `serverless` requires the `risk_notes`
   text to contain certain keywords. If the regex only matches
   `timeout|limit|long`, a legitimate note like "ML inference needs
   GPU; serverless platforms have GPU constraints" gets
   rejected because "GPU" isn't in the pattern. **The full pattern
   should be:** `timeout|limit|long|gpu|constraint|stateful`. Add
   new keywords whenever a new stack type wants to opt-in via
   risk-note disclosure.

8. **Mock LLM emits colliding blueprint_ids.** If the mock LLM
   generates IDs with second-precision timestamps (e.g.
   `bp_20260707_102344`), two consecutive runs in the same second
   produce the **same** ID, which the persistence layer treats as
   supersede (not as a new entry) — even if the content is different.
   The mock must use **microsecond precision** plus a
   collision-counter suffix (`-2`, `-3` when `bp_20260707_102344_776073.json`
   already exists). Real LLM IDs have UUID-like randomness so this
   only affects mocks, but the persistence layer should always
   detect collision regardless.

## Verification Checklist

- [ ] All 23 required field paths checked.
- [ ] All three hard rules (2a, 2b, 2c) enforced as FATAL.
- [ ] `provider_comparison.length >= 5` enforced.
- [ ] `requires_user_confirmation_for_auto_deploy` is `true` unless
      explicit user confirmation is logged.
- [ ] `canonicalized_blueprint` returned (defaults filled, types
      normalized) so downstream consumers don't re-parse the original.
- [ ] `ready_for_deploy_agent: true` only on PASS.
- [ ] Validator NEVER throws — every error path returns a structured
      result with the offending field and remediation hint.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

On PASS → the canonicalized Blueprint goes to:
1. The chat response (rendered for the user).
2. Blueprint Persistence (for follow-up sessions).
3. The Deploy Agent (only if the user explicitly says deploy / if
   `requires_user_confirmation_for_auto_deploy` was flipped to `false`
   by a confirmed user message).

On FAIL → the findings list goes back to the LLM Core for a single
re-prompt with the remediation hints. If it fails twice in a row on
the same field, surface the issue to the user via `chat_response`:
"I'm having trouble generating a valid Blueprint for your stack —
here's the issue: ..." with the offending code/message.

The validator itself is stateless. The same input always produces the
same output.

## Retry policy (Q3 = B: LLM retry as a NEW cycle)

When validation FAILS, the validator emits `findings[]` with
`remediation` hints. The LLM Core's behavior is then:

1. **Treat the retry as a NEW cycle**, NOT a re-prompt of the same
   cycle. Per agents.md §5.3: "Iterasi berikutnya memicu siklus baru
   dengan `PreviousBlueprint` sebagai referensi, bukan memanggil LLM
   berkali-kali dalam satu siklus yang sama."

2. **Set `PreviousBlueprint` to the failed Blueprint** (not to a
   previous-success). The `delta` block (per `context-builder` skill)
   should mark `validation_status: "failed"`, not just "from → to"
   field changes.

3. **LLM Core must rebuild the Prompt ComposedContext with the
   findings**. The validator output becomes part of the input to the
   next LLM call. The LLM sees its own previous output + the
   validator's complaint, and produces a new Blueprint.

4. **Cap retries at 2 per cycle** (1 original + 1 retry). After 2
   fails on the same field, escalate to the user (don't burn cycles
   on a confused LLM).

5. **Save the FAILED blueprint to `blueprint-persistence` with
   `status: "draft"`** before the retry. If the LLM/retry crashes, the
   draft is preserved for the user to inspect.

### Cycle counter

The LLM Core should track:

```json
{
  "cycle_count": 1,
  "last_validation_status": "FAIL",
  "last_fail_field": "recommendation.architecture",
  "last_fail_code": "INCONSISTENT_ARCH"
}
```

On the 2nd retry (`cycle_count: 2`), if validation still fails, the
LLM Core emits a `chat_response` like:

> "I'm having trouble picking an architecture for your Go backend.
> The validator says serverless is risky because of Lambda's 15-minute
> timeout. Two options:
> 1. Switch to a container platform (Fly.io / Render / Railway).
> 2. Stay on serverless and accept the constraint.
> Which way do you want to go?"

This is a **user-in-the-loop escalation** — the LLM Core stops
auto-retrying and surfaces the constraint for human judgment.

### Why cap at 2, not 5?

- Each cycle costs an LLM call.
- 3+ cycles on the same failure = the LLM doesn't understand the
  constraint, more calls won't help.
- The user is the only one who can break the tie when "the math says
  one thing, but the LLM keeps picking the other" happens.

## Mesh context (DeployBuddy Intelligence)

This skill is the **gate** in the DeployBuddy Intelligence mesh defined
by `agents.md` §2 and `SOUL.md`. It runs LAST — after the other 4
skills have populated their fields. Related skills (upstream — must
run before this one):

- **`stack-detector`** — populates `repo_context.detected_stack` and
  `repo_context.architecture_pattern`. Rule 2a (`STACK_EMPTY`) routes
  failures back here.
- **`cloud-provider-matrix`** — populates `provider_comparison[]` and
  `recommendation.region`. Rule 2b + §3 region check depend on this.
- **`finops-cost-estimator`** — populates `cost_estimation` components (does **not** fabricate values) and `total_monthly_estimate`. §3 sum-mismatch check depends on this.
- **`iac-config-generator`** — populates `deployment_config_refs[]`.
  §3 fabricated-paths check depends on this.

**Entry point for the mesh:** `stack-detector`. This validator is the
**exit gate** — the Deploy Agent receives the Blueprint only after
PASS.

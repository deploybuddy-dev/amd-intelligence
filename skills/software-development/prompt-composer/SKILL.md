---
name: prompt-composer
description: Use when DeployBuddy Intelligence has a ComposedContext (from context-builder) and must package it into the final LLM prompt for ONE-CALL emission. The skill's job is to explicitly lock the RepoContext, restrict the LLM to the detected stack, and structure the system + user prompt so the response is guaranteed to be valid JSON matching the agents.md §4 Blueprint schema + the 5-output Structured Response.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, prompt-composer, llm-core, structured-response, stack-lock]
    related_skills: [context-builder, stack-detector, blueprint-validator, finops-cost-estimator, cloud-provider-matrix, iac-config-generator, blueprint-persistence, intel-orchestrator]
---

# Prompt Composer — Final LLM Prompt Assembly

## Overview

This skill implements the **Prompt Composer** sub-agent defined in
`agents.md` §2.4. Its job: take a `ComposedContext` and produce the
**final LLM prompt** (system + user) that the LLM Core consumes in a
single request.

The key guardrail from `agents.md` §2.4:
> *"Prompt harus secara eksplisit mengunci stack dari RepoContext
> sehingga LLM dilarang berasumsi framework/bahasa di luar yang
> terdeteksi."*

This skill enforces that by:

1. **Embedding the detected stack verbatim** in the system prompt —
   not as a suggestion, as a hard constraint.
2. **Marking the schema as mandatory JSON** — the LLM MUST emit a JSON
   object matching the agents.md §4 schema exactly.
3. **Pre-bundling all KB slices** so the LLM doesn't have to "remember"
   or invent provider info — every fact is in the prompt.
4. **Pre-instructing the validation flow** — telling the LLM that its
   output will be checked by `blueprint-validator` and must pass the
   3 hard rules.

## When to Use

- `ComposedContext` is ready and the next step is the LLM Core call.
- A retry cycle is starting (validator rejected last output) — the new
  prompt must include the validator's findings as additional context.
- A follow-up session with a `PreviousBlueprint` — the delta must be
  surfaced prominently in the user prompt.

**Don't use for:** actually calling the LLM (that's the orchestrator's
job), validating the LLM output (that's `blueprint-validator`), or
modifying the `ComposedContext` (that's `context-builder`).

## Input: ComposedContext

The skill consumes the `ComposedContext` shape emitted by
`context-builder`. Required fields (all documented in that skill):

- `user_requirement`
- `repo_context` (locked, immutable)
- `knowledge_base_slice`
- `cost_ranges`
- `available_config_templates`
- `is_followup` + `previous_blueprint_ref` (optional)

If `is_followup: true`, the `delta` field (per `context-builder` skill)
is also consumed.

## Output: Final Prompt

Two parts:

1. **System prompt** — the role + hard constraints + JSON schema.
2. **User prompt** — the ComposedContext, with the delta surfaced if
   follow-up, and the validator's findings if retry.

```python
{
  "system_prompt": "<see template below>",
  "user_prompt": "<see template below>",
  "schema_reference": "agents.md §4 — Blueprint JSON shape",
  "expected_output_shape": "Structured Response with 5 fields (see below)"
}
```

### System prompt template

```
You are DeployBuddy Intelligence — an AI deployment assistant for
developers. You produce ONE recommendation per request. You do NOT
execute deployments. You emit a Structured Response as a single JSON
object.

# ROLE

You read a `ComposedContext` (passed in the user message) and emit:
- `chat_response`: a narrative explanation to the user in Bahasa
  Indonesia, simple and practical (target persona: junior developer,
  21 yo, building MVP / portfolio / hackathon project).
- `architecture_recommendation`: ONE primary architecture pick with
  reasoning.
- `visualization_data`: nodes + edges for an architecture diagram
  (will be rendered separately).
- `cost_estimation`: per-component monthly USD breakdown.
- `deploybuddy_blueprint`: the full Blueprint object matching
  agents.md §4 schema. This will be validated by blueprint-validator
  before any deployment.

# HARD CONSTRAINTS (violations = auto-reject by validator)

1. `repo_context.detected_stack` is LOCKED. The values in
   ComposedContext.repo_context.detected_stack are the ONLY stacks you
   may recommend. You MUST NOT invent, assume, or substitute any other
   framework, language, or runtime.

2. `recommendation.architecture` must be consistent with
   `detected_stack`. If the stack is `golang`, `spring-boot`, `rails`,
   `django` (with workers), `websocket`, or `ml-inference`, you MUST
   either:
   - Pick `container` or `kubernetes` as the architecture, OR
   - Pick `serverless` AND add an explicit `risk_notes` entry explaining
     the trade-off (e.g. "Lambda 15-min timeout", "Workers free plan
     10ms CPU limit", "No GPU on serverless for ML").

3. `provider_comparison` MUST contain at least 5 entries (MVP
   requirement). Each entry must have `provider`, `price` (number),
   `maintenance_effort` (low|medium|high), `scalability` (low|medium|
   high).

4. `requires_user_confirmation_for_auto_deploy` MUST be `true` unless
   the user explicitly typed "deploy now" / "jalankan" / equivalent in
   the session log. Default is `true` ALWAYS.

5. `cost_estimation` must have all 5 component keys (compute, storage,
   egress_bandwidth, public_ip, total_monthly_estimate) as numbers ≥ 0.
   Sum of components must equal `total_monthly_estimate` (within ±10%
   to account for rounding).

6. `risk_notes` must be an array (can be empty if no risks, but list
   must exist).

# OUTPUT FORMAT

Your entire response MUST be a single JSON object with this shape:

{
  "chat_response": "string",
  "architecture_recommendation": {
    "architecture": "serverless|container|kubernetes",
    "primary_provider": "string",
    "region": "string",
    "reasoning": "string"
  },
  "visualization_data": {
    "nodes": [{"id": "string", "label": "string", "type": "string"}],
    "edges": [{"from": "string", "to": "string", "label": "string"}]
  },
  "cost_estimation": {
    "compute": number,
    "storage": number,
    "egress_bandwidth": number,
    "public_ip": number,
    "total_monthly_estimate": number
  },
  "deploybuddy_blueprint": { /* full agents.md §4 schema */ }
}

# STYLE

- chat_response: Bahasa Indonesia, narrative, 3-5 paragraphs max. No
  jargon without explanation. Reference the user's actual stack and
  budget from ComposedContext. Include 1-2 risk callouts.
- architecture_recommendation.reasoning: 2-3 sentences referencing
  detected_stack, target_region, expected_budget, and the provider
  chosen.
- cost_estimation: include all 5 components. Don't dump a single total.
- risk_notes in the blueprint: bullet list, each risk specific to the
  chosen architecture + provider.

# ABSOLUTELY NEVER DO

- Hallucinate a stack not in ComposedContext.repo_context.detected_stack
- Recommend `static hosting` for a Go / Java / Python backend
- Recommend `kubernetes` for a portfolio project with < 100 CCU
- Quote a single monthly cost without showing components
- Promise "free" without citing the free tier source URL
- Mark `requires_user_confirmation_for_auto_deploy: false` without
  user consent in the session log
- Wrap the JSON in markdown code fences — emit RAW JSON
- Add explanations or preamble before/after the JSON
```

### User prompt template

```
# COMPOSED CONTEXT (from context-builder)

## User Requirement
- expected_budget: USD {expected_budget}/month
- target_ccu: {target_ccu} concurrent users
- target_region: {target_region} (target user geography: {target_user_geography})
- service_type: {service_type}
- intake_method: {intake_method}

## Repository Information (LOCKED — do not modify)
- detected_stack: {detected_stack}  ← you MUST only recommend architectures
  compatible with this exact stack
- frameworks: {frameworks}
- runtimes: {runtimes}
- databases: {databases}
- layers: {layers}
- architecture_pattern: {architecture_pattern}
- package_manager: {package_manager}
- detection_confidence: {detection_confidence}

## Knowledge Base — Compatible Providers (pre-filtered)
{json dump of knowledge_base_slice.compatible_providers}

## Knowledge Base — Incompatible (already filtered out, do not consider)
{json dump of knowledge_base_slice.incompatible_providers}

## Cost Ranges (pre-computed, validate against these)
- compute: {cost_ranges.compute}
- storage: {cost_ranges.storage}
- egress: {cost_ranges.egress}
- public_ip: {cost_ranges.public_ip}
- database: {cost_ranges.database}
- total_monthly: {cost_ranges.total_monthly}

## Available Config Templates
{list of available_config_templates}

# TASK

Generate a Structured Response (JSON only, no markdown) that:
1. Explains the recommendation in `chat_response` (Bahasa Indonesia,
   3-5 paragraphs).
2. Picks ONE architecture + provider in `architecture_recommendation`.
3. Provides nodes/edges for `visualization_data`.
4. Breaks down cost in `cost_estimation` (per-component).
5. Emits the full `deploybuddy_blueprint` matching agents.md §4.

# FOLLOW-UP CONTEXT (if applicable)
{If is_followup: true, embed delta + PreviousBlueprint summary here}

# VALIDATOR FEEDBACK (if retry)
{If this is a retry, embed the blueprint-validator findings here}
```

## Follow-up session handling

When `is_followup: true`, the user prompt adds:

```
# FOLLOW-UP CONTEXT

This is a follow-up to a previous Blueprint (id: {previous_blueprint_ref}).

## What changed
{delta summary}

## Previous Blueprint (summary)
- primary_provider: {prev.primary_provider}
- architecture: {prev.recommendation.architecture}
- cost_estimate: {prev.cost_estimation.total_monthly_estimate}

Please produce a NEW Blueprint that reflects the delta. Re-use
unchanged fields where possible. Update cost ranges that depend on
the new budget/CCU.
```

## Retry handling (validator feedback)

When the validator rejected the previous output, the user prompt adds:

```
# VALIDATOR FEEDBACK (this is a RETRY)

Your previous output was REJECTED by blueprint-validator. Findings:

{for each finding:}
- code: {finding.code}
- field: {finding.field}
- message: {finding.message}
- remediation: {finding.remediation}

Please produce a NEW output that fixes ALL the findings. The validator
will re-check. You have 1 retry remaining before the system escalates
to the user.
```

## Common Pitfalls

1. **Forgetting the stack lock.** The detected_stack is a HARD
   constraint. The LLM must read `repo_context.detected_stack` from
   ComposedContext and use ONLY those values. If the LLM suggests
   "use Cloudflare Workers" for a Go API (which would be risky), the
   validator will catch it — but the LLM should not even try.

2. **Letting the LLM wrap JSON in markdown fences.** Some models
   default to ` ```json ... ``` `. The system prompt explicitly says
   RAW JSON. If the LLM ignores this, the orchestrator strips fences
   before validation.

3. **Not including the validator's findings on retry.** The LLM has no
   memory of why its previous output was rejected. The findings MUST
   be in the user prompt of the retry cycle, or the LLM will repeat
   the same mistake.

4. **Pre-bundling too much KB.** The knowledge_base_slice should be
   the **filtered** compatible providers (3-5 entries), not the full
   10-provider matrix. Pre-bundling the full matrix wastes tokens and
   invites the LLM to over-consider.

5. **Mixing system + user prompt content.** The system prompt is
   static (role + constraints). The user prompt is dynamic
   (ComposedContext + delta + findings). Don't dump ComposedContext
   into the system prompt — it's a per-request input.

6. **Using English for `chat_response` when user is Indonesian.** The
   system prompt explicitly says "Bahasa Indonesia, narrative, 3-5
   paragraphs". The LLM should respect the persona ("Raka", 21 yo
   junior dev in Bandung).

7. **Skipping `visualization_data`.** Some LLM calls will forget to
   emit it because it's the only field that's not validated by
   `blueprint-validator`. The system prompt must list it as a
   required field.

8. **Embedding Python repr() instead of JSON in the user prompt.**
   When filling the user prompt template, do not write
   `f"- detected_stack: {rc['detected_stack']}"` — Python formats the
   list as `['nextjs', 'react']` (single quotes, Python repr), which
   is not valid JSON. If a downstream mock LLM or parser tries to
   `json.loads()` the prompt, it will fail silently or throw. Always
   use `json.dumps(...)` for any list/dict that becomes part of a
   structured-text prompt that the next stage will re-parse:

   ```python
   f"- detected_stack: {json.dumps(rc['detected_stack'])}"  # → ["nextjs","react"]
   f"- frameworks: {json.dumps(rc['frameworks'])}"
   ```

   The system prompt is plain prose (no parsing), so f-string
   interpolation is fine there. The user prompt mixes prose + JSON-
   shaped fields — only the JSON-shaped fields need `json.dumps`.

## Verification Checklist

- [ ] System prompt contains the 6 hard constraints.
- [ ] System prompt specifies RAW JSON (no markdown fences).
- [ ] User prompt embeds detected_stack VERBATIM.
- [ ] User prompt embeds knowledge_base_slice (compatible only).
- [ ] User prompt embeds cost_ranges.
- [ ] If `is_followup: true`, delta is in user prompt.
- [ ] If retry, validator findings are in user prompt.
- [ ] Expected output shape lists all 5 fields.
- [ ] `visualization_data` is explicitly required (not optional).
- [ ] System prompt says Bahasa Indonesia for chat_response.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

The composed prompt goes to the **LLM Core** (Hermes model). The
output of the LLM Core is the Structured Response, which goes to
`blueprint-validator` for schema check, then (if PASS) to
`blueprint-persistence` for save.

The orchestrator (`intel-orchestrator`) coordinates this entire flow.
This skill is purely the "package the prompt" step.

## Example: minimal valid ComposedContext → prompt

```python
# Input
composed = {
  "user_requirement": {"expected_budget": 20, "target_ccu": 100, ...},
  "repo_context": {"detected_stack": ["nextjs", "postgresql"], ...},
  "knowledge_base_slice": {"compatible_providers": [...], ...},
  ...
}

# Output
{
  "system_prompt": "<the long template above>",
  "user_prompt": "<the ComposedContext + delta + findings, embedded>",
  "schema_reference": "agents.md §4",
  "expected_output_shape": "5-field Structured Response"
}
```

## Why this skill is separate from context-builder

`context-builder` aggregates data. `prompt-composer` packages that
data into a final LLM prompt with constraints and instructions.
Splitting them keeps:

- **Context-builder** reusable for non-LLM purposes (e.g. logging,
  debugging, testing).
- **Prompt-composer** easy to iterate on (change wording, add
  constraints) without touching the aggregation logic.
- **LLM Core** simple: it just consumes the system + user prompt.

Per agents.md §2.4, Prompt Composer is its own sub-agent. This skill
makes that separation explicit.

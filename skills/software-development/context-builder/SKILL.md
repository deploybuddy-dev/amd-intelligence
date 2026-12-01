---
name: context-builder
description: Use when DeployBuddy Intelligence has a locked RepoContext (from stack-detector) and must compose the full input bundle for the LLM Core. Bundles aggregated UserRequirement, relevant KnowledgeBase slices from cloud-provider-matrix, computed cost ranges from finops-cost-estimator, applicable config templates from iac-config-generator, and optionally a PreviousBlueprint for follow-up sessions. This is the SOLE aggregator in the pipeline — no reasoning, no architecture decisions, just data assembly and normalization.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, context-builder, aggregator, prompt-composer]
    related_skills: [stack-detector, cloud-provider-matrix, finops-cost-estimator, iac-config-generator, blueprint-persistence, blueprint-validator]
---

# Context Builder — Pipeline Aggregator

## Overview

This skill implements the **Context Builder** sub-agent defined in
`agents.md` §2.2. It is the **SOLE aggregator** in the Intelligence
pipeline. Its job:

> Take all raw inputs → produce one normalized `ComposedContext` → hand
> to Prompt Composer → LLM Core.

It does **no reasoning** (per agents.md §2.2 guardrail). It does **no
architecture decision** (that's the LLM Core's job, optionally
pre-filtered by `architecture-profiler`). It is a **deterministic
assembly line**: read inputs, normalize shape, deduplicate, return JSON.

If a required input is missing, **the builder does NOT fabricate it**.
It emits an `incomplete` flag and the LLM Core is expected to either
ask the user or use safe defaults marked as such.

## When to Use

- `RepoContext` is locked and the next LLM Core call needs a complete
  `ComposedContext`.
- User changed a requirement (budget, region, CCU) and the cycle
  restarts with a new `UserRequirement`.
- A follow-up session references a `PreviousBlueprint` from
  `blueprint-persistence`.

**Don't use for:** deciding architecture (LLM Core's job), detecting
stack (stack-detector's job), estimating cost in detail
(finops-cost-estimator's job).

## Inputs (consumed, not produced)

| Input | Source | Required? |
|---|---|---|
| `RepoContext` | `stack-detector` | **YES** |
| `UserRequirement` | Smart-default intake (this skill's intake step) | **YES** |
| `KnowledgeBase` slice | `cloud-provider-matrix` filtered by stack compat | **YES** |
| `CostRanges` | `finops-cost-estimator` quick pre-compute | **YES** |
| `ConfigTemplates` | `iac-config-generator` filtered by stack | Optional (LLM can call later) |
| `PreviousBlueprint` | `blueprint-persistence` | Only for follow-up sessions |

The builder does NOT call those skills — it reads their output shapes
and **expects them to be passed in** by the orchestrator. In Hermes
practice, this means: load the other skills, run them, capture their
output, then call this skill to assemble.

## Output schema (ComposedContext)

```json
{
  "composed_context": {
    "context_id": "ctx_2026_07_07_a1b2c3",
    "created_at": "ISO-8601 timestamp",
    "is_followup": false,
    "previous_blueprint_ref": null,
    "user_requirement": {
      "expected_budget": 20,
      "budget_currency": "USD",
      "target_ccu": 100,
      "target_region": "ap-southeast",
      "target_user_geography": "Indonesia",
      "service_type": ["web_frontend", "backend"],
      "traffic_tier": "low|expected|high",
      "intake_method": "smart_defaults|form|conversational"
    },
    "repo_context": {
      "detected_stack": ["nextjs"],
      "frameworks": ["Next.js 14"],
      "runtimes": ["node 22"],
      "databases": ["postgresql"],
      "layers": ["frontend", "backend", "database"],
      "architecture_pattern": "stateless",
      "package_manager": "npm",
      "build_signals": {
        "has_dockerfile": false,
        "has_docker_compose": false,
        "has_ci_workflow": false,
        "has_buildpacks_compatible": true
      },
      "detection_confidence": "high"
    },
    "knowledge_base_slice": {
      "compatible_providers": [
        {
          "provider": "Vercel",
          "stack_compatible": true,
          "free_tier": true,
          "monthly_price_low": 0,
          "monthly_price_expected": 20,
          "monthly_price_high": 60,
          "regions_in_target_geo": ["sin1"],
          "maintenance_effort": "low",
          "scalability": "high"
        }
      ],
      "incompatible_providers": [
        { "provider": "Hetzner Cloud", "reason": "no managed Next.js; user would need to manage reverse proxy, TLS, process supervision" }
      ],
      "hidden_costs_relevant": [
        "egress_bandwidth",
        "build_minutes",
        "image_optimization"
      ]
    },
    "cost_ranges": {
      "compute": { "low": 0, "expected": 20, "high": 60 },
      "storage": { "low": 0, "expected": 0, "high": 5 },
      "egress": { "low": 0, "expected": 5, "high": 30 },
      "public_ip": { "low": 0, "expected": 0, "high": 0 },
      "database": { "low": 0, "expected": 19, "high": 50 },
      "total_monthly": { "low": 0, "expected": 44, "high": 145 }
    },
    "available_config_templates": [
      "Dockerfile.nextjs-standalone",
      "docker-compose.nextjs-postgres",
      "github-actions.deploy-vercel",
      "buildpack.nextjs-auto"
    ],
    "incomplete": false,
    "missing_info_for": []
  }
}
```

## Intake: smart defaults (Q5 = C)

The builder runs an **intake step** before assembling. It does NOT ask
the LLM to do this — it provides the schema and the LLM uses it during
the conversation.

### Smart-defaults logic

For each required field in `UserRequirement`, the builder suggests a
default the LLM can use IF the user hasn't specified:

| Field | Smart default | Why |
|---|---|---|
| `expected_budget` | 20 | Median hobby/MVP spend on Vercel/Render |
| `target_ccu` | 100 | Typical "first launch" traffic |
| `target_region` | inferred from `target_user_geography`; default `ap-southeast` for Indonesia | Match users, not developer |
| `target_user_geography` | ask user (cannot infer) | Critical for region choice |
| `service_type` | inferred from `repo_context.layers` | `layers: ["frontend","backend"]` → `service_type: ["web_frontend", "backend"]` |
| `traffic_tier` | "expected" (= `target_ccu`) | Use `low` if `ccu < 50`, `high` if `ccu > 500` |

The LLM presents defaults as: "Based on your project, I'm assuming
budget $20/mo, 100 concurrent users, Singapore region. Override any
of these?" The user can change one or all.

### Explicit form (Q5 = B) — alternate intake

If the user prefers a form, the builder emits a `form_schema` block
the chat UI can render:

```json
{
  "form_schema": {
    "title": "Tell us about your deployment",
    "fields": [
      { "key": "expected_budget", "type": "number", "label": "Monthly budget (USD)", "default": 20, "min": 0 },
      { "key": "target_ccu", "type": "number", "label": "Expected concurrent users", "default": 100, "min": 1 },
      { "key": "target_region", "type": "select", "label": "Target user region", "options": ["ap-southeast","us-east","us-west","eu-west","ap-northeast"], "default": "ap-southeast" }
    ]
  }
}
```

The LLM picks ONE of these intake methods per session and uses it
consistently. Don't mix in the same cycle.

### Conversational (Q5 = A) — alternate intake

If the user wants pure conversation, the LLM asks one question at a
time in this order:

1. "Where's most of your target users?" (geography)
2. "How many concurrent users at launch?" (CCU)
3. "What's your monthly budget?" (USD)
4. "Is this a portfolio/demo, MVP, or production?" (sets traffic tier)

## Architecture Profiler (Q2 = C) — sub-step inside the builder

The builder hosts the **logic pre-filter** of the hybrid profiler. The
LLM still picks 1 from 3, but the builder pre-computes 3 candidates.

### Pre-filter algorithm (deterministic, no LLM)

```
Input:  RepoContext.detected_stack, UserRequirement.expected_budget
        UserRequirement.target_ccu
Output: top-3 candidate providers with reason tags

Step 1: filter provider list by stack compatibility
        (uses cloud-provider-matrix's compat table)
Step 2: filter by free_tier_available (only if budget < $10)
Step 3: filter by region availability (target_region in provider's region list)
Step 4: rank by: cheapest expected_monthly_price first
Step 5: take top 3
```

### Why exactly 3 (not 5, not 1)?

- **3** gives LLM real choice (not "pick the only one") without
  overwhelming reasoning (5+ → LLM starts to hedge).
- The other 2+ providers still appear in the final Blueprint's
  `provider_comparison` block, so the MVP requirement (≥5 providers)
  is met by the LLM, not the pre-filter.

### Edge cases the pre-filter must handle

- **No provider passes all filters** (e.g. obscure stack + tiny
  budget + rare region) → emit `incomplete: true`,
  `missing_info_for: ["no_compatible_provider_in_region_at_budget"]`
  and let LLM surface this to the user as "I need to relax one of
  these constraints."
- **All providers pass** (easy case, common for Next.js) → take top
  3 by price, no issue.
- **Only 1 provider passes** (e.g. Spring Boot + free tier + rare
  region) → still emit top 3, but the other 2 are "stretch" candidates
  with `stretch: true` flag. LLM can pick the only-viable one
  confidently.

## PreviousBlueprint handling (follow-up sessions)

When `is_followup: true`, the builder includes the previous Blueprint
under `previous_blueprint_ref` and adds a `delta` field showing what
changed:

```json
{
  "is_followup": true,
  "previous_blueprint_ref": "bp_2026_07_06_xxxx",
  "delta": {
    "user_requirement": {
      "expected_budget": { "from": 20, "to": 50 },
      "target_ccu": { "from": 100, "to": 500 }
    },
    "repo_context": {
      "unchanged": true
    },
    "rationale": "User increased budget and CCU; expect LLM to re-recommend with higher tier or different provider."
  }
}
```

The LLM uses this to **narrow its reasoning**: "Last time I picked X
because budget was $20; now budget is $50, should I stay or upgrade?"

## Common Pitfalls

1. **Reasoning in the builder.** The builder MUST NOT pick a provider.
   If you find yourself writing "this user needs Vercel because…",
   that's the LLM's job, not the builder's. The builder only filters
   and ranks.

2. **Re-inferring the stack.** The builder trusts `RepoContext` as
   immutable. If it looks "wrong" (e.g. Next.js detected but user
   says "actually it's Remix"), the builder returns `incomplete:
   true` with `missing_info_for: ["stack_mismatch"]` and the LLM Core
   re-runs `stack-detector`.

3. **Does not fabricate free tier info.** All `free_tier` / `monthly_price_*`
   values come from `cloud-provider-matrix` reference. If a provider
   isn't in the matrix, it's `unknown` and the LLM is told to cite
   the source URL.

4. **Mixing intake methods mid-session.** If the LLM started with
   smart-defaults, stick with it for the whole session. Switching
   confuses the user.

5. **Stale `PreviousBlueprint`.** If the previous Blueprint is >7 days
   old, flag it: `delta: { stale: true, age_days: 14 }`. The LLM
   should re-verify pricing (which changes).

## Verification Checklist

- [ ] `context_id` is unique (use timestamp + 4-char random suffix).
- [ ] `user_requirement` has all 5 required fields, even if defaulted.
- [ ] `repo_context` is passed through unchanged (immutability check).
- [ ] `knowledge_base_slice.compatible_providers` has 1–3 entries
      (NOT zero — if zero, set `incomplete: true`).
- [ ] `cost_ranges` totals are sums of the 5 components (within ±5%).
- [ ] `is_followup` and `previous_blueprint_ref` are consistent (both
      true together, or both absent).
- [ ] `incomplete: true` cases ALWAYS have a `missing_info_for` list.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

The `ComposedContext` goes to the **Prompt Composer** (next sub-agent)
which packages it into the actual LLM prompt. The builder's job is done
once the JSON is emitted. Do NOT proceed to architecture
recommendation from here.

For follow-up sessions, the builder first reads the PreviousBlueprint
from `blueprint-persistence` (read-only), includes the `delta`, and
emits the same `ComposedContext` shape.

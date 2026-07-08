---
name: intel-orchestrator
description: Use when DeployBuddy Intelligence must run the FULL end-to-end flow for a user's deployment request in the correct order. Coordinates stack-detector → context-builder → prompt-composer → LLM Core → blueprint-validator → blueprint-persistence. This is the meta-skill that turns the 9 individual Intel skills into ONE demo-ready command. Also handles retry cycles, follow-up sessions, and Deploy Agent handoff.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, orchestrator, intel-flow, end-to-end, demo]
    related_skills: [stack-detector, context-builder, prompt-composer, blueprint-validator, blueprint-persistence, finops-cost-estimator, cloud-provider-matrix, iac-config-generator, deploybuddy-intel-audit]
---

# Intel Orchestrator — End-to-End DeployBuddy Intelligence Flow

## Overview

This skill is the **orchestrator** that runs the **full DeployBuddy
Intelligence flow** in the correct order. It coordinates the 9
individual Intel skills:

1. `stack-detector` (Repository Analyzer, §2.1)
2. `context-builder` (Context Builder, §2.2)
3. `prompt-composer` (Prompt Composer, §2.4)
4. `cloud-provider-matrix` (Knowledge Base / RAG, §2.2 input)
5. `finops-cost-estimator` (FinOps, §2.6)
6. `iac-config-generator` (IaC, §2.7)
7. `blueprint-validator` (Blueprint Parser, §3)
8. `blueprint-persistence` (Persistence, §2.8)
9. (Implicit) `architecture-diagram` (visualization_data render)

The flow is:
```
user_input (repo URL + user requirement)
   → stack-detector (RepoContext)
   → context-builder (ComposedContext, with KB slice + cost ranges)
   → prompt-composer (final LLM prompt)
   → LLM Core (Structured Response with 5 fields)
   → blueprint-validator (schema + 3 hard rules check)
   → [if FAIL] retry as new cycle (cap 1 retry)
   → [if PASS] blueprint-persistence (save to ~/.deploybuddy/blueprints/)
   → return Blueprint to user
```

The orchestrator **does not** perform any of these steps itself — it
**calls the other skills** in order and passes the output of one to
the input of the next. It is the **conductor**, not a player.

## When to Use

- User gives a deployment request (repo URL + target CCU + budget +
  region) and wants the full flow to run.
- Demo / hackathon scenario: "show me Intel in action with one
  command."
- After a patch to any Intel skill — re-run the orchestrator to verify
  end-to-end still works.

**Don't use for:** running individual skills (call them directly),
running the Deploy Agent (different scope), or running the audit
(use `deploybuddy-intel-audit`).

## The flow, step by step

### Step 1: User intake (smart defaults, per Q5=C)

Accept inputs in any of these forms:

| Form | Example |
|---|---|
| Natural language | "Deploy my Next.js portfolio for Indonesian users, budget $20/mo" |
| URL only | "https://github.com/me/my-app" → ask for budget/CCU/region |
| Full structured | `{"repo_url": "...", "expected_budget": 20, "target_ccu": 100, "target_region": "ap-southeast", "service_type": ["web_frontend"]}` |
| Follow-up | "load my last blueprint" + new budget |

Apply smart defaults per `context-builder` skill (Q5=C). If a field is
missing, suggest a default and confirm with the user.

### Step 2: stack-detector

```
Input:  repo_url (or local path) + user_requirement
Call:   stack-detector skill
Output: RepoContext (locked, immutable)
        - detected_stack: ["nextjs", "postgresql"]
        - layers: ["frontend", "backend", "database"]
        - architecture_pattern: "stateless"
        - detection_confidence: "high"
        - incomplete: false
```

If `incomplete: true` → STOP. Ask the user for clarification (per
`stack-detector` guardrail).

### Step 3: context-builder

```
Input:  RepoContext + UserRequirement + KB slice request + cost ranges request
Call:   context-builder skill (which internally calls cloud-provider-matrix
        and finops-cost-estimator to get KB slice + cost ranges)
Output: ComposedContext
        - user_requirement
        - repo_context (passthrough)
        - knowledge_base_slice (compatible_providers: 3-5, ranked)
        - cost_ranges (5 components × 3 traffic tiers)
        - available_config_templates
        - is_followup + previous_blueprint_ref (if follow-up)
```

### Step 4: prompt-composer

```
Input:  ComposedContext
Call:   prompt-composer skill
Output: { system_prompt, user_prompt, schema_reference, expected_output_shape }
```

### Step 5: LLM Core (Hermes model)

```
Input:  system_prompt + user_prompt
Call:   Hermes LLM Core (the model itself — not a skill)
Output: Structured Response (raw JSON, 5 fields)
        {
          "chat_response": "...",
          "architecture_recommendation": {...},
          "visualization_data": {...},
          "cost_estimation": {...},
          "deploybuddy_blueprint": {...}
        }
```

This is the **single LLM call per cycle** per agents.md §1.

### Step 6: blueprint-validator

```
Input:  Structured Response.deploybuddy_blueprint
Call:   blueprint-validator skill
Output: validation_result
        - status: PASS | FAIL
        - findings: [{severity, code, field, message, remediation}, ...]
        - canonicalized_blueprint (if PASS)
        - ready_for_deploy_agent: true | false
```

If `status: FAIL`:

- Check cycle_count (per `blueprint-validator` retry policy).
- If `cycle_count < 2`: re-run from Step 3 (rebuild ComposedContext
  with validator findings embedded) → Step 4 → Step 5 → Step 6.
- If `cycle_count == 2` (2 fails on the same field): escalate to user
  with chat_response explaining the constraint + 2 options to break
  the tie.

### Step 7: blueprint-persistence

```
Input:  canonicalized_blueprint (from validator)
Call:   blueprint-persistence skill
Output: { save_status: "ok", blueprint_id: "bp_YYYYMMDD_xxxx" }
```

The Blueprint is saved to `~/.deploybuddy/blueprints/<id>.json` and
indexed in `index.json`.

### Step 8: Return to user

```
Return to user:
  - chat_response (narrative in Bahasa Indonesia)
  - architecture_recommendation summary
  - cost_estimation (itemized)
  - blueprint_id (so user can re-load in follow-up)
  - visualization_data (rendered via architecture-diagram if HTML/UI
    supports it)
  - risk_notes (the bullet list from the Blueprint)
```

The Deploy Agent handoff is **NOT** done by this orchestrator. Per
agents.md §3, the Blueprint is ready (in `~/.deploybuddy/blueprints/`
with `ready_for_deploy_agent: true`) for the Deploy Agent to pick up.
The handoff is a **separate flow** — the user (or the chat UI) decides
when to invoke the Deploy Agent.

## Retry policy (Q3=B)

Per `blueprint-validator` retry section + agents.md §5.3, retry is
treated as a **NEW cycle** (not a re-prompt of the same cycle).

```
cycle_count = 1   # original cycle
                ↓ validator FAIL
                ↓ save FAILED blueprint to persistence as "draft"
                ↓ embed findings in new ComposedContext
cycle_count = 2   # retry cycle
                ↓ LLM emits new output
                ↓ validator PASS or FAIL
                ↓ if FAIL again: escalate to user, do NOT retry more
```

**Cap: 2 cycles total (1 original + 1 retry).** After that, escalate.

## Follow-up session handling

When the user says "load my last blueprint" or starts a new session
referencing a previous Blueprint:

1. Call `blueprint-persistence.load_latest()`.
2. Pass the loaded Blueprint as `previous_blueprint_ref` to
   `context-builder` (sets `is_followup: true`).
3. The `delta` block is computed by `context-builder`.
4. The LLM Core uses the delta + previous Blueprint to produce a
   refined new Blueprint.

## Demo command (hackathon-friendly)

For demo, the orchestrator can be invoked with a single natural
language request:

```
User: "Deploy https://github.com/vercel/next-learn for 100 Indonesian
      users, budget $20/month, region Southeast Asia"

Orchestrator:
  1. clone repo (stack-detector Step 0)
  2. detect stack (stack-detector main) → RepoContext
  3. assemble context (context-builder) → ComposedContext
  4. compose prompt (prompt-composer) → final LLM prompt
  5. call LLM → Structured Response
  6. validate (blueprint-validator) → PASS
  7. save (blueprint-persistence) → bp_2026_07_07_xxxx
  8. return to user → chat_response + summary + blueprint_id
```

The user gets a complete deployment plan in **one turn**, in
**Bahasa Indonesia**, with itemized cost and a Blueprint saved for
follow-up.

## Source-doc discovery protocol (read before declaring scope done)

**Critical lesson learned the hard way:** when this orchestrator is the entry point of a sub-team (e.g. DeployBuddy Intel vs DeployBuddy Deploy Agent), the relevant doc corpus is *not* just the agent contract (`agents.md` / `AGENTS.md` / `system_design.md`). There is usually also a **product requirement document (PRD / spec / RFC)** that describes what the *user* expects to be able to do.

**Discipline before claiming "done":**

1. List every doc in the project root or `docs/` directory.
2. For each doc, identify whether it is an **agent contract** (describes internal sub-system boundaries, e.g. "Intelligence produces a Blueprint") or a **user contract** (describes what a user can do, e.g. "User can ask for auto-deploy and the system deploys").
3. For every user-flow verb in the PRD (deploy, execute, run, send, push, help, send-message), check whether any sub-team in the agent contract owns that flow.
4. If a PRD flow is not owned by any sub-team, **that is hidden scope**. Either it is a gap (raise it) or another sub-team owns it (state that explicitly so the user knows where the work lives).

The single biggest risk: declaring "Intel is done" based on coverage of agents.md §2, when the PRD P5 Flow B describes auto-deploy behavior that the agents.md splits into a separate Deploy Agent team. Both can be true at the same time. Reading only the agent contract produces false confidence. Always read the PRD too.

## Auto-deploy integration (PRD P5 Flow B)

When the user confirms auto-deploy (or the orchestrator receives `--auto-deploy`), the flow extends past Step 7:

```
Step 7: blueprint-persistence → bp_*.json saved
Step 8: deployment-executor  → spec_*.json saved (executable spec)
         - auth.env_var (token name reference, NEVER the value)
         - request.{method,url,headers,body}  (HTTP API)
         - cli.command                         (terminal command)
         - python_sdk.code                     (SDK snippet)
         - health_check, rollback, env_vars
Step 9: deployer-blueprint-shaper → deploy_request_*.json saved
                                  → POST DEPLOYER_URL/api/deployments
Step 10: return Deployer response to user as chat_response (Bahasa Indonesia)
```

`executable_now: false` is a hard gate. The orchestrator sets it
`false`; only the user's explicit "deploy now" message (or a
Deploy Agent consuming the spec) flips it to `true`. The orchestrator
itself never executes. Per agents.md §3 and SOUL.md §4e, Intel
generates the executable spec; the Deploy Agent (or the user, with
a secrets manager like Vault/KMS) injects the actual token and
runs the call.

The full cross-mesh bridge protocol (provider alignment, error
cascades, file layout, deferred items) is documented in
`references/intel-deployer-bridge.md`.

`executable_now: false` is a hard gate. The orchestrator sets it
`false`; only the user's explicit "deploy now" message (or a
Deploy Agent consuming the spec) flips it to `true`. The orchestrator
itself never executes. Per agents.md §3 and SOUL.md §4e, Intel
generates the executable spec; the Deploy Agent (or the user, with
a secrets manager like Vault/KMS) injects the actual token and
runs the call.

## Common Pitfalls

1. **Re-cloning the repo on retry.** Don't. Once the repo is cloned
   to a temp dir in Step 2, the RepoContext is captured. Retry cycles
   re-use the RepoContext, not re-clone.

2. **Re-running stack-detector on retry.** Don't. The RepoContext is
   immutable (per agents.md §5.2). Retry cycles re-use it.

3. **Letting the LLM emit markdown-wrapped JSON.** Even with the
   explicit "RAW JSON" instruction in the system prompt, some models
   default to ` ```json ... ``` `. The orchestrator should strip
   fences if present, then parse.

4. **Skipping validator on retry.** The orchestrator must validate
   EVERY LLM output, including retries. Skipping validation = risk of
   passing an invalid Blueprint to Deploy Agent.

5. **Saving a FAILED Blueprint as "final".** FAILED Blueprints go to
   persistence as `status: "draft"`, not `"final"`. Only PASS results
   become `"final"`.

6. **Letting the LLM call modify RepoContext.** Per agents.md §5.2,
   the RepoContext is immutable. If the LLM tries to change
   `detected_stack` in its output, the orchestrator must reject that
   field and re-emit the original.

7. **Auto-deploying after a PASS without re-checking the user
   confirm gate.** The orchestrator's job ends at "Blueprint + spec
   saved, ready for handoff". Even when `--auto-deploy` is passed,
   the spec is emitted with `executable_now: false`. Only the
   user (or Deploy Agent) flips it to `true`. Per SOUL.md §4e and
   agents.md §3, Intel never executes deployment.

8. **Assuming `gh` or `git` is in PATH.** Before invoking either, the
   acquisition step must check with `shutil.which("gh")` and
   `shutil.which("git")` and fail fast with a clear error if both
   are missing. The flow must work in minimal CI containers, fresh
   machines, and the local dev box. Fallback chain: `gh` → `git` →
   local path → error. Never assume any one is present.

9. **Embedding Python lists in f-string prompts.** When formatting
   the ComposedContext into the user prompt, never rely on Python's
   default `repr()` for lists/dicts that the next stage will re-parse
   as JSON. `f"{rc['detected_stack']}"` produces `['nextjs','react']`
   (single quotes) which is **not** valid JSON. Always use
   `json.dumps(...)` for any value that another component (mock LLM,
   regex parser, real LLM) will re-parse:
   `f"{json.dumps(...)}"` → `["nextjs","react"]` (valid). This bites
   hardest in mock-LLM paths where a regex tries to re-extract the
   stack from the prompt text and silently fails.

10. **Mock LLM produces duplicate IDs in same-second runs.** When
    the mock LLM uses `prefix + datetime.now().strftime("%Y%m%d_%H%M%S")`
    as the ID, two consecutive orchestrator runs in the same second
    produce the same `blueprint_id` and the persistence index
    corrupts the supersede chain. Add microsecond precision or a
    short random suffix (`-{:04x}`.format(random.randint(0, 0xFFFF))).
    Validate in the persistence smoke test: two consecutive saves
    within one second must produce two distinct IDs.

11. **Skipping smart defaults in `context-builder`.** If a user
    provides only `--budget` and no other fields, the
    `build_composed_context` function MUST apply smart defaults
    (`target_ccu=100`, `target_region=ap-southeast`, `intake_method=smart_defaults`,
    etc.). Without these defaults, the LLM context is sparse and
    produces low-quality recommendations. A test that verifies
    smart-defaults application is **P1**, not P2.

12. **Treating "lanjut" / "next" / "continue" as a direction.** The
    user often types "lanjut" without specifying which tier or which
    direction to continue. Don't auto-advance through your own
    planned tier list — **stop and ask for the next concrete goal**.
    Maintain a current-tier counter and surface what comes next in a
    numbered list (A, B, C, ...) for the user to pick from.

13. **Using letter labels (A-G) without explanation.** When you
    offer 7 options as "Opsi A: ..., Opsi B: ..., ...", the user
    may not realize A-G are just labels for choices. Always preface
    a list-of-options with a one-line sentence: "**7 opsi (A-G,
    label only, bukan error):**" or similar. User was confused once
    by the labels themselves, not the content.

14. **Pushing to `main` without confirmation.** When the user says
    "jangan push ke main, buat branch baru" or "biarkan main pakai
    commit yang kemarin", **default to a new branch and surface
    the choice before pushing**. The standard pattern is:
    - Create a new branch at the current commit (e.g. `tier-N-staging`)
    - Force-push `main` back to its prior state if you've already
      moved it
    - Push the new branch
    - Surface the state of both branches for user verification
    Then the user can open a PR if they want to merge.

15. **Embedding home-dir paths in subprocess without env override.**
    On Windows, child processes started by `subprocess.run` may not
    inherit `HOME` (only `USERPROFILE`). If the child uses
    `Path.home()`, it can fail with `RuntimeError: Could not
    determine home directory`. Always pass
    `env={**os.environ, "HOME": str(Path.home()), "USERPROFILE": str(Path.home())}`
    when running Python subprocesses that need filesystem access.

## Verification Checklist

- [ ] All 8 steps complete in correct order.
- [ ] `cycle_count` is tracked and capped at 2.
- [ ] Each step's output is the next step's input (no skips).
- [ ] FAILED Blueprints saved as `draft`, PASS as `final`.
- [ ] visualization_data is in the LLM response (even if not
      validated).
- [ ] chat_response is in Bahasa Indonesia.
- [ ] `requires_user_confirmation_for_auto_deploy` is `true` unless
      user explicitly typed deploy-now.
- [ ] The orchestrator does NOT call Deploy Agent — that is a
      separate handoff.
- [ ] If user explicitly requested a non-main branch, the orchestrator
      surfaces branch state before any push.
- [ ] Smart defaults applied when user input is minimal (single
      `--budget` only).
- [ ] Intent routing: chat mode does not require `--repo` or `--local`.

## Hand-off

The orchestrator's final output is the saved `blueprint_id` + the
`chat_response` + the cost summary. The user sees the response in
chat. The Blueprint is on disk for follow-up.

If the user later says "deploy this", that's a **separate flow** that
the Deploy Agent handles. Intel's job is done.

## Why a separate orchestrator skill

The 9 Intel skills are **stateless, single-responsibility** modules.
The orchestrator is the **stateful coordinator** that:

- Tracks `cycle_count`.
- Maintains the session's `composed_context` history.
- Decides when to retry vs escalate.
- Saves the right artifacts at the right time.

Splitting orchestrator from skills means:

- Each skill can be **unit-tested** in isolation (skill test = no
  orchestrator needed).
- The orchestrator can be **replaced** (e.g. with a different LLM
  client, or a different retry policy) without touching the skills.
- **Debugging** is easier: the orchestrator logs which step failed,
  so you know whether stack-detector or blueprint-validator is the
  culprit.

## Intent routing (chat vs deploy mode)

The orchestrator's `--mode` flag controls whether the user's input
triggers the full Blueprint flow or just a chat response:

| Mode | Behavior | When to use |
|---|---|---|
| `auto` (default) | Classify user intent via `intent_classifier`. Deploy keywords → full flow. Chat keywords → chat mode. | General use |
| `deploy` | Force full Blueprint flow (regardless of prompt content) | User explicitly says "deploy this" but prompt is ambiguous |
| `chat` | Force chat-only response, no Blueprint generated. Bypass `--repo`/`--local` requirement. | General questions, exploration, no actual deploy intent |

The `intent_classifier.py` script (in `scripts/`) implements:

1. **Rule-based** — keyword match against `DEPLOY_KEYWORDS` (e.g.
   "deploy", "jalankan", "generate blueprint", "rancang deployment")
   and `CHAT_KEYWORDS` (e.g. "what is", "apa itu", "compare",
   "bandingkan", "?"). 8/8 deploy prompts + 8/9 chat prompts
   correctly classified in test.
2. **LLM-based** (optional) — falls back to Groq with a one-shot
   classification prompt if rule-based is uncertain. Used when
   `is_groq_available()` and the rule-based classifier returns
   `"unknown"`.

The chat-mode handler:
- Uses a friendly mock response in Bahasa Indonesia (no Blueprint).
- If Groq is available, calls LLM with a chat-tuned system prompt
  (different from the deploy-mode one — chat is conversational,
  deploy is JSON-strict).
- Surfaces a footer with the deploy command so the user knows how
  to switch to deploy mode.

## LLM backend (mock vs Groq)

The orchestrator's LLM call supports two backends:

| Backend | When | How |
|---|---|---|
| **Mock** (default) | `--no-mock` not set, OR `GROQ_API_KEY` not in env | `run_intel_flow._mock_llm_response(prompt)` — deterministic rule-based output |
| **Groq** | `--no-mock` AND `GROQ_API_KEY` in env | `run_intel_flow._groq_llm_response(prompt)` → calls `groq-llm-client` skill |

The Groq path:
1. Adds `groq-llm-client/scripts/` to `sys.path` dynamically.
2. Calls `groq_client.groq_chat_completion(system_prompt, user_prompt)`.
3. Parses response with `groq_client.parse_blueprint_response(raw)` —
   handles markdown fences, prose, missing fields.
4. Maps Groq exceptions to structured errors:
   - `GroqAuthError` (401/403) → log + fallback to mock
   - `GroqRateLimitError` (429) → log + fallback to mock
   - `GroqServerError` (5xx) → log + fallback to mock
   - `LLMResponseParseError` → log + fallback to mock
5. **Always falls back to mock on any error** — so a bad Groq key
   doesn't break the demo.

The mock path:
- Deterministic (same input → same output).
- Stack-aware: long-running stacks → container, otherwise serverless.
- No network calls (works offline, in CI, on a fresh machine).
- Heuristic for provider pick based on stack + budget.

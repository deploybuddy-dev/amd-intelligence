---
name: deploybuddy-intel-audit
description: Use when DeployBuddy Intelligence skill set needs a deterministic quality audit. Runs 6 checks (frontmatter, cross-ref, anti-hallucination, SOUL.md §4e compliance, schema consistency vs agents.md §4, description quality) plus an end-to-end smoke test. Returns PASS/FAIL per skill with auto-fix hints for common issues like YAML colon collisions in description.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, audit, validation, smoke-test, quality-gate]
    related_skills: [hermes-agent-skill-authoring, stack-detector, context-builder, blueprint-validator, blueprint-persistence, finops-cost-estimator, iac-config-generator, cloud-provider-matrix]
---

# DeployBuddy Intel Audit — Quality Gate

## Overview

This skill runs the **full audit + smoke test protocol** for the
DeployBuddy Intelligence mesh defined in `agents.md` §2. It is the
**last gate before "Intel is demo-ready"**.

The audit catches the four classes of bugs that have historically
broken DeployBuddy builds in hackathon settings:

1. **Frontmatter rejections** — YAML colon collisions in `description`
   fields, missing `name`, description > 1024 chars.
2. **Cross-reference rot** — `related_skills` pointing at renamed or
   removed skills.
3. **Hidden hallucination risk** — words like "fabricate" / "guess" in
   the wrong direction (e.g. "we may fabricate the stack" instead of
   "don't fabricate").
4. **Schema drift** — Blueprint field added in `agents.md` §4 but not
   referenced in `blueprint-validator`.

Plus an end-to-end **smoke test** that simulates the full pipeline
with a fake Next.js project to catch shape mismatches before a real
repo hits the system.

The Intel mesh currently has 11 skills (8 from `agents.md` §2 plus
3 meta/auxiliary):

| # | Skill | agents.md ref | Purpose |
|---|---|---|---|
| 1 | `stack-detector` | §2.1 | Repository Analyzer — emit locked RepoContext |
| 2 | `context-builder` | §2.2 | Context Builder — aggregate ComposedContext |
| 3 | `prompt-composer` | §2.4 | Prompt Composer — package final LLM prompt |
| 4 | `intel-orchestrator` | (meta) | End-to-end coordinator + retry logic |
| 5 | `deployment-executor` | PRD P5 | Per-provider executable spec (10 providers) |
| 6 | `blueprint-validator` | §3 | Blueprint Parser — schema + 3 hard rules |
| 7 | `blueprint-persistence` | §2.8 | JSON file storage at `~/.deploybuddy/blueprints/` |
| 8 | `deploybuddy-intel-audit` | (meta) | This skill — audit + smoke test |
| 9 | `cloud-provider-matrix` | §2.2 KB | KnowledgeBase / RAG for 10 providers |
| 10 | `finops-cost-estimator` | §2.6 | Per-component cost breakdown |
| 11 | `iac-config-generator` | §2.7 | Dockerfile / compose / CNB / GitHub Actions |

If you add or remove an Intel skill, update the `INTEL` list at the
top of `scripts/audit.py` and the table above.

## When to Use

- After building / patching the 7 Intel skills and before declaring
  "demo-ready".
- Before a hackathon presentation (1 hour before the demo).
- After `agents.md` or `SOUL.md` changes — re-audit to catch drift.
- When a new skill is added to the Intel mesh.

**Don't use for:** validating end-user Blueprints (use
`blueprint-validator` for that), or auditing non-Intel skills
(Deploy Agent, research, etc. — out of scope here).

## The 6 audit phases

### A1: Frontmatter validity (FATAL if any fail)

Run the validator from `hermes-agent-skill-authoring` on every Intel
skill. Hard rules:

- File starts with `---` (byte 0).
- Closes with `\n---\n` before body.
- Parses as YAML.
- `name` and `description` present.
- `description` ≤ 1024 chars.
- `name` ≤ 64 chars, lowercase + hyphens only.

**Common fix:** YAML colon collision in description. A bare colon
followed by space in the value (`Use when X: blah`) makes YAML treat
`blah` as a nested mapping. Fix by rephrasing (`Use when X. Bundles
blah`) or wrapping the value in quotes.

### A2: Cross-reference integrity (FATAL if any related_skill missing)

For every skill, read `metadata.hermes.related_skills` and verify
each name resolves to an existing `SKILL.md` directory in the
profile. Missing references mean the agent will not know the related
skill exists at runtime.

**WARN** (not FATAL) if a `related_skills` entry points outside the
Intel mesh (e.g. `hermes-agent-skill-authoring`) — that's a peer
reference, OK but not loadable in the same cycle.

### A3: Anti-hallucination compliance (FATAL if a skill instructs the LLM to guess)

The Intel mesh is anti-hallucination by design. Grep each skill for
forbidden phrases:

- `assume the (stack|framework|language|runtime)`
- `presume the (stack|framework|language)`
- `make up`
- `invent (a|an|the)`
- `just guess`

These must NOT appear. If they do, the skill is telling the LLM to
hallucinate — FIX IMMEDIATELY.

Words like `fabricate` / `hallucinate` ARE allowed **if** they appear
in a "don't" / "catches" / "no fabricated" context. The audit
script checks the surrounding 30 chars to determine intent.

### A4: SOUL.md §4e compliance — no execution (FATAL if any skill instructs deployment)

SOUL.md §4e: *"Tidak mengeksekusi tindakan deployment nyata."* The
Intel mesh must not run `terraform apply`, `kubectl apply`, `gh repo
create`, `vercel --prod`, etc.

**Allowed:** source acquisition commands (`gh repo clone`, `git
clone`, `tar -xzf`, `rm -rf`) in `stack-detector` — these are
read-only.

**Allowed:** deploy-step **examples** in `iac-config-generator`'s
GitHub Actions template — they are *string content* the user
copies into their workflow, not commands the agent runs.

Each skill should explicitly state its boundary. Phrases to check:

- `(does not|don't|must not|never) execut`
- `(Deploy Agent|out of scope|Intelligence does not)`
- `hand-off`

If a skill has none of these, **WARN** that the boundary is implicit
and should be made explicit.

### A5: Schema consistency vs agents.md §4 (FATAL for blueprint-validator)

Every required field in `agents.md` §4 must be either referenced in
the skill that owns it, or referenced in `blueprint-validator`'s
required-fields table.

`blueprint-validator` is special: it must reference ALL 23 required
paths. If any path is missing, the validator will silently let bad
Blueprints through. This is **FATAL**.

Other skills' ownership map:

- `stack-detector` owns: `detected_stack`, `architecture_pattern`, `layers`
- `context-builder` owns: `context_id` (different from `blueprint_id`!)
- `cloud-provider-matrix` owns: `provider_comparison`, `primary_provider`, `region`
- `finops-cost-estimator` owns: `cost_estimation`, `egress_bandwidth`, `public_ip`, `total_monthly_estimate`, `compute`, `storage`
- `iac-config-generator` owns: `deployment_config_refs`
- `blueprint-persistence` owns: `blueprint_id`, `_envelope`, `status`

### A6: Description quality (FATAL if too long, WARN if too short)

Every description must:

- Start with `Use when`.
- Be between 80 and 1024 chars (sweet spot 300–500).
- Have a clear "when X, this skill Y" trigger pattern.
- Have ≥ 2 comma-separated clauses (info density).
- Reference `DeployBuddy Intelligence` or `agents.md` at least once
  (so the agent knows it's a DeployBuddy skill, not generic).

## Smoke test (end-to-end)

After A1–A6 pass, run the smoke test. The test simulates:

1. **T1: stack-detector** — emit a `RepoContext` for a fake Next.js
   project. Check shape matches the spec.
2. **T2: context-builder** — emit a `ComposedContext`. Check sum of
   cost components ≈ `total_monthly` (within ±$5).
3. **T3: Blueprint schema** — emit a candidate Blueprint. Check all
   23 required paths from agents.md §4 are present.
4. **T4: validator hard rules** — 4 sub-tests:
   - T4a: clean Blueprint → PASS
   - T4b: empty `detected_stack` → REJECT (STACK_EMPTY)
   - T4c: `auto_deploy: false` without user log → REJECT
     (AUTO_DEPLOY_UNCONFIRMED)
   - T4d: `golang` + `serverless` without risk note → REJECT
     (INCONSISTENT_ARCH)
5. **T5: persistence round-trip** — save a Blueprint to
   `~/.deploybuddy-test/blueprints/<id>.json`, write
   `index.json`, reload both, verify identity.
6. **T6: hard rules enforcement** — read
   `blueprint-validator/SKILL.md` and confirm all 3 hard rules from
   agents.md §4 are documented as FATAL.

The test home is `~/.hermes/profiles/<profile>/.deploybuddy-test/` —
created on-demand, **cleaned up at the end of the test** (regardless
of pass/fail) so it never leaks.

## Running the audit

### Method 1: Execute code in chat

```python
# 1. Run A1–A6 via execute_code (the audit script is in
#    this skill's "Audit script" section below).
# 2. Run T1–T6 smoke test.
# 3. Report.
```

### Method 2: Manual run from the skill

This skill **is** the audit protocol. To re-run after edits, copy
the audit script below into an `execute_code` call.

## Audit script (re-runnable)

The full audit + smoke test script lives at
`scripts/audit.py` in this skill. Run it from any Python with PyYAML:

```bash
python ~/.hermes/profiles/amd/skills/software-development/deploybuddy-intel-audit/scripts/audit.py
```

Exit codes: `0` = full pass, `1` = some FATAL fail, `2` = script error.

The script:

- Re-validates all 8 Intel skills across A1–A6.
- Runs the 6-step smoke test (T1–T6) including a real file round-trip
  in a `tempfile.mkdtemp` directory that's auto-cleaned.
- Prints a JSON summary with `ready_for_demo: true|false`.

When this skill was authored (2026-07-07), the inline version
produced 9/9 pass after one fix: a YAML colon collision in
`context-builder`'s description. The script catches the same class
of bug in A1 (YAML parse failure).

A trimmed A1-only snippet is in the **One-Shot Recipes** section
below for ad-hoc checks.

## Output format

After running, return a JSON summary:

```json
{
  "audit_run": {
    "timestamp": "2026-07-07T13:45:00Z",
    "skills_audited": 7,
    "phases_run": 6,
    "smoke_tests_run": 6,
    "passes": 13,
    "fails": 0,
    "warnings": 0,
    "results": {
      "A1_frontmatter": {"passes": 7, "fails": 0},
      "A2_crossref":    {"passes": 7, "fails": 0},
      "A3_antihalluc":  {"passes": 7, "fails": 0},
      "A4_execution":   {"passes": 7, "fails": 0},
      "A5_schema":      {"passes": 7, "fails": 0},
      "A6_description": {"passes": 7, "fails": 0},
      "T1_repo_shape":  "PASS",
      "T2_ctx_shape":   "PASS",
      "T3_bp_schema":   "PASS",
      "T4_validator":   "PASS (4/4 subtests)",
      "T5_persist":     "PASS",
      "T6_hard_rules":  "PASS"
    },
    "fixes_applied": [
      "context-builder: rephrased description to avoid YAML colon collision"
    ],
    "ready_for_demo": true
  }
}
```

`ready_for_demo: true` ONLY if `fails == 0`.

## Common Pitfalls

1. **Running audit in a dirty working tree.** If a skill is being
   patched mid-audit, results are stale. Always commit (or
   `git stash`) before running.

2. **Trusting the audit once and never re-running.** Skill files
   drift. Re-run after every patch, especially before a demo.

3. **Confusing A1 failures with skill logic bugs.** A1 is purely
   frontmatter — a YAML colon collision has nothing to do with the
   skill's behavior. Fix the frontmatter, re-run A1, move on.

4. **Letting `WARNING` findings accumulate.** A `WARN` is "not
   blocking but should be cleaned up." 5+ WARNs on the same skill =
   the skill needs an editorial pass.

5. **Cleaning up the test home manually.** The audit script uses
   `tempfile.mkdtemp` and `shutil.rmtree` to isolate test artifacts;
   it cleans up automatically in a `try/finally`. Don't `cd` into
   the temp dir or edit files there — they vanish on script exit.

6. **Auditing before fixing A1 fails.** A2–A6 may produce
   meaningless results if the YAML doesn't even parse. Fix A1
   first, re-run, then continue.

7. **Putting a colon in the `description` field.** This is the
   single most common A1 failure. A bare colon followed by a space
   (`description: Use when X: blah`) makes YAML treat `blah` as a
   nested mapping, the frontmatter fails to parse, and the skill
   won't load. **Rephrase** with a period (`Use when X. Bundles blah`)
   or **wrap in quotes** (`description: "Use when X: blah"`).
   This is a peer-convention trap — the skill-authoring guide lists
   the validator rules but doesn't call out this exact failure.

8. **`INTEL` list drift in the audit script.** The `INTEL` array at
   the top of `scripts/audit.py` lists the skills the script audits.
   If you add a new Intel skill (e.g. `deployment-executor`) but
   forget to add it to the list, the script silently skips it —
   `skills_audited: 10` instead of 11, and you miss regressions.
   Always update the list when adding/removing an Intel skill, and
   re-run the audit to confirm `skills_audited` matches the real
   count.

## Verification Checklist

- [ ] All 6 audit phases return `passes == 7, fails == 0`.
- [ ] All 6 smoke tests (T1–T6) return `PASS`.
- [ ] `ready_for_demo: true` in the summary.
- [ ] Test artifacts (`~/.deploybuddy-test/`) cleaned up.
- [ ] No warnings OR warnings are documented as "deferred" with
      rationale.

## One-Shot Recipes

### Quick audit (just A1)

```python
import yaml, re, pathlib
from pathlib import Path
ROOTS = [Path.home()/"AppData/Local/hermes/profiles/amd/skills/software-development",
         Path.home()/"AppData/Local/hermes/profiles/amd/skills/devops"]
INTEL = ["stack-detector", "context-builder", "cloud-provider-matrix",
         "finops-cost-estimator", "iac-config-generator",
         "blueprint-validator", "blueprint-persistence"]
for name in INTEL:
    for r in ROOTS:
        p = r / name / "SKILL.md"
        if p.exists():
            c = p.read_text(encoding="utf-8")
            if not c.startswith("---"):
                print(f"❌ {name}: no leading ---")
                break
            m = re.search(r'\n---\s*\n', c[3:])
            try:
                fm = yaml.safe_load(c[3:m.start()+3])
                dlen = len(fm.get("description", ""))
                status = "✅" if dlen <= 1024 and "name" in fm and "description" in fm else "❌"
                print(f"{status} {name}: name={fm.get('name')}, desc={dlen} chars")
            except yaml.YAMLError as e:
                print(f"❌ {name}: YAML error: {e}")
            break
```

### Quick smoke test (just T4 — validator hard rules)

```python
def test_clean_pass(): pass  # see scripts/audit.py for full
```

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

- **PASS** → DeployBuddy Intel mesh is demo-ready. Proceed to the
  demo.
- **FAIL** → apply fixes (most are 1-line patches), re-run audit.
- **Stuck after 3 runs** → the skill needs a redesign, not a patch.
  Load `hermes-agent-skill-authoring` and walk through the
  writing-quality principles.

The audit script is the source of truth. The conversation log from
the original run (2026-07-07) has the full inline version.

## Related references

- `references/intel-deploy-integration-contract.md` — **read this
  before integrating with the Deploy Agent team**. Defines the
  Blueprint ↔ Deploy Agent contract, the gaps Intel currently has for
  PRD P5 Flow B (executable deploy spec), and an integration test
  protocol. Update it whenever you add/remove a Blueprint field or
  the PRD's user flow changes.

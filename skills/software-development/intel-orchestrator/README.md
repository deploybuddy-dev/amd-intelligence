# DeployBuddy Intelligence — Mesh Documentation

This is the **DeployBuddy Intelligence** end-to-end flow for generating
deployment recommendations and validated Blueprints from a repository.

The mesh is composed of **10 skills** + **2 runnable scripts**:

## Skills (10)

| # | Skill | Purpose | Path |
|---|---|---|---|
| 1 | `stack-detector` | Repository Analyzer — emit locked `RepoContext` | `software-development/stack-detector/` |
| 2 | `context-builder` | Context Builder — aggregate `ComposedContext` | `software-development/context-builder/` |
| 3 | `prompt-composer` | Prompt Composer — package final LLM prompt | `software-development/prompt-composer/` |
| 4 | `intel-orchestrator` | End-to-end coordinator (this is the meta-skill) | `software-development/intel-orchestrator/` |
| 5 | `blueprint-validator` | Blueprint Parser — schema + 3 hard rules | `software-development/blueprint-validator/` |
| 6 | `blueprint-persistence` | JSON file storage at `~/.deploybuddy/blueprints/` | `software-development/blueprint-persistence/` |
| 7 | `deploybuddy-intel-audit` | Audit + smoke test protocol | `software-development/deploybuddy-intel-audit/` |
| 8 | `cloud-provider-matrix` | Knowledge Base (RAG) for 10 providers | `devops/cloud-provider-matrix/` |
| 9 | `finops-cost-estimator` | Per-component cost breakdown | `devops/finops-cost-estimator/` |
| 10 | `iac-config-generator` | Dockerfile / compose / CNB / GitHub Actions | `devops/iac-config-generator/` |

## Scripts (2)

| Script | Purpose | Path |
|---|---|---|
| `audit.py` | Run all 6 audit phases + 6 smoke tests | `software-development/deploybuddy-intel-audit/scripts/audit.py` |
| `run_intel_flow.py` | End-to-end Intel flow (real runner) | `software-development/intel-orchestrator/scripts/run_intel_flow.py` |

## Quick start

### Run the end-to-end flow on a local repo

```bash
python scripts/run_intel_flow.py \
  --local /path/to/your/repo \
  --budget 20 \
  --ccu 100 \
  --region ap-southeast \
  --geography Indonesia
```

Output: a Blueprint saved to `~/.deploybuddy/blueprints/bp_*.json` +
a narrative chat response in Bahasa Indonesia.

### Run the end-to-end flow on a public GitHub repo

```bash
python scripts/run_intel_flow.py \
  --repo https://github.com/owner/repo \
  --budget 30 \
  --ccu 200 \
  --region ap-southeast \
  --geography Indonesia
```

Requires `gh` CLI or `git` in PATH.

### Audit the full mesh

```bash
python scripts/audit.py
```

Output: JSON with `passes`, `fails`, `warnings`, and per-phase detail.
Exit code 0 = all good, 1 = at least one FATAL, 2 = user error.

## Flow

```
1. acquire source ───────┐
2. stack-detector ───────┼─→ RepoContext
3. context-builder ──────┼─→ ComposedContext
4. prompt-composer ──────┼─→ final LLM prompt
5. LLM Core (Hermes) ────┼─→ Structured Response
6. blueprint-validator ──┼─→ PASS | FAIL (with findings)
7. blueprint-persistence ┼─→ saved to ~/.deploybuddy/blueprints/
8. return to user ───────┘
```

Per `agents.md` §1, **one LLM call per cycle**. Retry cycles (max 1)
are treated as new cycles with `PreviousBlueprint` reference.

## The 3 hard rules (agents.md §4)

The validator enforces these as FATAL:

1. **`detected_stack` non-empty** — `STACK_EMPTY`
2. **Architecture consistent with stack** — `INCONSISTENT_ARCH`
   (e.g. `golang` + `serverless` without explicit risk note)
3. **Auto-deploy default = `true`** — `AUTO_DEPLOY_UNCONFIRMED`
   (only flip to `false` with explicit user "deploy now" message)

## Storage layout

```
~/.deploybuddy/
├── blueprints/
│   ├── index.json              ← list of all blueprints
│   ├── bp_YYYYMMDD_HHMMSS.json ← individual Blueprint + envelope
│   └── ...
├── logs/
│   └── deploybuddy.log         ← append-only event log
```

## What's NOT in scope

- **Deploy Agent** (Blueprint Parser → Planner → Execution → Provider
  Adapter → Health Checker → Deployment Report → Chat Timeline).
  Per `agents.md` §3, the Deploy Agent is a separate subsystem. The
  Intel mesh produces a Blueprint and hands off via
  `ready_for_deploy_agent: true` flag on a saved file.

- **Live API calls** to AWS Price List, GCP Billing, etc. The
  `finops-cost-estimator` uses a static pricing reference. For MVP
  this is sufficient; production would call live APIs.

- **GitHub App auth** for private repos. The `stack-detector` uses
  `gh repo clone` (public repos). For private repo access, an
  authenticated GitHub App would be needed (PRD §4.a).

## Audit status (last run)

```
skills_audited: 10
phases_run: 6
smoke_tests_run: 6
passes: 69
fails: 0
warnings: 14 (non-blocking)
ready_for_demo: true
```

## License

MIT. Author: DeployBuddy Intelligence.

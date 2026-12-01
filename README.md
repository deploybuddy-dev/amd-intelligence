# DeployBuddy Intelligence

AI Deployment Assistant — generates architecture, provider, region, resource, and cost
recommendations from your repository code, then emits a validated Blueprint for the
Deploy Agent to execute.

Part of the **DeployBuddy** platform (AMDathon project, Intel side).

## What's in this repo

- **`skills/`** — 11 DeployBuddy Intelligence skills (SKILL.md format)
  - `software-development/`: stack-detector, context-builder, prompt-composer,
    intel-orchestrator, deployment-executor, blueprint-validator,
    blueprint-persistence, deploybuddy-intel-audit
  - `devops/`: cloud-provider-matrix, finops-cost-estimator, iac-config-generator
- **`docs/`** — `agents.md` and `SOUL.md` (architecture contract + role spec)
- **`scripts/`** — runnable Python scripts (audit + end-to-end flow)
- **`tests/`** — test reports and audit snapshots

## Quick start

```bash
# Audit all 11 skills
python scripts/audit.py

# Run end-to-end Intel flow on a local repo
python scripts/run_intel_flow.py \
  --local /path/to/your/repo \
  --budget 20 --ccu 100 \
  --region ap-southeast --geography Indonesia

# End-to-end with public GitHub URL
python scripts/run_intel_flow.py \
  --repo https://github.com/owner/repo \
  --budget 20 --ccu 100 \
  --region ap-southeast --geography Indonesia

# Auto-generate deployment-executor spec (PRD P5 Flow B)
python scripts/run_intel_flow.py \
  --local /path/to/your/repo \
  --auto-deploy

# Generate spec from existing Blueprint
python scripts/generate_spec.py \
  --blueprint ~/.deploybuddy/blueprints/bp_xxx.json \
  --save --json
```

See **`intel-orchestrator/README.md`** for the full flow documentation.

## Architecture (per `agents.md`)

```
User Prompt
  → Repository Analyzer (stack-detector)
  → Context Builder (context-builder)
  → Prompt Composer (prompt-composer)
  → LLM (one request, single call per cycle)
  → Structured Response
       → Chat Response (English)
       → Architecture Recommendation
       → Visualization Data
       → Cost Estimation
       → DeployBuddy Blueprint
  → blueprint-validator (3 hard rules: STACK_EMPTY, INCONSISTENT_ARCH, AUTO_DEPLOY_UNCONFIRMED)
  → blueprint-persistence (saved to ~/.deploybuddy/blueprints/)
  → deployment-executor (optional: --auto-deploy flag → exec spec for Deploy Agent)
```

## Sub-agents (8 per agents.md §2)

| # | Sub-agent | Skill | Status |
|---|---|---|---|
| 2.1 | Repository Analyzer | `stack-detector` | ✅ |
| 2.2 | Context Builder | `context-builder` | ✅ |
| 2.3 | Architecture Profiler | hybrid: pre-filter + LLM | ✅ |
| 2.4 | Prompt Composer | `prompt-composer` | ✅ |
| 2.5 | LLM Core | Hermes model | ⚪ n/a |
| 2.6 | FinOps | `finops-cost-estimator` | ✅ |
| 2.7 | IaC | `iac-config-generator` | ✅ |
| 2.8 | Persistence | `blueprint-persistence` | ✅ |
| Meta | End-to-end | `intel-orchestrator` | ✅ |
| Meta | Audit | `deploybuddy-intel-audit` | ✅ |
| Meta | Executor | `deployment-executor` | ✅ |

## Intel → Deployer integration

Intel produces a high-level Blueprint (decision-oriented). Deployer
expects an executable schema (services[]/dependsOn/apiKeys). The bridge
between them is `deployer-blueprint-shaper` (see
`docs/INTEL_TO_DEPLOYER_HANDOFF.md` for the full contract).

Quick command to push a Blueprint to Deployer:

```bash
python skills/software-development/deployer-blueprint-shaper/scripts/shape_and_deploy.py \
  --blueprint ~/.deploybuddy/blueprints/bp_xxx.json \
  --repo https://github.com/me/myapp \
  --save --post
```

## Chat mode

The orchestrator supports a chat mode that does NOT generate a Blueprint.
Use this for general questions:

```bash
python skills/software-development/intel-orchestrator/scripts/run_intel_flow.py \
  --mode chat \
  --prompt "apa itu Vercel?"
```

## Real LLM (Fireworks primary, Groq fallback)

Intel uses a deterministic mock by default. To use a real LLM:

```bash
export FIREWORKS_API_KEY="fw_..."
export FIREWORKS_MODEL="accounts/fireworks/models/deepseek-v3p1"
export GROQ_API_KEY="gsk_..."
python skills/software-development/intel-orchestrator/scripts/run_intel_flow.py \
  --mode auto \
  --local /path/to/repo \
  --no-mock
```

## Intel → Deployer integration

Intel produces a high-level Blueprint (decision-oriented). Deployer
expects an executable schema (services[]/dependsOn/apiKeys). The bridge
between them is `deployer-blueprint-shaper` (see
`docs/INTEL_TO_DEPLOYER_HANDOFF.md` for the full contract).

Quick command to push a Blueprint to Deployer:

```bash
python skills/software-development/deployer-blueprint-shaper/scripts/shape_and_deploy.py \
  --blueprint ~/.deploybuddy/blueprints/bp_xxx.json \
  --repo https://github.com/me/myapp \
  --save --post
```

## Chat mode

The orchestrator supports a chat mode that does NOT generate a Blueprint.
Use this for general questions:

```bash
python skills/software-development/intel-orchestrator/scripts/run_intel_flow.py \
  --mode chat \
  --prompt "apa itu Vercel?"
```

Auto-detection (default): if the prompt contains deploy keywords
("deploy", "jalankan", etc.), Intel runs the full Blueprint flow.
Otherwise, it responds in chat mode.

## Real LLM (Fireworks primary, Groq fallback)

Intel uses a deterministic mock by default. To use a real LLM:

```bash
export FIREWORKS_API_KEY="fw_..."
export FIREWORKS_MODEL="accounts/fireworks/models/deepseek-v3p1"
export GROQ_API_KEY="gsk_..."
python skills/software-development/intel-orchestrator/scripts/run_intel_flow.py \
  --mode auto \
  --local /path/to/repo \
  --no-mock
```

Fireworks and Groq both use OpenAI-compatible APIs. Intelligence calls
Fireworks first. If Fireworks is missing, rate-limited, or returns an error,
it automatically tries Groq. The deterministic mock remains the final
fallback for non-forced flows.

### Gemini for Architecture Advisor

Set `GEMINI_API_KEY` in your shell environment, then run:

```bash
python skills/software-development/intel-orchestrator/scripts/run_intel_flow.py \
  --mode advisor --repo https://github.com/deploybuddy-dev/deployer --no-mock --json
```

For Docker Compose staging, set the key in the private file passed to `--env-file`.
Gemini is selected for real Advisor requests when the key is configured.
`GEMINI_MODEL` defaults to `gemini-3.1-flash-lite`. Successful JSON responses
include `provider`, `model`, and `llm_response_id` from the Gemini integration.
Failed Gemini requests return `GEMINI_ADVISOR_FAILED`.

## Test status

47 test scenarios verified: 8 P0 (critical), 9 P1 (important), 9 P2 (nice-to-have),
6 audit smoke tests, 11-skill audit × 6 phases = 75 audit passes.

Last audit: `tests/audit-snapshot-*.json`

## License

MIT. Author: DeployBuddy Intelligence (AMDathon).

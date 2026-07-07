---
name: deployment-executor
description: Use when DeployBuddy Intelligence has a validated Blueprint and the user has agreed to auto-deploy. Generates executable deployment specs (HTTP API call, CLI command, OR Python SDK snippet) per provider — Vercel, Railway, Render, Fly.io, Cloudflare, AWS, GCP, DO, Hetzner. Output is JSON with auth requirements, env vars, and the exact request body or command, ready for the Deploy Agent or OS-level execution.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, deployment-executor, push-api, sdk, cli, rest-api, executable-spec]
    related_skills: [intel-orchestrator, iac-config-generator, blueprint-validator, blueprint-persistence, prompt-composer, stack-detector]
---

# Deployment Executor — Executable Spec Generator

## Overview

This skill implements the **"push API atau SDK"** requirement from
`PRD-OTWWISUDA.pdf` page 5 (Flow B) — when a user has agreed to
auto-deploy, the system must produce **executable deployment specs**
that can be passed to the Deploy Agent or executed by the OS.

The skill is the **bridge** between:

```
Blueprint (validated, high-level decision)
   │
   ▼
DeploymentExecutorSpec (concrete, runnable)
   │
   ▼
Deploy Agent / OS curl / Python script / CLI subprocess
```

It does **NOT execute** the deployment itself (that is the Deploy
Agent's job, per agents.md §3). It produces the **spec** that
another component consumes.

Per `PRD-OTWWISUDA.pdf` page 5 (Flow B):
> *"Sistem akan menanyakan apakah akan dibantu mendeploy kode
> tersebut atau tidak. Jika iya, maka sistem AI akan membuat kode
> berupa push API atau SDK untuk mendeploy aplikasinya. Setelah
> sudah siap kodenya, AI akan meminta OS untuk menjalankan API atau
> SDK tersebut untuk mendeploy aplikasinya."*

## When to Use

- User says "deploy this" / "jalankan" / "yes" after seeing a
  Blueprint.
- `requires_user_confirmation_for_auto_deploy` is flipped to `false`
  by an explicit user message.
- A follow-up session loads a previous Blueprint and the user asks
  to redeploy.
- The Deploy Agent requests a concrete spec (not just a high-level
  Blueprint) to start execution.

**Don't use for:** generating config files (use
`iac-config-generator`), validating Blueprints (use
`blueprint-validator`), picking providers (use
`cloud-provider-matrix`).

## Inputs

| Input | Source | Required? |
|---|---|---|
| Validated `Blueprint` | `blueprint-validator` PASS output | **YES** |
| `repo_url` | User input or git remote | **YES** |
| User's auth token env-var name | Per-provider (e.g. `VERCEL_TOKEN`) | **YES** (in spec, not actual value) |
| `env` key-value list | User requirement + per-provider defaults | Optional |

The skill **never** holds or transmits the actual token value. It
only references the env-var name where the token will be injected at
runtime by the Deploy Agent (per SOUL.md §4e + PRD P4.f: HashiCorp
Vault / AWS KMS).

## Output Schema

```json
{
  "deployment_executor_spec": {
    "spec_id": "spec_2026_07_07_xxxx",
    "blueprint_ref": "bp_2026_07_07_xxxx",
    "provider": "Vercel",
    "provider_slug": "vercel",
    "region": "sin1",
    "architecture": "serverless",
    "deploy_method": "rest_api | cli | sdk",
    "auth": {
      "type": "bearer_token | api_key | oauth | env_var",
      "env_var": "VERCEL_TOKEN",
      "how_to_get": "https://vercel.com/account/tokens",
      "scope": "full account or per-project"
    },
    "request": {
      "method": "POST",
      "url": "https://api.vercel.com/v13/deployments",
      "headers": {"Authorization": "Bearer ${VERCEL_TOKEN}"},
      "body": { /* provider-specific */ }
    },
    "cli": {
      "command": "vercel --prod --yes",
      "preflight": "vercel login",
      "postflight": "vercel ls"
    },
    "python_sdk": {
      "pip_install": "vercel-py",
      "code": "import vercel\n..."
    },
    "env_vars": [
      {"key": "DATABASE_URL", "value_ref": "${USER_DATABASE_URL}", "secret": true}
    ],
    "preflight_checks": [
      "git status clean",
      "Dockerfile present",
      "DATABASE_URL env var set"
    ],
    "health_check": {
      "url": "https://my-app.vercel.app/api/health",
      "method": "GET",
      "expected_status": 200,
      "timeout_seconds": 30
    },
    "rollback": {
      "method": "vercel rollback",
      "command": "vercel rollback <deployment_id>"
    },
    "estimated_duration_seconds": 90,
    "requires_user_confirmation": true,
    "executable_now": false
  }
}
```

### Key fields

- **`deploy_method`**: chose the cheapest path. Most providers
  support all three (API/CLI/SDK) — pick the one that fits the
  Deploy Agent's runtime.
- **`auth`**: tells the caller **which env var** to inject the token
  into. Never include the actual token.
- **`request` / `cli` / `python_sdk`**: three flavors, **all three
  emitted** so the Deploy Agent picks what works.
- **`env_vars`**: list of env vars the user's app needs. `secret:
  true` means it must come from a secrets manager (Vault/KMS), not
  hard-coded.
- **`health_check`**: where to verify post-deploy.
- **`rollback`**: how to revert if it breaks.
- **`executable_now: false`**: gate. The Deploy Agent flips this to
  `true` only after the user explicitly confirms.

## Provider specs (the actual reference data)

The skill embeds per-provider reference for **10 providers**. For each:

- Auth scheme + env var name
- 3 deploy methods (API / CLI / SDK)
- Pre-flight checks
- Health check default
- Rollback command
- Estimated duration

This is the **canonical table** — see `references/provider-specs.md`
for the full per-provider detail (curled from official docs).

Quick reference (env-var + method):

| Provider | Auth env var | Default method | API base |
|---|---|---|---|
| **Vercel** | `VERCEL_TOKEN` | `rest_api` | `https://api.vercel.com` |
| **Railway** | `RAILWAY_TOKEN` | `graphql` | `https://backboard.railway.com/graphql/v2` |
| **Render** | `RENDER_API_KEY` | `rest_api` | `https://api.render.com/v1` |
| **Fly.io** | `FLY_API_TOKEN` | `cli` (flyctl) | `https://api.fly.io` |
| **Cloudflare Pages+Workers** | `CLOUDFLARE_API_TOKEN` | `rest_api` | `https://api.cloudflare.com/client/v4` |
| **AWS (ECS/App Runner)** | `AWS_ACCESS_KEY_ID`+`AWS_SECRET_ACCESS_KEY` | `cli` (aws) | per-service |
| **GCP (Cloud Run)** | `GOOGLE_APPLICATION_CREDENTIALS` (file) | `cli` (gcloud) | per-service |
| **DigitalOcean App Platform** | `DIGITALOCEAN_TOKEN` | `rest_api` | `https://api.digitalocean.com/v2` |
| **Azure** | `AZURE_CREDENTIALS` (JSON) | `cli` (az) | per-service |
| **Hetzner Cloud** | `HCLOUD_TOKEN` | `cli` (hcloud) | `https://api.hetzner.cloud/v1` |

## How the spec is consumed

### By the Deploy Agent (primary use case)

```python
# Pseudocode
spec = load_from_disk("spec_xxx.json")
if spec["deploy_method"] == "rest_api":
    response = requests.request(
        method=spec["request"]["method"],
        url=spec["request"]["url"],
        headers=inject_token(spec["request"]["headers"]),
        json=spec["request"]["body"],
        timeout=spec.get("estimated_duration_seconds", 120),
    )
    poll_health(spec["health_check"])
elif spec["deploy_method"] == "cli":
    run_subprocess(spec["cli"]["command"], env=inject_secrets())
```

### By the OS directly (per PRD P5 "meminta OS untuk menjalankan")

The Deploy Agent can choose to invoke the `cli.command` via the OS:

```bash
export VERCEL_TOKEN=$(vault read -field=value secret/vercel/token)
vercel --prod --yes
```

The token is fetched from a secrets manager (Vault/KMS) at
runtime — never hard-coded.

### By a human (debugging / manual fallback)

The `python_sdk.code` block is copy-paste runnable in a Python REPL
once the user has set the env vars. Useful for manual retries.

## Integration with other Intel skills

| Skill | Role |
|---|---|
| `blueprint-validator` | Validates Blueprint before executor runs. Executor only accepts `status: PASS`. |
| `blueprint-persistence` | Blueprint is saved; spec is saved alongside as `_spec.json` for audit trail. |
| `iac-config-generator` | Generates Dockerfile + .dockerignore referenced in `preflight_checks`. |
| `intel-orchestrator` | Calls this skill after user confirms auto-deploy. |

## Per-provider spec generators (the actual code)

The skill's executable part is a Python module that, given a
Blueprint, emits the spec. The reference data lives in
`scripts/provider_specs.py` (auto-generated from official provider
docs, kept in sync manually for MVP).

For the **mock LLM** in the standalone runner, the spec is hard-coded
per provider. For the **real LLM** in chat, the spec is generated
dynamically based on the Blueprint's `recommendation.primary_provider`.

## Common Pitfalls

1. **Embedding the actual token in the spec.** NEVER. The spec
   references `${VERCEL_TOKEN}` (or similar). The Deploy Agent
   injects the real value at execution time, after fetching it from
   Vault/KMS. Embedding the token = security breach + non-rotatable.

2. **Picking the wrong deploy_method.** Some providers are
   CLI-only (Fly.io via flyctl, AWS via aws cli, Hetzner via
   hcloud). Don't try to wrap them in a Python SDK if one doesn't
   exist.

3. **Hard-coding env var values.** The `env_vars` list should
   reference `${USER_FOO}` placeholders. The Deploy Agent resolves
   these from the secrets manager.

4. **Skipping the health check.** Without it, "deploy succeeded" is
   just "API returned 200" — the app could be 500-ing. Always
   poll the health URL after deploy.

5. **Forgetting rollback.** If a deploy breaks prod, the Deploy
   Agent needs a fast rollback path. Emit it explicitly.

6. **Generating the spec before user confirmation.** This skill
   only runs after the user has said "yes, deploy". The
   `executable_now: false` field is the gate.

7. **Treating `deploy_method: rest_api` as universally better than
   `cli`.** They're equivalent. CLI is often simpler because the
   provider's CLI handles pagination, retries, and edge cases.
   `rest_api` is better for CI/CD pipelines that don't want shell
   dependencies.

## Verification Checklist

- [ ] `provider` matches `Blueprint.recommendation.primary_provider`.
- [ ] `region` matches `Blueprint.recommendation.region`.
- [ ] `auth.env_var` is the canonical name for that provider.
- [ ] `request`, `cli`, `python_sdk` all three present (Deploy Agent
      picks).
- [ ] `env_vars` references user env vars as `${...}` placeholders,
      no actual values.
- [ ] `health_check.url` is reachable (parseable URL).
- [ ] `rollback` field non-empty.
- [ ] `executable_now: false` until user explicitly confirms.
- [ ] `estimated_duration_seconds` is a reasonable number
      (30-600s typical).

## Hand-off

The spec is saved as a separate file alongside the Blueprint:

```
~/.deploybuddy/blueprints/
├── bp_2026_07_07_xxxx.json         ← Blueprint
├── spec_2026_07_07_xxxx.json       ← Executor spec (this skill)
└── index.json
```

The Deploy Agent reads the spec, fetches secrets from Vault/KMS,
and executes. Intel's job ends when the spec is written.

## Why this skill is separate

- **`iac-config-generator`**: produces files in the user's repo
  (Dockerfile, compose, GH Actions).
- **`deployment-executor`**: produces a spec the **Deploy Agent**
  reads at runtime.

Splitting them:

- Keeps `iac-config-generator` purely about file generation (no
  provider API knowledge).
- Keeps `deployment-executor` purely about runtime spec (no file
  generation).
- Makes the contract between Intel and Deploy Agent **explicit and
  testable**: the spec is a JSON file both sides agree on.

This matches `agents.md` §3 + PRD P5 Flow B's split: Intel
decides + generates; Deploy Agent executes.

## Future extensions

- **OpenAPI spec generation**: for providers that publish an
  OpenAPI/Swagger doc (Render, Railway, DO), parse the spec and
  emit a typed SDK client. PRD P3.a hints at "API-Driven" approach.
- **Multi-region deploy**: emit a spec with `regions: [sin1, hnd1]`
  for providers that support it (Fly.io, Cloudflare).
- **Canary / blue-green**: emit multiple specs (current + new) and
  a traffic-shift spec for providers that support it.
- **Cost guardrail**: auto-reject spec if `cost_estimation.total` >
  user's `expected_budget` (catches drift between plan and reality).

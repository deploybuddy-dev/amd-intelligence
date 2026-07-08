---
name: deployer-blueprint-shaper
description: "Use when DeployBuddy Intelligence has a validated Blueprint and needs to convert it to the Deployer-compatible format. Specifically, the shaper splits the Intel BP into Deployer services array, project, dependsOn, and apiKeys. Optionally POST to the Deployer HTTP API at /api/deployments. Bridges the gap between Intel and Deployer with audit trail."
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, deployer-integration, blueprint-shaper, http-api, multi-service]
    related_skills: [intel-orchestrator, deployment-executor, blueprint-validator, prompt-composer]
---

# Deployer Blueprint Shaper — Intel → Deployer Bridge

## Overview

This skill is the **bridge** between DeployBuddy Intelligence (Intel) and
DeployBuddy Deployer. It does two things:

1. **Shape**: Converts an Intel Blueprint (high-level decision) into the
   Deployer's executable schema (`services[]`, `project`, `dependsOn`,
   `apiKeys`, etc.).
2. **Handoff**: POSTs the shaped request to the Deployer's HTTP API
   `POST /api/deployments` (default `http://localhost:8080`).

> The authoritative schema for the Deployer HTTP API is the Go source at
> `deployer/src/models/appModels.go`. A condensed reference of that
> contract — including the full request/response shapes, the exact
> `${serviceId.outputName}` reference rules, and the per-provider
> credential requirements — lives in
> **`references/deployer-contract.md`**. Read it before changing the
> shaper output shape.

Per the Deployer schema (from `deployer/src/models/appModels.go`):

```go
type DeploymentRequest struct {
    Blueprint   Blueprint                    `json:"blueprint"`
    Credentials map[string]map[string]string `json:"credentials,omitempty"`
    APIKeys     map[string]map[string]string `json:"apiKeys,omitempty"`
    Options     DeploymentOptions            `json:"options,omitempty"`
}

type ServiceBlueprint struct {
    ID          string            `json:"id" binding:"required"`
    Type        string            `json:"type" binding:"required"`  // frontend/backend/database/ai
    Provider    string            `json:"provider" binding:"required"`
    Framework   string            `json:"framework,omitempty"`
    Engine      string            `json:"engine,omitempty"`     // postgres
    Version     string            `json:"version,omitempty"`    // 16
    Repository  *RepositorySpec   `json:"repository,omitempty"`
    Build       *BuildSpec        `json:"build,omitempty"`
    Runtime     *RuntimeSpec      `json:"runtime,omitempty"`
    Environment map[string]string `json:"environment,omitempty"`
    DependsOn   []string          `json:"dependsOn,omitempty"`
}
```

The Intel Blueprint's `recommendation.primary_provider` is just ONE service.
The shaper can split a single Intel BP into MULTIPLE services if the
detected stack has multiple layers (frontend + backend + database).

## When to Use

- After Intel's `blueprint-validator` returns `status: PASS`.
- User explicitly invoked `--auto-deploy` flag (existing flow).
- User says "deploy this" / "jalankan" / "yes" in chat.
- Deployer endpoint is reachable (default `http://localhost:8080`).

**Don't use for:** generating local dev artifacts (use
`iac-config-generator`), choosing providers (use `cloud-provider-matrix`).

## Inputs

| Input | Source | Required? |
|---|---|---|
| Validated `Blueprint` (Intel schema) | `blueprint-validator` PASS output | **YES** |
| `repo_url` | User input or git remote | **YES** for non-database services |
| `user_env_vars` | User requirement | Optional |
| `deployer_url` | `DEPLOYER_URL` env var or default | Optional |
| `dry_run` | `options.dryRun` boolean | Default `false` |

## Output

Two outputs:

1. **Shaped request** (JSON file) — saved alongside Blueprint as
   `deploy_request_<id>.json` for audit trail.
2. **Deployer response** (JSON) — Deployer's `DeploymentResponse`
   object with status, services, URLs, errors.

## Conversion Logic (Intel BP → Deployer BP)

The shaper does the following transformation:

```python
def shape(blueprint, repo_url, user_env_vars, project_name=None):
    # 1. Detect services from blueprint
    services = split_into_services(blueprint)

    # 2. Each service gets a complete ServiceBlueprint
    for service in services:
        # Frontend service (if Next.js/React/Vue detected)
        if "frontend" in blueprint.repo_context.layers and service.type == "frontend":
            service.repository = {"url": repo_url, "branch": "main", "root": "/"}
            service.build = {"install": "npm install", "build": "npm run build", "output": ".next"}

        # Backend service (if Express/FastAPI/Gin detected)
        if "backend" in layers and service.type == "backend":
            service.runtime = {"port": 3000}

        # Database service (if PG/MySQL detected)
        if "database" in layers and service.type == "database":
            service.engine = "postgres"
            service.version = "16"

    # 3. Wire dependsOn (database → backend → frontend)
    order = topological_sort(services)
    for i, svc in enumerate(order):
        if i > 0:
            svc.depends_on = [order[i-1].id]

    # 4. Environment variables: cross-service refs
    if backend and database:
        backend.environment["DATABASE_URL"] = "${database.connectionString}"
    if frontend and backend:
        frontend.environment["NEXT_PUBLIC_API_URL"] = "${backend.url}"

    # 5. Project name (auto from repo URL or user input)
    return shaped_request
```

## Service Type Mapping (Intel layer → Deployer service.type)

| Intel `layers[]` | Deployer `service.type` |
|---|---|
| `frontend` | `"frontend"` |
| `backend` | `"backend"` |
| `database` | `"database"` |
| `worker` | `"ai"` (if AI/LLM) or `"backend"` (general) |

## Provider Mapping (Intel → Deployer)

| Intel `recommendation.primary_provider` | Deployer `service.provider` |
|---|---|
| `"Vercel"` | `"vercel"` |
| `"Netlify"` | `"netlify"` |
| `"Render"` | `"render"` |
| `"Railway"` | `"railway"` |
| `"Neon"` | `"neon"` |
| `"Supabase"` | `"supabase"` |
| `"Modal"` | `"modal"` |
| `"Fly.io"`, `"AWS"`, `"GCP"`, `"Cloudflare"`, `"DO"`, `"Hetzner"`, `"Azure"` | **Not supported by Deployer** — falls back to advisory only |

When Intel picks a non-Deployer provider, the shaper **flags it** and
emits an advisory note in `chat_response` ("This stack works best on
Fly.io, but Deployer currently supports Vercel/Netlify/Render/Railway/
Neon/Supabase/Modal. Choose one of these for auto-deploy, or proceed
with this recommendation as a manual plan.").

## Framework Detection → Deployer `framework`

| Detected framework | Deployer `framework` |
|---|---|
| `nextjs` | `"nextjs"` |
| `react` | `"react"` |
| `vue` | `"vue"` |
| `express` | `"express"` |
| `fastapi` | `"fastapi"` |
| `flask` | `"flask"` |
| `django` | `"django"` |
| `gin` | `"gin"` |
| `spring-boot` | `"spring-boot"` |
| `axum` | `"rust"` |

## Environment Variables Mapping

The shaper transforms user requirement env vars into `service.environment`:

```json
{
  "DATABASE_URL": "postgresql://...",           // direct value (from user)
  "JWT_SECRET": "YOUR_JWT_SECRET",             // placeholder (user fills in)
  "NEXT_PUBLIC_API_URL": "${backend.url}"      // cross-service reference
}
```

Per the Deployer rules, cross-service refs use `${serviceId.outputName}`.
The shaper auto-generates these for:
- `frontend.NEXT_PUBLIC_*` ← `${backend.url}`
- `backend.DATABASE_URL` ← `${database.connectionString}`
- `worker/ai.OPENAI_API_KEY` ← direct value (if user provided)

## Build/Install/Output Inference

| Stack | `install` | `build` | `output` |
|---|---|---|---|
| Next.js | `npm install` | `npm run build` | `.next` |
| Vite/React | `npm install` | `npm run build` | `dist` |
| Express | `npm install` | (none) | (none) |
| FastAPI | `pip install -r requirements.txt` | (none) | (none) |
| Go | (none — Dockerfile) | (none) | (none) |
| Rust | `cargo build --release` | (none) | `target/release/` |

If user provides custom `package.json` build commands, the shaper prefers
those.

## Runtime Port Defaults

| Stack | Default port |
|---|---|
| Node.js | `3000` |
| Python (FastAPI/Flask) | `8000` |
| Go | `8080` |
| Rust | `8080` |

## API

The shaper's public API has 3 main functions:

- **`shape(blueprint, ...)`** — convert Intel BP to Deployer JSON (returns `dict`)
- **`post_to_deployer(request, ...)`** — POST the shaped JSON to the Deployer HTTP API (returns `dict`)
- **`save_request(request, ...)`** — save the request to disk for audit trail (returns `str` path)
Key/Credential Shape

The shaper emits `apiKeys: {}` as **placeholder structure** — the user
fills in actual tokens before submitting. We NEVER store real tokens.

```json
{
  "apiKeys": {
    "vercel": {
      "token": "YOUR_VERCEL_TOKEN",
      "teamId": "OPTIONAL_TEAM_ID"
    },
    "render": {
      "token": "YOUR_RENDER_TOKEN",
      "ownerId": "YOUR_RENDER_WORKSPACE_ID"
    }
  }
}
```

## Handoff: HTTP POST to Deployer

Once the request is shaped, the shaper POSTs to:

```
POST {DEPLOYER_URL}/api/deployments
Content-Type: application/json
{
  "blueprint": {...},
  "apiKeys": {...},
  "options": {"dryRun": false}
}
```

Response (per Deployer schema):

```json
{
  "id": "dep-xxxxx",
  "project": "my-project",
  "status": "succeeded | failed | running",
  "services": [
    {
      "serviceId": "frontend",
      "status": "succeeded",
      "resource": {"url": "https://my-app.vercel.app", ...},
      "outputs": {"url": "https://my-app.vercel.app"}
    }
  ]
}
```

The shaper:
1. Saves the shaped request as `deploy_request_<id>.json` for audit.
2. POSTs to Deployer.
3. Returns the response with `chat_response` in Bahasa Indonesia
   summarizing what happened.

## Error Handling

| Error | Shaper behavior |
|---|---|
| Deployer unreachable | Return error in chat, save request, suggest user runs Deployer manually |
| Deployer returns 4xx | Parse error, surface to user with remediation |
| Deployer returns 5xx | Retry once, then surface |
| Network timeout (60s) | Save request, return "deployment still running, check status at <deployer URL>" |
| Auth failure (401/403) | Surface error, tell user to check apiKeys |

## Integration with Other Intel Skills

```
blueprint-validator (PASS)
  ↓
deployment-executor (spec for human)
  ↓
deployer-blueprint-shaper (NEW)
  ├─ shape(blueprint) → request
  ├─ save_request_to_disk
  └─ POST /api/deployments
       ↓
       Deployer (executes)
       ↓
       Response → chat_response (Bahasa Indonesia)
```

## Common Pitfalls

1. **Embedding real API tokens in the shaper.** NEVER. Always placeholder
   `YOUR_*_TOKEN`. The user fills in actual values.

2. **Forgetting `repository` for non-database services.** All non-DB
   services REQUIRE `repository.url`. Deployer will REJECT without it.

3. **Using wrong cross-service reference syntax.** Must be
   `${serviceId.outputName}` not `${serviceId_outputName}` or
   `$serviceId.outputName`. Deployer is strict.

4. **Setting `publicUrl` in apiKeys but not having a frontend.** The
   `publicUrl` workaround in DOCS.md is for when Render doesn't return
   URL fast enough. Don't add it if not needed.

5. **Sending empty `apiKeys` for real deploy.** Deployer requires
   provider credentials in `apiKeys` or `credentials`. Use `dryRun: true`
   first to validate, then fill in real tokens.

## Verification Checklist

- [ ] `blueprint.version` is `"1.0"`
- [ ] `project.name` is non-empty
- [ ] Each service has `id`, `type`, `provider` (required fields)
- [ ] Non-DB services have `repository.url`
- [ ] `dependsOn` references valid service IDs
- [ ] `environment` uses `${serviceId.outputName}` for cross-service refs
- [ ] `apiKeys` has placeholder structure, no real tokens
- [ ] `framework` matches detected stack
- [ ] `build.install/build/output` populated for frontend services
- [ ] `runtime.port` set for backend services
- [ ] `engine` + `version` set for database services

## Hand-off

The shaper's output (Deployer response) goes back to:
1. The chat as `chat_response` in Bahasa Indonesia.
2. Persistence as `deploy_response_<id>.json` (audit trail).
3. The user via the chat UI.

The Deployer handles actual execution. Intel never executes deployment
itself (per SOUL.md §4e + PRD P4.f).

# Intel → Deployer Handoff Contract

This document specifies how DeployBuddy **Intelligence** (Intel) hands off
to DeployBuddy **Deployer** (Deploy).

## Flow

```
User (chat / CLI)
  │
  ▼
[Intel] run_intel_flow.py
  │  1. Detect stack (stack-detector)
  │  2. Build ComposedContext (context-builder)
  │  3. Compose prompt (prompt-composer)
  │  4. Call LLM (Fireworks → Groq → mock)
  │  5. Validate Blueprint (blueprint-validator)
  │  6. Save Blueprint (blueprint-persistence)
  │
  ▼
[Shaper] shape_and_deploy.py
  │  7. Convert Intel BP → Deployer-compatible JSON
  │
  ▼
[Deployer POST] http://localhost:8080/api/deployments
  │
  ▼
User sees live URL + status
```

## Schema (Deployer-compatible request)

```json
{
  "blueprint": {
    "version": "1.0",
    "metadata": {
      "generatedBy": "DeployBuddy Intelligence",
      "createdAt": "2026-07-08T..."
    },
    "project": {"name": "my-project", "environment": "production"},
    "services": [
      {
        "id": "database",
        "type": "database",
        "provider": "neon",
        "engine": "postgres",
        "version": "16"
      },
      {
        "id": "backend",
        "type": "backend",
        "provider": "render",
        "framework": "fastapi",
        "repository": {"url": "...", "branch": "main", "root": "/"},
        "build": {"install": "pip install -r requirements.txt"},
        "runtime": {"port": 8000},
        "environment": {
          "DATABASE_URL": "${database.connectionString}",
          "JWT_SECRET": "YOUR_JWT_SECRET"
        },
        "dependsOn": ["database"]
      },
      {
        "id": "frontend",
        "type": "frontend",
        "provider": "vercel",
        "framework": "nextjs",
        "repository": {"url": "...", "branch": "main", "root": "/"},
        "build": {"install": "npm install", "build": "npm run build", "output": ".next"},
        "runtime": {"port": 3000},
        "environment": {"NEXT_PUBLIC_API_URL": "${backend.url}"},
        "dependsOn": ["backend"]
      }
    ],
    "verification": {
      "healthChecks": [{"service": "backend", "path": "/health", "expectedStatus": 200}]
    }
  },
  "apiKeys": {
    "vercel": {"token": "YOUR_VERCEL_TOKEN", "teamId": "OPTIONAL_TEAM_ID"},
    "render": {"token": "YOUR_RENDER_TOKEN", "ownerId": "YOUR_RENDER_WORKSPACE_ID"},
    "neon": {"apiKey": "YOUR_NEON_API_KEY", "region": "aws-ap-southeast-1"}
  },
  "options": {"dryRun": false}
}
```

## Provider mapping (Intel → Deployer)

| Intel `primary_provider` | Deployer `service.provider` |
|---|---|
| Vercel | `vercel` |
| Netlify | `netlify` |
| Render | `render` |
| Railway | `railway` |
| Neon | `neon` |
| Supabase | `supabase` |
| Modal | `modal` |
| Fly.io, Cloudflare, AWS, GCP, DO, Hetzner, Azure | **advisory only** |

## Run order

`database` → `backend` → `frontend` → `ai`/`worker` (fixed topological order).

## Testing locally

```bash
# Terminal 1: start Deployer
cd deployer && go run ./src

# Terminal 2: shape + save
python scripts/shape_and_deploy.py \
  --blueprint ~/.deploybuddy/blueprints/bp_xxx.json \
  --repo https://github.com/me/myapp \
  --save

# Optional: POST to Deployer
python scripts/shape_and_deploy.py \
  --blueprint ~/.deploybuddy/blueprints/bp_xxx.json \
  --repo https://github.com/me/myapp \
  --post
```

## Failure modes

| Failure | Shaper behavior |
|---|---|
| Deployer unreachable | Return error in chat, save request, suggest user runs Deployer manually |
| Deployer returns 4xx | Surface error with remediation |
| Deployer returns 5xx | Retry once, then surface |
| Network timeout (60s) | Save request, return "deployment still running" |
| Auth failure (401/403) | Surface error, tell user to check apiKeys |

---
name: iac-config-generator
description: Use when DeployBuddy Intelligence must emit ready-to-use deployment config files (Dockerfile, docker-compose.yml, GitHub Actions workflow, Terraform basics, or Cloud Native Buildpacks pack.toml) for a chosen architecture. Generates files that match the detected stack + chosen provider and can be dropped into the user's repo without modification.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, iac, dockerfile, docker-compose, buildpacks, terraform, github-actions]
    related_skills: [stack-detector, cloud-provider-matrix, finops-cost-estimator, blueprint-validator]
---

# IaC & Config Generator

## Overview

This skill implements the **IaC & Config Generator** sub-agent defined in
`agents.md` §2.7. It produces the **exact files** the user needs to drop
into their repo to deploy the architecture recommended in the Blueprint.
Outputs are listed in `deployment_config_refs[]` of the Blueprint.

It supports four output types, chosen based on the recommendation:

1. **Dockerfile + .dockerignore** — universal default for container
   platforms (Railway, Render, Fly.io, DO App Platform, Cloud Run,
   Fargate, Hetzner, Kubernetes).
2. **docker-compose.yml** — for local dev + multi-service deploy (Render,
   Railway monorepo).
3. **Cloud Native Buildpacks (`pack build` / provider auto)** — when
   the user prefers "no Dockerfile" (Heroku-style, Fly.io, Cloud Run
   with CNB, Render auto-detect).
4. **GitHub Actions workflow** — for CI/CD to AWS / GCP / Azure / K8s
   where push-to-deploy is not built in.
5. **Provider-native config** — `vercel.json`, `netlify.toml`, `fly.toml`,
   `render.yaml` — for the specific provider when those files change
   behavior.

## When to Use

- Architecture Profiler has chosen a `recommendation.architecture` and
  `primary_provider`.
- The user wants a "give me the exact files to deploy" deliverable (not
  just a recommendation).
- Blueprint Persistence needs to store the actual generated configs (so
  the user can re-download in a later session).

**Don't use for:** the actual `docker push` / `kubectl apply` /
`terraform apply` execution — that's Deploy Agent's job (and out of
Intelligence scope per SOUL.md §4e).

## Output: a file manifest, not a wall of text

Always emit the result as a **manifest object** the user (or the chat UI)
can iterate over and write out:

```json
{
  "deployment_config_refs": [
    {
      "path": "Dockerfile",
      "type": "dockerfile",
      "content": "...",
      "purpose": "Production container build for <provider>"
    },
    {
      "path": ".github/workflows/deploy.yml",
      "type": "github-actions",
      "content": "...",
      "purpose": "CI/CD on push to main"
    }
  ]
}
```

The Deploy Agent and Chat UI consume `path` + `content` to write the
files. Don't paste full file bodies into chat — keep the chat short and
put the file bodies in the manifest.

## Stack-specific Dockerfile templates

These are the **minimum-viable production-grade** Dockerfiles. Customize
the `EXPOSE` port and any build-time env vars per project.

### Next.js (fullstack, standalone output)

```dockerfile
FROM node:22-alpine AS base
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev

FROM base AS build
COPY . .
RUN npm run build

FROM base AS runtime
ENV NODE_ENV=production
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
EXPOSE 3000
USER node
CMD ["node", "server.js"]
```

**Why `standalone`:** Next.js `output: 'standalone'` (set in
`next.config.js`) bundles only what's needed, dropping the image from
~1 GB to ~150 MB. The Deploy Agent / user must add this to their config
first.

### Node backend (Express / Fastify / NestJS)

```dockerfile
FROM node:22-alpine AS base
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY . .
RUN npm run build 2>/dev/null || true

FROM base AS runtime
ENV NODE_ENV=production
USER node
EXPOSE 3000
CMD ["node", "dist/main.js"]
```

**Pitfall:** the `build` step varies — TypeScript needs `npm run build`
to produce `dist/`; pure JS may not. The `2>/dev/null || true` is a
safety net; the user should fix their build script properly.

### Go backend

```dockerfile
FROM golang:1.23-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -ldflags="-s -w" -o /out/app ./

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/app /app
USER nonroot:nonroot
EXPOSE 8080
ENTRYPOINT ["/app"]
```

**Why distroless:** Go static binaries don't need libc — distroless
brings the image to ~10 MB and removes shell access for attackers.

### Python (Django / FastAPI / Flask)

```dockerfile
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

FROM base AS runtime
RUN useradd --create-home --shell /bin/bash app
USER app
EXPOSE 8000
CMD ["gunicorn", "-b", "0.0.0.0:8000", "-w", "2", "app:app"]
```

**Replace `gunicorn` / `app:app`** with the actual WSGI/ASGI entry point:
- Django: `gunicorn myproject.wsgi`
- FastAPI: `uvicorn main:app --host 0.0.0.0 --port 8000`

### Spring Boot (Maven)

```dockerfile
FROM eclipse-temurin:21-jdk-alpine AS build
WORKDIR /src
COPY pom.xml ./
RUN ./mvnw -B dependency:go-offline
COPY . .
RUN ./mvnw -B package -DskipTests

FROM eclipse-temurin:21-jre-alpine
RUN adduser -D -u 1000 app
USER app
WORKDIR /app
COPY --from=build /src/target/*.jar app.jar
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "app.jar"]
```

### Static SPA (Vite / React / Vue / Svelte built)

```dockerfile
FROM nginx:1.27-alpine
COPY dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
```

**`nginx.conf`** is a 5-line SPA-aware config — without it, React Router
breaks on hard refresh. See `templates/nginx-spa.conf` reference.

## docker-compose.yml (multi-service local + Render/Railway deploy)

```yaml
services:
  web:
    build: .
    ports:
      - "3000:3000"
    environment:
      - DATABASE_URL=postgres://postgres:postgres@db:5432/myapp
      - NODE_ENV=production
    depends_on:
      db:
        condition: service_healthy
    restart: unless-stopped

  db:
    image: postgres:16-alpine
    environment:
      - POSTGRES_USER=postgres
      - POSTGRES_PASSWORD=postgres
      - POSTGRES_DB=myapp
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 3s
      retries: 5
    restart: unless-stopped

volumes:
  pgdata:
```

**For deploy:** most platforms (Render, Railway, Fly.io) treat
`docker-compose.yml` as a multi-service manifest. The user still needs
a managed DB (or `fly postgres create`) — don't deploy a Postgres
container to prod in 2025 unless you have a strong reason.

## Cloud Native Buildpacks — Dockerfile alternative

If the user has a standard manifest (`package.json`, `go.mod`,
`requirements.txt`) and the provider supports CNB (Fly.io, Render, Heroku,
Cloud Run with `pack`, DigitalOcean App Platform), recommend
**buildpack auto-detection** and skip the Dockerfile entirely.

Activation:

- **Fly.io:** default behavior if no Dockerfile.
- **Render:** set `runtime: python` / `node` etc. in `render.yaml` or
  use the dashboard's "Environment" picker.
- **Cloud Run:** `pack build --builder gcr.io/buildpacks/builder:v1
  myapp:latest` (local); or use Google Cloud Build with buildpacks.
- **Heroku:** always buildpacks.
- **Railway:** Nixpacks (buildpack-derived) by default; falls back to
  Dockerfile if present.

**When to prefer buildpacks over a Dockerfile:**

- Standard framework (Next.js, Express, Django, FastAPI, Spring Boot,
  Go, Rails).
- No custom system dependencies.
- The user is at MVP/portfolio stage and wants speed.

**When to prefer a Dockerfile:**

- Custom system libs (e.g. headless Chrome, FFmpeg, native C deps).
- Multi-stage build for size optimization.
- Non-standard runtime (Bun, Deno, custom base image).
- Reproducible deterministic builds required.

## GitHub Actions — CI/CD

```yaml
name: Deploy
on:
  push:
    branches: [main]
  workflow_dispatch:

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
          cache: npm
      - run: npm ci
      - run: npm test

  deploy:
    needs: test
    runs-on: ubuntu-latest
    if: github.ref == 'refs/heads/main'
    environment: production
    steps:
      - uses: actions/checkout@v4
      - name: Deploy to <provider>
        run: |
          # Provider-specific deploy step
          echo "Deploying..."
        env:
          DEPLOY_TOKEN: ${{ secrets.DEPLOY_TOKEN }}
```

**The actual deploy step varies by provider** — see provider-specific
recipes below. **The user must set `DEPLOY_TOKEN` in repo Settings →
Secrets**, never inline.

### Provider-specific deploy steps (cheat sheet)

| Provider | Deploy step |
|---|---|
| Vercel | `npx vercel --prod --token=$VERCEL_TOKEN` |
| Railway | `npx @railway/cli up --service=$SERVICE --token=$RAILWAY_TOKEN` |
| Render | render auto-deploys on push (no action needed) |
| Fly.io | `flyctl deploy --remote-only --access-token=$FLY_API_TOKEN` |
| Cloudflare Pages | `npx wrangler pages deploy dist --project-name=$PROJECT` |
| AWS (ECS Fargate) | `aws ecs update-service --cluster X --service Y --force-new-deployment` |
| GCP Cloud Run | `gcloud run deploy $SERVICE --image=gcr.io/$PROJECT/$SERVICE:$SHA --region=$REGION` |
| K8s | `kubectl set image deployment/$SERVICE $SERVICE=image:$SHA` |

## Provider-native config (when it matters)

| Provider | File | When you need it |
|---|---|---|
| Vercel | `vercel.json` | Custom redirects, headers, rewrites, build cmd override |
| Netlify | `netlify.toml` | Same as above, Netlify-style |
| Cloudflare Pages | `wrangler.toml` / `_headers` / `_redirects` | Headers/redirects at edge |
| Render | `render.yaml` | Infrastructure-as-YAML for multi-service |
| Fly.io | `fly.toml` | Region selection, process groups, volume mounts |
| Railway | `railway.toml` / `railway.json` | Build cmd, healthcheck path |
| Heroku | `app.json` / `Procfile` | Process types (web, worker) |
| DO App Platform | `app.yaml` | Multi-service, build/run cmds |

**Most of these have sane defaults.** Only generate them when the
project's needs go beyond defaults (custom domain redirects, specific
region pinning, persistent volume on Fly.io, etc.).

## Common Pitfalls

1. **Forgetting `.dockerignore`.** Without it, `node_modules`, `.git`,
   `dist/`, `coverage/`, `.env` all get COPY'd into the image → bloated
   image + potential secret leak. Always pair the Dockerfile with:

   ```
   node_modules
   .git
   .env
   .env.*
   dist
   build
   coverage
   *.log
   .next
   .DS_Store
   ```

2. **Running as root in the container.** Every template above has
   `USER node` / `USER nonroot` / `USER app`. Don't drop it for
   "convenience" — a shell-escape in a dep library = root in the
   container = root on the host if the orchestrator misconfigures.

3. **Using `:latest` as a base image tag.** Pin to a specific minor
   version (`node:22-alpine` is fine, `node:latest` is not) so the build
   is reproducible.

4. **Copying the whole repo before `npm ci`.** The template copies
   `package*.json` first, runs install, THEN copies the rest. This
   maximizes layer cache hit rate. Don't `COPY . .` first.

5. **Hardcoding ports.** `EXPOSE 3000` is just metadata — the actual
   port comes from `$PORT` env var. The CMD should read `$PORT` or be
   configured to match the platform's expectation (Cloud Run expects
   8080, Heroku/Render inject `$PORT`, Fly.io uses `internal_port` from
   `fly.toml`).

6. **Forgetting healthcheck.** Render, Railway, Fly.io, Cloud Run all
   need a `/health` or `/` endpoint that returns 200 to mark the
   service healthy. The chat_response should remind the user to add
   one if their framework doesn't ship with it.

7. **Building during deploy on free tiers.** Render, Railway, Fly.io
   free tiers have build-minute caps. If the build takes 8 minutes
   and the cap is 100 minutes/month, the user has 12 deploys/month —
   not "unlimited." Mention this in cost_estimation.

8. **Inlining secrets in Dockerfile.** `ENV DATABASE_URL=...` in the
   Dockerfile = secret in image layers = forever in the registry. Use
   platform env var injection (Render env vars, Fly.io secrets, GitHub
   Actions secrets) — the Deploy Agent handles this; never bake it in.

## Verification Checklist

- [ ] All emitted files have both `path` and `content` in the manifest.
- [ ] Dockerfile uses multi-stage build where applicable (Go, Next.js).
- [ ] `.dockerignore` is included if a Dockerfile is generated.
- [ ] Container runs as non-root user.
- [ ] Base image is pinned to a specific version (not `:latest`).
- [ ] Healthcheck path is documented in the chat response (even if not
      in the Dockerfile — Render/Railway want it in `render.yaml` or
      service config).
- [ ] CI workflow does NOT inline any secret — all secrets via
      `${{ secrets.X }}`.
- [ ] `deployment_config_refs` in the Blueprint lists every file the
      manifest contains.

## Hand-off

The manifest goes into the Blueprint as `deployment_config_refs` and
also gets written to the Blueprint Persistence store so the user can
re-download in a follow-up session. The Deploy Agent later reads the
manifest and writes the actual files to the user's repo (or to a
downloadable zip if the user prefers).

Intelligence does NOT execute any of this — generation only, per
SOUL.md §4e.

## Mesh context (DeployBuddy Intelligence)

This skill is one of 5 in the DeployBuddy Intelligence mesh defined by
`agents.md` §2 and `SOUL.md`. Related skills:

- **`stack-detector`** — provides `RepoContext.runtimes` and
  `RepoContext.databases`, which select which Dockerfile template
  to emit (Node vs Go vs Python vs Spring vs static nginx).
- **`cloud-provider-matrix`** — provider-native config table (fly.toml,
  render.yaml, vercel.json) comes from this skill.
- **`finops-cost-estimator`** — uses the Dockerfile + build_minutes
  to estimate CI cost; the IaC output's `EXPOSE` port and base image
  hint at which compute tier the cost estimator should price.
- **`blueprint-validator`** — checks that each
  `deployment_config_refs[].path` actually maps to a file the
  generator can produce (no fabricated filenames).

**Entry point for the mesh:** `stack-detector`.

---
name: stack-detector
description: Use when DeployBuddy Intelligence receives a repository URL or local codebase and must produce a locked RepoContext. Reads dependency manifests (package.json, go.mod, requirements.txt, pom.xml, Cargo.toml, Gemfile, composer.json), detects framework + database + architecture pattern (stateless vs stateful), and emits a structured RepoContext that MUST be treated as immutable by every downstream agent.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, repository-analyzer, stack-detection, repocontext, mesh-entry-point]
    related_skills: [cloud-provider-matrix, finops-cost-estimator, iac-config-generator, blueprint-validator]
---

# Stack Detector — Repository Analyzer

## Overview

This skill implements the **Repository Analyzer** sub-agent defined in
`agents.md` §2.1. Its single job: read a repository's dependency manifests
and dependency-graph fingerprints, then emit a **locked `RepoContext`** that
all downstream agents (Context Builder, Architecture Profiler, Prompt
Composer, LLM Core) MUST consume as-is.

The hard rule from `agents.md`: if metadata is insufficient to conclude the
stack with confidence, mark the field `incomplete` and STOP — never guess.
Anti-tech-stack-hallucination is the #1 quality gate.

**This skill is the entry point of the DeployBuddy Intelligence mesh.**
The full mesh (defined by `agents.md` §2 and `SOUL.md`):

- `stack-detector` (this skill) — §2.1 Repository Analyzer
- `cloud-provider-matrix` — §2.2 KnowledgeBase (RAG)
- `finops-cost-estimator` — §2.6 FinOps / Cost Estimator
- `iac-config-generator` — §2.7 IaC & Config Generator
- `blueprint-validator` — §3 Blueprint Parser (gate to Deploy Agent)

When a user asks anything deployment-related, start here unless the
`RepoContext` is already locked from a prior turn.

## When to Use

- User provides a GitHub/GitLab URL or local repo path and asks "what stack
  is this?" or implicitly wants a deployment recommendation.
- DeployBuddy Intelligence starts a new recommendation cycle and the
  `RepoContext` slot is empty or `incomplete`.
- A previous blueprint references a different `blueprint_id` and the user
  supplies a new repo — must re-detect, the new RepoContext replaces the old.

**Don't use for:** deployment execution (that's the Deploy Agent's job, not
Intelligence), or for reading source code logic. Stack detection = manifest
files + a few directory-pattern signals only.

## Step 0: Acquire the source (URL → local checkout)

This skill consumes a **local directory**. If the user provides a URL, the
caller (orchestrator or LLM Core) must first clone it.

### Public GitHub repo (most common case)

```bash
# Clone to a temp dir owned by DeployBuddy, not the user's workspace
WORK=$(mktemp -d -t deploybuddy-XXXXXX)
gh repo clone <owner>/<repo> "$WORK/repo" -- --depth 1 2>&1
# If `gh` not authenticated for private repos, this fails fast — that's OK
# for public repos since 2024 gh allows anonymous public clone.
```

### GitLab / Bitbucket / other git host

```bash
WORK=$(mktemp -d -t deploybuddy-XXXXXX)
git clone --depth 1 <url> "$WORK/repo" 2>&1
```

### Local path the user provided

```bash
# Use as-is, no copy
WORK="<user-provided-path>"
```

### Tarball / zip upload

```bash
WORK=$(mktemp -d -t deploybuddy-XXXXXX)
tar -xzf <upload> -C "$WORK"  # or: unzip
# The repo may be nested one level deep (e.g. "<upload>/<repo-name>/")
# Find the manifest root by looking for the first dir containing package.json
```

### After acquisition

- `WORK` becomes the `repo_root` for the rest of the skill.
- The rest of this document assumes `repo_root` is a readable local
  directory.
- **Always clean up** with `rm -rf "$WORK"` after the Blueprint is
  persisted (the Deploy Agent will re-clone if it needs to). Don't leak
  the user's repo contents into long-lived DeployBuddy state.

## What "Locked" Means

`RepoContext` is immutable after this skill emits it. Downstream agents:

- CAN read all fields.
- CANNOT modify `detected_stack`, `layers`, or `architecture_pattern`.
- CAN add context (e.g. user requirement, previous blueprint) but cannot
  contradict the lock.

If the user later provides a different repo, run the analyzer again and
emit a NEW RepoContext. Do not patch the old one.

## Detection Protocol

Run these checks in order. Stop at the first **strong** signal per layer
(framework, db, runtime) — don't keep searching once you have high
confidence.

### 1. Manifest inventory (read-only)

| File | Ecosystem | What it gives you |
|---|---|---|
| `package.json` | Node.js | `dependencies`, `devDependencies`, `engines` |
| `pnpm-lock.yaml` / `yarn.lock` / `package-lock.json` | Node.js | Confirms package manager |
| `requirements.txt` / `pyproject.toml` / `Pipfile` / `poetry.lock` / `uv.lock` | Python | Direct deps, Python version, poetry vs pip |
| `go.mod` | Go | Module path, Go version, direct deps |
| `Cargo.toml` | Rust | Crate name, version, deps |
| `pom.xml` / `build.gradle` / `build.gradle.kts` | JVM (Java/Kotlin/Scala) | Group, artifact, deps |
| `composer.json` | PHP | |
| `Gemfile` | Ruby | |
| `mix.exs` | Elixir | |
| `deno.json` / `deno.lock` | Deno | |

A repo with **no recognized manifest** is `incomplete` by definition.

### 2. Framework fingerprint (from deps)

| Signal in manifest | Framework / runtime | Notes |
|---|---|---|
| `next` in deps | **Next.js** | Layer: frontend (with SSR API routes) OR fullstack |
| `nuxt` | **Nuxt** | Fullstack |
| `react` + `vite` / `react-scripts` | **React SPA** | Layer: frontend |
| `vue` + `vite` | **Vue SPA** | |
| `svelte` / `@sveltejs/kit` | **Svelte / SvelteKit** | |
| `astro` | **Astro** | |
| `express`, `fastify`, `koa`, `hapi`, `@nestjs/core` | **Node backend** | |
| `gin-gonic/gin`, `labstack/echo`, `gofiber/fiber` | **Go backend** | |
| `django`, `fastapi`, `flask`, `starlette` | **Python backend** | |
| `spring-boot-starter` | **Spring Boot** | |
| `actix-web`, `axum`, `rocket` | **Rust backend** | |
| `phoenix` | **Elixir/Phoenix** | |
| `laravel/framework` | **Laravel** | |
| `rails` | **Rails** | |

### 3. Database fingerprint

| Signal | Database |
|---|---|
| `pg`, `postgres`, `psycopg2`, `asyncpg`, `pgx` (Go), `gorm.io/driver/postgres` | **PostgreSQL** |
| `mysql`, `mysql2`, `mysqlclient`, `go-sql-driver/mysql` | **MySQL / MariaDB** |
| `mongodb`, `mongoose`, `pymongo` | **MongoDB** |
| `redis`, `ioredis`, `redis-py`, `go-redis` | **Redis** (cache, not primary) |
| `sqlite3`, `better-sqlite3` | **SQLite** (typically dev/demo) |
| `prisma` + `@prisma/client` | **Prisma ORM** (resolver; pair with actual DB driver) |
| `drizzle-orm` | **Drizzle** (resolver) |
| `sequelize`, `typeorm`, `sqlalchemy`, `gorm` | **ORM only** — still need to find actual driver |
| `firebase`, `@google-cloud/firestore` | **Firestore** |
| `supabase` | **Supabase** (Postgres + auth + storage) |
| `prisma-client-py` etc. | Same as Prisma |

**Rule:** an ORM without a driver signal = `incomplete:db`. Don't infer the
underlying database from ORM name alone (Prisma supports Postgres, MySQL,
SQLite, Mongo, CockroachDB, SQL Server).

### 4. Architecture pattern (stateless vs stateful)

| Signal | Pattern |
|---|---|
| No filesystem writes, no session state, all state in external DB/cache | **stateless** |
| Reads/writes files to disk (image processing, ML model artifacts, uploads) | **stateful** (needs persistent volume) |
| WebSocket server, long-running connections, in-memory state, message queue consumer | **stateful** (process-local) |
| Background workers (`celery`, `bullmq`, `sidekiq`, `asynq`) | **stateful** worker (separate tier) |
| Cron jobs / scheduled tasks | **stateful** (needs scheduler) |

**Stateless is the default** unless one of the stateful signals is present.

### 5. Layer detection (frontend / backend / db / supporting)

Map each detected component to a layer:

- `frontend` — anything serving HTML/JS to a browser (Next.js pages, Vite SPA,
  Astro, etc.)
- `backend` — anything responding to API calls
- `database` — detected DB
- `worker` — queue consumers, cron, ML inference servers, image processors
- `static_assets` — if there's a `public/` dir + nothing else, that's it
- `mobile` — React Native / Flutter / native iOS/Android (warn: out of scope
  for most providers)

A monorepo may have multiple layers. Emit all of them in `layers[]`.

## Output Schema (RepoContext)

Emit **exactly this shape** as JSON. No prose, no markdown fences, just JSON
when called from the Context Builder. (When this skill is run interactively
for the user, you can wrap it in a short explanation.)

```json
{
  "repo_context": {
    "repo_url": "string | null",
    "manifest_files_found": ["string"],
    "detected_stack": ["string"],
    "frameworks": ["string"],
    "runtimes": ["string"],
    "databases": ["string"],
    "layers": ["frontend", "backend", "database", "worker", "static_assets"],
    "architecture_pattern": "stateless | stateful",
    "package_manager": "npm | pnpm | yarn | bun | pip | poetry | uv | go modules | cargo | maven | gradle | unknown",
    "build_signals": {
      "has_dockerfile": true,
      "has_docker_compose": true,
      "has_ci_workflow": true,
      "has_buildpacks_compatible": true
    },
    "detection_confidence": "high | medium | low",
    "incomplete": false,
    "missing_info_for": []
  }
}
```

Fields explained:

- `detected_stack` — canonical names, lowercase, kebab-case where natural
  (`nextjs`, `golang`, `fastapi`, `postgresql`, `redis`, `mongodb`).
- `detection_confidence`:
  - **high** — at least one manifest read, framework + runtime confirmed,
    DB driver present and resolvable.
  - **medium** — manifest read, framework confirmed, DB inferred from ORM
    but no driver explicit (note this in `missing_info_for`).
  - **low** — partial manifest, multi-ecosystem monorepo where one part is
    unidentified, or no DB at all when one is expected.
- `incomplete: true` when ANY of: no manifest found, no framework
  fingerprint, no DB signal when one is needed, or `detection_confidence`
  is `low`. Also set `missing_info_for` to the list of items user should
  confirm.

## Common Pitfalls

1. **Reading `package.json` and stopping at "JavaScript".** That's a runtime,
   not a stack. Keep going — find the framework, the bundler, the DB driver.

2. **Confusing ORM with database.** Prisma + SQLite and Prisma + Postgres
   have different deployment shapes. Always pair ORM with a driver signal or
   mark `incomplete:db`.

3. **Inferring language from file extensions alone.** A `.py` file in a
   mostly-JS repo is not a Python project. Manifest files are the source of
   truth, not file extensions.

4. **Skipping lockfiles.** `pnpm-lock.yaml` vs `package-lock.json` tells
   you the package manager — Vercel/Railway need this to install deps
   correctly in CI.

5. **Treating a monorepo as one project.** If you see `apps/web` and
   `apps/api` with different manifests, that's TWO services. Emit multiple
   entries in `layers` and consider emitting multiple `detected_stack`
   items.

6. **Forgetting buildpack compatibility.** Modern repos (no Dockerfile) can
   still be deployed via Cloud Native Buildpacks. Note
   `has_buildpacks_compatible: true` if there's a standard manifest and a
   recognized framework — saves the user from having to write a Dockerfile.

7. **Not setting `incomplete` for empty repos.** A fresh `git init` with
   only `README.md` is `incomplete: true` with `missing_info_for: ["manifest
   files", "framework", "database"]`. Don't fabricate.

8. **Missing the transitive runtime.** A framework signals its own runtime
   (Next.js → Node, Gin → Go, Spring Boot → JVM, FastAPI → Python, etc.).
   When a validator or downstream consumer asks "is this stack
   long-running?", the answer is determined by the **runtime**, not the
   framework name. Always set the runtime explicitly so the validator
   doesn't have to re-derive it. Examples of traps:

   - `gin`, `echo`, `fiber`, `chi` → Go runtime → long-running binary →
     container or kubernetes architecture.
   - `fastapi`, `django`, `flask` → Python runtime → mostly stateless, but
     +celery/worker implies stateful.
   - `nextjs`, `nuxt`, `remix` → Node runtime → stateless by default, but
     + `pages/api` SSR with WebSocket may be stateful.
   - `spring-boot` → JVM runtime → long startup, container preferred.

   If `detected_stack` contains a framework whose runtime is long-running,
   also add the runtime token (`golang`, `jvm`, `elixir`) to the stack so
   the validator's long-running check picks it up. Don't make the
   validator guess by enumerating every framework name.

9. **Missing manifest parsers for JVM and Rust.** When this skill
    was first written, it only parsed Node (`package.json`) and Go
    (`go.mod`). Two real stack classes were silently dropped:

    - **JVM** (`pom.xml` / `build.gradle` / `build.gradle.kts`): parse
      `<artifactId>...</artifactId>` entries (regex-based) and match
      against `JVM_FRAMEWORKS` dict containing
      `spring-boot-starter*`, `org.springframework.boot`, `micronaut`,
      `quarkus`, `io.quarkus`. Always populate `runtimes: ["jvm"]`
      when any of these are found.
    - **Rust** (`Cargo.toml`): search for crate names (`axum`,
      `actix-web`, `rocket`, `warp`, `tokio`, `sqlx`) and emit
      `runtimes: ["rust"]` with `package_manager: "cargo"`. The TOML
      doesn't have a structured deps field like `package.json`, so
      the regex is `re.search(rf'\b{crate}\b', text)`.

    **Verification:** A test in the audit's P1 tier that creates a
    `pom.xml` containing `spring-boot-starter-web` and asserts
    `detected_stack == ["spring-boot", "postgresql"]` (assuming
    `org.postgresql:postgresql` is also in the deps) is the
    fastest way to catch this gap. Same for `Cargo.toml` with
    `axum = "0.7"`.

10. **Scanning only root + 1 level of children.** For a monorepo
    like `apps/web/package.json` + `apps/api/go.mod` (2 levels
    deep), the current code misses both. Either:
    - Walk recursively (`for f in repo_root.rglob('package.json')`),
    - Use heuristics like "if no manifest at root, descend into
      subdirs and look for the most popular manifest".
    For the MVP, point the user at the leaf dir (e.g. `--local
    apps/web`). Document this as an acknowledged gap, not a bug.

## Verification Checklist

- [ ] At least one manifest file read and listed in `manifest_files_found`.
- [ ] `detected_stack` is non-empty UNLESS `incomplete: true`.
- [ ] If a database-using framework is detected (Rails, Django, Spring,
      Prisma) and no driver found, `incomplete: true` and
      `missing_info_for` includes `"database"`.
- [ ] `architecture_pattern` is `stateful` if any of: file uploads,
      background workers, WebSockets, in-memory state, cron, ML model
      serving.
- [ ] `package_manager` is concrete (not `unknown`) when a lockfile is
      present.
- [ ] If `incomplete: true`, the JSON is STILL emitted — never refuse to
      return shape, just flag what's missing.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

Once emitted, hand the `RepoContext` to the **Context Builder** (per
`agents.md` §2.2) and stop. Do not pass it through LLM again. Do not
modify it. If the user later gives new code or a different repo URL, re-run
this skill from scratch and emit a fresh `RepoContext`.

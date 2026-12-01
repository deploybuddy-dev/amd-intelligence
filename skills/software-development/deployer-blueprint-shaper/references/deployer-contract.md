# Deployer Contract — Go Source Reference

Distilled from the actual Go source code at
`deployer/src/models/appModels.go`, `deployer/src/internal/deploy/orchestrator.go`,
and `deployer/src/internal/provider/*.go`. This is the **authoritative
contract** any Intel-side generator must conform to.

## Endpoint

```
POST {DEPLOYER_URL}/api/deployments
Content-Type: application/json
```

Default `DEPLOYER_URL` is `http://localhost:8080`. Override via
`DEPLOYER_URL` env var. The Go server reads `PORT` (default `8080`).

Health check: `GET {DEPLOYER_URL}/health` and `GET {DEPLOYER_URL}/api/health`
both return `{"status": "ok"}`.

## Request Schema (verbatim from `appModels.go`)

```go
type DeploymentRequest struct {
    Blueprint   Blueprint                    `json:"blueprint"`
    Credentials map[string]map[string]string `json:"credentials,omitempty"`
    APIKeys     map[string]map[string]string `json:"apiKeys,omitempty"`
    Options     DeploymentOptions            `json:"options,omitempty"`
}

type DeploymentOptions struct {
    DryRun bool `json:"dryRun,omitempty"`
}

type Blueprint struct {
    Version      string                `json:"version" binding:"required"`  // must be "1.0"
    Metadata     BlueprintMetadata     `json:"metadata,omitempty"`
    Project      ProjectBlueprint      `json:"project" binding:"required"`
    Services     []ServiceBlueprint    `json:"services" binding:"required"`
    Verification VerificationBlueprint `json:"verification,omitempty"`
}

type ServiceBlueprint struct {
    ID          string            `json:"id" binding:"required"`
    Type        string            `json:"type" binding:"required"`     // frontend|backend|database|ai
    Provider    string            `json:"provider" binding:"required"` // see provider set below
    Framework   string            `json:"framework,omitempty"`
    Engine      string            `json:"engine,omitempty"`             // postgres
    Version     string            `json:"version,omitempty"`            // 16
    Repository  *RepositorySpec   `json:"repository,omitempty"`
    Build       *BuildSpec        `json:"build,omitempty"`
    Runtime     *RuntimeSpec      `json:"runtime,omitempty"`
    Environment map[string]string `json:"environment,omitempty"`
    DependsOn   []string          `json:"dependsOn,omitempty"`
}

type RepositorySpec struct {
    URL    string `json:"url" binding:"required"`
    Branch string `json:"branch,omitempty"`
    Root   string `json:"root,omitempty"`
}

type BuildSpec struct {
    Install string `json:"install,omitempty"`
    Build   string `json:"build,omitempty"`
    Output  string `json:"output,omitempty"`
}

type RuntimeSpec struct {
    Port int `json:"port,omitempty"`
}

type VerificationBlueprint struct {
    HealthChecks []HealthCheckSpec `json:"healthChecks,omitempty"`
}

type HealthCheckSpec struct {
    Service        string `json:"service" binding:"required"`
    Path           string `json:"path,omitempty"`
    ExpectedStatus int    `json:"expectedStatus,omitempty"`
}
```

## Validated Provider Set (Deployer)

From `orchestrator.go` line 44-52:

```go
providers: map[string]provider.Deployer{
    "modal":    modal.New(httpClient),
    "neon":     neon.New(httpClient),
    "netlify":  netlify.New(httpClient),
    "railway":  railway.New(httpClient),
    "render":   render.New(httpClient),
    "supabase": supabase.New(httpClient),
    "vercel":   vercel.New(httpClient),
}
```

**Provider keys are lowercase strings.** Any other value → Deployer returns
`status: "failed"` with error like
`"unknown provider: <name>"`.

**Any non-DB service without `repository.url` → rejected with:**
`"service <id> membutuhkan repository.url"`.

## Response Schema

```go
type DeploymentResponse struct {
    ID          string                    `json:"id"`
    Project     string                    `json:"project"`
    Environment string                    `json:"environment,omitempty"`
    Status      string                    `json:"status"`  // running|succeeded|failed
    StartedAt   time.Time                 `json:"startedAt"`
    FinishedAt  *time.Time                `json:"finishedAt,omitempty"`
    Services    []ServiceDeploymentResult `json:"services"`
    Error       string                    `json:"error,omitempty"`
}

type ServiceDeploymentResult struct {
    ServiceID  string              `json:"serviceId"`
    Type       string              `json:"type"`
    Provider   string              `json:"provider"`
    Status     string              `json:"status"`  // running|succeeded|failed
    StartedAt  time.Time           `json:"startedAt"`
    FinishedAt *time.Time          `json:"finishedAt,omitempty"`
    Resource   *DeploymentResource `json:"resource,omitempty"`
    Outputs    map[string]string   `json:"outputs,omitempty"`
    Error      string              `json:"error,omitempty"`
}

type DeploymentResource struct {
    ID           string            `json:"id,omitempty"`
    Name         string            `json:"name,omitempty"`
    Provider     string            `json:"provider,omitempty"`
    URL          string            `json:"url,omitempty"`
    DashboardURL string            `json:"dashboardUrl,omitempty"`
    Metadata     map[string]string `json:"metadata,omitempty"`
}
```

## Cross-Service Reference Format

The orchestrator resolves `${serviceId.outputName}` patterns in
`service.environment` by looking up the deployed service's
`resource`/`outputs` field. **Exact format is strict**:
`${a-zA-Z0-9_-}+\.[a-zA-Z0-9_-]+}`. Other formats (`$serviceId.outputName`,
`${serviceId_outputName}`) are NOT resolved and the deploy will fail with
`"environment X mereferensikan output Y yang tidak tersedia"`.

| Source service | Available outputs |
|---|---|
| neon | `connectionString`, `DATABASE_URL` |
| supabase | `url`, `connectionString`, `DATABASE_URL` |
| vercel | `url` |
| netlify | `url` |
| render | `url` (if Render returns public URL) or `publicUrl` if sent in apiKeys |
| railway | `url` only if `publicUrl` is in apiKeys.railway |
| modal | `url` (currently points to Modal dashboard) |

## Per-Provider Credentials (`apiKeys` map)

| Provider | Required keys | Optional keys |
|---|---|---|
| vercel | `token` | `teamId` |
| netlify | `token` | `accountId`, `teamId` |
| render | `token`, `ownerId` | `workspaceId`, `serviceType`, `startCommand`, `plan`, `region`, `publicUrl` |
| railway | `token` | `publicUrl` |
| neon | `apiKey` (or `token`) | `region` |
| supabase | `accessToken`, `organizationSlug`, `databasePassword` | `region` |
| modal | `tokenId`, `tokenSecret` | `entrypoint`, `environment` |

Credentials are validated by `provider.Credential()` and
`provider.RequireCredential()` in `internal/provider/provider.go`. Missing
required keys raise a `ValidationError` (HTTP 400).

## Validation Pipeline (from `orchestrator.go`)

1. `o.validate(request)` — checks every non-DB service has `repository.url`.
2. `o.sortedServices(services)` — topological sort respecting `dependsOn`.
   Cycle → error.
3. Per-service `resolveEnvironment(env, outputsByService)` — expands
   `${serviceId.outputName}` references. Missing output → error.
4. `dryRun: true` → returns `dryRunResult()` without calling provider API.
5. Real run → `provider.Deploy(ctx, deployInput)` per service in
   topological order.

## Failure Modes (Observed)

- **Missing apiKey for used provider** → `"credential untuk provider %q wajib berisi salah satu key: ..."`
- **Empty `apiKeys` and `dryRun: false`** → Deployer returns 400 with validation error.
- **Bad token (401/403)** → returns 502 (BadGateway) with the provider's error body.
- **Network timeout (60s)** → 502; orchestrator returns `Status: "failed"`.
- **Cycle in dependsOn** → orchestrator's `sortedServices` returns an error
  before any provider call.

## Cross-Service Build Defaults (used by shaper)

Verified from shaper tests in `scripts/shape_and_deploy.py`:

| Framework | install | build | output | port |
|---|---|---|---|---|
| nextjs | `npm install` | `npm run build` | `.next` | 3000 |
| react / vue / svelte / astro | `npm install` | `npm run build` | `dist` | 3000 |
| express / fastify / nestjs | `npm install` | — | — | 3000 |
| fastapi / flask / django | `pip install -r requirements.txt` | — | — | 8000 |
| gin / echo / fiber / chi | — | `go build -o app .` | `app` | 8080 |
| spring-boot | — | `./mvnw package` | `target/*.jar` | 8080 |
| axum / actix-web / rocket | — | `cargo build --release` | `target/release/app` | 8080 |

## When this contract changes

If a future commit to `deployer/src/models/appModels.go` adds/removes
fields:

1. Re-read this file.
2. Update `deployer-blueprint-shaper/scripts/shape_and_deploy.py` to
   emit the new shape.
3. Add the change to `references/deployer-contract.md` (this file).
4. Add a smoke test that POSTs the new shape to a running Deployer and
   verifies the response is `status: "succeeded"` or
   `status: "failed"` (controlled).

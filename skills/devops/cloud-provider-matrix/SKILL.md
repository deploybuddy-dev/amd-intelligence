---
name: cloud-provider-matrix
description: Use when DeployBuddy Intelligence needs the KnowledgeBase (RAG) view of cloud deployment providers — Vercel, Railway, Render, Fly.io, Cloudflare Pages/Workers, AWS, GCP, Azure, DigitalOcean App Platform, Hetzner — with pricing, regions, free tiers, hidden costs (egress, build minutes, IP), and stack compatibility. The source of truth for the Provider Comparison Matrix in every Blueprint.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, knowledge-base, rag, cloud-providers, pricing, regions]
    related_skills: [stack-detector, finops-cost-estimator, iac-config-generator, blueprint-validator]
---

# Cloud Provider Matrix — Knowledge Base (RAG)

## Overview

This skill is the **KnowledgeBase** referenced in `agents.md` §2.2 (Context
Builder input). It is the RAG layer that the Architecture Profiler and
FinOps Cost Estimator read from when generating recommendations.

It contains a **hand-curated matrix of 10 deployment targets** with:

- Pricing model (free tier, then usage-based)
- Stack compatibility (which frameworks each one supports natively)
- Region list (geography + latency hints)
- Hidden costs (egress, build minutes, public IPv4, cold starts, fixed
  minimums)
- Maintenance effort (managed vs DIY)
- Scalability ceiling (when you outgrow the free tier or hobby plan)

> **Data freshness:** Pricing changes often. Treat the numbers below as
> order-of-magnitude, not invoices. Always cite the source URL when used
> in a recommendation and suggest the user verify the live pricing page
> before committing.

## When to Use

- Building a Provider Comparison Matrix in a Blueprint (mandatory per
  `agents.md` §2.3 — minimum 5 providers for MVP).
- Architecture Profiler needs to filter "which providers can actually run
  this stack?" — e.g. don't recommend Cloudflare Pages for a Spring Boot
  backend.
- FinOps Cost Estimator needs unit prices (per-GB egress, per-CPU-hour,
  per-GB-month storage) to build the cost breakdown.
- The user asks "where should I host this?" and you need to make a single
  opinionated pick with side-by-side comparison.

**Don't use for:** provisioning (Deploy Agent's job), actually running
`terraform apply`, or pricing for non-deployment services (databases-as-a-
service-only prices, ML inference pricing, etc. — covered separately).

## The Matrix

### Quick reference

| Provider | Best for | Free tier | Hidden costs to flag | Maintenance |
|---|---|---|---|---|
| **Vercel** | Next.js, frontend-heavy | Hobby: 100 GB egress, 100 GB-hr serverless | Egress overage, image optimization, seat licenses | Low (managed) |
| **Railway** | Fullstack monorepos, Node/Go/Python | $5 trial credit; no permanent free | Egress on usage plan, no permanent free tier (post-2024) | Low |
| **Render** | Web services, cron, background workers | Free for static + 750 hr/mo web (sleeps after 15 min idle) | Always-on upgrade, persistent disk add-on, egress | Low |
| **Fly.io** | Latency-sensitive apps, multi-region, Go/Rust/Node | Free allowance: 3 shared VMs, 3 GB storage, 160 GB egress | IPv4 $2/mo after first, persistent volumes billed, Anycast | Medium |
| **Cloudflare Pages + Workers** | Static + edge functions, low-latency read-heavy | Unlimited static, 100k req/day Workers | Workers CPU-time limit (10ms free plan), KV/D1 reads | Low |
| **AWS (ECS Fargate / App Runner / Beanstalk)** | Production at scale, compliance | 12-month free tier only | Egress (~$0.09/GB after 100GB), NAT gateway, ALB hours, data transfer between AZs | High |
| **GCP (Cloud Run / App Engine / GKE)** | Serverless containers, data/ML adjacent | Cloud Run: 2M req/mo free | Egress to internet, Cloud SQL instance hours, Artifact Registry | Medium-High |
| **Azure (App Service / Container Apps / AKS)** | Enterprise .NET, hybrid cloud | 12-month free + $200 credit | Egress, App Service plan minimum, App Insights | High |
| **DigitalOcean App Platform** | Simple PaaS, predictable pricing | $0 hobby tier (static) → $5/mo basic | Bandwidth overage (~$0.02/GB), build minute overage | Low |
| **Hetzner Cloud (via Coolify / Docker)** | Cost-sensitive, EU-strong, self-managed | None (but cheapest VMs: €4/mo for 2 vCPU/4GB) | You manage it; backups + snapshots + load balancer all extra | High (self-managed) |

### Stack compatibility quick-check

| Stack pattern | Vercel | Railway | Render | Fly.io | CF Pages+Workers | AWS | GCP | DO | Hetzner |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| **Next.js (fullstack)** | ✅ best | ✅ | ✅ | ✅ | ⚠ Workers only | ✅ | ✅ | ✅ | ✅ |
| **Vite/React/Astro static** | ✅ | ⚠ | ✅ | ⚠ | ✅ best | ✅ | ✅ | ✅ | ✅ |
| **Node backend (Express/Fastify/NestJS)** | ⚠ API routes only | ✅ | ✅ | ✅ | ⚠ Workers | ✅ | ✅ | ✅ | ✅ |
| **Golang backend** | ❌ | ✅ | ✅ | ✅ | ⚠ Workers | ✅ | ✅ | ✅ | ✅ |
| **Python (Django/FastAPI/Flask)** | ❌ | ✅ | ✅ | ✅ | ⚠ Workers | ✅ | ✅ | ✅ | ✅ |
| **Spring Boot / JVM** | ❌ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ | ✅ |
| **Rust (Axum/Actix)** | ❌ | ✅ | ✅ | ✅ | ⚠ Workers | ✅ | ✅ | ✅ | ✅ |
| **PHP (Laravel)** | ❌ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ | ✅ |
| **Elixir/Phoenix** | ❌ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ | ✅ |
| **Long-running WebSocket** | ⚠ | ✅ | ✅ | ✅ best | ❌ | ✅ | ✅ | ✅ | ✅ |
| **Background workers / cron** | ⚠ | ✅ cron | ✅ cron | ✅ | ❌ | ✅ | ✅ | ✅ cron | ✅ |
| **ML model serving (GPU)** | ❌ | ⚠ | ⚠ | ⚠ | ❌ | ✅ best | ✅ | ❌ | ⚠ |

Legend: ✅ = native, good fit. ⚠ = works with caveats. ❌ = not a real option.

## Hidden Cost Reference (the part beginners forget)

These are the line items that show up at month-end and ruin the "free
tier" expectation. Always include the relevant ones in `cost_estimation`.

| Cost | Where it bites | Typical price |
|---|---|---|
| **Egress bandwidth** | AWS, GCP, Azure, DO, Hetzner | $0.05–$0.09/GB after free quota |
| **Public IPv4** | Fly.io (after 1 free), AWS, GCP, Azure, Hetzner | $2–$4/mo per address |
| **Build minutes** | Vercel, Netlify, DO App Platform | $0.01–$0.05/min overage |
| **Serverless invocations** | Vercel, Cloudflare Workers (paid), AWS Lambda | $0.20–$2.00 per million |
| **Cold start latency** | Lambda, Cloud Run, Workers (free plan) | UX cost, not $ cost |
| **Managed DB instance hours** | AWS RDS, GCP Cloud SQL, DO Managed | $15–$200+/mo minimum |
| **Connection pooling (PgBouncer)** | Heroku, Railway, AWS | Add-on: $5–$50/mo |
| **Log retention** | CloudWatch, GCP Logging, Datadog | Often the surprise big number |
| **Secrets manager calls** | AWS KMS, Vault | Per-call pricing adds up at scale |
| **TLS certificate overage** | Some PaaS | Usually free via Let's Encrypt |

## Region reference

Match `user_requirement.target_region` to provider region codes. Default
recommendation: pick the region closest to the **target users**, not
closest to the developer.

| Region (common) | Vercel | Railway | Render | Fly.io | AWS | GCP | DO | Hetzner |
|---|---|---|---|---|---|---|---|---|
| US East (N. Virginia / Ohio) | `iad1` | ✅ | `oregon` / `ohio` | `iad` | `us-east-1` | `us-east4` | `nyc3` | ❌ |
| US West (Oregon / LAX) | `sfo1` | ✅ | `oregon` | `sjc` | `us-west-2` | `us-west1` | `sfo3` | ❌ |
| EU West (Frankfurt / Ireland) | `fra1` | ✅ | `frankfurt` | `fra` | `eu-west-1` | `europe-west1` | `ams3` | `fsn1`, `nbg1` |
| EU Central (Amsterdam) | — | ✅ | `frankfurt` | `ams` | `eu-central-1` | `europe-west4` | `ams3` | ✅ |
| Asia (Singapore) | `sin1` | ✅ | `singapore` | `sin` | `ap-southeast-1` | `asia-southeast1` | `sgp1` | ❌ |
| Asia (Tokyo) | `hnd1` | ✅ | — | `nrt` | `ap-northeast-1` | `asia-northeast1` | — | ❌ |
| Asia (Jakarta / SG adjacent) | `sin1` nearest | ✅ | `singapore` | `sin` | `ap-southeast-1` / `ap-southeast-3` (Jakarta) | `asia-southeast2` | `sgp1` | ❌ |
| South America (São Paulo) | `gru1` | ⚠ | — | `gru` | `sa-east-1` | `southamerica-east1` | — | ❌ |

**Indonesia-specific note:** No major provider has a Jakarta native region
except GCP (`asia-southeast2` was originally Jakarta) and AWS Jakarta
(`ap-southeast-3`). For most Indonesian users, recommend Singapore
(`ap-southeast-1`) as the closest practical low-latency region.

## Free tier durability check (don't promise what doesn't exist)

| Provider | Free tier today (2025–2026) | Worth relying on? |
|---|---|---|
| Vercel Hobby | Yes | ✅ for portfolio/demo |
| Railway | ❌ no permanent free since 2024 | Use $5 trial |
| Render Free | Yes (with sleep) | ✅ for static + demo |
| Fly.io Free Allowance | Yes (3 shared VMs, 160 GB egress) | ✅ for solo dev |
| Cloudflare Pages | Yes (unlimited static) | ✅ |
| Cloudflare Workers Free | Yes (100k req/day) | ✅ for low traffic |
| AWS Free Tier | 12 months only | ❌ for long-term |
| GCP Cloud Run | Yes (2M req/mo) | ✅ for low traffic |
| Azure | 12 months + $200 | ❌ for long-term |
| DO App Platform | Static only free | ⚠ dynamic needs $5/mo |
| Hetzner | ❌ no free | Cheapest paid: €4/mo |

## How this is consumed in a Blueprint

The **Provider Comparison Matrix** in `deploybuddy_blueprint` is a
truncated view of the above — pick the top 5–8 candidates filtered by
stack compatibility, then fill the schema:

```json
{
  "provider_comparison": [
    {
      "provider": "string",
      "price": 0,
      "maintenance_effort": "low|medium|high",
      "scalability": "low|medium|high"
    }
  ]
}
```

- `price` = monthly USD estimate at the user's CCU/traffic level
  (computed by `finops-cost-estimator`, not invented here).
- `maintenance_effort` = how much the user must operate (managed vs
  Kubernetes).
- `scalability` = growth ceiling (hobby vs enterprise).

## Common Pitfalls

1. **Recommending Cloudflare Pages for a Go backend.** Pages is static +
   edge functions only. A Go binary needs Workers (if it's a small
   handler) or a real compute target. Always re-check stack compatibility
   before recommending.

2. **Forgetting egress for AWS/GCP/Azure.** The free 100 GB/month on AWS
   looks generous until you serve images or have API consumers. A single
   1 TB egress month = ~$80 surprise.

3. **Promising "free" without checking the "12 months only" trap.** AWS
   and Azure free tiers end. For students / portfolio projects, prefer
   Vercel / Render / Fly.io / Cloudflare which have permanent free tiers.

4. **Ignoring cold starts on serverless.** Lambda / Workers free / Cloud
   Run minimum instances = first-request latency 200ms–2s. For latency-
   sensitive apps, recommend a "min instances ≥ 1" or a VM-based
   platform (Render, Fly.io, Railway).

5. **Recommending Kubernetes for a junior dev's portfolio site.** K8s has
   100+ concepts. A Next.js portfolio + Postgres fits in Render + Neon
   in 10 minutes. Reserve K8s suggestions for "I have a team and we know
   what we're doing" profiles.

6. **Using cached pricing from >6 months ago.** Cloud pricing changes
   multiple times a year. Always cite "verify at provider pricing page"
   and link it.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

**Hand-off contract:** the LLM Core reads the `cloud-provider-matrix` reference table via the `knowledge_base_slice` ComposedContext field. Each `compatible_providers` entry has shape `{provider, stack_compatible, free_tier, monthly_price_low/expected/high, maintenance_effort, scalability}`. Hand-off is read-only; no exec.

## Verification Checklist

- [ ] Matrix contains at least 5 providers (MVP requirement per
      `agents.md` §6).
- [ ] Stack compatibility filter applied: only providers that can run the
      detected stack appear in the comparison.
- [ ] Hidden costs relevant to the chosen architecture are itemized in
      `cost_estimation` (not just compute).
- [ ] Region choice is justified by target user geography, not developer
      geography.
- [ ] Each price entry has a `source_url` the user can verify (or at least
      a "see <provider>/pricing" pointer).

## When the user is in Indonesia / Southeast Asia

- Default region: `ap-southeast-1` (Singapore) on AWS, `asia-southeast1`
  on GCP, `sin1` on Vercel, `sin` on Fly.io. Not Jakarta — most providers
  don't have it, and Singapore latency to Jakarta is typically 15–25ms.
- If budget-sensitive: Vercel + Neon (free Postgres, Singapore region)
  or Fly.io free allowance.
- If the user needs an Indonesian data-residency story, that is a
  **legal** requirement, not a tech requirement — surface it and recommend
  they consult counsel; AWS Jakarta (`ap-southeast-3`) is one of the few
  options.

## Mesh context (DeployBuddy Intelligence)

This skill is one of 5 in the DeployBuddy Intelligence mesh defined by
`agents.md` §2 and `SOUL.md`. Related skills:

- **`stack-detector`** — must run first; provides the stack fingerprint
  used to filter the matrix's stack compatibility table.
- **`finops-cost-estimator`** — consumes this skill's unit prices to
  build the `cost_estimation` block of a Blueprint.
- **`iac-config-generator`** — uses this skill's provider-native config
  table to choose which files to emit.
- **`blueprint-validator`** — uses this skill to check that
  `recommendation.region` is a valid region for `primary_provider`.

**Entry point for the mesh:** `stack-detector`. If `RepoContext` is not
yet locked, route the user there first.

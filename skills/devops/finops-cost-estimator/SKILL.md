---
name: finops-cost-estimator
description: Use when DeployBuddy Intelligence must produce the cost_estimation block of a Blueprint — breaking down monthly USD spend into compute, storage, egress bandwidth, public IP, and database. Itemizes hidden costs, projects 3 tiers (low / expected / high traffic), and surfaces FinOps FOCUS-style breakdown so the user can see WHERE the money goes, not just the total.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, finops, cost-estimation, focus, billing]
    related_skills: [stack-detector, cloud-provider-matrix, iac-config-generator, blueprint-validator]
---

# FinOps Cost Estimator

## Overview

This skill implements the **FinOps / Cost Estimator** sub-agent defined in
`agents.md` §2.6. It turns the chosen provider + region + architecture
into a **per-component monthly USD estimate**, not a single hand-waved
total. The output is the `cost_estimation` block of the Blueprint.

The hard rules:

1. **Never quote a single number.** Always show the components.
2. **Always include hidden costs** (egress, IP, build minutes) — these are
   the line items that surprise beginners at month-end.
3. **Always project 3 traffic tiers** (low / expected / high) so the user
   understands the scaling curve, not just today's bill.
4. **Cite the source** — link the provider's pricing page. Pricing
   changes; your estimate is only honest if the user can verify it.

The estimation is based on the **Cloud Provider Matrix** skill's pricing
reference + the **Stack Detector** skill's resource profile. Both must
be loaded first.

## When to Use

- A `recommendation.primary_provider` has been chosen and the Blueprint
  needs the `cost_estimation` block filled.
- The user asks "how much will this cost me per month?" — produce a
  defensible, itemized estimate.
- The user gives a budget (`expected_budget`) and the Architecture
  Profiler needs to know if any provider fits within it.

**Don't use for:** actual billing analysis (read real invoices), reserved
instance / committed-use discount optimization (that's a separate FinOps
exercise), or non-deployment services pricing (LLM API calls, SMS, etc.).

## Inputs (must be in scope before running)

1. `RepoContext` from `stack-detector` — to know the workload profile
   (compute, DB, storage).
2. Provider chosen by Architecture Profiler — has unit prices.
3. `user_requirement.target_ccu` — concurrent users target.
4. `user_requirement.target_region` — affects data transfer and
   sometimes per-region pricing.
5. `recommendation.architecture` — serverless / container / kubernetes
   changes the cost model dramatically.

## Pricing model by architecture type

### Serverless (Vercel Functions, Cloudflare Workers, AWS Lambda, Cloud Run)

- **Compute** = per-invocation × invocations/mo + per-GB-second ×
  duration.
- **Cold starts** = UX cost, not $ cost, but note them.
- **Hidden cost** = serverless is cheap at low traffic, EXPENSIVE at
  sustained high traffic (compute-hour equivalents add up).

### Container (Railway, Render, Fly.io, DO App Platform, Cloud Run,
  AWS Fargate)

- **Compute** = vCPU-hour × price + GB-RAM-hour × price × hours-up.
- **Storage** = persistent volume GB-month.
- **Hidden cost** = idle machines, always-on vs scale-to-zero, IPv4
  ($2–$4/mo per address on Fly.io and most clouds).

### Kubernetes (EKS, GKE, AKS, Hetzner + k3s)

- **Compute** = node hours (control plane often free, worker nodes
  billed).
- **Hidden cost** = control plane, NAT gateway, ALB hours, log
  ingestion, the operational cost (your time).
- **Reality check** = a junior dev's portfolio site should NEVER
  run on K8s.

## Unit price reference (USD, 2025–2026 baseline)

These are the canonical numbers; verify at the source URL before
shipping a Blueprint.

### Compute (per vCPU-hour, per GB-RAM-hour, per invocation)

| Provider | vCPU-hr | GB-RAM-hr | Invocations | Source |
|---|---|---|---|---|
| Vercel Functions (Hobby → Pro) | n/a (per-GB-s) | n/a | $0.60/M (after 1M free) | vercel.com/pricing |
| Cloudflare Workers Paid | $0.02/M req (bundled) | n/a | $0.30/M after 10M free | cloudflare.com/plans/workers |
| AWS Lambda (x86, 128MB) | n/a (per-GB-s) | n/a | $0.20/M (after 1M free) | aws.amazon.com/lambda/pricing |
| AWS Fargate | $0.04048 | $0.004445 | n/a | aws.amazon.com/fargate/pricing |
| GCP Cloud Run | $0.00002400/vCPU-s | $0.00000250/GB-s | $0.40/M after 2M free | cloud.google.com/run/pricing |
| GCP GKE Standard | node-based (~$25/mo e2-small) | n/a | n/a | cloud.google.com/kubernetes-engine/pricing |
| Railway | usage-based: ~$0.000463/vCPU-min ($0.028/hr) | $0.000231/GB-min | n/a | railway.com/pricing |
| Render (Starter → Standard) | $7/mo (0.5 CPU, 512MB) → $25/mo | bundled | n/a | render.com/pricing |
| Fly.io shared-cpu-1x | $0.0000007/s = $0.0025/hr | bundled | n/a | fly.io/docs/about/pricing |
| DO App Platform | $5/mo (basic) → $12/mo (pro) | bundled | n/a | digitalocean.com/pricing/app-platform |
| Hetzner Cloud CCX/CPX | €4.85/mo (2 vCPU/4GB) | bundled | n/a | hetzner.com/cloud |

### Storage (per GB-month)

| Provider | SSD/Block | Object storage | Source |
|---|---|---|---|
| AWS EBS gp3 | $0.08/GB-mo | n/a | aws.amazon.com/ebs/pricing |
| AWS S3 Standard | n/a | $0.023/GB-mo | aws.amazon.com/s3/pricing |
| GCP Persistent Disk | $0.04/GB-mo (balanced) | n/a | cloud.google.com/compute/disks-image-pricing |
| GCP Cloud Storage | n/a | $0.020/GB-mo (standard) | cloud.google.com/storage/pricing |
| DO Volumes | $0.10/GB-mo (SSD) | $0.020/GB-mo (Spaces) | digitalocean.com/pricing |
| Fly.io Volume | $0.15/GB-mo | n/a | fly.io/docs/about/pricing |
| Render Persistent Disk | $0.15/GB-mo (after 1GB free on Standard) | n/a | render.com/pricing |
| Railway Volume | $0.50/GB-mo | n/a | railway.com/pricing |

### Egress (per GB, after free quota)

| Provider | Free quota | After free | Source |
|---|---|---|---|
| Vercel | 100 GB/mo (Hobby) / 1 TB (Pro) | $0.15/GB | vercel.com/pricing |
| Cloudflare | unmetered (R2 is $0.015/GB after free) | n/a | cloudflare.com/plans |
| AWS | 100 GB/mo (global) | $0.09/GB (first 10TB) | aws.amazon.com/ec2/pricing (Data Transfer) |
| GCP | 1 GB/mo (us regions) | $0.12/GB (first 1GB–1TB) | cloud.google.com/vpc/network-pricing |
| Render | 100 GB/mo (Standard+) | $0.05/GB | render.com/pricing |
| Fly.io | 160 GB/mo (Anycast) | $0.02/GB after | fly.io/docs/about/pricing |
| Railway | 0.5 GB included per $0.10 spend | $0.05/GB | railway.com/pricing |
| DO | 1 TB/mo (App Platform tier) | $0.02/GB | digitalocean.com/pricing |
| Hetzner | 20 TB/mo (Cloud) | $1.19/TB | hetzner.com/cloud |

### Managed Postgres (per month, smallest viable)

| Provider | Smallest | Price | Source |
|---|---|---|---|
| Neon (serverless Postgres) | Free: 0.5 GB, 191.9 compute-hr | Launch: $19/mo (1 GB) | neon.tech/pricing |
| Supabase | Free: 500 MB, 2 GB egress | Pro: $25/mo (8 GB) | supabase.com/pricing |
| Render Managed Postgres | Starter: 256 MB, 1 GB | $7/mo | render.com/pricing |
| Railway Postgres | usage-based | ~$5–$10/mo typical | railway.com/pricing |
| AWS RDS db.t4g.micro | 20 GB, 1 vCPU | ~$15/mo (on-demand) | aws.amazon.com/rds/postgresql/pricing |
| GCP Cloud SQL db-f1-micro | 10 GB, shared | ~$10/mo | cloud.google.com/sql/pricing |
| DO Managed Postgres | 1 GB, 1 vCPU | $15/mo | digitalocean.com/products/managed-databases |
| Hetzner Managed Postgres | none — DIY | n/a | hetzner.com |

### Public IPv4 ($/month, often forgotten)

| Provider | Cost | Note |
|---|---|---|
| AWS | ~$3.60/mo per address (after Feb 2024 charge) | |
| GCP | ~$3/mo per address | |
| Azure | ~$3/mo per address | |
| Fly.io | $2/mo per address (first one free on each app) | |
| Hetzner | included in server price | |
| DO, Render, Railway, Vercel, Cloudflare | included in plan | |

## Output Schema (cost_estimation block)

```json
{
  "cost_estimation": {
    "currency": "USD",
    "period": "monthly",
    "traffic_tiers": {
      "low":    { "ccu": 10,    "monthly_total": 0,  "components": {} },
      "expected": { "ccu": 100,  "monthly_total": 0,  "components": {} },
      "high":   { "ccu": 1000,  "monthly_total": 0,  "components": {} }
    },
    "component_breakdown_expected": {
      "compute": 0,
      "storage": 0,
      "egress_bandwidth": 0,
      "public_ip": 0,
      "database": 0,
      "build_minutes": 0,
      "other": 0
    },
    "hidden_costs_explained": [
      "string"
    ],
    "scaling_curve_note": "string",
    "source_urls": [
      "string"
    ],
    "estimation_method": "manual_unit_price_x_usage"
  }
}
```

### Rules for filling the schema

1. **`component_breakdown_expected`** must always have all 7 keys, even
   if value is 0 (use 0, not omitted).
2. **Sum of components** should equal `traffic_tiers.expected.monthly_total`.
   If they don't, document the discrepancy in `scaling_curve_note` (e.g.
   "free tier credits applied, see provider page").
3. **`hidden_costs_explained`** must list the 2–4 most relevant hidden
   costs for THIS choice (don't dump the whole table — pick the ones
   that actually apply).
4. **`source_urls`** must point to the specific provider pricing pages
   used in the math. Minimum 1, ideally 3–5.

## Estimation method (manual math, no LLM guessing)

For a Next.js hobby project on Vercel Hobby:

```
Compute:    $0  (Vercel Hobby: 100 GB-hr free serverless)
Storage:    $0  (no persistent storage needed for pure SSR)
Egress:     $0  (100 GB/mo free; portfolio ~1 GB/mo)
IP:         $0  (no public IP, Vercel-managed)
Database:   $0  (Neon free tier: 0.5 GB Postgres)
Build min:  $0  (Hobby: 100 build min/day, plenty)
TOTAL:      $0/mo

At 1000 CCU (Vercel Pro required):
Compute:    $20/mo  (Pro plan)
Storage:    $5/mo   (Vercel KV or Blob if used)
Egress:     $15/mo  (overage after 1 TB)
Database:   $19/mo  (Neon Launch 1GB)
TOTAL:      ~$59/mo
```

For a Go API on Fly.io shared-cpu-1x, 256MB, Singapore:

```
Compute (1 instance, 24/7):
  0.0025/hr × 730 hr = $1.83/mo
Storage: $0.50/GB-mo × 5 GB = $2.50/mo
Egress: 160 GB free → 5 GB used = $0
IPv4: 1 free = $0
Database: Managed $0 (use Supabase free) OR DIY Postgres on fly = +$1.83
TOTAL: ~$4.33–$6.16/mo

At 1000 CCU (3 instances):
Compute: $5.49/mo
Egress (20 GB): 0 (within free)
Database (Supabase Pro): $25/mo
TOTAL: ~$33–$35/mo
```

## Common Pitfalls

1. **Quoting a single number.** "It'll cost about $5/month" is
   unactionable. Always show components. The user needs to know that
   $5 = $0.50 compute + $0 egress + $4.50 database, so they can
   downgrade the DB later.

2. **Forgetting egress.** AWS and GCP egress alone can dwarf compute
   cost. A static image-heavy site with 5 TB/mo egress = $450/mo at AWS
   prices, even if compute is $5.

3. **Using on-demand prices when reserved/committed is available.** For
   production workloads, 1-year reserved on AWS = 30–40% off. But for
   MVP / portfolio / hackathon, on-demand is the right model — don't
   prematurely optimize.

4. **Promising "free" without checking the time bomb.** AWS 12-month
   free tier, Azure $200 credit, GCP $300 credit all expire. A
   6-month-old project suddenly gets a $200 bill. Always prefer providers
   with permanent free tiers for student/demo work.

5. **Ignoring operational time as cost.** "Self-hosted on Hetzner for
   €4/mo" ignores the user's time. A 1-hour debugging session
   outweighs the savings. Surface this in the chat_response even if the
   math is correct.

6. **Single-region pricing assumption.** Most providers price the same
   regardless of region, but egress pricing sometimes differs (Cloudflare
   unmetered, AWS tiered, GCP regional). Note when it matters.

7. **Mixing "compute-hour" and "invocation" units in one estimate.** Pick
   one model and stick to it per architecture type. Don't add a $0.50
   Fargate bill AND a Lambda invocation bill for the same workload.

## Verification Checklist

- [ ] `component_breakdown_expected` has all 7 component keys, even if 0.
- [ ] Sum of components = `traffic_tiers.expected.monthly_total` (or
      discrepancy is documented).
- [ ] Three traffic tiers shown (low / expected / high), not just one.
- [ ] `hidden_costs_explained` lists 2–4 items specific to this choice.
- [ ] `source_urls` contains at least the primary provider's pricing
      page URL.
- [ ] `currency: "USD"` (don't output in IDR/EUR unless user asks).
- [ ] If free tier is the recommendation, the source URL of the free
      tier is cited and the expiration (if any) is noted.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

Pass the `cost_estimation` JSON object to the LLM Core as part of the
Structured Response. Do not pre-render it as prose — the LLM will weave
the cost into the `chat_response` and `risk_notes` blocks. Keep the math
strictly numerical here; keep the interpretation human-readable there.

## Mesh context (DeployBuddy Intelligence)

This skill is one of 5 in the DeployBuddy Intelligence mesh defined by
`agents.md` §2 and `SOUL.md`. Related skills:

- **`stack-detector`** — provides `RepoContext.databases` and
  `architecture_pattern`, which select the managed-Postgres line item
  and the compute model (serverless vs container).
- **`cloud-provider-matrix`** — source of unit prices, free tier
  durability, and region egress deltas used in this skill's tables.
- **`iac-config-generator`** — emits the `deployment_config_refs` whose
  `build_minutes` line item this skill accounts for.
- **`blueprint-validator`** — checks that
  `cost_estimation.total_monthly_estimate` matches the sum of
  components within ±10%.

**Entry point for the mesh:** `stack-detector`.

## Supporting files

- `templates/mock_llm_standalone.py` — drop-in mock LLM that produces a
  valid Structured Response from a `prompt-composer` user prompt. Used
  by the `intel-orchestrator` script and any other flow that needs to
  exercise the full pipeline end-to-end without burning tokens on a real
  model. Enforces the FOCUS-style cost breakdown and ≥5 provider rule
  by construction, so mock outputs are realistic enough to catch
  validator and persistence regressions. Copy + adapt for your own
  flow; do not import directly (it's a template, not a library).

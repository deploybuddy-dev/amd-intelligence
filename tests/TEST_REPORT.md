# Test Reports

## Audit result (last run)

```
skills_audited: 11
phases_run: 6
smoke_tests_run: 6
passes: 75
fails: 0
warnings: 14
ready_for_demo: true
```

## P0 — Critical (8/8 PASS)

1. Validator rule 2a: empty `detected_stack` → REJECT (`STACK_EMPTY`)
2. Validator rule 2c: `auto_deploy: false` without user → REJECT (`AUTO_DEPLOY_UNCONFIRMED`)
3. Stack detection: empty repo → `incomplete: true, confidence: low`
4. Stack detection: Python (FastAPI) → `detected_stack: [fastapi, postgresql]`
5. All 10 provider specs generate correctly (Vercel, Railway, Render, Fly.io, Cloudflare, AWS, GCP, DO, Hetzner, Azure)
6. Retry cycle: FAIL → retry → PASS (2 cycles max per agents.md §5.3)
7. 2 fails → escalate to user (`VALIDATOR_FAILED_TWICE`)
8. Supersede: 2nd BP for same project → old marked `superseded`

## P1 — Important (9/9 PASS)

1. Follow-up session + delta (after ID collision fix)
2. Smart defaults intake (after missing-defaults fix)
3. Cost ranges vs Blueprint cost_estimation match (within ±10% ratio)
4. Hidden costs surfaced (egress, public_ip, build_minutes)
5. Java/Spring Boot detection via pom.xml (after JVM parser added)
6. Rust detection via Cargo.toml (after Rust parser added)
7. iac-config-generator quality (multi-stage, non-root, alpine, .dockerignore)
8. Deploy spec 4 contract fields (auth, env_vars, health_check, rollback)
9. visualization_data shape (nodes + edges with all required fields)

## P2 — Nice-to-have (8/9 PASS, 1 PARTIAL)

1. End-to-end with public GitHub URL (clone + BP save)
2. WebSocket server → container
3. ML inference → container (after long_running extension)
4. Monorepo detection — **PARTIAL** (1-level scan, 2-level acknowledged as gap)
5. English language in chat_response (runtime prompts and mock fallback verified)
6. Error handling: bad repo URL → graceful exit
7. Error handling: invalid Blueprint JSON → graceful exit
8. --json output for CI integration
9. Real LLM hook (call_llm has use_mock parameter + fallback)

## Real e2e verified

- ✅ Next.js (next, react) → Vercel + serverless + sin1 + $13/mo
- ✅ Go (gin) → Fly.io + container + sin1 + $17/mo
- ✅ Python (fastapi + psycopg2) → Railway + container
- ✅ Java (spring-boot) → AWS ECS Fargate + container
- ✅ Rust (axum + sqlx) → Fly.io + container
- ✅ Public repo (tj/commander.js) → Vercel

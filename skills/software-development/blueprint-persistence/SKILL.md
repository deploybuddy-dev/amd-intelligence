---
name: blueprint-persistence
description: Use when DeployBuddy Intelligence must save a validated Blueprint to disk for follow-up sessions, OR load a PreviousBlueprint into a new context. Stores as JSON files at ~/.deploybuddy/blueprints/<blueprint_id>.json with a tiny index.json for fast listing. Includes draft, final, and superseded lifecycle states.
version: 1.0.0
author: DeployBuddy Intelligence
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [deploybuddy, persistence, blueprint, storage, json]
    related_skills: [blueprint-validator, context-builder, stack-detector]
---

# Blueprint Persistence — JSON File Storage

## Overview

This skill implements the **Blueprint Persistence** sub-agent defined in
`agents.md` §2.8. It is the **storage layer** that turns a validated
Blueprint into a durable artifact the user can re-load in a follow-up
session, compare across iterations, or hand off to the Deploy Agent
later.

**Storage decision (hackathon scope):** JSON files at
`~/.deploybuddy/blueprints/`, NOT SQLite. Reasons:

- No schema migration when Blueprint fields evolve.
- Human-readable for debug (`cat` the file during the demo).
- Easy to inspect from the chat UI.
- Future migration to SQLite is straightforward (JSON is the ETL
  source).

## When to Use

- LLM Core produced a validated Blueprint (status: PASS) → save it
  as `final`.
- LLM Core produced a Blueprint that FAILED validation and is in the
  middle of a retry cycle → save as `draft` (so a crash doesn't lose
  the work).
- User starts a new session and says "load my last blueprint" → read
  the latest `final` Blueprint.
- New Blueprint supersedes an old one for the same project → mark old
  as `superseded`, write new as `final`.
- User asks "show me my history" → list from the index.

**Don't use for:** saving chat history (Hermes session DB does that),
saving cost estimates independently (those are part of the Blueprint),
or syncing to remote storage (out of scope).

## Storage layout

```
~/.deploybuddy/
├── blueprints/
│   ├── index.json                  ← fast listing, small
│   ├── bp_2026_07_07_a1b2c3.json   ← individual Blueprint (final)
│   ├── bp_2026_07_07_d4e5f6.json   ← draft, awaiting validation
│   └── bp_2026_07_06_x9y8z7.json   ← superseded by later Blueprint
├── config.json                     ← deploybuddy-wide settings
└── logs/
    └── deploybuddy.log             ← append-only event log
```

### `index.json` shape

```json
{
  "schema_version": 1,
  "last_updated": "2026-07-07T12:34:56Z",
  "blueprints": [
    {
      "blueprint_id": "bp_2026_07_07_a1b2c3",
      "status": "final | draft | superseded",
      "created_at": "2026-07-07T12:34:56Z",
      "updated_at": "2026-07-07T12:34:56Z",
      "repo_fingerprint": "nextjs-postgres-001",
      "primary_provider": "Vercel",
      "architecture": "serverless",
      "monthly_estimate": 20,
      "supersedes": null,
      "superseded_by": null
    }
  ]
}
```

`repo_fingerprint` is a short hash of `(detected_stack sorted +
package_manager)` — used to detect "same project, new iteration" so
supersede links work.

### Individual Blueprint file shape

Stored **as-is** from the LLM Core output (after `blueprint-validator`
PASS canonicalization). No re-shaping, no field dropping. Plus a tiny
envelope:

```json
{
  "_envelope": {
    "schema_version": 1,
    "blueprint_id": "bp_2026_07_07_a1b2c3",
    "status": "final",
    "created_at": "2026-07-07T12:34:56Z",
    "updated_at": "2026-07-07T12:34:56Z",
    "validator_pass_count": 1,
    "blueprint_version": 1
  },
  "blueprint": {
    "blueprint_id": "bp_2026_07_07_a1b2c3",
    "repo_context": { ... },
    "user_requirement": { ... },
    "recommendation": { ... },
    "resource_estimation": { ... },
    "cost_estimation": { ... },
    "provider_comparison": [ ... ],
    "deployment_config_refs": [ ... ],
    "risk_notes": [ ... ],
    "requires_user_confirmation_for_auto_deploy": true
  }
}
```

The envelope is **only for storage metadata**; the Deploy Agent reads
`blueprint` field directly.

## Operations

### `save(blueprint, status="final")`

1. Compute `repo_fingerprint` from `blueprint.repo_context`.
2. Generate `blueprint_id` if not present: `bp_<YYYYMMDD>_<4char>`.
3. Write individual file: `~/.deploybuddy/blueprints/<id>.json`.
4. Update `index.json`:
   - Add the new entry.
   - If `repo_fingerprint` matches an existing `final` entry, mark
     that entry as `superseded` and set `superseded_by: <new_id>`.
5. Append a line to `logs/deploybuddy.log`.
6. Return the saved `blueprint_id`.

### `load(blueprint_id)` / `load_latest(repo_fingerprint=None)`

1. If `blueprint_id` given → read the specific file.
2. If only `repo_fingerprint` given → find the latest `final`
   blueprint with that fingerprint.
3. If neither given → return the latest `final` blueprint overall.
4. Return the **envelope + blueprint** object.

### `list_all(status_filter=None)`

1. Read `index.json`.
2. Filter by `status` if given.
3. Return array of summary entries (no full Blueprint body — just
   the index fields).

### `supersede(old_id, new_id)`

1. Set the old entry's `status: "superseded"`, `superseded_by: new_id`.
2. Set the new entry's `supersedes: old_id`.
3. Re-write `index.json`.

### `delete(blueprint_id)`

- Soft delete: set `status: "deleted"`, keep file for 30 days
  (timestamp in `superseded_by: "deleted_at_<ts>"`).
- Hard delete: remove file AND remove from index (use sparingly).

## ID generation

```
blueprint_id = "bp_" + YYYYMMDD + "_" + random_hex(4)
```

Example: `bp_20260707_a1b2`.

If two blueprints are created in the same millisecond (rare), append
`-2`, `-3` etc. Collision is checked against `index.json` before write.

## Concurrency

This is a single-user hackathon tool, so:

- **Last write wins.** No file locking.
- If a `write` fails because the index is stale, retry once after
  re-reading.
- Don't worry about multi-user. If the team needs it later, swap to
  SQLite with WAL mode.

## Failure modes

| Failure | Behavior |
|---|---|
| Disk full | Log error, return `save_status: "disk_full"`, do NOT crash. The LLM Core sees the error and can warn the user. |
| Permission denied | Log error, return `save_status: "permission_denied"` with a hint to check `~/.deploybuddy/` ownership. |
| Corrupt index.json | Rebuild from individual files (scan directory, re-emit index). Never silently overwrite a corrupt index. |
| Blueprint file missing but index has it | Rebuild index from filesystem state. |
| `blueprint_id` collision | Suffix `-2`, `-3` etc. |

## Privacy

`~/.deploybuddy/blueprints/` may contain **user input** (repo URL, target
region, budget). This is **the user's own data on their own machine** —
no sync, no upload, no telemetry. If the user wants to share, they
copy the JSON file themselves.

Do NOT log Blueprint contents to `deploybuddy.log` — log only metadata
(id, status, fingerprint, timestamp).

## Common Pitfalls

1. **Writing to `~/` directly without permission checks.** Always
   create the directory if missing, but only inside the user's home
   (`~/.deploybuddy/`). Never write to `/tmp/` (might be wiped on
   reboot) or `/var/` (needs root).

2. **Forgetting to update the index.** Saving the individual file
   without updating `index.json` makes the blueprint invisible to
   `list_all()`. Always update both atomically (write index last, so a
   crash mid-save leaves the index consistent with the file system).

3. **Re-saving the same Blueprint repeatedly.** If the LLM re-emits the
   same Blueprint (same id, same content), don't bump `updated_at` —
   use the original `created_at`. The index should reflect "this
   blueprint was generated at X" not "this blueprint was last touched
   at Y."

4. **Letting `blueprint_id` collide with `draft` and `final`.** Treat
   them as separate IDs only if the user explicitly asked for two
   distinct versions. Default: a draft that becomes final is the SAME
   id, status flips from `draft` → `final`.

5. **Saving the `repo_context` from a `incomplete: true` detection.**
   Don't. If `stack-detector` returned `incomplete: true`, there's no
   Blueprint to save. Surface to user first, then save when they
   confirm the stack manually.

6. **Mixing up the envelope vs the blueprint.** The Deploy Agent reads
   `envelope.blueprint` — make sure the LLM's `deploybuddy_blueprint`
   output is wrapped in `{ "_envelope": {...}, "blueprint": {...} }`.

## Verification Checklist

- [ ] Save → file exists, index updated, log entry written.
- [ ] Load by id → returns envelope + blueprint unchanged.
- [ ] Load latest for fingerprint → returns the most recent `final`
      matching blueprint.
- [ ] List all with status filter → returns only matching entries.
- [ ] Supersede → old entry's status flipped, new entry's
      `supersedes` set.
- [ ] Re-save same id → no index churn, no log spam.
- [ ] `blueprint_id` always has the `bp_YYYYMMDD_xxxx` shape.
- [ ] `logs/deploybuddy.log` contains only metadata, never blueprint
      contents.

## Execution boundary

This skill **does not execute** any deployment actions. It generates data (RepoContext, ComposedContext, Blueprint, executor spec, etc.) that the Deploy Agent or the user executes separately. If you need actual deployment, use the `deployer-blueprint-shaper` skill which POSTs to the Deployer's `/api/deployments` endpoint.

## Hand-off

- **Save** returns the `blueprint_id` to the LLM Core, which surfaces
  it to the user as "Saved as `bp_2026_07_07_a1b2c3` — say 'load that'
  in your next session to continue."
- **Load** returns the full envelope+blueprint to the Context Builder,
  which embeds it as `previous_blueprint_ref` and computes the `delta`
  block (per `context-builder` skill).
- **List** returns the index array; the LLM can render it as a table
  in the chat for the user.
- **Delete** is rare; usually only when the user explicitly says
  "forget that one."

## Example: full save+load cycle

```python
# LLM Core calls save after validator PASS
result = persistence.save(
    blueprint=validated_blueprint,  # full Blueprint object
    status="final"
)
# → returns {"save_status": "ok", "blueprint_id": "bp_2026_07_07_a1b2c3"}

# Next session, user says "load my last blueprint"
result = persistence.load_latest()
# → returns {"_envelope": {...}, "blueprint": {...}}
# Context Builder embeds it in next ComposedContext as previous_blueprint_ref
```

## Future: migration to SQLite

When hackathon is over and we need queryable history (e.g. "all
blueprints that recommended Vercel"), a migration script can:

1. Scan `~/.deploybuddy/blueprints/*.json`.
2. Parse each into a `blueprints` table.
3. Keep JSON files as the canonical source-of-truth (read-only after
   migration).

The JSON layout here is designed to be ETL-friendly: top-level
envelope, then the full Blueprint nested under `blueprint` key.

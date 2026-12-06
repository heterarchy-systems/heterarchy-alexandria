---
name: operational-sync
description: Use when heterarchy-alexandria needs cause-specific recovery, Vault/index synchronization, bounded embedding maintenance, graph validation, or a scoped readiness proof.
---

# Operational Sync

Use the existing Alexandria read, preview, queue, and recovery surfaces to repair a bounded operational cause and prove the affected capability. Obsidian Markdown remains canonical source storage; PostgreSQL, FTS, pgvector, embedding rows, and the PostgreSQL graph projection are rebuildable runtime state. A healthy index or graph projection does not prove that canonical source storage or the whole Library is healthy.

## Choose the smallest owned path

Start with `alexandria_operational_readiness`. Then use `alexandria_memory_steward_readiness(mode="diagnose")` when the composed queue, CURRENT Compact, RAG, graph, and DLQ evidence matters. `alexandria_memory_steward_readiness(mode="seal")` is the final scoped circulation check.

Use the cause-specific owner indicated by the evidence:

- Managed note/index drift: `alexandria_recover(dry_run=true, trigger, actor)` and inspect its planned steps. For frontmatter-only repair, use `alexandria_repair_note(path, expected_content_hash, replacement_frontmatter={...})`. The CAS token is the full raw-document hash from `alexandria_read_note(path=..., raw=true)`, not an ordinary body hash. Server-owned fields and redaction placeholders are rejected while durable body bytes survive untouched.
- Raw source replacement: use `alexandria_read_note(path=..., raw=true)` first, then `alexandria_repair_note(path, expected_content_hash, raw_content=...)` only when the full replacement is based on an exact, byte-faithful read. Never turn a masked or non-byte-exact read into canonical Markdown.
- Embeddings: submit `alexandria_reindex_context_embeddings(requested_by, source_id, limit, force=false)` through the maintenance queue. Keep `limit` within the advertised bound and use a stable `source_id`.
- Graph projection: use `alexandria_graph_care(action="projection_status")`; invoke `alexandria_graph_care(action="rebuild_projection")` only for a missing, stale, failed, or explicitly requested projection rebuild. Then read status again and use `alexandria_graph_care(action="list_issues")` for bounded missing/ambiguous link evidence.
- Temporal packet gaps: use `alexandria_temporal_coverage(project, start_date, end_date, families?, not_expected?, timezone?)`. `BACKFILL`, `MISSING`, `OPEN`, and `NOT_EXPECTED` are distinct source states. Supply `not_expected` only with the task's calendar evidence; do not infer a holiday or `NO_CHANGE` from a missing packet.

Graph `issue_total=0` means the current projection has no reported missing/ambiguous target issues. It does not mean orphan debt is zero. Use `alexandria_graph_care` with `action="list_orphans"`, `action="orphan_status"`, or `action="suggest_relations"` for orphan debt and evidence-backed suggestions. Suggestions never create notes or relations.

## Recovery preview and apply

A recovery plan is a read-only preview. Use:

```text
alexandria_recover(
  dry_run=true,
  trigger="manual",
  actor="operator"
)
```

Read `steps`, `blocked_reasons`, `source_snapshot`, `plan_hash`, and `automatic_execution_allowed`. For a requested recovery when the plan permits apply, reuse the returned `idempotency_key` and exact `plan_hash`:

```text
alexandria_recover(
  dry_run=false,
  trigger="manual",
  actor="operator",
  idempotency_key="<plan.idempotency_key>",
  expected_plan_hash="<plan.plan_hash>"
)
```

The apply fence rejects a changed source snapshot or changed plan. Keep the returned persisted run ID and inspect it with `alexandria_recover(run_id="<run_id>")`. A failed or blocked run is evidence: retain its manifest, error code, blockers, and next actions. Do not edit PostgreSQL, Redis, or the Vault behind these boundaries, and do not invent a replacement idempotency key after an unknown response.

## Queue and embedding status

A queued embedding request returns a job identity. Poll up to fifty identities in one call with `alexandria_maintenance_queue(action="jobs", job_ids=[...])`. Preserve `QUEUED`, `RUNNING`, `RETRYING`, `SUCCEEDED`, `FAILED`, and explicit missing identities. Do not submit a duplicate job because polling timed out or transport returned no response. Completion requires the job to succeed and `alexandria_rag_status` to be current.

## Compile receipt interpretation

Read `compile_receipt` from operational readiness as a typed state. `NOT_APPLICABLE` means the path did not use the compiler. `OPTIONAL_PRESENT` is available evidence on an optional path. `REQUIRED_AND_PRESENT` means required evidence matches the expected compile plan/policy. `REQUIRED_MISSING`, `INVALID`, and `STALE` are explicit blockers on required paths.

## Completion boundary

Finish only after the affected operation has durable success evidence and the scoped readiness proof is understood. `READY` is stronger than source readability, index health, graph issue count, or a completed queue job. If residuals remain, report their exact status and owner; do not hide them by broad rebuild, purge, retry, or direct source mutation.

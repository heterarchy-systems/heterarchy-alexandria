---
name: operational-sync
description: Use when heterarchy-alexandria needs cause-specific recovery, Vault/index synchronization, bounded embedding maintenance, graph validation, or a scoped readiness proof.
---

# Operational Sync

Use the existing Alexandria CLI (`heterarchy-alexandria ops`, `compact`,
`notes`, `graph`) and Core MCP read surfaces to repair a bounded operational
cause and prove the affected capability. Obsidian Markdown remains canonical
source storage; PostgreSQL, FTS, pgvector, embedding rows, and the PostgreSQL
graph projection are rebuildable runtime state. A healthy index or graph
projection does not prove that canonical source storage or the whole Library is
healthy.

## Choose the smallest owned path

Start with `heterarchy-alexandria ops readiness`, and run
`heterarchy-alexandria compact readiness --project <project>` when CURRENT
Memory Compact freshness and review status matter.

Use the cause-specific owner indicated by the evidence:

- Managed note/index drift: run `heterarchy-alexandria ops recover` (or `heterarchy-alexandria ops recover --reindex-vault`) to directly rebuild the Vault metadata index and PostgreSQL graph projection sequentially. For frontmatter-only repair, run `heterarchy-alexandria notes repair --path <path> --expected-content-hash <sha256> --frontmatter-file <json-file>`. The CAS token is the full raw-document hash from `alexandria_read_note(path=..., raw=true)` or `heterarchy-alexandria notes read --path <path> --raw`, not an ordinary body hash. Server-owned fields and redaction placeholders are rejected while durable body bytes survive untouched.
- Raw source replacement: read exact raw bytes with `alexandria_read_note(path=..., raw=true)` or `heterarchy-alexandria notes read --path <path> --raw` first, then run `heterarchy-alexandria notes repair --path <path> --expected-content-hash <sha256> --raw-file <file>` only when the full replacement is based on an exact, byte-faithful read. Never turn a masked or non-byte-exact read into canonical Markdown.
- Embeddings: submit `heterarchy-alexandria ops reindex --requested-by <actor> --source-id <stable-id> --limit <1..1000>` through the maintenance queue (omit `--force` unless forcing rebuild). Keep `--limit` within the advertised bound and use a stable `--source-id`.
- Graph projection: run `heterarchy-alexandria graph care --action projection_status`; invoke `heterarchy-alexandria graph care --action rebuild_projection` only for a missing, stale, failed, or explicitly requested projection rebuild. Then read status again and run `heterarchy-alexandria graph care --action list_issues` for bounded missing/ambiguous link evidence.

## Direct Vault and graph rebuild

Trigger a direct rebuild of the Vault metadata index and PostgreSQL graph
projection when indexed state has drifted from canonical Markdown:

```bash
heterarchy-alexandria ops recover
```

Do not edit PostgreSQL or the Vault behind these boundaries. Re-check
`heterarchy-alexandria ops readiness` after the rebuild completes.

## Queue and embedding status

A queued embedding request returns a job identity. Poll up to fifty identities
in one call with
`heterarchy-alexandria ops queue --action jobs --job-id <id1> --job-id <id2>`.
Preserve `QUEUED`, `RUNNING`, `RETRYING`, `SUCCEEDED`, `DEAD_LETTER`, and
explicit missing identities. Do not submit a duplicate job because polling timed
out or transport returned no response. Completion requires the job to succeed
and `heterarchy-alexandria ops rag-status` to be current.

## Compile receipt interpretation

Read `compile_receipt` from operational readiness as a typed state.
`NOT_APPLICABLE` means the path did not use the compiler. `OPTIONAL_PRESENT` is
available evidence on an optional path. `REQUIRED_AND_PRESENT` means required
evidence matches the expected compile plan/policy. `REQUIRED_MISSING`, `INVALID`,
and `STALE` are explicit blockers on required paths.

## Completion boundary

Finish only after the affected operation has durable success evidence and the
scoped readiness proof is understood. `READY` is stronger than source
readability, index health, graph issue count, or a completed queue job. If
residuals remain, report their exact status and owner; do not hide them by broad
rebuild, purge, retry, or direct source mutation.

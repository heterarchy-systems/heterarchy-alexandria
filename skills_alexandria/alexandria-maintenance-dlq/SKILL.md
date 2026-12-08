---
name: alexandria-maintenance-dlq
description: Inspect bounded Alexandria maintenance job progress and reconcile lost write responses or dead-letter entries; select safe same-ID retry or provenance-preserving retirement.
---

# Alexandria Maintenance DLQ

Use the existing Redis maintenance lane and PostgreSQL-backed receipt evidence
through `heterarchy-alexandria ops queue` and `heterarchy-alexandria notes outcome`.
A DLQ entry is an operational record, not permission to replay blindly.

## Read the batch and entry first

For a circulation with one or several jobs, run
`heterarchy-alexandria ops queue --action jobs --job-id <id1> --job-id <id2>`
with one to fifty existing IDs. It returns known jobs in request order and
`missing_job_ids` separately. A missing or expired ID is not a failed job and is
not evidence that work can be submitted again.

Review the queue with `heterarchy-alexandria ops queue --action queue_status`
and entries with `heterarchy-alexandria ops queue --action dlq_list --limit 50`.
Keep the returned `entry_id`, original job identity, attempt history, error
summary, and source/effect evidence.

Inspect one entry before choosing an action:

```bash
heterarchy-alexandria ops queue \
  --action dlq_inspect \
  --entry-id <entry_id>
```

For a batch note-write entry, reconcile its per-item receipts without queue
mutation:

```bash
heterarchy-alexandria ops queue \
  --action dlq_reconcile \
  --entry-id <entry_id>
```

Mutation outcome lookup has two exact selector forms. Use the original receipt
key or the direct note-write receipt ID, and supply exactly one selector:

```bash
heterarchy-alexandria notes outcome \
  --operation note_write \
  --idempotency-key <original-key>
```

```bash
heterarchy-alexandria notes outcome \
  --operation note_write \
  --mutation-id <returned note-write: followed by 64 lowercase hex characters>
```

The accepted `--operation` values are `verified_upsert`, `relate`, and
`note_write` (or pass `--json`/`--json-file`). Direct `--mutation-id` lookup is
`note_write`-only; never synthesize a receipt ID. COMMITTED proves the primary
source effect, not all projections. NOT_COMMITTED with definitive evidence can
support retry; CONFLICTED needs source merge. The receipt status UNKNOWN is
distinct from the DLQ class UNKNOWN_OUTCOME.

## Unknown outcomes stop retry

`UNKNOWN_OUTCOME` and `RECONCILIATION_REQUIRED` require source/effect readback
and reconciliation. Do not invoke a fresh logical operation, invent a new
idempotency key, or guess whether the original effect committed. A conflicted or
unavailable source remains unresolved until its exact evidence is available.

Preview the same-ID retry eligibility before a mutation (dry-run is the default):

```bash
heterarchy-alexandria ops queue \
  --action dlq_retry \
  --entry-id <entry_id> \
  --reason "<bounded operator reason>"
```

After a definitive retryable preview, an authorized retry uses the same entry
with `--apply`. Keep already-COMMITTED batch items intact; do not resubmit them
as new writes. Poll the returned job with
`heterarchy-alexandria ops queue --action jobs --job-id <job_id>` and verify its
final result.

## Retire with preserved provenance

When an entry is obsolete, superseded, manually reconciled, invalid-source,
non-retryable, or historical residual, preserve the PostgreSQL provenance before
removing the live DLQ entry:

```bash
heterarchy-alexandria ops queue \
  --action dlq_retire \
  --entry-id <entry_id> \
  --reason "<why it is closed>" \
  --classification HISTORICAL_RESIDUAL \
  --retired-by <actor>
```

Choose one classification: OBSOLETE, SUPERSEDED, INVALID_SOURCE, MANUAL_RECONCILED,
NON_RETRYABLE or HISTORICAL_RESIDUAL; the example classification is not a combined
enum value. Inspect retired/pending_cleanup/archive_id evidence; failed cleanup
remains pending rather than erasing the retirement record.

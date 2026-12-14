---
name: alexandria-maintenance-dlq
description: Submit and inspect bounded PostgreSQL-backed Alexandria maintenance jobs, and preview or retry dead-letter jobs.
---

# Alexandria Maintenance DLQ

Use the PostgreSQL-backed maintenance queue through
`heterarchy-alexandria ops reindex` and `heterarchy-alexandria ops queue`. A
dead-letter (`DEAD_LETTER`) job record is operational evidence, not permission
to replay blindly.

## Submit or poll bounded maintenance jobs

Note mutations automatically enqueue deduplicated background incremental
embedding jobs while keeping existing vector embeddings active for `HYBRID`
recall. Queue an explicit embedding reindex job with bounded chunk count and a
stable duplicate-suppression source identifier when manual backfill or rebuild
is needed:

```bash
heterarchy-alexandria ops reindex \
  --requested-by <actor> \
  --source-id <stable-id> \
  --limit <1..1000>
```

Inspect overall queue status or poll one to fifty job IDs in request order:

```bash
heterarchy-alexandria ops queue --action queue_status
heterarchy-alexandria ops queue --action jobs --job-id <id1> --job-id <id2>
```

`--action jobs` returns known jobs (`QUEUED`, `RUNNING`, `RETRYING`,
`SUCCEEDED`, or `DEAD_LETTER`) in request order and `missing_job_ids`
separately. A missing ID is not evidence that work failed or should be submitted
again under a different source identifier.

## Inspect dead-letter jobs and retry safely

List and inspect dead-letter rows (`status = DEAD_LETTER`) before retrying:

```bash
heterarchy-alexandria ops queue --action dlq_list --limit 50
heterarchy-alexandria ops queue \
  --action dlq_inspect \
  --entry-id <job_id>
```

Retain the returned `job_id`, attempt count, `last_error`, timestamps, and
request metadata. Resolve the underlying dependency or source issue before
requeueing.

Preview same-ID retry eligibility first (dry-run is the default):

```bash
heterarchy-alexandria ops queue \
  --action dlq_retry \
  --entry-id <job_id> \
  --reason "<bounded operator reason>"
```

After a valid dry-run preview, execute the authorized same-ID requeue by adding
`--apply` (resetting the dead-letter row to `QUEUED` with `attempt=0`). Do not
submit a duplicate new job while same-ID retry is active. Poll completion with
`heterarchy-alexandria ops queue --action jobs --job-id <job_id>`.

# Composite operations

Use the deployed schema for optional fields and returned evidence. Examples use
realistic sample identities; replace them with exact task identities and returned
fences rather than running the samples as production mutations.

## Logical output

```json
{"tool":"alexandria_verified_upsert","arguments":{"request":{"identity":{"project":"heterarchy-alexandria","report":"integration-evidence","date":"2026-09-30","entity":"retrieval"},"title":"Retrieval integration evidence","body":"# Evidence\n\nObserved result and source references.","alexandria_type":"context","idempotency_key":"integration-evidence:retrieval:2026-09-30"}}}
```

Identity consists of project/report/ISO date/entity and optional edition. For a
replacement, read the existing source (`alexandria_read_note`) and add its
returned `expected_content_hash`; a changed request is a new mutation after the
previous outcome is resolved. Generic skills/prompts do not need invented dated
reports.

## Relate and verify

Read both existing note IDs (`alexandria_read_note`) before `alexandria_relate`.
The relation request uses `source_note_id`, `target_note_id`, `relation`,
`idempotency_key`, and optional `expected_source_hash`. Follow
source/edge/backlink/projection evidence separately. Link diagnostics alone do not
authorize relation mutations.

For read-only source, index, duplicate, and graph verification, use the CLI with
exactly one selector (`--note-id`, `--path`, logical identity flags
`--project`/`--report`/`--date`/`--entity` `[--edition]`, or `--json`/`--json-file`):

```bash
heterarchy-alexandria ops verify \
  --project heterarchy-alexandria \
  --report integration-evidence \
  --date 2026-09-30 \
  --entity retrieval
```

Null `vector_current`/`graph_current` means unverified. When passing `--json`,
use verify's `identity` key rather than recall's `logical_identity` field.

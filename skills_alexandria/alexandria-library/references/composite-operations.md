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

## Exact and historical reads

```json
{"tool":"alexandria_recall","arguments":{"request":{"query":"Which rule applied?","scope_mode":"STRICT","project":"example","include_scopes":["PROJECT"],"exact_only":true,"exact_selector":{"note_id":"decision-17"},"as_of":"2026-12-10T12:00:00+09:00","known_at":"2026-12-10T15:00:00+09:00"}}}
```

If a correction arrived on the 11th, do not attribute it to a decision
on the 10th. A later reindex may prevent proof of the earlier edition.
Use a distinct logical edition, supported availability evidence and the
correction reason when recording new information.

A correction uses a new `identity.edition` in the same logical report.
Set `valid_from`, `available_at` and `supersedes_context_id` to the effective
time, source availability time and prior bare ID respectively. Include
`obsidian:<prior_id>#sha256:<raw_digest>` in `provenance.evidence_refs`.
An authorized operator can obtain the prior digest from
`heterarchy-alexandria notes read --note-id "$id" --raw`. Keep the correction
reason in the body and verify both notes. Do not guess a missing time or hash.

## From experience to a procedure

When the connected writer supports the fields, use `context_kind` and
`memory_function` on a Context write. Keep a reproduced incident as
`BUG_ROOT_CAUSE` with `EXPERIENTIAL`. Use `FACTUAL` for a verified
explanation. Record a procedure candidate separately with `PROCEDURAL`.
Only the skill owner can approve and activate it.

Keep a concise source record with the applicable versions, attempted
action, actual outcome and evidence. Record a cause only when verified.
A procedure candidate adds a trigger, exclusions, the smallest safe
action, a check and a rollback. Verify with an unseen related task and
an unrelated control before asking its owner to promote it. For example,
if a client lacks a newly deployed field, compare that consumer's
tools/list with the service schema before considering a targeted refresh.
Do not restart unrelated services or rebuild the vault on that evidence.

## Read-only operator checks

```sh
heterarchy-alexandria ops memory-review --project Example --limit 50
heterarchy-alexandria ops procedure-review --project Example \
  --note-id "$candidate_id" --expected-source-hash "$candidate_raw_digest"
```

For the first command, repeat with `--after` and the returned `next_after`
until null. The command only reports candidates. For the second command,
pin 3 to 16 sources in the procedure's `provenance.evidence_refs`, each as
`obsidian:<id>#sha256:<raw_digest>`. Require two experiences with distinct
run IDs, inputs and bodies plus a factual source. Exit 2 signals a blocked
review. A positive result permits owner review only. If an input is
withdrawn or changed, stop using the procedure and review again.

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

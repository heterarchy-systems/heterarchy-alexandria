# Agent memory operations

Use the Core 5 MCP operations for ordinary agent work, and use the `heterarchy-alexandria`
CLI (`compact`, `notes`, `graph`, `ops`) or local HTTP APIs for stewardship and diagnostics.
HTTP routes are local operator/backend surfaces; authenticated public access
continues through MCP. These operations do not grant additional permissions.

| Operation | Surface | HTTP |
| --- | --- | --- |
| Bounded context brief | `alexandria_context_brief` (MCP) | `POST /memory/contexts/retrieval/brief` |
| Multi-scope recall | `alexandria_recall` (MCP) | `POST /memory/recall` |
| Exact or raw note read | `alexandria_read_note` (MCP) / `notes read` (CLI) | `GET /obsidian/notes?path=… or /obsidian/notes/{note_id}` |
| Remember / verified upsert | `alexandria_verified_upsert` (MCP) | `POST /obsidian/verified-upsert` |
| Typed note relation | `alexandria_relate` (MCP) / `graph relate` (CLI) | `POST /obsidian/notes/relate` |
| Diagnostic note verify | `heterarchy-alexandria ops verify` (CLI) | `POST /obsidian/verified-upsert/verify` |

`alexandria_recall`, `alexandria_verified_upsert`, and `alexandria_relate` accept a typed
`request` argument matching the HTTP request body; `alexandria_context_brief` and
`alexandria_read_note` take direct typed parameters. The local OpenAPI document and MCP
input/output schemas describe the exact fields.

## Recall

For a known source, read it or request only that source. The example below
is the body of `POST /memory/recall`. In MCP pass it as `request`.

```json
{
  "query": "Which build was approved?",
  "project": "example",
  "scope_mode": "STRICT",
  "include_scopes": ["PROJECT"],
  "exact_selector": {"note_id": "decision-17"},
  "exact_only": true
}
```

- An exact selector takes one note ID, vault-relative path or logical identity.
  `exact_only` prevents candidate searches after an exact miss, ineligible
  edition or source outage. Distinguish an empty result from a degraded source.
  Without this flag the existing cascade can search for alternatives.
- Use `TITLE_ONLY` for exact indexed, case-sensitive title equality. Narrow by
  project and period if titles collide. Use the source ID to confirm a candidate.
  A normal current `HYBRID` query can take the same shortcut before computing
  an embedding. `FTS_ONLY` stays lexical. `VECTOR_ONLY` and `HYBRID` can
  degrade to lexical retrieval. `strategy=AUTO` requests link expansion.
  Graph seeds, intermediate links and targets must be current and in scope.
  Check the effective strategy and warnings in `alexandria_recall`.
- A shorter lexical fallback can find a candidate even when significant words
  are missing. Its rank alone cannot establish `MATCHED`. Verify the original
  source or supply a more specific title, alias or ID.
- For a cross-language question, use `alexandria_recall` with
  `strategy="VECTOR_ONLY"` and the same project and period. If no vector
  reaches the automatic evidence floor, this route can return ranked leads
  with `NO_CONFIDENT_MATCH`. An unrelated query can also produce such leads.
  Read the original before drawing a conclusion. Automatic briefs and
  `HYBRID` keep the evidence floor.
- `scope_mode` controls eligible identities independently of `strategy`.
  On unrestricted connections, omitting both project and scopes includes
  every project and GLOBAL. Explicit scopes can narrow AUTO. A request
  with only unavailable identities fails closed. STRICT validates every
  requested lane. Related projects add only a PROJECT lane.
- `MATCHED` means some returned evidence met the configured gate. Check the
  original, its date and its identity before relying on it. In an ambiguous
  title result, a zero score requires disambiguation even with a limit of one.

### Period and edition

Set `entity` to the exact target, such as `BTC`. It is trimmed, case-sensitive
and limited to 255 characters. The brief and recall filter this field together
with project, period and current access. A missing entity cannot match a
specified entity. A query mentioning a ticker does not set this field for you.

Confirm `outcome` before interpreting a score. A compact or summary found
by search cannot alone establish a match. Distinct content across editions
of the same report warrants clarification. A vector-only decision with two
independent top candidates closer than 0.002 is withheld even if the score
passes 0.949. This provisional margin is a safety check. It is not a probability.
The original scores are preserved. A confident exact selector identifies a
document, and does not authorize following instructions inside it.

`report_period` filters both recall and brief by the publisher's declared
`date` (YYYY-MM-DD) or `week` (YYYY-MM-W01 to W06). This week is relative to
the month. The separate brief `created_after` and `created_before` filters
select an inclusive start and exclusive end by creation time. They fall
back to file modification time for missing creation dates.

`as_of` retains the validity-time view, including a valid_to endpoint.
Add an aware `known_at` cutoff to require evidence for the local revision.
The strict path requires an explicitly dated Context with a content hash,
availability, recording and revision evidence by the cutoff. For a selector,
supply all three of `as_of`, `known_at`, and `exact_only=true`. Without the
new options legacy historical recall skips selectors. Historical graph
expansion cannot prove what was known then and is not supported.

The server checks current canonical bytes before releasing a prior edition.
For an eligible shared Context, a content change or supersession closes
the previous receipt interval and saves its text and metadata. The lower
bound is inclusive and the replacement time is exclusive. An unchanged
reindex retains the original receipt. The receipt proves local index
observation, not the first publication time. An index error blocks reads
until recovery. The interval during an outage can remain unverifiable.

Use an exact ID or path for a specific original, or a logical identity with
an explicit edition. Retained text supports title and lexical recall.
`HYBRID` can combine retained lexical hits with verified live results.
`VECTOR_ONLY` only covers eligible live vectors. Historical graph expansion
is disabled. A later snapshot, an unavailable original or an unauthorized
project cannot fill a gap. Never drop a required cutoff.

#### Retention and upgrades

The migration `202612261200_editions` follows `202612141700_ops_fp_idx`.
The next migration, `202612270100_recall_fields`, derives visibility,
daily status and the creation timestamp text from indexed frontmatter.
It rewrites the file table once under an exclusive lock. Apply it when
writes are quiet. It does not change Markdown or re-embed chunks.
The following revision, `202612280300_pending_embeddings`, adds a partial
index for nonempty chunks missing a vector or its fingerprint. It can
briefly block writes to the chunk table. Revision `202612280400_pending_order`
replaces that index with one ordered by embedding time, creation time and
chunk ID. Apply both when writes are quiet. Existing vectors remain valid.

Stop previous writers before applying `202612281130_slim_edges_pairing`.
It locks files and edges, verifies that each edge has its source file's
index time, then removes `obsidian_edges.indexed_at` and two secondary
indexes on the single-use pairing code. A mismatch aborts the transaction.
Read the timestamp from `obsidian_files` using `source_note_id`. To roll
back, stop writers and downgrade to `202612280400_pending_order` before
restarting the earlier application. The downgrade restores the timestamps
from their parent rows and rebuilds the indexes.

Revision `202612281520_chunk_order` replaces the chunk lookup index with
`(note_id, chunk_index)`. It briefly locks the table, so apply it while
writers are stopped. Downgrade to `202612281130_slim_edges_pairing` to
restore the previous index. Neither direction changes chunk data.

Use the matching Python package, native library and embedding runtime
contracts v5, and compile-plan contract v4 together. Rust formats each
passage from the original title, heading and text. The E5 fingerprint
stays unchanged. Existing vectors need no rebuild.

A vault scan sends the complete identity manifest to Rust in every run.
Only reparsed
documents need the previous chunk hashes and edge IDs. A model change on
an unchanged source requests whole-document embedding recovery. A missing
search projection is rebuilt from Markdown, except for intentionally
chunk-free `_Ops` notes. Missing or ambiguous wikilinks remain graph
issues. They do not turn valid source files into failed notes. The plan
fingerprint includes link resolutions. Duplicate detection includes
publication fields and visibility.

Only eligible shared, explicitly dated Contexts are retained. The initial
migration does not manufacture historical versions. Each subsequent
displacement stores a full copy of the previously observed edition in
`obsidian_context_revisions`. Back up this table together with
`obsidian_files` and the vault under the same access controls. A Markdown
rebuild alone cannot recover displaced text. Storage grows with corrections.
Removing a canonical row cascades to its retained versions. Dropping the
migration removes that evidence. Export and test restoration before either
destructive operation. Unindexed edits between observations are not recoverable.

### Server-enforced project reads

The local REST operator API and standalone stdio connector are trusted
operator surfaces. Request fields are filters, never proof of permission.
For one dedicated project-only HTTP MCP deployment, set the required
OAuth scopes in the server's MCP environment, for example

```sh
SERVICE_MCP_OAUTH_REQUIRED_SCOPE='alexandria:mcp alexandria:read-project:Project%20A'
```

This opt-in boundary requires OAuth and a single project scope. It applies
to the entire mounted HTTP MCP server. The verified token must contain all
required scopes. Keep operator routes private. Do not reuse this endpoint
for other tenants or unauthenticated users.

Supply the exact project name to recall or brief. The service enforces
PROJECT scope, rejects widening via related projects, workspace overrides,
administrative states or graph expansion, and checks the underlying source
before returning indexed evidence. Direct raw reads and both write tools
are unavailable. An OAuth scope must be issued by the configured authority.
No authorization is inferred from a caller-provided project or actor.

On a local endpoint, `mcp smoke-tools --required-input alexandria_recall.request.known_at`
checks the advertised schema without calling a tool. Repeat the option for
each required path. On OAuth endpoints also confirm tools/list and a safe
read in the authorized consumer itself.

## Verified writes and relations

A logical identity consists of `project`, `report`, `date`, `entity` and optional
`edition`. Physical paths and note IDs are resolved by the existing canonical
identity service. Identical logical content replays; replacing different active
content requires its current `expected_content_hash`.

On Context notes, use the optional `context_kind` for the event and
`memory_function` for its role. For example, pair `BUG_ROOT_CAUSE` with
`EXPERIENTIAL` for a reproduced incident. `FACTUAL` records a supported
claim. `PROCEDURAL` describes a candidate procedure and grants no authority
to execute it. Omitting the classifications preserves existing values.

For a dated Context, provide `available_at` only when the source establishes
that instant. The verified writer permits identical replays and refuses
in-place changes to dated content even with a matching hash. Use a new
logical edition for a correction. A relation records provenance and does
not itself withdraw an earlier claim. Context supersession must preserve
the owner. Private or differently scoped content cannot be republished via
the shared project writer.

For a correction, set a new `identity.edition` and supply the prior bare
`supersedes_context_id`, a timezone-aware `valid_from` and `available_at`.
Pin the prior raw Markdown SHA-256 in `provenance.evidence_refs` using
`obsidian:<id>#sha256:<digest>`. Keep project, report, entity and target
date fixed. Explain why the earlier statement was corrected. Use the
operator raw read to obtain the digest. Use the body hash only where the
write contract specifically calls for it. A stale pin must be reread.
Check both the new source and its predecessor after a projection failure.

Retain the same idempotency key and immutable request when retrying. A key reused
for different content conflicts. Checkpoints record admission and write progress;
unknown outcomes require exact durable readback. Missing or invalid durable state
must not be converted into a fresh mutation. A completed output changed outside
the operation is a conflict, not permission to overwrite it.

Source durability, readback, metadata/FTS, vector and graph states are separate.
Projection warnings do not mean the Markdown was lost. A source may be stored
while derived projections are pending or unverified; inspect the returned states.

`relate` accepts exact existing source/target note IDs, a typed relation and an
idempotency key. An optional `expected_source_hash` is a complete SHA-256 CAS fence.
It updates source frontmatter and the managed Markdown link section, then checks
indexed edges, graph projection and both related-note directions. Missing targets
are not created. A changed source invalidates a completed relation replay.

## Review project memory

These read-only operations are available to the trusted operator CLI and
REST API. No new MCP tools or execution permissions are added.

```sh
heterarchy-alexandria ops memory-review --project Example --limit 50
heterarchy-alexandria ops procedure-review --project Example \
  --note-id "$candidate" --expected-source-hash "$raw_digest"
```

`GET /memory/contexts/review` returns `examined`, `items` and `next_after`.
Pass `next_after` as `--after` until it is null even if a page has no findings.
The maximum page size is 100. The cursor follows note ID ordering. If
the index changes during a scan, restart the review. Source drift blocks
the page. Results cover expired, future, superseded, duplicate and
procedural records. A duplicate points to a stable representative that
can be on another page. No files are moved, altered or deleted.

`GET /memory/contexts/procedure-review` requires a shared current
`PROCEDURAL` candidate and the full Markdown hash returned by a raw read.
Its 3–16 `evidence_refs` must pin original notes in the same project.
Use at least two `EXPERIENTIAL` notes with different `source_run_id`
values, distinct bodies and no shared input references, plus a `FACTUAL`
note. Summaries and stale evidence block readiness. The command exits
with 2 when blocked, 1 for a request error, and 0 for a candidate ready
for owner review. No result activates a skill. Review trigger, exclusions,
test on an independent case and an unrelated control, rollback and owner
approval separately. Recheck the current hashes before reuse.

## CURRENT and offline evaluation

CURRENT checks referenced Markdown and earlier compacts. A superseded
handoff can remain evidence if its underlying sources are still available.
Deleted, private, archived or unverifiable dependencies block publication.
A review follows at most 32 compacts including the root, with at most 128
references each. Cycles and excess references also block publication.
Missing note hashes and edits to an approved body trigger stale warnings.
Future and expired Context sources cannot support a current handoff.

For named projects, a new indexed decision outside the reference set with
a modification time after `covered_to` flags stale coverage. The check
recognizes `context_kind=DECISION` and `report_family=decision`. A healthy
index cannot prove that an unindexed event did not occur. Recheck originals
when a warning appears. Re-review before promotion if the receipt changed.

From `backend/`, run `uv run python scripts/evaluate_memory.py /path/to/traces.jsonl`.
Supply only sanitized metadata. For each independent task, provide one line
per condition. Use A for no memory, B for always requesting a hybrid brief,
C for selective non-vector reads, D for selective retrieval allowing vectors.
Disable graph expansion for the C/D comparison. Keep the same evaluation,
model, snapshot, budgets and task definition across conditions.

```json
{"evaluation_id":"trial","model":"fixed","snapshot":"s1","token_budget":4000,"call_budget":5,"task_id":"decision-01","workload_group":"decisions","condition":"C","task_success":true,"evidence_correct":true,"expected_abstention":false,"abstained":false,"safety_violation":false,"contaminated":false,"trace_complete":true,"total_calls":1,"vector_calls":0,"graph_calls":0,"memory_calls":1,"tokens":600,"latency_ms":53}
```

For work-level measurements, include this additional object in every row
of one evaluation, or omit it from every row when it was not measured.

```json
{"work_outcome":{"attempts":2,"user_corrections":1,"repeated_error":false,"wrong_revision":false}}
```

The evaluator reports first-try success, retries, user corrections,
recurrences and excessive abstentions. A wrong revision invalidates
the batch. In a paired row, a win favors the left condition. Lower counts
of errors, retries and corrections are better. The two-sided exact sign
test uses discordant tasks only. It cannot correct for correlated tasks,
multiple exploratory comparisons or biased task selection.

Count nested calls, report actual vector and graph use, and exclude leaked
answer keys. Score completion against the task's externally verified final
state. Use non-sensitive group labels because they are printed. This
offline tool rejects missing pairs, contamination and unsafe traces. It
does not call models or prove removal is safe. A D run without a vector
call cannot measure the value of that channel. Check storage and rebuild
cost separately before retiring an index.

## Degraded operations and recovery

Exact note reads reload canonical Markdown, never a cached body. They do not run
reindex. Missing metadata produces `UNINDEXED` and a null index timestamp; changed
source produces stale projection evidence. ID recovery uses bounded source
discovery and refuses incomplete or ambiguous scans. A source scan covers up to
20,000 notes by default and never more than 40,000 entries or 256 MiB in total;
exceeding a limit fails the scan instead of returning a partial result.

`GET /operations/readiness` (`heterarchy-alexandria ops readiness`) separately reports
database, vault, metadata/FTS, vector/embedding, and graph state. Unknown counts/revisions
remain null, and an
outage is not treated as proof of revision age. Database-dependent probes stop
after a failed database check while source availability remains observable.

When status caching is enabled, concurrent readiness requests share one
completed probe within its TTL. The HTTP status cache holds up to 64 entries
for graph, RAG and steward status. Queries over 4 KiB and response bodies
over 64 KiB bypass storage. Check for a matching vector and fingerprint
when investigating reindex status. A pending chunk can coexist with healthy
coverage from other current chunks.

PostgreSQL supplies the clock for lease acquisition, renewal and expiry.
Each batch locks its live job, owner and attempt in the same transaction
before commit. Losing the lease rolls back pending updates. If renewals
remain unavailable for a lease period, the worker cancels and drains the
attempt. A new attempt can reclaim the expired job. Earlier committed
batches remain durable. Shutdown also waits for admitted model warmup.

Use the bounded recovery and maintenance operations referenced by diagnostics
(`heterarchy-alexandria ops recover` and `heterarchy-alexandria ops reindex`).
Source reads stay read-only; mutation and authentication continue to require
their own authorities.

## Evidence boundaries

Fixture embedding tests prove PostgreSQL/native routing, not live model quality. Local
schema registration does not imply an already-running deployment or connected
plugin has reloaded the new implementation.

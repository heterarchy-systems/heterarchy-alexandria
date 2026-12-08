# Agent memory operations

Use the Core 5 MCP operations for ordinary agent work, and use the `heterarchy-alexandria`
CLI (`compact`, `notes`, `graph`, `ops`) or local HTTP APIs for stewardship and diagnostics.
HTTP routes are local operator/backend surfaces; authenticated public access
continues through MCP. These operations do not grant additional permissions.

| Operation | Surface | HTTP |
| --- | --- | --- |
| Bounded context brief | `alexandria_context_brief` (MCP) | `POST /memory/contexts/retrieval/brief` |
| Multi-scope recall | `alexandria_recall` (MCP) | `POST /memory/recall` |
| Exact or raw note read | `alexandria_read_note` (MCP) / `notes read` (CLI) | `GET /obsidian/notes/{by-path,raw,{note_id}}` |
| Remember / verified upsert | `alexandria_verified_upsert` (MCP) | `POST /obsidian/verified-upsert` |
| Typed note relation | `alexandria_relate` (MCP) / `graph relate` (CLI) | `POST /obsidian/notes/relate` |
| Diagnostic note verify | `heterarchy-alexandria ops verify` (CLI) | `POST /obsidian/verified-upsert/verify` |

`alexandria_recall`, `alexandria_verified_upsert`, and `alexandria_relate` accept a typed
`request` argument matching the HTTP request body; `alexandria_context_brief` and
`alexandria_read_note` take direct typed parameters. The local OpenAPI document and MCP
input/output schemas describe the exact fields.

## Recall

```json
{
  "query": "Why did remembered evidence disappear from semantic searches?",
  "project": "Heterarchy Alexandria",
  "related_projects": ["Heterarchy Forge"],
  "scope_mode": "AUTO",
  "limit": 5
}
```

AUTO selects identity lanes that are actually available and records missing lanes
as skipped. STRICT retains the low-level scope validation contract. Related
projects are bounded explicit context; they do not bypass workspace, user or
session isolation. An exact selector accepts one note ID, path or logical identity.

Ordinary Vault notes with no declared scope use PROJECT when a project is present,
or GLOBAL otherwise, consistently in FTS, vector and graph candidate retrieval.
Context notes still require their explicit scope contract; private scopes keep
their identity filters.

The cascade tries exact evidence, lexical/title/alias evidence, semantic retrieval,
related-project expansion and bounded global-scope fallback. Empty FTS stages use
the existing vector lane without repeating lexical work. The result distinguishes
`MATCHED`, `NO_CONFIDENT_MATCH`, `SEARCH_EXHAUSTED` and `DEGRADED_SEARCH`, with stage
trace, actual strategy, affinity and bounded provenance. Graph expansion continues
to use the existing PostgreSQL/Rust retrieval path.

An aware `as_of` timestamp selects historical validity through the existing temporal
authority. Current recall excludes future/superseded state and preserves unresolved
conflict evidence. Unknown authority or projection evidence remains unknown.

## Verified writes and relations

A logical identity consists of `project`, `report`, `date`, `entity` and optional
`edition`. Physical paths and note IDs are resolved by the existing canonical
identity service. Identical logical content replays; replacing different active
content requires its current `expected_content_hash`.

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

Use the existing recovery plan/run operations referenced by diagnostics. Source
reads stay read-only; mutation and authentication continue to require their own
authorities. Recovery admission and active-record updates are fenced across
processes, with atomic durable record replacement.

## Evidence boundaries

Fixture embedding tests prove PostgreSQL/native routing, not live model quality. Local
schema registration does not imply an already-running deployment or connected
plugin has reloaded the new implementation.

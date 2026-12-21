---
name: alexandria-library
description: Retrieve durable project decisions and evidence from Alexandria with bounded briefs, exact source reads and provenance; remember logical outputs or route to focused storage, CURRENT, graph and recovery workflows.
---

# Alexandria Library

Use Alexandria for a durable memory gap after checking the conversation, loaded
skills and relevant local files. Honor an instruction not to use Alexandria.

## Retrieve the specific gap

Reuse a relevant, already-known CURRENT Compact (or fetch it via
`heterarchy-alexandria compact get --project <project>`). Otherwise start with
`alexandria_context_brief` using a real project/scope, `byte_budget=16000`,
`record_budget=8`, and `strategy="HYBRID"`. These are starting budgets, not tool
defaults or permission to broaden the user's request.

```json
{"tool":"alexandria_context_brief","arguments":{"query":"What decision governs this project?","project":"heterarchy-alexandria","include_scopes":["PROJECT"],"byte_budget":16000,"record_budget":8,"strategy":"HYBRID","previously_delivered":[]}}
```

Keep delivered `(context_id, content_hash)` pairs in the consumer/session and
send them as `previously_delivered` next time. An updated hash can be delivered
again. Omitted/suppressed references remain exact-refetch candidates; neither
means the source is missing. Read only sources needed for the answer (via
`alexandria_read_note`) and cite canonical identities with their current
hash/provenance.

Use `alexandria_recall` with `scope_mode="AUTO"` when multi-scope routing or a
remaining gap needs it. Supply available workspace/project/agent/session/user
identities; inspect skipped lanes, effective strategy, trace and nullable
provenance. AUTO searches the given project (or every project when none is
given) together with GLOBAL in one stage. An `outcome` of
`NO_CONFIDENT_MATCH` can still carry a correct top match just below the
confidence gate; read the top result before rephrasing. For strict
project-only recall, use `scope_mode="STRICT"`, `project`, and
`include_scopes=["PROJECT"]`; inspect returned scope evidence.

Brief/recall filters worth knowing:
- Omitting both `project` and `include_scopes` searches GLOBAL notes and every
  project. Name a project only when the answer must come from it.
- Daily compacts are hidden by default because they match almost anything; set
  `include_daily_compacts=true` only for "what happened that day" questions.
- For time-bounded questions ("last week", "2nd week of December"), resolve the
  dates yourself and pass `created_after`/`created_before` as ISO-8601 with a
  timezone.
- Weak vector-only neighbours are dropped. An empty result means no confident
  match for that query, not that the note is missing; try an exact selector or
  a different angle rather than rephrasing the same query.

An `exact_selector` has one of `note_id`, `path`, or `logical_identity`. A known
exact source is preferable to repeating broad searches. Degraded retrieval or
an empty result does not prove source loss. Expand the graph only from a seed
that has been read and verified.

## Select the operation

| Need | Procedure |
|---|---|
| Budgeted context brief or exact note read | Core MCP: `alexandria_context_brief`, `alexandria_recall`, `alexandria_read_note` |
| Logical project/report/date/entity output | Core MCP: `alexandria_verified_upsert` with a stable key and source CAS on replacement |
| Typed relationship between existing notes | Core MCP: `alexandria_relate` (or CLI: `heterarchy-alexandria graph relate`) |
| Generic exact-path note, anchor patch, repair, or move-plan | [Safe Markdown Storage](../safe-markdown-storage/SKILL.md) (`heterarchy-alexandria notes ...`) |
| Project-aware final CURRENT refresh | [CURRENT Refresh](../alexandria-current-refresh/SKILL.md) (`heterarchy-alexandria compact ...`) |
| Graph projection health, link issues, or typed relations | [Graph Care](../alexandria-graph-care/SKILL.md) (`heterarchy-alexandria graph care ...`) |
| Read-only note/identity/projection diagnosis | CLI: `heterarchy-alexandria ops verify` with exactly one selector |
| Source/index/RAG recovery | [Operational Sync](../operational-sync/SKILL.md) (`heterarchy-alexandria ops ...`) |
| Batch jobs or dead-letter queue | [Maintenance and DLQ](../alexandria-maintenance-dlq/SKILL.md) (`heterarchy-alexandria ops queue`) |
| MCP authorization/connection problem | [Connection Hub](../connection-hub/SKILL.md) |

`alexandria_recall`, `alexandria_verified_upsert`, and `alexandria_relate` use
nested `request` arguments; `alexandria_context_brief` and `alexandria_read_note`
use flat arguments. Inspect the deployed registered schema; do not wrap every
tool indiscriminately. Read [Composite examples](references/composite-operations.md)
only when writing logical outputs, creating relations, or verifying notes.

## Record what was decided

Memory that is never written cannot be recalled. Before ending work that
produced a durable outcome, such as a merged fix and its root cause, a design
decision and its rejected alternative, or a deployment gotcha, record it with
`alexandria_verified_upsert`. Use a stable logical key per topic, the real
project, and a short body: what changed, why, and where (commit/PR). Skip
routine edits, in-progress state, and anything the repo or git history already
states plainly. Never store secrets or credentials.

## Evidence and availability

Source COMMITTED and pending vector/graph projections are separate outcomes;
note mutations automatically enqueue deduplicated background incremental
embedding jobs while keeping existing vector embeddings active for `HYBRID`
recall.
After a lost write response, keep the original request/key and verify exact
durable readback (`alexandria_read_note` or `heterarchy-alexandria ops verify`)
before retry. Uncertain or corrupt evidence cannot be cured by a fresh key or
by calling a timeout a failure.

Repo edits do not reload a running deployment. A missing capability remains an
explicit gap; use available exact reads for diagnosis and continue independent
work.

Markdown owns note source/relationships; PostgreSQL owns indexed/runtime
persistence; Rust owns deterministic retrieval/graph compute. Runtime status
comes from current MCP/CLI readiness surfaces (`heterarchy-alexandria ops readiness`,
checking the 4 core subsystems `database`, `vault`, `graph`, and `rag`).
Use only CLI groups shown by `heterarchy-alexandria --help`.

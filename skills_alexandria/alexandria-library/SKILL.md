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
provenance. AUTO can include its declared global fallback. For strict
project-only recall, use `scope_mode="STRICT"`, `project`, and
`include_scopes=["PROJECT"]`; inspect returned scope evidence.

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

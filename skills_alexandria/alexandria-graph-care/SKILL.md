---
name: alexandria-graph-care
description: Diagnose Alexandria graph projection health and link issues, rebuild the PostgreSQL graph projection, and persist verified typed relations between existing managed notes.
---

# Alexandria Graph Care

Use when graph projection status, missing/ambiguous targets, or a particular
typed relation needs inspection via the `heterarchy-alexandria graph` CLI group
(and `alexandria_relate` via MCP for interactive typed relations). Normal memory
delivery uses the Library brief first.

Markdown owns durable relationships, PostgreSQL owns indexed graph state, and
Rust computes graph projection/traversal. Do not add another graph store or
reproduce graph compute in client-side Python.

## Inspect projection health and link issues

Run `heterarchy-alexandria graph care --action projection_status` to check
projection readiness, and `heterarchy-alexandria graph care --action list_issues`
to paginate missing or ambiguous link issues (`--code`, `--note-id`, `--path`,
`--limit`, `--cursor`):

```bash
heterarchy-alexandria graph care --action projection_status
heterarchy-alexandria graph care --action list_issues --limit 50
```

If the projection is uninitialized, stale, or unavailable, rebuild it explicitly
before making a resolution claim:

```bash
heterarchy-alexandria graph care --action rebuild_projection
```

You can also run `heterarchy-alexandria ops recover` via
[Operational Sync](../operational-sync/SKILL.md) to rebuild both the Vault
metadata index and the PostgreSQL graph projection sequentially.

## Persist verified typed relations

Read both exact notes (`alexandria_read_note` via MCP or
`heterarchy-alexandria notes read`) before mutating a relation. If a
relationship repair is requested and source evidence supports it, use
`alexandria_relate` via MCP (with nested `request` fields `source_note_id`,
`target_note_id`, `relation`, a stable `idempotency_key`, and the returned
source hash as `expected_source_hash`) or `heterarchy-alexandria graph relate`:

```bash
heterarchy-alexandria graph relate \
  --source-note-id parent-note-id \
  --target-note-id child-note-id \
  --relation contains \
  --idempotency-key relate:parent:child:contains \
  --expected-source-hash <source-sha256>
```

For canonical parent ownership, the source is the existing parent/hub and the
target is the child with relation `contains`. Keep source/edge/backlink/projection
evidence separate; resolve uncertain outcomes through exact durable readback
(`alexandria_read_note` or `heterarchy-alexandria notes read`) before retry.

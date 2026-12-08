---
name: alexandria-graph-care
description: Diagnose Alexandria graph link issues and orphan debt, inspect evidence-backed relation candidates, and record standalone decisions or verify resolution without automatically creating links or targets.
---

# Alexandria Graph Care

Use when graph discovery, missing parents, orphan debt or a particular relation
needs inspection via the `heterarchy-alexandria graph` CLI group (and
`alexandria_relate` via MCP for interactive typed relations). Normal memory
delivery uses the Library brief first.

Markdown owns durable relationships, PostgreSQL owns indexed graph state, and
Rust computes graph projection/traversal/suggestions. Do not add another graph
store or reproduce graph compute in client-side Python.

## Identify the kind of debt

Run `heterarchy-alexandria graph care --action projection_status` and, for
missing or ambiguous links, `heterarchy-alexandria graph care --action list_issues`.
Projection `status=ready` and link `issue_total=0` do not prove orphan debt is
zero. If projection is uninitialized or unavailable, repair it with
`heterarchy-alexandria graph care --action rebuild_projection` or through
[Operational Sync](../operational-sync/SKILL.md) before making a resolution claim.

```bash
heterarchy-alexandria graph care \
  --action list_orphans \
  --project heterarchy-alexandria \
  --limit 50
```

Page using `--cursor <next_cursor>`, preserving the same `--project`/filter.
Maximum census page size is 200. The census records first/last-seen diagnostic
metadata; it does not create or edit canonical notes. Distinguish measured
`debt_kinds`, in/out degree, `canonical_parent_count`, wikilink-only connectivity
and declared unresolved relations. A wikilink is not canonical contains-parent
ownership. Archive/historical standalone notes can be intentional.

## Read suggestions as evidence

Read one exact seed note (`alexandria_read_note` via MCP or
`heterarchy-alexandria notes read`) before requesting candidates:

```bash
heterarchy-alexandria graph care \
  --action suggest_relations \
  --note-id exact-existing-note-id \
  --limit 10
```

Use `--note-id` or `--path`; maximum 50 suggestions. Inspect candidate
identity/path, proposed relation, shared tags/neighbors, title overlap,
confidence and explanation. Read the exact candidate before treating it as a
parent. No returned suggestion grants permission to mutate a relation. Do not
create a target merely to make the orphan count zero.

If a relationship repair is requested and evidence supports it, use
`alexandria_relate` via MCP (with nested `request` fields `source_note_id`,
`target_note_id`, `relation`, a stable `idempotency_key`, and the returned source
hash as `expected_source_hash`) or `heterarchy-alexandria graph relate`:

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
evidence separate; resolve uncertain outcomes through receipts before retry.

## Record intentional standalone or verify resolution

When the task calls for accepting a standalone node:

```bash
heterarchy-alexandria graph care \
  --action acknowledge_orphan \
  --note-id exact-existing-note-id \
  --decision ACKNOWLEDGED_STANDALONE \
  --reason "Intentional archived reference; no canonical parent required." \
  --acknowledged-by task-operator
```

`IGNORED_WITH_REASON` requires `--reason`. Acknowledgement is persisted
provenance, not debt deletion. An existing different decision is a conflict.

After an authorized repair and current projection verification, use:

```bash
heterarchy-alexandria graph care \
  --action orphan_status \
  --note-id exact-existing-note-id
```

OPEN/acknowledged statuses describe current debt. RESOLVED requires a verified,
initialized projection with the actual node and no current native debt; a
missing node/projection cannot prove resolution. Retain first/last run IDs and
readback evidence. A reappearing debt preserves acknowledgement history.

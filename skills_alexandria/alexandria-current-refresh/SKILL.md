---
name: alexandria-current-refresh
description: Draft, semantically edit, review and promote a project CURRENT Memory Compact with exact source/body fences.
---

# Alexandria CURRENT Refresh

Use for a requested project handoff/CURRENT refresh or period closure via the
`heterarchy-alexandria compact` CLI group. Ordinary recall stays with
[Alexandria Library](../alexandria-library/SKILL.md).

## Establish the source and coverage

Read the current project Compact (`heterarchy-alexandria compact get --project <project>`)
and the exact supporting sources (`alexandria_read_note` via MCP or
`heterarchy-alexandria notes read`). Retain source IDs, detail paths and
returned hashes. A source origin type is not its privacy scope;
AGENT/USER/SESSION/WORKSPACE-private observations cannot be exposed through
public project CURRENT. Never invent IDs or echo a requested hash as observed
source evidence.

Check coverage separately from the review score. A new project decision outside
the source list, a corrected source, missing evidence or an unavailable coverage
check calls for inspecting the affected originals. Compare the report period
with the actual receipt time. Do not count a source, its wiki and its weekly
summary as independent evidence. Do not copy a private, revoked or inaccessible
reference into a public draft. On failure keep the previous approved version
only if it remains authorized.

Previous CURRENTs can be cited after supersession while their sources
remain available. Include the original evidence for the decision. Treat a
cycle, an unverified reference or a chain exceeding 32 compacts or 128
references per compact as blocked. Resolve the source gap before promotion.

## Draft, edit, review, apply

Preview `heterarchy-alexandria compact refresh` without `--apply` and with
`--draft-only`, supplying project-specific `--source-refs-file` (or
`--source-refs-json`) and `--semantic-template-file` / `--body-file` (or inline
options). The default generated body contains readiness scaffolding; it is not
an inferred project summary. Ground facts in sources and author the final
semantic body before promotion.

If the preview says a refresh is needed, authorized draft creation uses the same
inputs with `--apply --draft-only`. If no refresh is needed, retain the current
result; use `--force` only for an intentionally requested refresh. Inspect
returned blockers and created Compact identity rather than assuming `--apply`
always creates a draft. A stale review of the old CURRENT can block this
workflow. Passing `--apply --draft-only` creates a DRAFT without promoting
CURRENT; supply optional `--covered-to`, `--body-file` / `--semantic-template-file`,
and exact `--source-refs-file` inputs through the CLI. If the backend is
unavailable, report the draft-creation capability gap; do not rewrite CURRENT
directly.

```bash
heterarchy-alexandria compact refresh \
  --project heterarchy-alexandria \
  --draft-only
```

Read the created DRAFT with `heterarchy-alexandria compact get --compact-id <draft-id>`
and retain its `draft_hash`. Edit through the DRAFT-only CLI command, not an
ordinary note-write to a CURRENT path:

```bash
heterarchy-alexandria compact edit \
  --compact-id <returned-draft-id> \
  --expected-draft-hash <returned-draft-hash> \
  --body-file /path/to/final-compact.md
```

Use the actual 64-character hex `draft_hash` returned by `compact get`
(pass `--body` for short inline text or `--body-file -` for stdin). Include
Durable Decisions, Current State, Risks and Blockers, Next Actions, Coverage and
Evidence Summary. Coverage identifies project and aware start/end boundaries;
Evidence Summary links the actual source IDs/paths/titles.

Run `heterarchy-alexandria compact review --compact-id <returned-draft-id>`
after the last semantic edit. General rubric PASS is insufficient: CURRENT
admission requires `total_score == max_score == 20`, available source evidence
and no drift. Resolve missing/unlinked/private references or contradictions and
review again.

Authorized promotion uses the exact returned review hash:

```bash
heterarchy-alexandria compact apply \
  --compact-id <returned-draft-id> \
  --expected-review-hash <returned-review-hash>
```

Use the actual 64-character hex `review_hash` returned by `compact review`. Any body/source
change invalidates it. A body-only edit can reuse unchanged source refs, but the
edit command cannot replace them. If a pinned source content hash changed,
create a fresh DRAFT with newly observed source refs and review that draft;
editing only the old body cannot cure a stale pinned source hash. A
revision-only change with the same content hash still requires a fresh
authoritative review. Do not reuse old scores or bypass RAG admission. CURRENT
creation and promotion are gated on RAG health: an unhealthy FTS, vector or
embedding component (or any RAG warning) rejects the apply with HTTP 400
`blocked_by_rag_health`, listing `gate_status`, `components`, `warnings`,
`recommended_recovery_tools` and `retryable`. Follow the recommended CLI
commands (`heterarchy-alexandria ops rag-status`, then a queued
`heterarchy-alexandria ops reindex` when reindex is required; see
[Operational Sync](../operational-sync/SKILL.md)), wait for healthy RAG, then
review and apply again; never work around the gate. A failed apply leaves the
previous CURRENT in place. On an uncertain response, read the draft and project
CURRENT before another promotion attempt.

## Verify the final body

Read project CURRENT with `heterarchy-alexandria compact get --project <project>`
(or pass `--list` to inspect paginated artifacts). Require the expected
identity, one CURRENT for the project, the final semantic body,
`review_attestation_status="VERIFIED"`, and matching
`reviewed_body_hash`/`current_body_hash` plus the admitted
`review_receipt_hash`. Report operational RAG/graph freshness separately. A
local unit/ASGI proof does not prove a deployed model/provider is healthy.

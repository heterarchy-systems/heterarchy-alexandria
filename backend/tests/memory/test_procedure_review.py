"""Procedure readiness through real PostgreSQL, canonical Markdown and the operator API."""

from __future__ import annotations

import os
from contextlib import aclosing
from pathlib import Path

import anyio
from tests.mcp.test_mcp_public_domain_roundtrip import (
    _client,
    _database_session,
    _with_lifespan,
)
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.cli.gateways.ops_http_gateway import OpsStatusHttpGateway
from app.shared.compute.native_text_hashing import hash_text


def test_procedure_review_requires_distinct_current_evidence_and_pinned_hashes() -> (
    None
):
    async def scenario() -> None:
        vault = Path(os.environ["SERVICE_OBSIDIAN_VAULT_PATH"])
        project = "review-candidate"
        async with _database_session() as session, aclosing(_client()) as client:
            gateway = OpsStatusHttpGateway(client)

            async def save(key, role, *, run=None, body=None, refs=(), **metadata):
                path = f"Alexandria/procedures/{key}.md"
                await seed_obsidian_context(
                    session,
                    vault,
                    note_id=key,
                    title=key,
                    project=project,
                    relative_path=path,
                    body=body or f"Observed outcome for {key}.",
                    extra_frontmatter={
                        "memory_function": role,
                        "source_run_id": run,
                        "evidence_refs": list(refs),
                        **metadata,
                    },
                )
                digest = hash_text((vault / path).read_text())
                return f"obsidian:{key}#sha256:{digest}"

            async def review(key, refs, **fields):
                pin = await save(key, "PROCEDURAL", refs=refs, **fields)
                return await gateway.procedure_review(
                    project, key, pin.split("#sha256:")[1]
                )

            fact = await save("fact", "FACTUAL")
            first = await save(
                "run-a", "EXPERIENTIAL", run="r1", body="First occurrence"
            )
            second = await save("run-b", "EXPERIENTIAL", run="r2")
            refs = [fact, first, second]
            candidate = await save("candidate", "PROCEDURAL", refs=refs)
            digest = candidate.split("#sha256:")[1]
            approved = await gateway.procedure_review(project, "candidate", digest)
            assert approved == {
                "ready_for_owner_review": True,
                "reasons": [],
                "independent_runs": 2,
                "factual_sources": 1,
            }
            unavailable = await gateway.procedure_review(project, "candidate", "0" * 64)
            assert (
                unavailable["ready_for_owner_review"] is False
                and unavailable["independent_runs"] == 0
            )
            assert (
                await gateway.procedure_review("foreign", "candidate", digest)
                == unavailable
            )

            for key, options in (
                ("same-run", {"run": "r1"}),
                (
                    "same-input",
                    {
                        "run": "r3",
                        "body": "First occurrence",
                        "context_kind": "RESEARCH",
                    },
                ),
                ("same-reference", {"run": "r4", "evidence_refs": ["source://one"]}),
            ):
                other = await save(key, "EXPERIENTIAL", **options)
                run = first
                if key == "same-reference":
                    run = await save(
                        "mirror", "EXPERIENTIAL", run="r5", refs=["source://one"]
                    )
                result = await review(key + "-candidate", [fact, run, other])
                assert not result["ready_for_owner_review"]
            assert await review("duplicate-ref", [fact, first, first]) == unavailable
            assert not (await review("nested", [fact, first, candidate]))[
                "ready_for_owner_review"
            ]
            for key, fields in (
                ("compiled", {"context_kind": "COMPACT"}),
                ("daily", {"compact_granularity": "daily"}),
                ("weekly", {"document_type": "weekly-temporal-compact"}),
            ):
                assert await review(key, refs, **fields) == unavailable

            stale_ref = first.split("#")[0] + "#sha256:" + "1" * 64
            assert await review("stale", [fact, stale_ref, second]) == unavailable
            (vault / "Alexandria/procedures/fact.md").unlink()
            assert (
                await gateway.procedure_review(project, "candidate", digest)
                == unavailable
            )

    anyio.run(_with_lifespan, scenario)

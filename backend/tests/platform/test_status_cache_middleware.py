"""Short-lived in-memory graph and embedding status cache contracts."""

from __future__ import annotations

import asyncio

import httpx
from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.platform.config.maintenance_config import StatusCacheConfig
from app.platform.middleware.status_cache import InMemoryStatusCacheMiddleware


def test_graph_and_embedding_status_use_monotonic_ttls_and_preserve_headers() -> None:
    """Exact status GETs should cache for configured TTLs and expire deterministically."""
    now = 100.0

    def fake_clock() -> float:
        return now

    app = FastAPI()
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=StatusCacheConfig(
            _env_file=None,
            cache_enabled=True,
            graph_status_ttl_seconds=5,
            embedding_health_ttl_seconds=10,
        ),
        clock=fake_clock,
    )
    calls = {"graph": 0, "embedding": 0}

    @app.get("/obsidian/graph/projection/status")
    async def graph_status() -> dict[str, int]:
        calls["graph"] += 1
        return {"calls": calls["graph"]}

    @app.get("/memory/contexts/rag/status")
    async def embedding_status(response: Response) -> dict[str, int]:
        response.headers["X-Alexandria-Retrieval-Kernel-Authority"] = "rust"
        calls["embedding"] += 1
        return {"calls": calls["embedding"]}

    with TestClient(app) as client:
        first_graph = client.get("/obsidian/graph/projection/status")
        second_graph = client.get("/obsidian/graph/projection/status")
        first_embedding = client.get("/memory/contexts/rag/status")
        second_embedding = client.get("/memory/contexts/rag/status")

        assert first_graph.headers["X-Alexandria-Cache"] == "MISS"
        assert second_graph.headers["X-Alexandria-Cache"] == "HIT"
        assert first_embedding.headers["X-Alexandria-Cache"] == "MISS"
        assert second_embedding.headers["X-Alexandria-Cache"] == "HIT"
        assert (
            first_embedding.headers["X-Alexandria-Retrieval-Kernel-Authority"] == "rust"
        )
        assert (
            second_embedding.headers["X-Alexandria-Retrieval-Kernel-Authority"]
            == "rust"
        )
        assert calls == {"graph": 1, "embedding": 1}

        now = 106.0
        third_graph = client.get("/obsidian/graph/projection/status")
        third_embedding = client.get("/memory/contexts/rag/status")

        assert third_graph.headers["X-Alexandria-Cache"] == "MISS"
        assert third_embedding.headers["X-Alexandria-Cache"] == "HIT"
        assert calls == {"graph": 2, "embedding": 1}

        now = 111.0
        fourth_embedding = client.get("/memory/contexts/rag/status")
        assert fourth_embedding.headers["X-Alexandria-Cache"] == "MISS"
        assert calls == {"graph": 2, "embedding": 2}


def test_related_mutations_invalidate_cached_status_only_on_success() -> None:
    """Successful write endpoints evict affected cached status entries; 5xx leaves cache intact."""
    app = FastAPI()
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=StatusCacheConfig(_env_file=None, cache_enabled=True),
    )
    calls = {"graph": 0, "embedding": 0, "fail_rebuild": 0}

    @app.get("/obsidian/graph/projection/status")
    async def graph_status() -> dict[str, int]:
        calls["graph"] += 1
        return {"calls": calls["graph"]}

    @app.get("/memory/contexts/rag/status")
    async def embedding_status() -> dict[str, int]:
        calls["embedding"] += 1
        return {"calls": calls["embedding"]}

    @app.post("/obsidian/index/rebuild")
    async def rebuild_index() -> dict[str, str]:
        if calls["fail_rebuild"]:
            raise HTTPException(status_code=503, detail="unavailable")
        return {"status": "ok"}

    @app.post("/operations/maintenance/embedding-reindex/jobs")
    async def enqueue_reindex() -> dict[str, str]:
        return {"job_id": "j-1"}

    with TestClient(app) as client:
        assert (
            client.get("/obsidian/graph/projection/status").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )
        assert (
            client.get("/memory/contexts/rag/status").headers["X-Alexandria-Cache"]
            == "MISS"
        )

        calls["fail_rebuild"] = 1
        assert client.post("/obsidian/index/rebuild").status_code == 503
        assert (
            client.get("/obsidian/graph/projection/status").headers[
                "X-Alexandria-Cache"
            ]
            == "HIT"
        )

        calls["fail_rebuild"] = 0
        assert client.post("/obsidian/index/rebuild").status_code == 200
        assert (
            client.get("/obsidian/graph/projection/status").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )
        assert (
            client.get("/memory/contexts/rag/status").headers["X-Alexandria-Cache"]
            == "MISS"
        )

        assert (
            client.post("/operations/maintenance/embedding-reindex/jobs").status_code
            == 200
        )
        assert (
            client.get("/obsidian/graph/projection/status").headers[
                "X-Alexandria-Cache"
            ]
            == "HIT"
        )
        assert (
            client.get("/memory/contexts/rag/status").headers["X-Alexandria-Cache"]
            == "MISS"
        )


def test_steward_readiness_caches_by_query_string_and_invalidates_all_variants() -> (
    None
):
    """Steward readiness caches per canonical query string and evicts all variants on mutations."""
    now = 50.0

    def fake_clock() -> float:
        return now

    app = FastAPI()
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=StatusCacheConfig(
            _env_file=None,
            cache_enabled=True,
            operational_readiness_ttl_seconds=4,
        ),
        clock=fake_clock,
    )
    calls = {"readiness": 0}

    @app.get("/operations/memory-steward/readiness")
    async def steward_readiness(
        project: str | None = None,
        max_compact_age_days: int = 30,
    ) -> dict[str, object]:
        calls["readiness"] += 1
        return {
            "calls": calls["readiness"],
            "project": project,
            "max_compact_age_days": max_compact_age_days,
        }

    @app.get("/memory/compacts/current")
    async def current_compact() -> dict[str, str]:
        return {"id": "c-current"}

    @app.post("/operations/memory-steward/refresh-current-compact")
    async def refresh_current() -> dict[str, str]:
        return {"status": "refreshed"}

    @app.post("/memory/compacts/{compact_id}/mark-current")
    async def mark_current(compact_id: str) -> dict[str, str]:
        return {"id": compact_id}

    @app.post("/obsidian/index/rebuild")
    async def rebuild_index() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/operations/maintenance/embedding-reindex/jobs")
    async def enqueue_reindex() -> dict[str, str]:
        return {"job_id": "j-1"}

    with TestClient(app) as client:
        alpha_first = client.get(
            "/operations/memory-steward/readiness?project=alpha&max_compact_age_days=14"
        )
        alpha_reordered = client.get(
            "/operations/memory-steward/readiness?max_compact_age_days=14&project=alpha"
        )
        beta_first = client.get(
            "/operations/memory-steward/readiness?project=beta&max_compact_age_days=14"
        )
        default_first = client.get("/operations/memory-steward/readiness")

        assert alpha_first.headers["X-Alexandria-Cache"] == "MISS"
        assert alpha_reordered.headers["X-Alexandria-Cache"] == "HIT"
        assert alpha_reordered.json() == alpha_first.json()
        assert beta_first.headers["X-Alexandria-Cache"] == "MISS"
        assert beta_first.json()["project"] == "beta"
        assert default_first.headers["X-Alexandria-Cache"] == "MISS"
        assert calls["readiness"] == 3

        # Read-only GET under /memory/compacts/ must not evict readiness entries.
        assert client.get("/memory/compacts/current").status_code == 200
        assert (
            client.get(
                "/operations/memory-steward/readiness?project=alpha&max_compact_age_days=14"
            ).headers["X-Alexandria-Cache"]
            == "HIT"
        )

        # Refreshing current compact evicts all cached query-string variants.
        assert (
            client.post(
                "/operations/memory-steward/refresh-current-compact"
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/operations/memory-steward/readiness?project=alpha&max_compact_age_days=14"
            ).headers["X-Alexandria-Cache"]
            == "MISS"
        )
        assert (
            client.get(
                "/operations/memory-steward/readiness?project=beta&max_compact_age_days=14"
            ).headers["X-Alexandria-Cache"]
            == "MISS"
        )
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )

        # Any POST starting with /memory/compacts/ evicts readiness.
        assert client.post("/memory/compacts/c-42/mark-current").status_code == 200
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )

        # Index rebuild and maintenance embedding reindex POSTs also evict readiness.
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "HIT"
        )
        assert client.post("/obsidian/index/rebuild").status_code == 200
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )
        assert (
            client.post("/operations/maintenance/embedding-reindex/jobs").status_code
            == 200
        )
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )

        # TTL expiration evicts after operational_readiness_ttl_seconds.
        now = 55.0
        assert (
            client.get("/operations/memory-steward/readiness").headers[
                "X-Alexandria-Cache"
            ]
            == "MISS"
        )


def test_write_during_a_status_read_prevents_storing_the_older_state() -> None:
    """A GET that read before the write must not repopulate the evicted cache."""
    app = FastAPI()
    app.add_middleware(
        InMemoryStatusCacheMiddleware,
        config=StatusCacheConfig(
            _env_file=None, cache_enabled=True, graph_status_ttl_seconds=5
        ),
    )
    state = {"version": 1}

    async def scenario() -> tuple[dict[str, int], httpx.Response]:
        read_done = asyncio.Event()
        release_read = asyncio.Event()

        @app.get("/obsidian/graph/projection/status")
        async def graph_status() -> dict[str, int]:
            observed = dict(state)
            if not read_done.is_set():
                read_done.set()
                await release_read.wait()
            return observed

        @app.post("/obsidian/graph/projection/rebuild")
        async def rebuild() -> dict[str, bool]:
            state["version"] = 2
            return {"ok": True}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            slow_read = asyncio.create_task(
                client.get("/obsidian/graph/projection/status")
            )
            await read_done.wait()
            await client.post("/obsidian/graph/projection/rebuild")
            release_read.set()
            stale = (await slow_read).json()
            return stale, await client.get("/obsidian/graph/projection/status")

    stale, fresh = asyncio.run(scenario())

    assert stale == {"version": 1}
    assert fresh.json() == {"version": 2}
    assert fresh.headers["X-Alexandria-Cache"] == "MISS"


def test_write_evicts_before_its_response_reaches_the_caller() -> None:
    """A read sent as soon as the write is acknowledged must not see old state."""
    responses: list[bytes] = []
    state = {"version": b"1"}

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] == "POST":
            state["version"] = b"2"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": state["version"]})

    middleware = InMemoryStatusCacheMiddleware(
        app, config=StatusCacheConfig(_env_file=None, cache_enabled=True)
    )

    async def receive() -> Message:
        return {"type": "http.request"}

    async def read() -> None:
        async def collect(message: Message) -> None:
            if message["type"] == "http.response.body":
                responses.append(message["body"])

        await middleware(_scope("GET", "status"), receive, collect)

    async def read_when_acknowledged(message: Message) -> None:
        if message["type"] == "http.response.start":
            await read()

    async def scenario() -> None:
        await read()
        await middleware(_scope("POST", "rebuild"), receive, read_when_acknowledged)

    asyncio.run(scenario())

    assert responses == [b"1", b"2"]


def _scope(method: str, action: str) -> Scope:
    return {
        "type": "http",
        "method": method,
        "path": f"/obsidian/graph/projection/{action}",
        "query_string": b"",
    }


def test_expired_query_variants_are_dropped_when_a_new_response_is_stored() -> None:
    """Arbitrary query strings must not grow the cache beyond live entries."""
    now = 0.0
    app = FastAPI()

    @app.get("/obsidian/graph/projection/status")
    async def graph_status() -> dict[str, bool]:
        return {"ok": True}

    middleware = InMemoryStatusCacheMiddleware(
        app,
        config=StatusCacheConfig(
            _env_file=None, cache_enabled=True, graph_status_ttl_seconds=5
        ),
        clock=lambda: now,
    )
    with TestClient(middleware) as client:
        for index in range(20):
            client.get(f"/obsidian/graph/projection/status?probe={index}")
        now = 6.0
        client.get("/obsidian/graph/projection/status?probe=last")

    assert len(middleware._entries) == 1

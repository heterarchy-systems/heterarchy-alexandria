# Context Recall Guide 01 — capture → recall → inspect

## 목적

처음 사용하는 사람이 heterarchy-alexandria의 핵심 가치인 **durable context 재사용**을 5분 안에 확인한다.

이 가이드는 설치가 끝난 뒤 다음 성공 상태를 만든다.

```text
context 저장
→ FTS/HYBRID recall
→ Context Pack 확인
→ 원문 read/RAG 상태 확인
```

## 전제

- backend가 `http://localhost:8000`에서 실행 중이다.
- Hermes runtime에서 Alexandria MCP tools를 호출할 수 있다.
- 실제 secret/API key/token 값은 예제에 넣지 않는다.

## 1. 첫 context 저장

Obsidian vault가 유일한 source of truth이므로 저장은 Markdown note 쓰기다.
논리 단위 note는 duplicate-safe `alexandria_verified_upsert`로 저장한다.

```text
alexandria_verified_upsert(
  request={
    "identity": {
      "project": "heterarchy-alexandria",
      "report": "first-context",
      "date": "2026-09-30",
      "entity": "context-vault"
    },
    "title": "First Alexandria context",
    "body": "Use Context Vault for durable decisions and handoffs.",
    "alexandria_type": "context",
    "idempotency_key": "first-context:context-vault:2026-09-30"
  }
)
```

## 2. recall 확인

`alexandria_context_brief` 또는 `alexandria_recall`을 호출해 저장한 기억이 회수되는지 확인한다.
처음 smoke test에서 embedding 상태와 무관하게 재현하려면 `alexandria_context_brief(strategy="FTS_ONLY", ...)`를 사용할 수 있다.

```text
alexandria_recall(
  request={
    "query": "durable decisions handoffs memory compacts",
    "project": "heterarchy-alexandria",
    "limit": 3
  }
)
```

성공 기준:

- 결과에 matching note/chunk와 provenance 정보가 나온다.
- 저장한 title 또는 content 일부가 검색된다.

## 3. RAG 상태 확인

```bash
heterarchy-alexandria ops rag-status
# 또는
curl -fsS http://127.0.0.1:8000/memory/contexts/rag/status | jq
```

해석:

- `FTS` healthy면 기본 텍스트 recall 가능.
- `vector`/`embedding`이 degraded여도 FTS smoke test는 가능하다.
- `HYBRID`는 vector/embedding 상태가 정상일 때 기본 전략으로 적합하다.

## 4. 원문과 상태 확인

```bash
heterarchy-alexandria ops readiness
```

저장한 note는 `alexandria_read_note`(또는 `heterarchy-alexandria ops verify`)로 vault 원문과 색인 정합성을 확인한다.
SQL context 목록 API(`GET /memory/contexts`)는 제거되었다. FTS/vector/RAG 상태는
`/memory/contexts/rag/status` 또는 `heterarchy-alexandria ops rag-status`로 확인한다.

## 흔한 실패

| 증상 | 확인 | 조치 |
| --- | --- | --- |
| backend 연결 실패 | `/health/ready` 확인 | backend 실행 또는 `--base-url` 수정 |
| recall 결과 없음 | 저장 project/query 확인 | `--project`를 빼고 다시 검색 |
| vector degraded | `/memory/contexts/rag/status` 확인 | FTS_ONLY로 smoke test 후 embedding/pgvector 상태 점검 |
| recall 결과가 비어 있음 | project/filter 확인 | 더 좁은 query 또는 RAG 상태 확인 |

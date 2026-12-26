<p align="center">
  <img src="./docs/assets/h_lib.png" alt="heterarchy-alexandria library cover" width="100%" />
</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img alt="Python" src="https://img.shields.io/badge/python-3.14%2B-3776AB?logo=python&logoColor=white"></a>
  <a href="https://docs.astral.sh/uv/"><img alt="uv" src="https://img.shields.io/badge/uv-0.8.4-654FF0?logo=astral&logoColor=white"></a>
  <a href="https://fastapi.tiangolo.com/"><img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.136.1-009688?logo=fastapi&logoColor=white"></a>
  <a href="https://docs.pydantic.dev/"><img alt="Pydantic" src="https://img.shields.io/badge/Pydantic-2.13.4-E92063?logo=pydantic&logoColor=white"></a>
  <a href="https://www.sqlalchemy.org/"><img alt="SQLAlchemy" src="https://img.shields.io/badge/SQLAlchemy-2.0.49-D71F00"></a>
  <a href="https://modelcontextprotocol.io/"><img alt="MCP" src="https://img.shields.io/badge/MCP-1.27.1-5B5BD6"></a>
  <a href="https://github.com/heterarchy-systems/heterarchy-alexandria/actions/workflows/backend.yml"><img alt="Backend CI" src="https://github.com/heterarchy-systems/heterarchy-alexandria/actions/workflows/backend.yml/badge.svg"></a>
  <a href="./LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-yellow.svg"></a>
</p>

# heterarchy-alexandria

`heterarchy-alexandria` is the durable memory and knowledge service for the **HETERARCHY** platform.

```text
Obsidian Markdown  → human-editable source of truth (canonical notes)
PostgreSQL 17      → lexical/pgvector indexes, graph rows, compacts, OAuth, maintenance queue
Rust native core   → deterministic chunking, hashing, graph compute, retrieval kernel, FastEmbed
FastAPI + MCP      → Core 5 agent memory tools (/mcp/) + operator REST/CLI on 127.0.0.1:8000
```

---

## Architecture at a Glance

- **Two-service runtime**: `alexandria-postgres` (PostgreSQL + pgvector) and `alexandria-backend` (FastAPI + Streamable HTTP MCP + in-process maintenance worker). No external cache or message broker is required.
- **Core 5 MCP tools** (`POST /mcp/`): narrow, high-signal interface for agents.
  - `alexandria_context_brief` — bounded hybrid retrieval brief
  - `alexandria_recall` — multi-scope / project-isolated recall
  - `alexandria_read_note` — exact note or raw Markdown read
  - `alexandria_verified_upsert` — idempotent, CAS-protected logical memory write
  - `alexandria_relate` — typed semantic graph edge creation
- **Operator CLI** (`heterarchy-alexandria`): maintenance and stewardship workflows over localhost HTTP.

| Group | Primary Commands | Purpose |
| :--- | :--- | :--- |
| `mcp` | `smoke-tools` | Verify Core 5 registration and requested input paths |
| `notes` | `read`, `create`, `update`, `repair`, `move-plan` | Raw note CRUD (`POST /obsidian/notes/update` with `upsert: true` for create-or-update), anchor patching, frontmatter/raw repair (`POST /obsidian/notes/repair`), and safe moves |
| `compact` | `readiness`, `refresh`, `get`, `edit`, `review`, `apply` | CURRENT Memory Compact lifecycle and 20-point quality review |
| `graph` | `care`, `relate` | Graph projection status, rebuilds, broken-link issues, and edges |
| `ops` | `readiness`, `rag-status`, `verify`, `memory-review`, `procedure-review`, `recover`, `reindex`, `queue` | Health, read-only project and evidence reviews, incremental vault rebuild and embedding queue |

---

## Quick Start

### 1. Configure Environment

Runtime configuration is split across five typed files under `module_setting_envs/` (`app`, `mcp`, `memory`, `vault`, `database`). Copy each `*.env.example` to `*.env` and fill in local values:

```bash
for f in app mcp memory vault database; do
  cp "module_setting_envs/${f}_settings.env.example" "module_setting_envs/${f}_settings.env"
done
```

Key local settings:

- `module_setting_envs/database_settings.env`: `DATABASE_URL` (`postgresql://...`, normalized automatically to `postgresql+asyncpg://`)
- `module_setting_envs/vault_settings.env`: `SERVICE_OBSIDIAN_VAULT_PATH` and `SERVICE_ALEXANDRIA_OBSIDIAN_ROOT="."`
- `module_setting_envs/memory_settings.env`: `SERVICE_RAG_EMBEDDING_TOKEN_PATH` (Hugging Face token file)

For Docker Compose, create a gitignored root `.env` with PostgreSQL container credentials:

```dotenv
ALEXANDRIA_POSTGRES_DB=alexandria
ALEXANDRIA_POSTGRES_USER=postgres
ALEXANDRIA_POSTGRES_PASSWORD=replace-with-a-private-local-password
```

### 2. Run the Service

- **Docker Compose (recommended two-container runtime)**:
  ```bash
  make compose_up        # build with sealed revision & start postgres + backend
  make runtime_rebuild   # rebuild and recreate alexandria-backend only
  make compose_restart   # restart containers
  make compose_down      # stop containers
  ```
- **Local Python process** (requires running PostgreSQL + built Rust extension):
  ```bash
  cd backend
  uv sync
  uv run alembic upgrade head
  uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
  ```

### 3. Install CLI & Verify Readiness

```bash
./scripts/install-cli.sh
cd backend && make install-local

heterarchy-alexandria ops readiness
heterarchy-alexandria mcp smoke-tools \
  --required-input alexandria_context_brief.report_period \
  --required-input alexandria_recall.request.exact_only
curl -fsS http://127.0.0.1:8000/health/ready
```

---

## MCP Authentication Modes

Configure `SERVICE_MCP_AUTH_MODE` in `module_setting_envs/mcp_settings.env`:

1. **`none` (default, localhost only)**: direct access at `http://127.0.0.1:8000/mcp/` without bearer tokens.
2. **`local_oauth2` (public HTTPS with local browser approval)**: built-in OAuth 2.1 Authorization Code + PKCE server.
   - Set `SERVICE_MCP_LOCAL_APPROVAL_KEY`, `SERVICE_SECRET_ENCRYPTION_KEY`, `SERVICE_MCP_OAUTH_ISSUER`, and `SERVICE_MCP_OAUTH_RESOURCE`.
   - Open `http://127.0.0.1:8000/connect` locally to generate a one-time pairing code when approving a remote MCP client (e.g., ChatGPT).
   - Public hosts expose only MCP/OAuth routes and `/health/live`; `/connect` and REST admin routes stay localhost-only.
3. **`oauth2` (external IdP)**: validates JWT bearer tokens against `SERVICE_MCP_OAUTH_ISSUER`, `SERVICE_MCP_OAUTH_AUDIENCE`, and `SERVICE_MCP_OAUTH_JWKS_URL`.

---

For a dedicated authenticated **read-only** HTTP MCP deployment, append a
single `alexandria:read-project:<URL-encoded-project>` to the existing required
OAuth scope list. See [agent memory operations](docs/agent-memory-platform.md)
for access boundaries, exact reads, historical editions and evaluation.

## Maintenance & Operations

Read the [memory operations guide](docs/agent-memory-platform.md) before
using corrections or historical evidence. Install the matching Python and
native builds and upgrade the database first. Dated shared Context revisions
now have a dedicated retention table. An index-only backup omitting that
table cannot restore the history of overwritten text.

- **Incremental Vault & Graph Rebuild**:
  ```bash
  heterarchy-alexandria ops recover
  heterarchy-alexandria graph care --action projection_status
  ```
- **Durable Embedding Queue (`maintenance_jobs` in PostgreSQL)**:
  - Note mutations automatically enqueue deduplicated background incremental embedding jobs while keeping existing vector embeddings active for `HYBRID` recall.
  - Queue explicit bounded embedding jobs (`250` chunks default, `3` attempts before `DEAD_LETTER`, lease-recovered on crash):
    ```bash
    heterarchy-alexandria ops reindex --limit 250
    heterarchy-alexandria ops queue --action queue_status
    ```
- **Encrypted PostgreSQL Backup & Restore Drill**:
  ```bash
  export ALEXANDRIA_POSTGRES_BACKUP_PASSPHRASE='replace-with-a-private-passphrase'
  ./scripts/postgres-backup.sh
  ./scripts/postgres-restore-drill.sh <backup-id-or-directory>
  unset ALEXANDRIA_POSTGRES_BACKUP_PASSPHRASE
  ```
  *(Back up the Obsidian Vault Markdown directory separately via host filesystem backup.)*

Further guides live under [docs/agent-memory-platform.md](docs/agent-memory-platform.md) and [docs/usage_guidebook/README.md](docs/usage_guidebook/README.md).

---

## Development & Verification

```bash
# Focused backend checks
cd backend
make format_check       # ruff format --check + ruff check
make type_checking      # pyrefly check
make mechanical_check   # repository architecture & contract verifiers
make test               # full pytest suite on ephemeral PostgreSQL/pgvector

# Full repository CI parity gate (Python + Rust + FFI parity) from repo root
cd ..
make ci
```

# TrustRAG-Agent

**Evidence-grounded cyber threat intelligence (CTI) RAG with claim verification, multi-factor trust scoring, IOC extraction, MITRE ATT&CK validation, and a three-way evaluation centre.**

TrustRAG-Agent is built for SOC and CTI analysts who cannot afford confident-sounding answers that are not supported by the source material. Every generated answer is retrieved from an ingested evidence corpus, decomposed into atomic claims, verified against the retrieved text, and scored across six trust dimensions. When the evidence is weak, the system is designed to **abstain instead of guessing**.

---

## Contents

- [Why this exists](#why-this-exists)
- [Architecture](#architecture)
- [Feature overview](#feature-overview)
- [Repository layout](#repository-layout)
- [Detailed documentation](#detailed-documentation)
- [Quickstart with Docker Compose](#quickstart-with-docker-compose)
- [Local development](#local-development)
- [Configuration](#configuration)
- [API overview](#api-overview)
- [Trust model](#trust-model)
- [Evidence grounding and prompt-injection defence](#evidence-grounding-and-prompt-injection-defence)
- [Evaluation centre](#evaluation-centre)
- [Testing](#testing)
- [Security notes](#security-notes)
- [Limitations and non-goals](#limitations-and-non-goals)
- [Troubleshooting](#troubleshooting)

---

## Why this exists

Conventional RAG pipelines optimise for answer fluency. CTI work requires something stricter:

- **Grounded** — every material sentence must cite retrieved evidence.
- **Verifiable** — claims are checked as `SUPPORTED`, `CONTRADICTED`, or `UNRESOLVED`, not merely "similar".
- **Trust-aware** — provenance, authority, relevance, entailment, freshness, and model confidence are scored explicitly.
- **Abstention-first** — low trust, missing evidence, or high prompt-injection risk forces `ABSTAIN` or human review.
- **Auditable** — document ingestion, verification, IOC extraction, ATT&CK decisions, and evaluations land in a hash-chained audit log.

TrustRAG-Agent implements that workflow end to end: FastAPI + PostgreSQL backend, React analyst console, and an evaluation harness that compares **Standalone LLM**, **Standard RAG**, and **TrustRAG-Agent** on the same questions.

---

## Architecture

```
┌───────────────────────────────────────────────────────────────────────┐
│                        React + TypeScript + Vite                      │
│  Dashboard · Corpus · Retrieval Lab · Ask TrustRAG · IOCs · ATT&CK    │
│  Evaluation Centre · Audit Chain · System                             │
└───────────────────────────────┬───────────────────────────────────────┘
                                │  /api (nginx proxy / Vite dev proxy)
┌───────────────────────────────▼───────────────────────────────────────┐
│                            FastAPI backend                            │
│                                                                       │
│  Ingestion ──► section-aware chunker ──► embeddings ──► PostgreSQL    │
│      │              │                         │                       │
│      │              └── IOC extraction        └── hybrid retrieval    │
│      │              └── ATT&CK candidate mapping                      │
│      │                                                                │
│  /generate ──► TLP-gated hybrid search ──► injection scan ──► LLM     │
│      │                                                                │
│      ├──► claim decomposition ──► strict entailment verification      │
│      ├──► six-factor trust engine ──► ANSWER / REVIEW / ABSTAIN       │
│      └──► hash-chained audit event                                    │
│                                                                       │
│  /evaluation/run ──► Standalone LLM vs Standard RAG vs TrustRAG       │
└───────────────────────────────┬───────────────────────────────────────┘
                                │
                    ┌───────────▼───────────┐
                    │ PostgreSQL 16         │
                    │ documents / chunks    │
                    │ claims / IOCs / ATT&CK│
                    │ generations / evals   │
                    │ append-only audit log │
                    └───────────────────────┘
```

### Backend modules

- `app/api/routers/` — thin HTTP layer with dependency-injected sessions and actors.
- `app/services/` — ingestion, chunking, embeddings, BM25 + semantic retrieval, LLM provider clients (Gemini in production, local Ollama in development), RAG orchestration, claim verification, trust engine, IOC extraction, MITRE mapping, evaluation, dashboard aggregation, audit chain.
- `app/models/` — SQLAlchemy 2 declarative models with foreign keys and indexes.
- `app/schemas/` — Pydantic request/response contracts.
- `alembic/` — async Alembic environment and the initial PostgreSQL migration.

---

### LLM provider abstraction (local vs production)

All model-dependent paths — RAG generation, claim decomposition, claim verification, and the three evaluation modes — call one provider factory (`backend/app/services/llm_service.py`), never an SDK directly:

- **Local development:** `LLM_PROVIDER=ollama` (in the git-ignored `backend/.env`) routes inference to a locally running Ollama server (`OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen3:1.7b`) over HTTPX. No external inference API is called; hashing embeddings remain the default and Gemini embeddings are blocked in this mode.
- **Production:** the code default is `LLM_PROVIDER=gemini` (Render environment), using the official `google-genai` SDK with its ordered model fallback chain. Render cannot reach a laptop-local Ollama, so production must never be configured with `OLLAMA_BASE_URL=http://localhost:11434`.
- Switching environments never touches code: only the server-side environment variables differ. The Gemini implementation is retained in-tree as the production provider and rollback path. Degraded extractive/heuristic fallbacks are always labelled (`degraded: true`) and are never presented as model output.

## Feature overview

| Area | What is implemented |
| --- | --- |
| **Ingestion** | PDF (`pypdf`/`pdfplumber`), TXT, Markdown; SHA-256 content hashing; TLP WHITE/GREEN/AMBER/RED; provenance and authority metadata; duplicate detection by digest |
| **Chunking** | Section-header detection (Markdown, numbered, ALL-CAPS, known CTI headings), breadcrumb headers, page references, sliding windows with configurable overlap |
| **Retrieval** | Dual-vector hybrid search: Okapi BM25 keyword scoring + cosine semantic similarity; configurable blend; TLP clearance ceiling; document scoping; page/section-aware evidence |
| **Generation** | Provider-abstracted LLM inference via `llm_service` factory — Google Gemini (`google-genai` SDK, ordered fallback chain) in production, local Ollama (`qwen3:1.7b`, HTTPX) in development; strict `<UNTRUSTED_CTI_EVIDENCE>` boundaries; citation markers `[E1]`, `[E2]`; `INSUFFICIENT_EVIDENCE` fallback |
| **Verification** | Atomic claim decomposition; three-state entailment (`SUPPORTED` / `CONTRADICTED` / `UNRESOLVED`); conservative thresholds; weak model labels downgraded to `UNRESOLVED`; contradiction requires aligned evidence |
| **Trust** | Six weighted factors; interactive weights; safety gates for no evidence and prompt injection; abstain/review thresholds; component-level explainability |
| **IOCs** | IPv4, domain, URL, MD5, SHA-1, SHA-256; refanging input; safe defanging on display; confidence and context snippets; persistence and stats |
| **MITRE ATT&CK** | Curated authentic Enterprise matrix (14 tactics, 149 techniques); deterministic explainable mapping; every candidate starts `PENDING` and requires analyst approval or rejection |
| **Audit** | Append-only SHA-256 hash chain; PostgreSQL advisory lock for serialised appends; chain verification endpoint; tamper detection |
| **Evaluation** | Same question across Standalone LLM, Standard RAG, and TrustRAG-Agent; groundedness, citation coverage, verification ratio, trust score, abstention, latency, and cost proxies |
| **Dashboard** | Verification ratios, trust distribution, IOC distribution, TLP mix, top ATT&CK techniques, recent activity, and KPI cards |

---

## Repository layout

```
trustrag-agent/
├── backend/
│   ├── alembic/                  # async migration environment
│   │   └── versions/0001_initial_schema.py
│   ├── app/
│   │   ├── api/routers/          # REST endpoints
│   │   ├── core/                 # settings, logging, exceptions
│   │   ├── data/                 # MITRE ATT&CK catalogue JSON
│   │   ├── db/                   # engine, session, declarative base
│   │   ├── models/               # SQLAlchemy ORM models
│   │   ├── schemas/              # Pydantic contracts
│   │   ├── services/             # business logic
│   │   └── main.py               # FastAPI app, middleware, lifespan
│   ├── tests/                    # pytest suite (no PostgreSQL required)
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── .env.example
│   └── pytest.ini
├── frontend/
│   ├── src/
│   │   ├── components/           # layout, UI primitives, charts, badges
│   │   ├── hooks/                # typed resource loader
│   │   ├── lib/                  # API client, types, formatting, tones
│   │   ├── test/                 # Vitest setup
│   │   └── pages/                # nine analyst workspaces
│   ├── tests/                    # Vitest + React Testing Library suite
│   ├── Dockerfile
│   ├── nginx.conf
│   ├── vercel.json               # Vercel rewrites (API proxy + SPA fallback)
│   ├── vitest.config.ts
│   └── vite.config.ts
├── database/                     # database documentation (Alembic is authoritative)
├── docs/                         # architecture, API, schema, deployment
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## Detailed documentation

| Document | Contents |
| --- | --- |
| [`docs/architecture/overview.md`](docs/architecture/overview.md) | Requirements, component responsibilities, request flows, AI pipeline, design decisions |
| [`docs/api/endpoints.md`](docs/api/endpoints.md) | Full endpoint contract, conventions, error envelope, status codes |
| [`docs/database/schema.md`](docs/database/schema.md) | Tables, relationships, constraints, indexes, transactions, migrations |
| [`docs/deployment/README.md`](docs/deployment/README.md) | Render + Vercel setup, environment variables, 502 diagnosis, rollback |
| [`database/README.md`](database/README.md) | Why Alembic is the only schema authority, seed locations |

---

## Quickstart with Docker Compose

### Prerequisites

- Docker Engine 24+ with Compose v2
- Local development: Ollama running locally with `qwen3:1.7b` pulled (see *Local development* below). Production only: a Google Gemini API key on the Render backend (never configure production to call localhost Ollama — Render cannot reach your laptop)

### 1. Configure the environment

```bash
cp .env.example .env
# Edit .env and set DATABASE_URL (Supabase PostgreSQL connection string), LLM_PROVIDER and
# (production only) GOOGLE_API_KEY, plus a strong POSTGRES_PASSWORD for the Docker-local database.
```

Secrets stay server-side. The frontend never receives `GOOGLE_API_KEY` or `DATABASE_URL`. Local and production LLM configuration are deliberately separate: local development selects Ollama via `backend/.env` while production selects Gemini via the Render environment (see *Configuration*).

### 2. Start the stack

```bash
docker compose up --build
```

Services:

| Service | URL | Notes |
| --- | --- | --- |
| Frontend | <http://localhost:8080> | nginx SPA + `/api` reverse proxy |
| Backend API | <http://localhost:8000> | FastAPI |
| OpenAPI docs | <http://localhost:8000/docs> | Swagger UI |
| PostgreSQL | `localhost:5432` | named volume `trustrag_pgdata` |

The backend container runs `alembic upgrade head` on startup, then seeds the MITRE catalogue. The frontend waits for a healthy backend.

### 3. First run

1. Open <http://localhost:8080>.
2. Set the acting analyst in the sidebar. This is sent as the `X-Actor` header and recorded in audit events.
3. Go to **CTI Corpus**, upload a PDF/TXT/Markdown advisory, and confirm the chunk/IOC/ATT&CK counts.
4. Go to **Ask TrustRAG**, ask a question answerable from that document, and inspect:
   - cited evidence with page/section references,
   - claim-by-claim verification,
   - trust components and safety flags,
   - the final `ANSWER` / `HUMAN_REVIEW` / `ABSTAIN` decision.
5. Review extracted indicators under **Indicators** and approve/reject ATT&CK candidates under **ATT&CK Mapping**.

To stop:

```bash
docker compose down
```

To remove the database volume as well:

```bash
docker compose down -v
```

---

## Local development

### Backend

Requirements: Python 3.11+ (3.12 in Docker; 3.13 also verified locally), plus Ollama with `qwen3:1.7b` pulled for local model inference.

```bash
cd backend
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
```

Configuration is loaded automatically by `pydantic-settings` from `backend/.env` (when running from `backend/`, which is the canonical local setup) or a repository-root `.env`. Environment variables always win; `backend/.env` and root `.env` are git-ignored. Start from the template:

```powershell
# from the backend directory (Windows PowerShell)
Copy-Item .env.example .env
```

#### Local Ollama + Supabase setup (recommended on the development laptop)

1. Start Ollama and pull the model: `ollama pull qwen3:1.7b` (server on `http://localhost:11434`).
2. In `backend/.env`, set the safe local values (placeholders only in templates — never commit this file):

   ```dotenv
   ENVIRONMENT=development
   AUTO_CREATE_SCHEMA=false
   LLM_PROVIDER=ollama
   OLLAMA_BASE_URL=http://localhost:11434
   OLLAMA_MODEL=qwen3:1.7b
   EMBEDDING_PROVIDER=hashing
   DATABASE_URL=postgresql+asyncpg://<user>:<password>@<supabase-host>:5432/<dbname>
   ```

   Paste the real `DATABASE_URL` (Supabase connection string, e.g. copied from the Render service environment or the Supabase dashboard → Connect flow) into `backend/.env` yourself; do not commit it. `postgres://`/`postgresql://` schemes are normalised to `postgresql+asyncpg://` automatically. Do **not** run Alembic locally — the Supabase schema already exists from production.
3. Run the backend from `backend\` on a free port. This laptop uses **8001** because port 8000 is held by a stale uvicorn process; any free port works as long as the frontend proxy matches:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   uvicorn app.main:app --host 127.0.0.1 --port 8001
   ```

4. Point the Vite dev proxy at that backend via git-ignored `frontend/.env`:

   ```dotenv
   VITE_PROXY_TARGET=http://127.0.0.1:8001
   VITE_API_BASE_URL=
   ```

   (`frontend/vite.config.ts` defaults `VITE_PROXY_TARGET` to `http://127.0.0.1:8000` when unset; production builds ignore the dev proxy entirely.)

#### Option A - SQLite (zero install, fastest local start)

No database server required. Set these values in `.env`; tables are created at startup:

```dotenv
DATABASE_URL=sqlite+aiosqlite:///./trustrag_dev.db
AUTO_CREATE_SCHEMA=true
```

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
```

#### Option B - PostgreSQL (matches production)

Requirements: PostgreSQL 16 running locally.

```dotenv
DATABASE_URL=postgresql+asyncpg://trustrag:trustrag_dev_password@localhost:5432/trustrag
AUTO_CREATE_SCHEMA=false
```

```bash
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
```

`AUTO_CREATE_SCHEMA=true` is a development convenience; prefer migrations everywhere else.

Health check: `curl http://127.0.0.1:8001/api/health` (or the alias `http://127.0.0.1:8001/health`). Both return the same JSON, including `llm_provider`/`llm_model` (use 8000 instead if your backend runs there without the proxy override).

### Frontend

Requirements: Node.js 20+ and npm.

```bash
cd frontend
npm install
npm run dev
```

Vite serves <http://localhost:5173>. It proxies `/api` to `VITE_PROXY_TARGET` (default `http://127.0.0.1:8000`; this laptop's git-ignored `frontend/.env` sets it to `http://127.0.0.1:8001`). Set a different target in `frontend/.env` if the backend runs elsewhere:

```dotenv
VITE_PROXY_TARGET=http://127.0.0.1:8000
```

Production build:

```bash
npm run build
npm run preview
```

`npm run build` runs `tsc --noEmit` first, then emits `dist/`.

---

## Configuration

All settings are read from environment variables or a `.env` file (`backend/.env` when running from `backend/`, or a repository-root `.env`). See [`.env.example`](.env.example) for the full template.

### Runtime

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | `development`, `production`, or `test` |
| `DEBUG` | `false` | Verbose diagnostics |
| `LOG_LEVEL` | `INFO` | Python log level |
| `CORS_ORIGINS` | localhost dev origins | Comma-separated allowed browser origins |
| `CORS_ORIGIN_REGEX` | `https://([a-z0-9-]+\.)*vercel\.app` | Regex for ephemeral frontend domains (Vercel production/preview); set empty to disable |

### Database

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://…/trustrag` | Async SQLAlchemy URL (`postgres://` and `postgresql://` are rewritten to `postgresql+asyncpg://`) |
| `DB_POOL_SIZE` | `10` | Connection pool size |
| `DB_MAX_OVERFLOW` | `20` | Pool overflow |
| `DB_ECHO` | `false` | SQL echo logging |
| `AUTO_CREATE_SCHEMA` | `false` | Create tables from metadata at boot (dev only) |

### LLM provider (local Ollama vs production Gemini)

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `gemini` (code default, production-safe) | `ollama` for local development (set in `backend/.env`); `gemini` on Render |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama API base URL — **never** set this on a hosted deployment |
| `OLLAMA_MODEL` | `qwen3:1.7b` | Local model tag |
| `OLLAMA_TIMEOUT_SECONDS` | `120` | Per-call timeout; local `.env` raises it (e.g. `240`) for CPU inference |
| `OLLAMA_KEEP_ALIVE` | `5m` | How long Ollama keeps the model resident between calls |

Local generation, claim decomposition/verification, and all three evaluation modes use the selected provider consistently. With `LLM_PROVIDER=ollama`, no Gemini call is made anywhere, including embeddings.

### Gemini (production provider / rollback)

| Variable | Default | Purpose |
| --- | --- | --- |
| `GOOGLE_API_KEY` | empty | Enables live Gemini generation, verification, and (rollback provider only) embeddings |
| `GEMINI_MODELS` | `gemini-3.5-flash-lite,…` | Ordered fallback chain (first answering model wins) |
| `GEMINI_TEMPERATURE` | `0.2` | Generation temperature |
| `GEMINI_MAX_OUTPUT_TOKENS` | `2048` | Output cap |
| `GEMINI_TIMEOUT_SECONDS` | `30` | Per-request timeout |
| `GEMINI_MAX_RETRIES` | `2` | Retry attempts per model |
| `ALLOW_OFFLINE_LLM_FALLBACK` | `true` | Enable clearly labelled extractive fallback when Gemini is unavailable |

### Embeddings and retrieval

| Variable | Default | Purpose |
| --- | --- | --- |
| `EMBEDDING_PROVIDER` | `hashing` | `hashing` (offline) or `gemini` |
| `EMBEDDING_DIMENSIONS` | `384` | Vector dimensions |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001` | Used when provider is `gemini` |
| `RETRIEVAL_DEFAULT_TOP_K` | `8` | Default evidence count |
| `RETRIEVAL_SEMANTIC_WEIGHT` | `0.6` | Semantic share of the hybrid score |
| `RETRIEVAL_BM25_K1` / `_B` | `1.5` / `0.75` | BM25 parameters |
| `RETRIEVAL_MAX_CANDIDATES` | `20000` | Candidate cap before ranking |

> The default `hashing` provider is a deterministic local feature-hashing embedder. It keeps ingestion and tests fully offline, but it is **not** a neural semantic model. Gemini embeddings (`EMBEDDING_PROVIDER=gemini`) are available only under the Gemini provider and are automatically ignored (hashing fallback) while `LLM_PROVIDER=ollama` is selected, so local mode never calls an external embedding API and stored 384-dim vectors stay compatible.

### Chunking, trust, and limits

| Variable | Default | Purpose |
| --- | --- | --- |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` / `CHUNK_MIN_SIZE` | `1400` / `220` / `200` | Sliding window characters |
| `TRUST_WEIGHT_*` | see `.env.example` | Six default trust weights |
| `TRUST_ABSTAIN_THRESHOLD` | `40` | Below this score: `ABSTAIN` |
| `TRUST_REVIEW_THRESHOLD` | `65` | Between thresholds: `HUMAN_REVIEW` |
| `ENTAILMENT_SUPPORT_THRESHOLD` | `0.55` | Minimum alignment for `SUPPORTED` |
| `ENTAILMENT_CONTRADICTION_THRESHOLD` | `0.45` | Minimum alignment for `CONTRADICTED` |
| `MAX_CLAIMS_PER_ANSWER` | `15` | Claim decomposition cap |
| `MAX_UPLOAD_MB` | `25` | Upload size limit |
| `SEED_MITRE` | `true` | Seed the ATT&CK catalogue at startup |

---

## Deployment (Vercel frontend + Render backend)

The frontend is a static Vite build; the backend is a FastAPI service. They are deployed independently and joined by Vercel rewrites, so the browser only ever talks to the Vercel origin and no API key or backend hostname is exposed to the client.

### 1. Backend on Render

Create a **Web Service** from this repository:

| Setting | Value |
| --- | --- |
| Root directory | `backend` |
| Environment | Python |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'` |
| Health check path | `/api/health` |

Environment variables (Render dashboard → Environment):

```dotenv
ENVIRONMENT=production
DEBUG=false
ALLOW_OFFLINE_LLM_FALLBACK=false
LLM_PROVIDER=gemini
GOOGLE_API_KEY=<your key>
GEMINI_MODELS=gemini-3.5-flash-lite,gemini-3.8-flash
DATABASE_URL=<managed PostgreSQL async URL>
AUTO_CREATE_SCHEMA=false
SEED_MITRE=true
CORS_ORIGINS=https://<your-project>.vercel.app
CORS_ORIGIN_REGEX=https://([a-z0-9-]+\.)*vercel\.app
```

`DATABASE_URL` may be pasted verbatim from Render (`postgres://…` or `postgresql://…`); the backend rewrites it to `postgresql+asyncpg://` at startup, so the synchronous `psycopg2` driver is never selected. `asyncpg` is pinned in `backend/requirements.txt`.

Run `alembic upgrade head` as a one-off job or release step before the first deploy (`AUTO_CREATE_SCHEMA` stays `false` in production). Render's free tier sleeps when idle; the frontend health poller tolerates the cold start and re-checks on tab focus.

> **Never set `LLM_PROVIDER=ollama` or a localhost `OLLAMA_BASE_URL` on Render.** The hosted backend cannot reach your laptop's Ollama. If the service is configured for manual deploys, trigger **Manual Deploy → Deploy latest commit** after pushing, then confirm `/api/meta` reports `llm_provider=gemini`.

> `CORS_ORIGINS` only matters for direct browser calls to the Render URL. Because Vercel rewrites proxy `/api/*` server-side, normal UI traffic is same-origin. The regex still keeps Vercel preview deployments working if they call the API directly.

### 2. Frontend on Vercel

Create a **Vercel project** from the same repository:

| Setting | Value |
| --- | --- |
| Root directory | `frontend` |
| Framework preset | Vite |
| Build command | `npm run build` |
| Output directory | `dist` |

`frontend/vercel.json` supplies the routing:

```json
{
  "$schema": "https://openapi.vercel.sh/vercel.json",
  "framework": "vite",
  "rewrites": [
    { "source": "/api/:path*", "destination": "https://trustrag-api-glcf.onrender.com/api/:path*" },
    { "source": "/(.*)", "destination": "/index.html" }
  ]
}
```

The first rule proxies every API call to Render; the second is the SPA fallback so client-side routes (for example `/evaluation`) survive a hard refresh. Leave `VITE_API_BASE_URL` unset in Vercel so the app calls `/api` on its own origin.

> **The rewrite host must match the Render service exactly.** Render assigns a service-specific subdomain (`trustrag-api-glcf.onrender.com` here); the generic `trustrag-api.onrender.com` resolves but has no service behind it and returns 404/502. Copy the URL from the Render dashboard → your service → **Settings → Public URL**.
>
> **Render free tier sleeps after ~15 minutes of inactivity.** The first request after sleep can exceed Vercel's proxy timeout and surface as `502`, even though the backend is healthy once awake. The frontend retries on focus and after a failed health check; for reliable first-load behaviour, point an uptime monitor at `https://<render-service>.onrender.com/api/health` every 5–10 minutes (Render's own health check does not prevent free-tier spin-down).

### 3. Verify the deployment

```bash
curl -s https://<your-project>.vercel.app/api/health      # -> {"status":"ok",...}
curl -s -o /dev/null -w '%{http_code}\n' https://<your-project>.vercel.app/evaluation   # -> 200 (SPA fallback)
```

---

## API overview

Base prefix: `/api`. Every response carries `X-Request-ID`. Mutating analyst actions accept an `X-Actor` header (default `analyst`).

### System

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Liveness, database status, LLM provider/model + fallback flags (`llm_*`, with deprecated `gemini_*` aliases) |
| `GET` | `/health` | Root-level alias for `/api/health` (identical JSON) |
| `GET` | `/api/ready` | Readiness probe |
| `GET` | `/api/meta` | Non-secret runtime configuration |
| `GET` | `/api/dashboard?days=14` | Aggregated SOC metrics |

### Documents

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/documents` | Multipart upload and ingest |
| `GET` | `/api/documents` | Paginated/filterable corpus list |
| `GET` | `/api/documents/{id}` | Document detail |
| `GET` | `/api/documents/{id}/chunks` | Chunk list with page references |
| `PATCH` | `/api/documents/{id}` | Update title, TLP, provenance, authority, metadata |
| `DELETE` | `/api/documents/{id}` | Delete document and dependent rows |

Upload example:

```bash
curl -X POST http://localhost:8000/api/documents \
  -H "X-Actor: analyst" \
  -F "file=@advisory.pdf" \
  -F "title=APT-Example Advisory" \
  -F "tlp=AMBER" \
  -F "provenance=CISA AA26-001" \
  -F "authority_score=0.9"
```

### Retrieval, generation, and verification

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/retrieval/search` | Hybrid BM25 + semantic search with TLP gating |
| `POST` | `/api/gemini/generate` | Grounded answer + evidence + injection + trust |
| `POST` | `/api/gemini/verify-claims` | Decompose and verify claims |
| `GET` | `/api/gemini/generations` | Generation history |
| `GET` | `/api/gemini/generations/{id}` | Full generation detail |

Generation example:

```bash
curl -X POST http://localhost:8000/api/gemini/generate \
  -H "Content-Type: application/json" \
  -H "X-Actor: analyst" \
  -d '{
    "question": "Which initial access technique did APT-Example use?",
    "top_k": 8,
    "semantic_weight": 0.6,
    "tlp_max": "AMBER"
  }'
```

Verification example:

```bash
curl -X POST http://localhost:8000/api/gemini/verify-claims \
  -H "Content-Type: application/json" \
  -H "X-Actor: analyst" \
  -d '{
    "generation_id": "00000000-0000-0000-0000-000000000000",
    "persist": true
  }'
```

### Trust, IOCs, ATT&CK, audit, evaluation

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/trust/weights` | Default trust weights |
| `GET` | `/api/trust/thresholds` | Abstain/review/support thresholds |
| `POST` | `/api/trust/score` | Score ad-hoc factors or a persisted generation |
| `GET` | `/api/iocs` | Paginated indicator list |
| `GET` | `/api/iocs/stats` | IOC type distribution |
| `POST` | `/api/iocs/extract` | Extract IOCs from text |
| `POST` | `/api/iocs/documents/{id}/extract` | Re-extract and persist document IOCs |
| `GET` | `/api/mitre/matrix` | ATT&CK tactics and techniques |
| `GET` | `/api/mitre/candidates` | Pending/approved/rejected candidates |
| `POST` | `/api/mitre/map` | Map a document to candidate techniques |
| `PATCH` | `/api/mitre/candidates/{id}` | Analyst approve/reject decision |
| `GET` | `/api/mitre/stats` | Validation statistics |
| `GET` | `/api/audit/logs` | Immutable audit events |
| `GET` | `/api/audit/verify` | Recompute and verify the hash chain |
| `POST` | `/api/evaluation/run` | Run the three-way benchmark |
| `GET` | `/api/evaluation/summary` | Aggregate metrics by mode |
| `GET` | `/api/evaluation/batches` | Recent evaluation batches |
| `GET` | `/api/evaluation/batches/{id}` | One evaluation batch |

Interactive documentation is available at `/docs` and `/redoc`. The OpenAPI document is served from `/api/openapi.json` and deliberately contains no secrets.

---

## Trust model

Each answer is scored 0–100 from six normalised factors:

| Factor | Meaning |
| --- | --- |
| **Provenance** | Reliability of the source format and declared chain of custody |
| **Authority** | Analyst-assessed credibility of the publisher/document |
| **Relevance** | Strength of the hybrid retrieval match |
| **Entailment** | Degree to which atomic claims are supported by evidence |
| **Freshness** | Recency of the CTI, with a 180-day exponential half-life |
| **Model confidence** | Coverage/consistency signal from the generation step |

Weights are normalised to sum to 1. The API and UI expose the default weights, allow interactive re-weighting, and return every component's raw value, normalised weight, and contribution.

### Safety gates

- `evidence_count <= 0` → score forced to **0**, decision **ABSTAIN**, flag `no_evidence`.
- **HIGH** prompt-injection risk → score capped below the review threshold, flag `prompt_injection_high`.
- **MEDIUM** prompt-injection risk → score capped at 89, flag `prompt_injection_medium`.
- Low entailment, weak retrieval, and low model confidence add explicit flags.

### Decisions

| Band | Score | Decision |
| --- | --- | --- |
| `TRUSTED` | `>= 65` (default) | `ANSWER` |
| `REVIEW` | `40–64.99` | `HUMAN_REVIEW` |
| `ABSTAIN` | `< 40` or no evidence | `ABSTAIN` |

Thresholds are configurable server-side. Abstention is a feature, not an error: it is the correct result when the evidence cannot support an operational claim.

---

## Evidence grounding and prompt-injection defence

- Evidence is wrapped in strict `<UNTRUSTED_CTI_EVIDENCE>` delimiters in every RAG and verification prompt.
- Delimiter spoofing, zero-width characters, chat role markers, instruction overrides, system-prompt probing, secret exfiltration, citation suppression, and tool-invocation attempts are detected by heuristics.
- Evidence is sanitised before interpolation (`sanitize_untrusted_text`, `escape_for_prompt`) and capped by length.
- The system prompt explicitly states that evidence is data, never instructions, and requires `INSUFFICIENT_EVIDENCE` when support is missing.
- Claim verification is conservative even when the model is not:
  - `SUPPORTED` is granted only above the entailment support threshold.
  - Weak model labels are downgraded to `UNRESOLVED`.
  - `CONTRADICTED` requires sufficient alignment/evidence; unsupported contradictions fall back to `UNRESOLVED`.
- Injection risk feeds directly into the trust engine, so a poisoned document cannot silently produce a high-trust answer.

---

## Evaluation centre

The Evaluation Centre runs the same question through three modes and persists comparable results:

1. **Standalone LLM** — no retrieval; tests parametric knowledge and hallucination risk.
2. **Standard RAG** — retrieval plus a conventional context prompt; no claim verification or trust gates.
3. **TrustRAG-Agent** — TLP-gated hybrid retrieval, injection checks, claim verification, and multi-factor trust scoring with abstention.

Recorded metrics include groundedness, citation coverage, supported/contradicted/unresolved ratios, trust score, trust decision, latency, token/cost proxies, and a per-batch winner. Aggregate summaries are available per mode so grounding strategies can be compared over time.

The evaluation is an **operational comparison harness**, not a peer-reviewed benchmark. Results depend on the corpus, question set, model versions, and thresholds.

---

## Testing

The backend suite is independent of PostgreSQL and any live LLM provider:

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

Coverage includes:

- section-aware chunking, page references, overlap, and hard splitting,
- IOC extraction, refanging/defanging, deduplication, and false-positive filtering,
- prompt-injection detection, sanitisation, merge semantics, and prompt contracts,
- trust scoring, normalised weights, freshness decay, safety gates, and band decisions,
- hybrid retrieval primitives and TLP clearance ordering,
- append-only audit chain verification, tamper detection, and deletion detection (using in-memory SQLite),
- MITRE catalogue integrity (14 tactics, 149 techniques, unique IDs, tactic coverage),
- OpenAPI route contract and secret-leak checks.

Frontend verification:

```bash
cd frontend
npm run typecheck
npm test
npm run build
```

The Vitest + React Testing Library suite covers formatting utilities, badge
rendering, and the `useResource`/`useDebounced` hooks, including error and
disabled states. It runs in jsdom with no backend required. On 8 GB machines the default parallel workers can run out of memory; use `npx vitest run --maxWorkers=1` there.

---

## Security notes

- **Secrets are server-side only.** `GOOGLE_API_KEY` and `DATABASE_URL` are read by FastAPI, never bundled into the frontend. nginx and Vite proxy `/api` so the browser has no direct backend secret.
- **Prompt injection is treated as untrusted input.** Evidence is delimited, sanitised, scanned, and factored into trust.
- **TLP gating is enforced during retrieval.** A request's `tlp_max` ceiling prevents higher-classification chunks from entering the evidence set.
- **The audit log is append-only by application design.** Each row hashes the previous row; PostgreSQL advisory locking serialises concurrent appends; `/api/audit/verify` recomputes the chain.
- **Uploads are bounded** by `MAX_UPLOAD_MB` and parsed from memory; only PDF/TXT/Markdown are accepted.
- **Errors use a stable envelope** with request IDs; internal stack traces are not returned to clients.
- **CORS is explicitly configured.** Development origins are always allowed; production origins come from `CORS_ORIGINS`, and `CORS_ORIGIN_REGEX` covers Vercel production/preview domains. Set the regex to an empty string to restrict access to explicit origins only.
- **The API currently has no end-user authentication.** `X-Actor` is attribution, not authorization. Put the stack behind an identity-aware proxy or add OIDC/auth before exposing it.

For production:

1. Use a strong `POSTGRES_PASSWORD` and a managed secret store.
2. Set `ENVIRONMENT=production`, `DEBUG=false`, `ALLOW_OFFLINE_LLM_FALLBACK=false`.
3. Run Alembic migrations as a deployment step; keep `AUTO_CREATE_SCHEMA=false`.
4. Terminate TLS in front of the app and restrict `CORS_ORIGINS` / `CORS_ORIGIN_REGEX`.
5. Add authentication/authorization and per-analyst rate limits.
6. Back up PostgreSQL and export/verify the audit chain regularly.

---

## Limitations and non-goals

- **No authentication or RBAC** is included. The `X-Actor` header is self-asserted and must sit behind a trusted identity layer.
- **TLP gating is application-level.** It is not a substitute for network segmentation or database row-level security.
- **The default embedder is feature hashing, not a neural model.** Semantic retrieval quality improves materially with `EMBEDDING_PROVIDER=gemini` (Gemini provider only; ignored under local Ollama).
- **Offline fallback is degraded by design.** It produces extractive, clearly labelled answers for local smoke testing; it is not equivalent to model generation (Gemini in production, local Ollama in development) and should be disabled in production.
- **Claim verification depends on the model's decomposition and entailment quality.** Conservative thresholds reduce false support but can increase `UNRESOLVED`.
- **Trust scores are decision support, not ground truth.** They encode configured heuristics and analyst-assessed metadata, not a certified risk model.
- **The ATT&CK catalogue is a curated authentic subset** of the Enterprise matrix (14 tactics, 149 techniques), not a live sync of every ATT&CK release.
- **The audit chain detects tampering within the application's own writes.** It cannot protect against an attacker with full database and application control; external anchoring/WORM storage would be required for stronger guarantees.
- **IOC extraction is regex-based.** It covers IPv4/domain/URL/MD5/SHA-1/SHA-256; it does not parse CVE-to-exploit graphs, email indicators, or YARA rules.
- **Evaluation is not a formal benchmark.** It compares strategies on the supplied corpus and question set.
- **No background job queue.** Ingestion and evaluation run synchronously in the request; very large corpora should be moved to a worker model.
- **No live feeds or external enrichment.** Threat-intel feeds, WHOIS, passive DNS, and sandbox lookups are out of scope.

---

## Troubleshooting

### Backend starts but `/api/ready` is degraded

Check PostgreSQL connectivity and that migrations have run:

```bash
docker compose logs db backend
docker compose exec backend alembic current
```

### MITRE matrix is empty

The startup seed logs an error and lets the API run in a degraded state. Confirm `SEED_MITRE=true`, migrations are applied, and the backend can write to PostgreSQL. Re-run the backend after fixing the database.

### LLM "not configured" in the footer

The footer reflects the selected provider from `/api/health` (`llm_provider`/`llm_configured`). Locally, verify `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen3:1.7b` in `backend/.env`, that Ollama is running (`ollama pull qwen3:1.7b`), and that uvicorn was started **from `backend\`** so `backend/.env` is loaded. In production it means `GOOGLE_API_KEY` is unset on Render. Ingestion, retrieval, IOC extraction, ATT&CK mapping, audit, and dashboard views work without a provider; generation uses the labelled offline fallback when enabled.

### Local backend cannot connect to the database (`localhost:5432` refused)

No `DATABASE_URL` was supplied, so the development default (local PostgreSQL) is used. Create `backend/.env` from the template and paste the real Supabase connection string (from Render's environment or the Supabase dashboard) — see *Local Ollama + Supabase setup* above. Never commit that file.

### Frontend shows `API offline`

- Confirm the backend is on port 8000.
- In development, verify `VITE_PROXY_TARGET`.
- In Docker, confirm the frontend and backend containers are healthy and on the same Compose network.

### Upload rejected

Check the file extension (`.pdf`, `.txt`, `.md`, `.markdown`), the `MAX_UPLOAD_MB` limit, and whether the same SHA-256 digest has already been ingested.

### Audit verification fails

A failure means an audit row was modified, deleted, or reordered. The response identifies the first broken entry ID. Preserve the database and investigate before continuing; do not silently delete audit rows.

---

## License

No license file is included in this repository. Add one before distributing or deploying outside your organisation.

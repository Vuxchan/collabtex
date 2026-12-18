# CollabTeX

A self-hosted, real-time collaborative LaTeX editor with a sandboxed, quota-free compile service.

* **Collaborative editing**: CodeMirror 6 + Yjs CRDTs over WebSockets, with live cursors,
  presence, offline merge and multi-instance fan-out.
* **Real TeX Live compiles**: pdfLaTeX, XeLaTeX and LuaLaTeX, BibTeX and Biber, custom
  classes and styles, TikZ/PGFPlots, Vietnamese and other Unicode scripts. Each compile runs in
  an isolated container with no network, no secrets, a read-only filesystem and resource limits.
  There are no quotas.
* **PDF.js viewer** with SyncTeX forward/inverse search. The last good PDF stays visible when a
  build fails.
* **Workspaces and roles** (Owner/Admin/Editor/Viewer), invitation links, project sharing.
* **Version history** (automatic and labelled, diff, restore, deleted-file recovery), **inline
  comments** with replies, mentions and notifications.
* **Import/export**: ZIP, GitHub import, push, pull and commit list.

![Editor](docs/screenshots/editor.png)

## Quick start (Docker Compose)

```bash
cp .env.example .env            # set POSTGRES_PASSWORD, COLLABTEX_SECRET_KEY, S3_SECRET_KEY
sudo mkdir -p /var/lib/collabtex/compile
docker compose --profile build build
docker compose up -d
# → http://localhost:8080
```

The first build downloads TeX Live scheme-full (~5 GB compressed). See
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for TLS, scaling, backups, external
Postgres/Redis/S3, and **installing extra TeX Live packages and fonts**.

## Documentation

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture diagram, components, data model, collaboration and compile pipelines, design trade-offs |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, compile sandbox, Docker socket handling, auth, authorization, rate limiting |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Compose deployment, configuration reference, scaling, TeX Live packages, backups, upgrades |
| [docs/API.md](docs/API.md) / [docs/openapi.json](docs/openapi.json) | REST and WebSocket API (Swagger UI at `/api/docs`) |
| [docs/TESTING.md](docs/TESTING.md) | Test suites and how to run them |
| [docs/CHECKLIST.md](docs/CHECKLIST.md) | Feature checklist with implementation status |

## Repository layout

```
backend/            FastAPI API, collaboration server, compile worker (Python 3.11+)
  app/api/          REST + WebSocket routes
  app/collab/       y-websocket protocol, rooms, persistence
  app/services/     files, projects, compile orchestration, CRDT helpers, log parser, SyncTeX, GitHub, archives
  app/worker/       ARQ worker, sandbox (docker | local), compile runner, crash reaper
  app/templates_data/  project templates
  alembic/          database migrations
  tests/            integration tests (real API, worker, TeX, WebSockets)
frontend/           React + TypeScript + Vite + Tailwind SPA, Nginx config, browser e2e
deploy/texlive/     TeX Live compile image (the only place user LaTeX runs)
examples/           example LaTeX projects (custom class, Unicode, failures, security probe, infinite loop)
docs/               documentation
docker-compose.yml  production-style stack
```

## Development

Prerequisites: Python 3.11+, Node 20+, PostgreSQL 14+, Redis 6+, and TeX Live with `latexmk`
and `biber`, or Docker with the `collabtex-texlive` image and `COLLABTEX_COMPILE_SANDBOX=docker`.

```bash
# backend
cd backend
python -m venv .venv && . .venv/bin/activate && pip install -e '.[test]'
export COLLABTEX_DATABASE_URL=postgresql://postgres@localhost:5432/collabtex
export COLLABTEX_SECRET_KEY=$(openssl rand -hex 32)
export COLLABTEX_PUBLIC_URL=http://localhost:5173 COLLABTEX_LOG_JSON=false
alembic upgrade head
uvicorn app.main:app --reload --port 8000          # API + collaboration
arq app.worker.main.WorkerSettings                  # compile worker (another shell, same env)

# frontend
cd frontend && npm install && npm run dev           # http://localhost:5173 (proxies /api and /ws)
```

Tests: `cd backend && pytest -q` (see [docs/TESTING.md](docs/TESTING.md));
browser e2e: `cd frontend && BASE_URL=http://localhost:5173 node e2e/collab.e2e.mjs`.

## Screenshots

| | |
|---|---|
| ![Diagnostics](docs/screenshots/diagnostics.png) | ![Dark theme](docs/screenshots/dark.png) |
| ![Dashboard](docs/screenshots/dashboard.png) | ![Vietnamese (XeLaTeX)](docs/screenshots/vietnamese.png) |

## License

Choose a license before distributing. None is included by default.

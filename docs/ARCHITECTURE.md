# CollabTeX architecture

## Overview

```mermaid
flowchart LR
  subgraph Browser
    UI[React SPA<br/>CodeMirror 6 + Yjs<br/>PDF.js]
  end

  subgraph edge[edge network]
    NGX[Nginx<br/>static SPA, /api, /ws proxy]
    API[API (FastAPI)<br/>REST + WebSocket collab<br/>N replicas]
  end

  subgraph internal[internal network: no internet]
    PG[(PostgreSQL<br/>metadata, CRDT update log,<br/>versions, jobs)]
    RD[(Redis<br/>pub/sub fan-out, presence,<br/>rate limits, ARQ queue)]
    S3[(S3-compatible store<br/>binary files, PDFs, logs)]
    WK[Compile worker (ARQ)<br/>N replicas, trusted code]
    DP[docker-socket-proxy<br/>containers API only]
  end

  subgraph sandbox[per-job sandbox: --network none]
    TX[TeX Live container<br/>non-root, read-only rootfs,<br/>cap-drop ALL, cgroup limits]
  end

  UI -- HTTPS --> NGX
  UI -- WSS y-websocket --> NGX
  NGX --> API
  API --> PG & RD & S3
  API -- enqueue --> RD
  WK -- dequeue --> RD
  WK --> PG & S3
  WK -- docker run/kill --> DP
  DP -. /var/run/docker.sock .-> TX
  WK -- bind-mounted job dir --> TX
```

ASCII version:

```
 Browser ──HTTPS/WSS──► Nginx ──► API (FastAPI, N replicas) ──► PostgreSQL
                                   │  ▲                     ├──► Redis (pub/sub, queue, presence)
                                   │  └── Redis pub/sub ◄───┤
                                   └────────────────────────┴──► S3 (blobs, artifacts)
                                         Redis queue (ARQ)
                                               │
                                   Worker (N replicas) ──► docker-socket-proxy ──► dockerd
                                               │                                     │
                                               └── job dir (bind mount) ──► TeX Live sandbox container
                                                                             (no network, no secrets)
```

## Components

| Component | Code | Responsibility |
|---|---|---|
| SPA | `frontend/src` | Dashboard, editor (CodeMirror 6 + `y-codemirror.next`), PDF.js viewer, file tree, logs, comments, history, settings. Zustand for editor state, TanStack Query for server state. |
| API | `backend/app/api/*`, `backend/app/main.py` | Auth, workspaces, RBAC, projects, files, compile orchestration, versions, comments, notifications, GitHub, SyncTeX, health. |
| Collab server | `backend/app/collab/*`, `backend/app/api/ws.py` | y-websocket protocol endpoint per text file, persistence, cross-instance fan-out, awareness. |
| Worker | `backend/app/worker/*` | ARQ consumer: materialises a project snapshot, runs latexmk in a sandbox, parses logs, uploads artifacts, records status. Reaper for crashed jobs. |
| TeX Live image | `deploy/texlive/Dockerfile` | The only place user LaTeX ever executes. |
| Nginx | `frontend/nginx.conf` | Static files, reverse proxy, WebSocket upgrade, edge rate limiting, security headers/CSP. |

## Data model (PostgreSQL)

`users`, `auth_sessions`, `workspaces`, `workspace_members`, `invitations`, `projects`,
`project_members`, `project_files`, `document_updates`, `document_versions`,
`compilation_jobs`, `compilation_artifacts`, `comments`, `comment_replies`, `notifications`.
Schema: `backend/app/models.py`; migration: `backend/alembic/versions/0001_initial_schema.py`.

Key choices:

* **`project_files`** is a tree (`parent_id`), unique `(project_id, parent_id, name)` with
  `NULLS NOT DISTINCT`. No hard-coded structure. Text files keep `content` (materialised text)
  **and** `yjs_state` (CRDT snapshot); binary files keep a `storage_key` into S3.
* **`document_updates`** is an append-only log of Yjs updates per file (bigserial id).
  `state = yjs_state ⊕ updates`. Compaction folds updates into `yjs_state` under a row lock and
  deletes exactly the folded ids, so concurrent appends are never lost.
* **`document_versions`** holds full-text snapshots (`auto`, `manual`, `restore`, `delete`) with
  author ids. Deleting a file snapshots it first, so deleted files can be restored.
* **`compilation_jobs`** is the source of truth for job state (`queued → running →
  success|failed|error|timeout|cancelled`), with `attempt`, `worker_id`, `heartbeat_at`,
  parsed `diagnostics` (JSONB). Redis only carries the job id.

## Real-time collaboration

* Protocol: standard **y-websocket** (sync step 1/2, updates, awareness) on
  `/ws/doc/{file_id}`. The browser uses the stock `y-websocket` provider; the server
  implements the protocol with `pycrdt` (Yjs-compatible Rust core).
* **Room** = one file on one API instance. On first join the room subscribes to the Redis
  channel `ctx:doc:{file_id}` *before* loading state from Postgres (buffering early messages),
  so no update can fall between "load" and "subscribe".
* Every update from a client is applied to the room doc, broadcast to local peers, published
  to Redis (tagged with the instance id to avoid echo) and queued for persistence. Persistence
  is batched every 150 ms (merged per author) and **retried until written**. A failed write
  never drops an update.
* Materialised text (`project_files.content`) is refreshed every `collab_flush_interval`
  seconds and on room close; compile requests flush local rooms first, so compiles include
  edits typed a moment ago.
* REST writes to a text file (upload/overwrite, version restore, GitHub pull) are applied as a
  **CRDT diff** (`services/ydoc.set_text`) and published as an update, so open editors merge them
  instead of being overwritten.
* Viewers receive sync but their updates are ignored server-side (read-only enforced on the
  server, not only in the UI).
* Presence: awareness for cursors/selections per file; project-level presence (who is in
  which file) via `/ws/projects/{id}` backed by a Redis hash with heartbeats.
* Reconnection: the provider reconnects with backoff and re-syncs via state vectors. Edits made
  while offline merge on reconnect (tested).

**Trade-off:** server-side CRDT (pycrdt) instead of a Node y-websocket server keeps a single
backend language and lets the API enforce permissions and persistence itself. The cost is
that each API instance holds an in-memory doc per open file. Rooms unload 10 s after the last
client leaves.

## Compilation pipeline

1. `POST /api/projects/{id}/compile` flushes local collab rooms, resolves the main file
   (configured, or detected via `\documentclass`), **coalesces** still-queued jobs for the same
   project (marks them `cancelled: superseded`), inserts a `queued` job row, commits, then
   enqueues the job id in ARQ (`_job_id = job id`, so enqueueing is idempotent).
2. A worker claims the job under a row lock (`running`, `attempt += 1`, `worker_id`), starts a
   heartbeat (10 s), and writes the project snapshot into a fresh job directory using
   `safe_join` (every path is re-validated).
3. `latexmk -norc -pdf|-xelatex|-lualatex -f -interaction=nonstopmode -file-line-error
   -synctex=1 -no-shell-escape` runs **inside the sandbox** from the main file's directory.
   latexmk decides how many passes are needed and runs BibTeX or Biber.
4. The log (and `.blg`) is parsed into structured diagnostics (file, line, severity, message)
   with paths relativised to the project. PDF, log, SyncTeX, raw output and `.blg` are uploaded
   to `compiles/{project}/{job}/`.
5. Status: `success` only if a PDF exists, latexmk exited 0 and there are no errors;
   otherwise `failed` (the UI keeps showing the last successful PDF); `timeout`; `error` for
   infrastructure faults. Events are pushed to project subscribers over Redis → WebSocket.
6. History is pruned to `compile_history_keep` jobs (the latest successful one is always kept).

**Recovery:** a reaper (runs at worker start and every minute) finds `running` jobs whose
heartbeat is older than 60 s (the worker died), kills the orphaned sandbox container,
clears ARQ's in-progress marker and re-queues the job. After 3 attempts it is marked `error`.
ARQ itself re-delivers jobs whose worker vanished. `SIGTERM` lets in-flight jobs finish
(`stop_grace_period`). Verified with a SIGKILL test both locally and under Docker Compose.

**No quotas.** There are no per-user or per-day compile limits. Resources are bounded only by
infrastructure limits: timeout, memory, CPU, PIDs, disk/file size, output size, project size,
and worker concurrency. Throughput scales by adding worker replicas.

## SyncTeX

The worker stores the gzipped `.synctex` file as an artifact. `services/synctex.py` parses it
(pure Python, LRU-cached per job) for forward search (source line → page + boxes) and inverse
search (page + point → file:line). The UI highlights the boxes in the PDF and jumps the editor
on double-click / Ctrl-Alt-click.

## Storage

`storage.py` has a `LocalStorage` (dev/tests) and an `S3Storage` (any S3-compatible service;
Compose bundles SeaweedFS). Keys: `projects/{project}/files/{file}/{sha}`,
`compiles/{project}/{job}/{name}`. Blob deletes are deferred until after the DB commit.

## Scaling

* API: stateless apart from in-memory collab rooms, which are consistent across instances via
  Redis pub/sub and the shared Postgres log. Run N replicas behind Nginx. Sticky sessions are
  not required.
* Workers: run N replicas (`docker compose up -d --scale worker=N`). Each runs
  `worker_concurrency` jobs.
* Postgres/Redis/S3: standard managed services can be swapped in by URL.

## Phase-by-phase design notes and trade-offs

| Phase | Design | Trade-offs |
|---|---|---|
| 1 Foundation | FastAPI + SQLAlchemy async, Alembic, argon2, JWT access token (30 min) + rotating opaque refresh token (hashed, in `auth_sessions`, revocable), httpOnly cookies + Bearer support. | JWTs are short-lived and checked against the session row, so logout/revocation is immediate at the cost of one DB lookup per request. |
| 2 Files | Tree in Postgres, text inline and binary in S3; strict path normalisation; ZIP import with entry/size/ratio/symlink checks. | Inline text keeps reads and compiles simple. The project size limit keeps this bounded. |
| 3 Compile | ARQ on Redis; DB is the source of truth; sibling sandbox containers. | ARQ is lighter than Celery and asyncio-native. The docker-socket-proxy is still a privileged component (see SECURITY.md). |
| 4 Collab | y-websocket protocol, pycrdt server, Redis fan-out, append-only update log + compaction. | See trade-off above. |
| 5 History/comments/Git | Auto snapshots by time + authors, manual labelled versions, diff via difflib; inline comments anchored with Yjs relative positions; GitHub via REST API with per-request tokens. | Tokens are never stored, so there is no background sync. Push/pull are explicit user actions. |
| 6 Deployment | Compose with internal network, socket proxy, SeaweedFS, Nginx, migrations job, health checks. | SeaweedFS replaced MinIO, whose community images are no longer published on Docker Hub. Any S3 endpoint can be configured. |

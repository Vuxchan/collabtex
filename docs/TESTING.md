# Testing

## Backend integration suite (`backend/tests`)

The suite is end-to-end at the service level: `conftest.py` resets a dedicated Postgres
database, runs Alembic migrations, flushes a Redis DB (15), and launches a **real uvicorn API**
and a **real ARQ worker** as subprocesses. Tests talk HTTP/WebSocket to them, and compiles run
real TeX. Nothing is mocked except GitHub, which uses an in-process fake of its REST API.

Prerequisites: PostgreSQL and Redis on localhost, TeX Live with `latexmk`, `biber`,
`xelatex`, `lualatex` (or Docker plus the `collabtex-texlive` image for the docker sandbox mode).

```bash
cd backend
python -m venv .venv && . .venv/bin/activate && pip install -e '.[test]'
createdb collabtex_test                 # or set TEST_DATABASE_URL
pytest -q                               # local sandbox (rlimits) – fast
TEST_COMPILE_SANDBOX=docker pytest -q tests/test_compile.py   # real container sandbox
```

Environment overrides: `TEST_DATABASE_URL` (default
`postgresql://postgres@localhost:5432/collabtex_test`), `TEST_REDIS_URL`
(default `redis://localhost:6379/15`), `TEST_COMPILE_SANDBOX`, `TEST_COMPILE_DOCKER_IMAGE`.

| File | Covers |
|---|---|
| `test_auth_workspaces.py` | register/login, refresh, logout revokes the session, bearer auth, weak password/duplicate email, CSRF Origin check, invitations (preview, accept, email binding, project-scoped, revoke), role changes and owner protections, viewer cannot write/compile/delete, **workspace isolation** (404 for non-members) |
| `test_security_extras.py` | password change revokes all other sessions, invitation role ceiling and expiry, download headers (no inline HTML, `nosniff`, CSP sandbox), Redis fixed-window rate limiter |
| `test_projects_files.py` | templates, project CRUD/duplicate/archive/unarchive, file/folder CRUD, name conflicts, move with cycle detection, Unicode content, path traversal rejection, folder uploads incl. binary, file size limit, ZIP import/export round trip, malicious ZIPs (traversal, symlink, bomb), cross-workspace file isolation, deleted file recoverable from history |
| `test_compile.py` | pdfLaTeX + BibTeX, multi-file thesis with BibLaTeX/**Biber** + **TikZ**, **XeLaTeX Vietnamese** (Unicode project name), **LuaLaTeX TikZ/PGFPlots**, LuaLaTeX Unicode fonts, **custom .cls/.sty/.bst**, Beamer, failure diagnostics + previous PDF preserved, errors in included files, **security probe** (no shell escape, no secrets in the sandbox env, no writes outside the project), main file in a subfolder, **6 concurrent compiles** overlapping in time, 8 back-to-back compiles (**no quota**), queue coalescing, **SyncTeX** forward/inverse, timeout kills an infinite loop, **worker crash recovery** (SIGKILL mid-compile → reaper → re-run) |
| `test_collab.py` | y-websocket protocol client (pycrdt): **concurrent editing** converges, late joiner, offline edits merge on reconnect, viewer read-only, unauthorized rejected, awareness, REST writes merge into live docs, multiple files at once, auto versions, **cross-instance** collaboration (two API processes), compile includes un-flushed live edits, project events/presence |
| `test_comments_git.py` | comments/replies/resolve/reopen/mentions → notifications, manual versions + restore, GitHub push/pull/import/commits against a fake GitHub API, log parsers, path normalisation |

## Browser end-to-end (`frontend/e2e/collab.e2e.mjs`)

Two real browser users (Playwright/Chromium) against a running stack: register, create a
project from a template, share via invitation link, accept, type concurrently in the same
file (texts converge), see each other's cursors and presence, "All changes saved", compile
(PDF rendered in both browsers), SyncTeX highlight, break the document (errors, gutter
markers, "showing last successful PDF"), inline comment visible to the collaborator, labelled
version.

```bash
cd frontend
BASE_URL=http://localhost:8080 node e2e/collab.e2e.mjs       # against docker compose
BASE_URL=http://localhost:5173 node e2e/collab.e2e.mjs       # against the dev servers
```

## Frontend static checks

`npm run typecheck` (`tsc -b`) and `npm run build`.

## Example projects

`examples/` contains projects used by the tests and useful for manual checks:
`custom-class` (own .cls/.sty/.bst), `unicode-lualatex`, `failing` (intentional errors),
`security-probe`, `infinite-loop`. Built-in templates (`backend/app/templates_data`) cover
article/BibTeX, thesis (multi-file, Biber, TikZ, figures, tables, custom .sty), Vietnamese
(XeLaTeX), Beamer and TikZ/PGFPlots (LuaLaTeX).

# API

* Interactive docs: `/api/docs` (Swagger UI) and `/api/redoc` on a running server.
* Machine-readable: [`docs/openapi.json`](openapi.json). Regenerate with
  `cd backend && python -c "import json; from app.main import create_app; json.dump(create_app().openapi(), open('../docs/openapi.json','w'), indent=1)"`
  (needs `COLLABTEX_DATABASE_URL` and `COLLABTEX_SECRET_KEY` set; nothing is contacted).

## Conventions

* JSON in and out; ids are UUIDs; timestamps are ISO-8601 UTC.
* Auth: `ctx_access` httpOnly cookie (browser) **or** `Authorization: Bearer <access token>`.
  `POST /api/auth/refresh` rotates the refresh cookie.
* State-changing requests from browsers must send an `Origin` matching the public URL.
* Errors: `{"detail": "..."}` with a meaningful status. **404** is used for resources the caller
  cannot see. **403** means visible but not allowed (e.g. a viewer editing). **409** is a
  conflict (duplicate name, GitHub non-fast-forward). **413** means a size limit was hit.
  **429** means rate limited.
* Every response carries `X-Request-ID`.

## Endpoints

| Area | Method & path |
|---|---|
| Health | `GET /healthz`, `GET /readyz` |
| Auth | `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/refresh`, `POST /api/auth/logout`, `GET /api/auth/me` |
| Profile | `PATCH /api/users/me`, `POST /api/users/me/password` |
| Workspaces | `GET/POST /api/workspaces`, `GET/PATCH/DELETE /api/workspaces/{id}` |
| Members | `GET /api/workspaces/{id}/members`, `PATCH/DELETE /api/workspaces/{id}/members/{user_id}` |
| Invitations | `GET/POST /api/workspaces/{id}/invitations`, `DELETE …/invitations/{inv_id}`, `GET /api/invitations/{token}` (preview), `POST /api/invitations/{token}/accept` |
| Templates | `GET /api/templates` |
| Projects | `GET/POST /api/projects`, `POST /api/projects/import-zip`, `GET/PATCH/DELETE /api/projects/{id}`, `POST …/duplicate`, `POST …/archive`, `POST …/unarchive`, `GET …/export.zip` |
| Project members | `GET/POST /api/projects/{id}/members`, `DELETE …/members/{user_id}` |
| Files | `GET/POST /api/projects/{id}/files`, `POST …/files/upload` (multipart, relative paths, `overwrite`), `PATCH/DELETE …/files/{file_id}` (rename/move/delete), `GET/PUT …/files/{file_id}/content`, `GET …/files/{file_id}/download` |
| Compile | `POST /api/projects/{id}/compile` (`{compiler?, main_file_id?, draft?}`), `GET …/compiles`, `GET …/compiles/latest?successful=true`, `GET …/compiles/{job_id}`, `POST …/compiles/{job_id}/cancel`, `GET …/compiles/{job_id}/artifacts/{pdf\|log\|synctex\|output\|blg}?download=` |
| SyncTeX | `POST …/compiles/{job_id}/synctex/forward` (`{file, line, column?}`), `POST …/synctex/inverse` (`{page, x, y}`) |
| Versions | `GET /api/projects/{id}/versions?file_id=&deleted=`, `GET …/versions-summary`, `GET …/versions/{vid}`, `GET …/versions/{vid}/diff`, `POST …/files/{file_id}/versions` (manual, labelled), `POST …/versions/{vid}/restore` |
| Comments | `GET/POST /api/projects/{id}/comments`, `PATCH/DELETE …/comments/{cid}` (edit, resolve/reopen), `POST …/comments/{cid}/replies`, `DELETE …/replies/{rid}` |
| Notifications | `GET /api/notifications`, `GET /api/notifications/unread-count`, `POST /api/notifications/{id}/read`, `POST /api/notifications/read-all` |
| GitHub | `POST /api/github/import`, `POST /api/projects/{id}/github/push`, `POST …/github/pull`, `POST …/github/commits` (token passed in the body, never stored) |

## WebSockets

| Path | Purpose |
|---|---|
| `/ws/doc/{file_id}` | y-websocket protocol for one text file (sync + awareness). Auth via cookie, `Authorization` header or `?token=`. Viewers are read-only. |
| `/ws/projects/{project_id}` | Project events (`files.changed`, `project.updated`, `compile.queued/started/finished`, `comments.changed`, `presence`) and presence heartbeats (`{"type":"presence","file_id":…}`). |

User-level events (notifications) are delivered on the project socket of any open project and
picked up by polling `unread-count` otherwise.

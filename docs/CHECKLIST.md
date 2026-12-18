# Implementation checklist

Legend: ✅ implemented and covered by automated tests · 🟢 implemented, verified manually or in the browser e2e · 🟡 partial (see notes) · ⬜ not implemented

## 1. Authentication, workspaces, permissions
- ✅ Register / login / logout / refresh (rotating, revocable sessions), password change (revokes other sessions)
- ✅ Profile (name, avatar colour) · 🟢 profile page
- ✅ Workspaces: create, rename, delete, multiple per user, personal workspace on signup
- ✅ Invitations via secure links (hashed tokens, expiry, max uses, email binding, revoke, role ceiling)
- ✅ RBAC Owner / Admin / Editor / Viewer, owner protections
- ✅ Project-level permissions (project members, project-scoped invites; effective role = max)
- ✅ Workspace isolation (404 for non-members)

## 2. Project management
- ✅ Create (6 templates), rename, duplicate, archive/unarchive, delete
- ✅ File/folder create, rename, delete, move (cycle-safe), upload (multi-file, folders), download
- 🟢 Drag-and-drop (move within tree; external files/folders upload)
- ✅ Multiple .tex and .bib, assets, configurable main file (auto-detected otherwise), project settings
- ✅ Templates: blank, article (BibTeX), thesis (multi-file, Biber, TikZ, figures, tables, custom .sty), Vietnamese (XeLaTeX), Beamer, TikZ/PGFPlots (LuaLaTeX)

## 3. Editor (CodeMirror 6)
- 🟢 LaTeX highlighting, autocomplete (commands, environments, snippets, `\ref`/`\cite`/`\input`/`\includegraphics`/`\usepackage` arguments), bracket matching, folding, line numbers, search/replace, tabs, shortcuts (Ctrl/Cmd-Enter, Ctrl/Cmd-S compile, Ctrl/Cmd-Alt-J SyncTeX)
- 🟢 Auto-save (continuous via CRDT), "Saving…/All changes saved", dirty indicators on tabs
- 🟢 Error/warning markers in the gutter, jump to error from logs
- 🟡 Large files: CodeMirror virtualises rendering. Not benchmarked beyond a few thousand lines.

## 4. Real-time collaboration (Yjs)
- ✅ y-websocket protocol server (pycrdt), conflict-free concurrent editing
- ✅ Cursors/selections (awareness), presence (per project and file), active users
- ✅ Reconnection and offline-edit merge, persistence (append-only log + compaction)
- ✅ No silent overwrites: REST writes merge as CRDT diffs, deletes snapshot first
- ✅ Multiple files simultaneously; multi-instance via Redis pub/sub
- ✅ Viewers are read-only server-side

## 5. Compilation
- ✅ Dedicated worker service (ARQ on Redis), job queue, concurrent jobs, horizontally scalable
- ✅ pdfLaTeX, XeLaTeX, LuaLaTeX; BibTeX, Biber, BibLaTeX (latexmk)
- ✅ Full TeX Live (scheme-full image), custom .sty/.cls/.bst, Vietnamese, TikZ/PGFPlots
- ✅ Logs, structured diagnostics (file/line/severity), status, artifacts, history, cancel, coalescing
- ✅ **No quotas**: only infra limits (timeout, memory, CPU, PIDs, disk, output size, project size, concurrency)
- ✅ Isolated execution: Docker sandbox (no network, read-only, non-root, cap-drop, limits). Test suite passes in both sandbox modes.
- ✅ Worker crash recovery (heartbeat reaper, orphan container kill, retry cap); graceful shutdown
- ✅ Documented TeX Live package installation (docs/DEPLOYMENT.md)
- ✅ Draft mode (graphics placeholders)

## 6. PDF viewer (PDF.js)
- 🟢 Side-by-side, resizable, zoom/fit, page navigation, text search, download, auto refresh
- 🟢 Previous successful PDF preserved on failure, errors shown separately (banner + Logs tab)
- ✅ SyncTeX forward and inverse search (API tested; UI verified in e2e)

## 7. Version history
- ✅ Automatic snapshots (interval + authors), manual labelled versions
- ✅ List, compare (unified diff in UI), restore (snapshots current text first), author + timestamp
- ✅ Deleted files recoverable

## 8. Comments
- ✅ Project, file and inline comments (anchored with Yjs relative positions, so anchors survive edits)
- ✅ Replies, resolve/reopen, edit/delete, @mentions → notifications (bell, unread count)

## 9. Git / import-export
- ✅ ZIP export and import (hardened)
- ✅ GitHub import (zipball), push (creates repo optionally, non-force), pull (CRDT merge, never deletes), commit history listing
- 🟡 "Git repository initialization" is done through GitHub (creating or initialising an empty repo). There is no built-in git server or local `.git` export.
- ⬜ Background two-way sync / webhooks (tokens are deliberately not stored)

## 10. UI
- 🟢 File explorer, editor tabs, PDF / Logs / Comments / History panel, toolbar (name, save status, avatars, compile, compiler, settings, share)
- 🟢 Dark/light theme, responsive (single-pane mobile layout), resizable panes

## 11. Infrastructure and non-functional
- ✅ Alembic migrations with indexes; env validation; health/readiness endpoints; structured JSON logs; request ids
- 🟢 Dockerfiles (API, worker, web, TeX Live), Docker Compose (Postgres, Redis, SeaweedFS S3, socket proxy, Nginx, migrations job, health checks), `.env.example`
- 🟢 Full browser e2e passes against the Compose stack; SIGKILL recovery verified under Compose
- ✅ Rate limiting (API, auth, WebSocket connections, Nginx edge)
- 🟡 Migration downgrade is generated but only exercised manually
- ⬜ Frontend unit tests (covered by typecheck + browser e2e instead)
- ⬜ Kubernetes manifests / Helm chart

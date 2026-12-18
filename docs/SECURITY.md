# Security model

User-provided LaTeX is **untrusted code**: TeX is Turing-complete, can read files, write
files and (with shell escape) run programs. CollabTeX never runs it in the API process or the
API container.

## Compile sandbox (`compile_sandbox=docker`, used by Docker Compose)

Each job runs in a fresh container from `collabtex-texlive` (TeX Live only, no app code, no
credentials, no Docker client), started by the worker with:

| Control | Flag |
|---|---|
| No network | `--network none` |
| Read-only root FS | `--read-only`; writable: the job dir (`/work`), `/tmp` tmpfs (noexec, nosuid, nodev, 256 MB), `/var/tmp/par` tmpfs (512 MB, needed by biber's self-extracting binary: ~118 MB unpacked on x86_64, more on ARM64) |
| Non-root | `--user 1000:1000` |
| No privileges | `--cap-drop ALL`, `--security-opt no-new-privileges` |
| Memory | `--memory` = `--memory-swap` = `COLLABTEX_COMPILE_MEMORY_MB` |
| CPU | `--cpus COLLABTEX_COMPILE_CPUS` |
| Processes | `--pids-limit COLLABTEX_COMPILE_PIDS_LIMIT` |
| Disk | `--ulimit fsize` (per-file), output-size check after the run, project size limit before it |
| Time | wall-clock timeout → `docker kill`; cancellations poll the DB |
| Optional | `COLLABTEX_COMPILE_DOCKER_RUNTIME=runsc` (gVisor) for a kernel-level boundary |

TeX-level hardening (passed as kpathsea env vars): `shell_escape=f` (no `\write18`),
`openout_any=p` (no writes to absolute paths, parent directories or dotfiles), latexmk with
`-norc` so a project-supplied `latexmkrc` (Perl) is **never** executed, and `-no-shell-escape`.

> **TeX Live 2026 note:** `openin_any` is now a deliberate no-op (see the comment in
> TeX Live's `texmf.cnf`). TeX can read any file the process can read. Read isolation therefore
> comes from the container: its filesystem holds only TeX Live, and its environment holds only
> the variables above. `examples/security-probe` reads `/proc/self/environ` from inside a
> compile, and the test suite asserts that no `COLLABTEX_*` variable, secret key, DB URL or
> Redis URL appears.

### Docker socket

* Compile containers **never** get the socket.
* The worker doesn't mount the socket either. It talks to `tecnativa/docker-socket-proxy`,
  which mounts the socket read-only and exposes only the container endpoints (create, start,
  wait, kill, delete). Image pull, build, exec, volumes, networks, swarm and system endpoints
  are denied.
* **Residual risk:** whoever can create containers can, in principle, create a privileged
  one. The proxy narrows the API surface but isn't a security boundary against a fully
  compromised worker. The worker only runs CollabTeX code (never user code) and sits on the
  internal network with no internet access. For stronger separation, run workers on dedicated
  hosts, or use rootless Docker / gVisor.

## Local sandbox (`compile_sandbox=local`, dev and tests)

Runs latexmk as a child process with `setsid`, rlimits (address space, CPU, file size, core,
open files, processes), a scrubbed environment and, when the worker runs as root, `setuid` to
`COLLABTEX_COMPILE_UID`. It has no network or filesystem isolation. Production refuses to
start with `local` unless a dedicated `COLLABTEX_COMPILE_UID` is configured, because TeX running
as the worker's own uid could read the worker's `/proc/<pid>/environ`. Use `docker` in
production.

## Application security

* **Passwords:** argon2id. **Sessions:** short-lived JWT access tokens tied to a revocable
  server-side session. Refresh tokens are opaque, stored SHA-256 hashed, and rotated on every use.
  Cookies are `HttpOnly`, `SameSite=Lax` (access) / `Strict` and path-scoped to `/api/auth` (refresh), and `Secure` when `COLLABTEX_COOKIE_SECURE=true`.
* **CSRF:** state-changing `/api` requests must carry an `Origin` header matching
  `COLLABTEX_PUBLIC_URL` / `ALLOWED_ORIGINS`. WebSocket handshakes check `Origin` too.
* **Authorization:** every project/file/job/comment route resolves the caller's effective role
  = max(workspace role, project role). Non-members get **404**, not 403, so resource ids aren't
  confirmed. Viewers cannot write via REST or via the CRDT socket (updates are dropped server-side).
  Workspace isolation is covered by tests.
* **Roles:** Owner > Admin > Editor > Viewer. Only owners can delete a workspace or grant owner.
  Admins manage members and invitations. Editors edit and compile. Viewers read and comment.
* **Invitations:** random tokens, stored hashed, optional email binding, expiry, max uses,
  revocation, and acceptance under a row lock. Invitations cannot grant a role above the
  inviter's own.
* **Paths:** `paths.normalize_rel_path` rejects absolute paths, `..`, drive letters, NUL/control
  characters and over-long names/paths; names are NFC-normalised. The worker re-validates with `safe_join` when materialising files.
* **Archives:** ZIP import enforces max entries, max total uncompressed size (streamed, not
  trusting headers), max compression ratio (zip bombs), and rejects symlinks and encrypted
  entries. `__MACOSX` and build artefacts are skipped.
* **Uploads/downloads:** size limits per file and per project. Downloads are
  `Content-Disposition: attachment` except PDFs and images, which are served inline with
  `Content-Security-Policy: sandbox` and `nosniff`.
* **Rate limiting:** Redis fixed-window limits for auth endpoints (per IP) and the API (per user
  or IP), a per-user WebSocket connection cap, plus Nginx `limit_req` / `limit_conn` at the edge.
  These protect the service; they are **not** compile quotas.
* **Secrets:** none are hard-coded. Configuration is env-only (`COLLABTEX_*`), validated at
  startup. Production refuses placeholder secret keys. GitHub tokens are passed per request and
  never stored or logged.
* **Network segmentation (Compose):** Postgres, Redis, S3, workers and the socket proxy are on an
  `internal: true` network with no internet route. Only the API (GitHub sync) and Nginx are on
  the edge network.
* **Headers:** CSP, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`.

## Reporting

This is a self-hosted project. Report vulnerabilities privately to the maintainers of your
deployment.

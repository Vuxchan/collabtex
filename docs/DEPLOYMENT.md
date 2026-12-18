# Deployment

## Docker Compose (single host)

Requirements: Docker Engine 24+ with Compose v2, ~12 GB disk for the TeX Live image, x86_64 or arm64.

```bash
cp .env.example .env
# fill in POSTGRES_PASSWORD, COLLABTEX_SECRET_KEY, S3_SECRET_KEY, e.g.:
#   openssl rand -hex 32
sudo mkdir -p /var/lib/collabtex/compile          # COLLABTEX_COMPILE_HOST_DIR

docker compose --profile build build               # builds texlive, api, worker, web images
docker compose up -d
docker compose ps                                   # all services healthy
open http://localhost:8080                          # COLLABTEX_PUBLIC_URL
```

Services: `web` (Nginx + SPA, the only published port), `api`, `worker`, `migrate`
(runs `alembic upgrade head` and exits), `postgres`, `redis`, `s3` (SeaweedFS),
`docker-proxy`. The `texlive` service only exists to build the compile image.

Building behind a TLS-intercepting proxy: the Dockerfiles accept an optional extra CA as a
BuildKit secret: `docker build --secret id=extra_ca,src=/path/ca.crt ...`.

### TLS / public URL

Terminate TLS in front of `web` (e.g. Caddy, Traefik, a cloud load balancer, or add a `443`
server block to `frontend/nginx.conf`) and set:

```
COLLABTEX_PUBLIC_URL=https://latex.example.com
COLLABTEX_COOKIE_SECURE=true
```

`COLLABTEX_PUBLIC_URL` must be the exact browser origin: it is used for CSRF/Origin checks on
REST and WebSockets and for invitation links. Extra origins: `COLLABTEX_ALLOWED_ORIGINS='["https://a","https://b"]'`.

### External Postgres / Redis / S3

Point the URLs in `docker-compose.yml` (`x-app-env`) at managed services and remove the bundled
ones. For AWS S3 leave `COLLABTEX_S3_ENDPOINT_URL` empty and set `COLLABTEX_S3_REGION`. For R2,
MinIO or Ceph set the endpoint URL. The bucket is created on startup if it is missing.

## Configuration reference

All settings are environment variables with the `COLLABTEX_` prefix (`backend/app/config.py`),
validated at startup. Invalid configuration aborts the process with a clear error.

| Variable | Default | Notes |
|---|---|---|
| `ENV` | development | `production` enables strict checks |
| `DATABASE_URL` | required | `postgresql://…` (asyncpg is used automatically) |
| `REDIS_URL` | `redis://localhost:6379/0` | |
| `SECRET_KEY` | required | ≥ 32 chars, JWT signing |
| `PUBLIC_URL`, `ALLOWED_ORIGINS` | | see above |
| `ACCESS_TOKEN_TTL_MINUTES` / `REFRESH_TOKEN_TTL_DAYS` | 30 / 30 | |
| `COOKIE_SECURE` | false | set true behind HTTPS |
| `ALLOW_REGISTRATION` | true | false = invite-only |
| `STORAGE_BACKEND` | local | `s3` in Compose |
| `S3_ENDPOINT_URL`, `S3_REGION`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | | |
| `MAX_FILE_SIZE_MB` / `MAX_PROJECT_SIZE_MB` / `MAX_FILES_PER_PROJECT` | 50 / 500 / 5000 | storage limits |
| `MAX_ZIP_ENTRIES` / `MAX_ZIP_UNCOMPRESSED_MB` / `MAX_ZIP_RATIO` | 5000 / 1024 / 200 | archive-bomb protection |
| `COMPILE_SANDBOX` | local | **`docker` in production** |
| `COMPILE_DOCKER_IMAGE` | `collabtex-texlive:latest` | |
| `COMPILE_DOCKER_RUNTIME` | (none) | e.g. `runsc` for gVisor |
| `COMPILE_TIMEOUT_SECONDS` | 240 | wall clock per compile |
| `COMPILE_MEMORY_MB` / `COMPILE_CPUS` / `COMPILE_PIDS_LIMIT` | 2048 / 2 / 512 | per compile container |
| `COMPILE_DISK_MB` / `COMPILE_MAX_OUTPUT_MB` | 2048 / 512 | per file / total output |
| `COMPILE_WORK_DIR` / `COMPILE_HOST_WORK_DIR` | | must be the same host path in Compose |
| `COMPILE_UID` / `COMPILE_GID` | 1000 in Compose | unprivileged compile user |
| `WORKER_CONCURRENCY` | 4 | concurrent compiles per worker |
| `COMPILE_HISTORY_KEEP` | 50 | stored jobs/artifacts per project |
| `COLLAB_FLUSH_INTERVAL_SECONDS` | 2.0 | text materialisation interval |
| `COLLAB_COMPACT_AFTER_UPDATES` | 500 | CRDT log compaction threshold |
| `VERSION_SNAPSHOT_INTERVAL_SECONDS` | 300 | automatic version snapshots |
| `RATE_LIMIT_ENABLED`, `RATE_LIMIT_AUTH_PER_MINUTE`, `RATE_LIMIT_API_PER_MINUTE`, `RATE_LIMIT_WS_CONNECTIONS_PER_USER` | true, 20, 1200, 50 | abuse protection, not compile quotas |
| `LOG_LEVEL`, `LOG_JSON` | INFO, true | structured JSON logs to stdout |

There is deliberately **no** setting for compile quotas or daily limits.

## Scaling

* **Compile throughput:** `docker compose up -d --scale worker=4`, and/or raise
  `COLLABTEX_WORKER_CONCURRENCY`. Size it as concurrency × `COMPILE_MEMORY_MB` ≤ host RAM.
  Workers on other hosts need the TeX Live image, access to Redis/Postgres/S3, and a local
  Docker daemon behind a socket proxy.
* **API:** run several `api` replicas and list them in the Nginx `upstream`. Collaboration
  stays consistent across replicas through Redis pub/sub (tested with two instances).

## Health and monitoring

* `GET /healthz`: process liveness.
* `GET /readyz`: checks DB and Redis and reports compile queue depth. Returns 503 when a
  dependency is down.
* Container health checks are defined for every service. Logs are JSON on stdout with
  `request_id`, `user_id`, `job_id`, durations.

## Installing additional TeX Live packages and fonts

The default image is TeX Live **scheme-full**, so every CTAN package is already present. To add
something else (newer package versions, commercial fonts, a house class), build a derived image:

```dockerfile
# deploy/texlive/Dockerfile.local
FROM collabtex-texlive:latest
USER root
# CTAN packages (update first if the base image is older than the package):
RUN tlmgr update --self && tlmgr install <package1> <package2>
# Fonts: copy into the system font dir and refresh caches
COPY fonts/ /usr/local/share/fonts/custom/
RUN fc-cache -f && luaotfload-tool -u --force
# Site-wide classes/styles:
COPY texmf/ /usr/local/texlive/texmf-local/
RUN mktexlsr
USER 1000:1000
```

```bash
docker build -t collabtex-texlive:custom -f deploy/texlive/Dockerfile.local deploy/texlive
# .env
COLLABTEX_COMPILE_DOCKER_IMAGE=collabtex-texlive:custom
docker compose up -d worker
```

Per-project packages need no image change: upload `.sty`, `.cls`, `.bst`, `.bbx/.cbx` or font
files into the project (any folder on the TeX path, usually next to the main file) and they are
used automatically. See `examples/custom-class`.

## Backups and recovery

* **Postgres** holds all metadata, text content, the CRDT update log, versions and jobs:
  `docker compose exec postgres pg_dump -U collabtex -Fc collabtex > collabtex.dump`.
* **S3** holds binary files and compile artifacts. Back up the bucket (or the `s3data` volume).
  Artifacts can be regenerated by recompiling, binary project files cannot.
* **Redis** holds only transient state (queue, presence, rate limits). Queued jobs are recovered
  from Postgres by the reaper if Redis is lost.
* Restore: restore Postgres and S3, start the stack. `migrate` brings the schema up to date.

## Upgrades

`git pull && docker compose --profile build build && docker compose up -d`. Migrations run
automatically before the API and worker start. Workers finish in-flight jobs on `SIGTERM`
(`stop_grace_period: 5m`), and the reaper re-queues anything interrupted.

## Local development (without Docker)

See the README "Development" section.

# syntax=docker/dockerfile:1.7
# CollabTeX API / worker image (Python). It never runs TeX itself in the
# recommended "docker" sandbox mode: the worker starts sibling containers from
# the separate TeX Live image (deploy/texlive/Dockerfile).
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
# Optional extra CA for builds behind a TLS-intercepting proxy:
#   docker build --secret id=extra_ca,src=/path/to/ca.crt ...
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    pip install . && rm -rf /root/.cache

COPY alembic.ini ./
COPY alembic ./alembic

# ---------------------------------------------------------------- API image
FROM base AS api
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin collabtex \
    && mkdir -p /data && chown collabtex /data
USER collabtex
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*", "--ws-max-size", "16777216"]

# ------------------------------------------------------------- worker image
# Contains the Docker CLI only (talks to a restricted socket proxy), no TeX.
FROM base AS worker
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
# Root inside the worker container is needed to chown job directories to the
# unprivileged compile uid before they are bind-mounted into the sandbox.
# The worker itself never executes user code.
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
  CMD arq --check app.worker.main.WorkerSettings || exit 1
CMD ["arq", "app.worker.main.WorkerSettings"]

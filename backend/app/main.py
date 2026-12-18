"""FastAPI application factory (API server). Run: ``uvicorn app.main:app``."""
from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import auth, comments, compile, files, git, projects, versions, workspaces, ws
from app.config import get_settings
from app.db import dispose_engine, get_engine
from app.deps import extract_token
from app.logging import configure_logging, get_logger
from app.redis import close_redis, get_redis, rate_limit_hit
from app.security import decode_access_token
from app.storage import get_storage

log = get_logger("app")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    get_storage().ensure_ready()
    log.info("api.started", env=s.env)
    yield
    from app.collab.rooms import manager
    from app.services.compile import close_queue

    await manager.close_all()  # flush every open document before exit
    await close_queue()
    await close_redis()
    await dispose_engine()
    log.info("api.stopped")


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="CollabTeX API",
        version="0.1.0",
        description="Self-hosted collaborative LaTeX platform. Compilation is limited only by infrastructure "
                    "resource controls; there are no per-user compile quotas.",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, path=request.url.path, method=request.method)
        start = time.perf_counter()

        path = request.url.path
        if path.startswith("/api/"):
            # CSRF defence for cookie auth: state-changing requests must come from our own origin
            if request.method not in SAFE_METHODS:
                origin = request.headers.get("origin")
                if origin and origin.rstrip("/") not in {o.rstrip("/") for o in s.allowed_origins}:
                    return JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)
            # Generic API rate limit (per user if authenticated, else per IP)
            token = extract_token(request.headers, request.cookies)
            payload = decode_access_token(token) if token else None
            ident = f"u:{payload['sub']}" if payload else f"ip:{request.client.host if request.client else '-'}"
            try:
                ok, retry = await rate_limit_hit(f"api:{ident}", s.rate_limit_api_per_minute)
            except Exception:  # noqa: BLE001 - Redis outage must not take the API down
                ok, retry = True, 0
            if not ok:
                return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429,
                                    headers={"Retry-After": str(retry)})
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if path.startswith("/api/") and not path.startswith("/api/docs"):
            response.headers.setdefault("X-Frame-Options", "DENY")
        if not path.startswith(("/healthz", "/readyz")):
            log.info("http.request", status=response.status_code,
                     duration_ms=round((time.perf_counter() - start) * 1000, 1))
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("http.unhandled_error")
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    @app.get("/healthz", tags=["health"])
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    async def readyz():
        checks = {}
        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error: {type(e).__name__}"
        try:
            await get_redis().ping()
            checks["redis"] = "ok"
        except Exception as e:  # noqa: BLE001
            checks["redis"] = f"error: {type(e).__name__}"
        try:
            from app.services.compile import QUEUE_NAME

            checks["queue_depth"] = await get_redis().zcard(QUEUE_NAME)
        except Exception:  # noqa: BLE001
            pass
        ok = checks.get("database") == "ok" and checks.get("redis") == "ok"
        return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)

    for r in (auth.router, auth.users_router, workspaces.router, workspaces.inv_router, projects.router,
              projects.templates_router, files.router, compile.router, versions.router, comments.router,
              comments.notif_router, git.router, ws.router):
        app.include_router(r)
    return app


app = create_app()

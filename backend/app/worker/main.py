"""ARQ worker entrypoint: ``arq app.worker.main.WorkerSettings``.

* Concurrency = COLLABTEX_WORKER_CONCURRENCY (jobs per worker process).
  Scale horizontally by running more worker containers.
* Reliability: ARQ keeps a job in the queue until it completes, so a crashed
  worker's job is picked up again by another worker; our own ``attempt``
  counter turns repeated crashes into a visible error instead of a loop.
* Graceful shutdown: on SIGTERM ARQ stops taking jobs and waits for running
  ones (bounded by job_completion_wait); interrupted jobs are re-queued.
* A cron reaper re-enqueues jobs whose worker stopped heart-beating.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import asyncio

from arq import cron
from arq.constants import in_progress_key_prefix
from sqlalchemy import select

from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker
from app.logging import configure_logging, get_logger
from app.models import CompilationJob, JobStatus
from app.redis import close_redis, get_redis
from app.services.compile import QUEUE_NAME, enqueue, redis_settings
from app.storage import get_storage
from app.worker.compiler import CompileRunner

log = get_logger(__name__)


async def startup(ctx: dict) -> None:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    storage = get_storage()
    storage.ensure_ready()
    ctx["runner"] = CompileRunner(s, get_sessionmaker(), storage)
    log.info("worker.started", concurrency=s.worker_concurrency, sandbox=s.compile_sandbox)
    await reap_stale_jobs(ctx)


async def shutdown(ctx: dict) -> None:
    from app.services.compile import close_queue

    await close_queue()
    await close_redis()
    await dispose_engine()
    log.info("worker.stopped")


async def compile_project(ctx: dict, job_id: str) -> str:
    return await ctx["runner"].run(uuid.UUID(job_id))


async def _kill_container(name: str) -> None:
    proc = await asyncio.create_subprocess_exec("docker", "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.DEVNULL)
    await proc.wait()


async def reap_stale_jobs(ctx: dict) -> None:
    """Re-enqueue jobs whose worker died (stale heartbeat) or that were lost from Redis."""
    now = datetime.now(UTC)
    async with get_sessionmaker()() as db:
        stale_running = (await db.execute(select(CompilationJob).where(
            CompilationJob.status == JobStatus.running,
            CompilationJob.heartbeat_at < now - timedelta(seconds=60),
        ))).scalars().all()
        old_queued = (await db.execute(select(CompilationJob).where(
            CompilationJob.status == JobStatus.queued,
            CompilationJob.created_at < now - timedelta(seconds=60),
        ))).scalars().all()
        redis = ctx.get("redis") or get_redis()
        for job in stale_running:
            log.warning("compile.reaped", job_id=str(job.id), worker=job.worker_id)
            job.status = JobStatus.queued
            job.worker_id = None
            # Heartbeats are every 10s, so the owning worker is dead: release ARQ's in-progress
            # marker so the job (still in the queue) is picked up now rather than after job_timeout.
            await redis.delete(in_progress_key_prefix + str(job.id))
            if get_settings().compile_sandbox == "docker":
                await _kill_container(f"ctx-compile-{job.id}")
        await db.commit()
        for job in [*stale_running, *old_queued]:
            await enqueue(job.id)  # idempotent (same ARQ job id)


_s = get_settings()


class WorkerSettings:
    functions = [compile_project]
    cron_jobs = [cron(reap_stale_jobs, second={0}, run_at_startup=False)]
    on_startup = startup
    on_shutdown = shutdown
    queue_name = QUEUE_NAME
    redis_settings = redis_settings()
    max_jobs = _s.worker_concurrency
    job_timeout = _s.compile_timeout_seconds + 180
    max_tries = 5
    keep_result = 60
    job_completion_wait = _s.compile_timeout_seconds + 30
    health_check_interval = 30
    handle_signals = True

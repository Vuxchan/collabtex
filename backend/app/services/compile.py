"""API-side compile orchestration: create jobs and enqueue them for workers."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from arq.connections import ArqRedis, RedisSettings, create_pool
from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import CompilationJob, Compiler, JobStatus, Project, ProjectFile
from app.redis import publish_project_event
from app.services import files as fs

QUEUE_NAME = "collabtex:compile"
_pool: ArqRedis | None = None


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().redis_url)


async def get_queue() -> ArqRedis:
    global _pool
    if _pool is None:
        _pool = await create_pool(redis_settings(), default_queue_name=QUEUE_NAME)
    return _pool


async def close_queue() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
    _pool = None


async def enqueue(job_id: uuid.UUID) -> None:
    q = await get_queue()
    # The ARQ job id equals our job id, so re-enqueueing is idempotent
    await q.enqueue_job("compile_project", str(job_id), _job_id=str(job_id), _queue_name=QUEUE_NAME)


async def create_job(db: AsyncSession, project: Project, user_id: uuid.UUID | None, compiler: Compiler | None = None,
                     main_file_id: uuid.UUID | None = None, draft: bool = False) -> CompilationJob:
    main: ProjectFile | None = None
    if main_file_id:
        main = await fs.get_file(db, project.id, main_file_id)
    elif project.main_file_id:
        main = await db.get(ProjectFile, project.main_file_id)
    if main is None:
        main = await fs.detect_main_file(db, project)
        if main is not None:
            project.main_file_id = main.id
    if main is None or not main.is_text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No main .tex document configured for this project")
    main_path = await fs.file_path(db, main)
    # Coalesce: a newer request supersedes jobs still waiting in the queue
    await db.execute(
        update(CompilationJob)
        .where(CompilationJob.project_id == project.id, CompilationJob.status == JobStatus.queued)
        .values(status=JobStatus.cancelled, error_message="Superseded by a newer compile request",
                finished_at=datetime.now(UTC))
    )
    job = CompilationJob(project_id=project.id, requested_by=user_id, compiler=compiler or project.compiler,
                         bib_tool=project.bib_tool, main_file=main_path, draft=draft, status=JobStatus.queued)
    db.add(job)
    await db.commit()
    await enqueue(job.id)
    await publish_project_event(project.id, "compile.queued", {"job_id": str(job.id), "user_id": str(user_id)})
    return job


async def cancel_job(db: AsyncSession, job: CompilationJob) -> None:
    if job.status in (JobStatus.queued, JobStatus.running):
        job.status = JobStatus.cancelled
        job.error_message = "Cancelled by user"
        job.finished_at = datetime.now(UTC)
        await db.commit()
        await publish_project_event(job.project_id, "compile.finished",
                                    {"job_id": str(job.id), "status": job.status.value})


async def latest_jobs(db: AsyncSession, project_id: uuid.UUID, limit: int = 20) -> list[CompilationJob]:
    return list((await db.execute(
        select(CompilationJob).where(CompilationJob.project_id == project_id)
        .order_by(CompilationJob.created_at.desc()).limit(limit)
    )).scalars().all())

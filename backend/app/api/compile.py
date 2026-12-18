from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import Response
from sqlalchemy import select

from app.deps import DB, ProjectEditor, ProjectViewer
from app.models import CompilationArtifact, CompilationJob, JobStatus
from app.schemas import CompileIn, JobOut, StatusOut, SyncTexForwardIn, SyncTexInverseIn
from app.paths import content_disposition
from app.services import compile as svc
from app.services import synctex
from app.storage import get_storage

router = APIRouter(prefix="/api/projects/{project_id}", tags=["compile"])


async def _job(db, project_id: uuid.UUID, job_id: uuid.UUID) -> CompilationJob:
    job = await db.get(CompilationJob, job_id)
    if job is None or job.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return job


@router.post("/compile", response_model=JobOut, status_code=202)
async def compile_project(access: ProjectEditor, db: DB, body: CompileIn | None = None):
    body = body or CompileIn()
    from app.collab.rooms import manager

    await manager.flush_project(access.project.id)  # make sure live edits are durable before snapshotting
    job = await svc.create_job(db, access.project, access.user.id, body.compiler, body.main_file_id, body.draft)
    await db.refresh(job, ["artifacts"])
    return job


@router.get("/compiles", response_model=list[JobOut])
async def history(access: ProjectViewer, db: DB, limit: int = 20):
    return await svc.latest_jobs(db, access.project.id, min(max(limit, 1), 100))


@router.get("/compiles/latest", response_model=JobOut | None)
async def latest(access: ProjectViewer, db: DB, successful: bool = False):
    q = select(CompilationJob).where(CompilationJob.project_id == access.project.id)
    if successful:
        q = q.where(CompilationJob.status == JobStatus.success)
    return (await db.execute(q.order_by(CompilationJob.created_at.desc()).limit(1))).scalar_one_or_none()


@router.get("/compiles/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, access: ProjectViewer, db: DB):
    return await _job(db, access.project.id, job_id)


@router.post("/compiles/{job_id}/cancel", response_model=StatusOut)
async def cancel(job_id: uuid.UUID, access: ProjectEditor, db: DB):
    await svc.cancel_job(db, await _job(db, access.project.id, job_id))
    return StatusOut()


@router.get("/compiles/{job_id}/artifacts/{kind}")
async def artifact(job_id: uuid.UUID, kind: str, access: ProjectViewer, db: DB, download: bool = False):
    job = await _job(db, access.project.id, job_id)
    art = next((a for a in job.artifacts if a.kind == kind), None)
    if art is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    try:
        data = await get_storage().aget_bytes(art.storage_key)
    except FileNotFoundError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact data missing") from e
    filename = art.name
    if kind == "pdf":
        safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in access.project.name).strip() or "output"
        filename = f"{safe}.pdf"
    disp = "attachment" if download or kind not in ("pdf", "log", "output", "blg") else "inline"
    return Response(data, media_type=art.content_type, headers={
        "Content-Disposition": content_disposition(disp, filename),
        "Cache-Control": "private, max-age=31536000, immutable",  # artifacts never change
        "X-Content-Type-Options": "nosniff",
    })


async def _synctex(db, project_id: uuid.UUID, job_id: uuid.UUID) -> synctex.SyncTexData:
    key = str(job_id)
    cached = synctex.cache.get(key)
    if cached is not None:
        return cached
    job = await _job(db, project_id, job_id)
    art: CompilationArtifact | None = next((a for a in job.artifacts if a.kind == "synctex"), None)
    if art is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No SyncTeX data for this compile")
    raw = await get_storage().aget_bytes(art.storage_key)
    data = synctex.parse(raw, job_marker=str(job_id))
    synctex.cache.put(key, data)
    return data


@router.post("/compiles/{job_id}/synctex/forward")
async def synctex_forward(job_id: uuid.UUID, body: SyncTexForwardIn, access: ProjectViewer, db: DB):
    data = await _synctex(db, access.project.id, job_id)
    return {"boxes": synctex.forward(data, body.file, body.line)}


@router.post("/compiles/{job_id}/synctex/inverse")
async def synctex_inverse(job_id: uuid.UUID, body: SyncTexInverseIn, access: ProjectViewer, db: DB):
    data = await _synctex(db, access.project.id, job_id)
    res = synctex.inverse(data, body.page, body.x, body.y)
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No source location found")
    return res

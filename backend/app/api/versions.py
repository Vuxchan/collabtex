from __future__ import annotations

import difflib
import hashlib
import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from app.deps import DB, ProjectEditor, ProjectViewer
from app.models import DocumentVersion
from app.schemas import VersionCreate, VersionDetail, VersionOut
from app.services import files as fs
from app.services import ydoc

router = APIRouter(prefix="/api/projects/{project_id}", tags=["versions"])


def _out(v: DocumentVersion, cls=VersionOut):
    o = cls.model_validate(v)
    o.size = len(v.content.encode()) if v.content else 0
    return o


async def _version(db, project_id: uuid.UUID, version_id: uuid.UUID) -> DocumentVersion:
    v = await db.get(DocumentVersion, version_id)
    if v is None or v.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    return v


@router.get("/versions", response_model=list[VersionOut])
async def list_versions(access: ProjectViewer, db: DB, file_id: uuid.UUID | None = None, deleted: bool = False,
                        limit: int = 200):
    q = select(DocumentVersion).where(DocumentVersion.project_id == access.project.id)
    if file_id:
        q = q.where(DocumentVersion.file_id == file_id)
    if deleted:
        q = q.where(DocumentVersion.kind == "delete")
    rows = (await db.execute(q.order_by(DocumentVersion.created_at.desc()).limit(min(limit, 1000)))).scalars().all()
    return [_out(v) for v in rows]


@router.get("/versions/{version_id}", response_model=VersionDetail)
async def get_version(version_id: uuid.UUID, access: ProjectViewer, db: DB):
    return _out(await _version(db, access.project.id, version_id), VersionDetail)


@router.get("/versions/{version_id}/diff")
async def diff_version(version_id: uuid.UUID, access: ProjectViewer, db: DB, against: str = "current"):
    """Unified diff between a version and the current file (or another version id)."""
    v = await _version(db, access.project.id, version_id)
    if against == "current":
        if v.file_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "File no longer exists")
        f = await fs.get_file(db, access.project.id, v.file_id)
        other_text, other_label = await ydoc.materialize_text(db, f), "current"
    else:
        o = await _version(db, access.project.id, uuid.UUID(against))
        other_text, other_label = o.content, f"version {o.created_at.isoformat()}"
    diff = difflib.unified_diff(v.content.splitlines(keepends=True), other_text.splitlines(keepends=True),
                                fromfile=f"{v.path} @ {v.created_at.isoformat()}", tofile=f"{v.path} ({other_label})")
    return {"diff": "".join(diff)}


@router.post("/files/{file_id}/versions", response_model=VersionOut, status_code=201)
async def create_version(file_id: uuid.UUID, body: VersionCreate, access: ProjectEditor, db: DB):
    from app.collab.rooms import manager

    f = await fs.get_file(db, access.project.id, file_id)
    if not f.is_text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only text files have versions")
    room = manager.rooms.get(file_id)
    if room:
        await room._persist_pending()
    text = await ydoc.materialize_text(db, f)
    v = DocumentVersion(project_id=access.project.id, file_id=f.id, path=await fs.file_path(db, f), content=text,
                        sha256=hashlib.sha256(text.encode()).hexdigest(), kind="manual", label=body.label,
                        created_by=access.user.id, author_ids=[str(access.user.id)])
    db.add(v)
    await db.commit()
    return _out(v)


@router.post("/versions/{version_id}/restore")
async def restore_version(version_id: uuid.UUID, access: ProjectEditor, db: DB):
    """Restore a version. The current text is snapshotted first; the restore itself is a CRDT edit,
    so collaborators see it live and nothing is silently overwritten."""
    v = await _version(db, access.project.id, version_id)
    p = access.project
    f = await db.get(fs.ProjectFile, v.file_id) if v.file_id else None
    if f is not None:
        current = await ydoc.materialize_text(db, f)
        db.add(DocumentVersion(project_id=p.id, file_id=f.id, path=await fs.file_path(db, f), content=current,
                               sha256=hashlib.sha256(current.encode()).hexdigest(), kind="restore",
                               label=f"Before restoring version from {v.created_at:%Y-%m-%d %H:%M}",
                               created_by=access.user.id, author_ids=[str(access.user.id)]))
        update = await ydoc.set_text(db, f, v.content, access.user.id)
        if update:
            db.info.setdefault("pending_doc_updates", []).append((f.id, update))
        file_id = f.id
    else:
        # Deleted file: recreate it at its old path (or a non-conflicting one)
        path = v.path
        if await fs.find_by_path(db, p.id, path):
            stem, dot, ext = path.rpartition(".")
            path = f"{stem} (restored).{ext}" if dot else f"{path} (restored)"
        nf = await fs.put_path(db, p, path, v.content.encode(), access.user.id)
        v.file_id = nf.id
        file_id = nf.id
    await db.commit()
    await fs.after_commit(db)
    from app.redis import publish_project_event

    await publish_project_event(p.id, "files.changed", {})
    return {"file_id": str(file_id)}


@router.get("/versions-summary")
async def versions_summary(access: ProjectViewer, db: DB):
    rows = (await db.execute(
        select(DocumentVersion.file_id, func.count(), func.max(DocumentVersion.created_at))
        .where(DocumentVersion.project_id == access.project.id).group_by(DocumentVersion.file_id)
    )).all()
    return [{"file_id": str(r[0]) if r[0] else None, "count": r[1], "latest": r[2]} for r in rows]

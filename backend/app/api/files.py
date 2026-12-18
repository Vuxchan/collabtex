from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response

from app.config import get_settings
from app.deps import DB, ProjectEditor, ProjectViewer
from app.models import FileKind, ProjectFile
from app.paths import PathError, normalize_rel_path
from app.redis import publish_project_event
from app.schemas import FileContentIn, FileContentOut, FileCreate, FileOut, FileUpdate, StatusOut
from app.services import files as fs
from app.services import ydoc

router = APIRouter(prefix="/api/projects/{project_id}/files", tags=["files"])


def _file_out(f: ProjectFile, path: str) -> FileOut:
    o = FileOut.model_validate(f)
    o.path = path
    return o


async def _tree_changed(project_id: uuid.UUID) -> None:
    await publish_project_event(project_id, "files.changed", {})


@router.get("", response_model=list[FileOut])
async def list_tree(access: ProjectViewer, db: DB):
    files = await fs.list_files(db, access.project.id)
    paths = fs.build_paths(files)
    return sorted((_file_out(f, paths[f.id]) for f in files), key=lambda o: (o.kind != FileKind.folder, o.path.lower()))


@router.post("", response_model=FileOut, status_code=201)
async def create(body: FileCreate, access: ProjectEditor, db: DB):
    p = access.project
    if body.kind == FileKind.folder:
        f = await fs.create_folder(db, p, body.parent_id, body.name, access.user.id)
    else:
        f = await fs.create_text_file(db, p, body.parent_id, body.name, body.content or "", access.user.id)
    if p.main_file_id is None and f.kind == FileKind.file and f.name.endswith(".tex"):
        p.main_file_id = f.id
    path = await fs.file_path(db, f)
    await db.commit()
    await _tree_changed(p.id)
    return _file_out(f, path)


@router.post("/upload", response_model=list[FileOut], status_code=201)
async def upload(access: ProjectEditor, db: DB, files: list[UploadFile] = File(...),
                 parent_id: uuid.UUID | None = Form(None), overwrite: bool = Form(False)):
    """Upload one or more files. ``filename`` may contain a relative path (folder drag-and-drop)."""
    p = access.project
    limit = get_settings().max_file_size
    base = ""
    if parent_id:
        parent = await fs.get_file(db, p.id, parent_id)
        if parent.kind != FileKind.folder:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Parent must be a folder")
        base = await fs.file_path(db, parent) + "/"
    created: list[ProjectFile] = []
    cache: dict = {}
    for up in files:
        data = await up.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"{up.filename} exceeds file size limit")
        try:
            rel = normalize_rel_path(base + (up.filename or "upload.bin"))
        except PathError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{up.filename}: {e}") from e
        if not overwrite and await fs.find_by_path(db, p.id, rel):
            raise HTTPException(status.HTTP_409_CONFLICT, f"'{rel}' already exists")
        await fs.check_limits(db, p.id, len(data))
        created.append(await fs.put_path(db, p, rel, data, access.user.id, cache=cache, overwrite=overwrite))
    paths = fs.build_paths(await fs.list_files(db, p.id))
    await db.commit()
    await fs.after_commit(db)
    await _tree_changed(p.id)
    return [_file_out(f, paths[f.id]) for f in created]


@router.patch("/{file_id}", response_model=FileOut)
async def rename_move(file_id: uuid.UUID, body: FileUpdate, access: ProjectEditor, db: DB):
    f = await fs.get_file(db, access.project.id, file_id)
    await fs.rename_or_move(db, f, body.name, body.move, body.parent_id)
    path = await fs.file_path(db, f)
    await db.commit()
    await _tree_changed(access.project.id)
    return _file_out(f, path)


@router.delete("/{file_id}", response_model=StatusOut)
async def delete(file_id: uuid.UUID, access: ProjectEditor, db: DB):
    f = await fs.get_file(db, access.project.id, file_id)
    await fs.delete_file(db, f, access.user.id)
    await db.commit()
    await fs.after_commit(db)
    await _tree_changed(access.project.id)
    return StatusOut()


@router.get("/{file_id}/content", response_model=FileContentOut)
async def get_content(file_id: uuid.UUID, access: ProjectViewer, db: DB):
    f = await fs.get_file(db, access.project.id, file_id)
    if not f.is_text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Binary file; use /download")
    text = await ydoc.materialize_text(db, f)
    await db.commit()
    return FileContentOut(id=f.id, content=text)


@router.put("/{file_id}/content", response_model=StatusOut)
async def put_content(file_id: uuid.UUID, body: FileContentIn, access: ProjectEditor, db: DB):
    """Replace text content. Applied as a CRDT diff, so concurrent live edits are merged, not overwritten."""
    f = await fs.get_file(db, access.project.id, file_id)
    if not f.is_text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Not a text file")
    new_size = len(body.content.encode())
    await fs.check_limits(db, access.project.id, max(0, new_size - f.size), 0)
    update = await ydoc.set_text(db, f, body.content, access.user.id)
    if update:
        db.info.setdefault("pending_doc_updates", []).append((f.id, update))
    await db.commit()
    await fs.after_commit(db)
    return StatusOut()


@router.get("/{file_id}/download")
async def download(file_id: uuid.UUID, access: ProjectViewer, db: DB, inline: bool = False):
    f = await fs.get_file(db, access.project.id, file_id)
    if f.kind != FileKind.file:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Not a file")
    try:
        data = await fs.read_bytes(db, f)
    except FileNotFoundError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File data missing") from e
    mime = f.mime_type or "application/octet-stream"
    # Never render user-uploaded HTML/SVG inline from our origin (stored XSS)
    safe_inline = inline and mime in {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp"}
    disp = "inline" if safe_inline else "attachment"
    return Response(data, media_type=mime if safe_inline or f.is_text is False else "text/plain; charset=utf-8",
                    headers={"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(f.name)}",
                             "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; sandbox"})

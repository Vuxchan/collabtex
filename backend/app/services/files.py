"""Project file tree operations."""
from __future__ import annotations

import hashlib
import mimetypes
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import DocumentVersion, FileKind, Project, ProjectFile
from app.paths import PathError, is_text_filename, looks_like_text, normalize_rel_path, validate_name
from app.redis import get_redis
from app.services import ydoc
from app.storage import get_storage

REST_ORIGIN = b"rest-api-origin!"  # 16 bytes; marks updates not coming from a room


def bad_request(msg: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, msg)


async def list_files(db: AsyncSession, project_id: uuid.UUID) -> list[ProjectFile]:
    return list(
        (await db.execute(select(ProjectFile).where(ProjectFile.project_id == project_id))).scalars().all()
    )


def build_paths(files: list[ProjectFile]) -> dict[uuid.UUID, str]:
    by_id = {f.id: f for f in files}
    cache: dict[uuid.UUID, str] = {}

    def path_of(f: ProjectFile, depth: int = 0) -> str:
        if f.id in cache:
            return cache[f.id]
        if depth > 64:
            raise RuntimeError("cycle in file tree")
        parent = by_id.get(f.parent_id) if f.parent_id else None
        p = f.name if parent is None else f"{path_of(parent, depth + 1)}/{f.name}"
        cache[f.id] = p
        return p

    for f in files:
        path_of(f)
    return cache


async def file_path(db: AsyncSession, f: ProjectFile) -> str:
    parts = [f.name]
    cur = f
    while cur.parent_id:
        cur = await db.get(ProjectFile, cur.parent_id)
        if cur is None:
            break
        parts.append(cur.name)
    return "/".join(reversed(parts))


async def get_file(db: AsyncSession, project_id: uuid.UUID, file_id: uuid.UUID) -> ProjectFile:
    f = await db.get(ProjectFile, file_id)
    if f is None or f.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    return f


async def project_usage(db: AsyncSession, project_id: uuid.UUID) -> tuple[int, int]:
    row = (
        await db.execute(
            select(func.coalesce(func.sum(ProjectFile.size), 0), func.count(ProjectFile.id)).where(
                ProjectFile.project_id == project_id
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def check_limits(db: AsyncSession, project_id: uuid.UUID, add_bytes: int, add_files: int = 1) -> None:
    s = get_settings()
    if add_bytes > s.max_file_size:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File exceeds {s.max_file_size_mb} MB limit")
    size, count = await project_usage(db, project_id)
    if size + add_bytes > s.max_project_size:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"Project exceeds {s.max_project_size_mb} MB limit")
    if count + add_files > s.max_files_per_project:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Too many files in project")


async def _check_parent(db: AsyncSession, project_id: uuid.UUID, parent_id: uuid.UUID | None) -> None:
    if parent_id is None:
        return
    parent = await db.get(ProjectFile, parent_id)
    if parent is None or parent.project_id != project_id or parent.kind != FileKind.folder:
        raise bad_request("Parent folder not found")


async def _check_unique(db: AsyncSession, project_id: uuid.UUID, parent_id: uuid.UUID | None, name: str,
                        exclude: uuid.UUID | None = None) -> None:
    q = select(ProjectFile.id).where(
        ProjectFile.project_id == project_id,
        ProjectFile.parent_id.is_(None) if parent_id is None else ProjectFile.parent_id == parent_id,
        ProjectFile.name == name,
    )
    existing = (await db.execute(q)).scalar_one_or_none()
    if existing is not None and existing != exclude:
        raise HTTPException(status.HTTP_409_CONFLICT, f"'{name}' already exists in this folder")


def _validated(name: str) -> str:
    try:
        return validate_name(name)
    except PathError as e:
        raise bad_request(str(e)) from e


async def create_folder(db: AsyncSession, project: Project, parent_id: uuid.UUID | None, name: str,
                        user_id: uuid.UUID | None) -> ProjectFile:
    name = _validated(name)
    await _check_parent(db, project.id, parent_id)
    await _check_unique(db, project.id, parent_id, name)
    f = ProjectFile(project_id=project.id, parent_id=parent_id, name=name, kind=FileKind.folder, created_by=user_id)
    db.add(f)
    await db.flush()
    return f


async def create_text_file(db: AsyncSession, project: Project, parent_id: uuid.UUID | None, name: str,
                           content: str, user_id: uuid.UUID | None, check: bool = True) -> ProjectFile:
    name = _validated(name)
    content = ydoc.normalize_newlines(content)
    data_len = len(content.encode("utf-8"))
    await _check_parent(db, project.id, parent_id)
    await _check_unique(db, project.id, parent_id, name)
    if check:
        await check_limits(db, project.id, data_len)
    f = ProjectFile(
        project_id=project.id, parent_id=parent_id, name=name, kind=FileKind.file, is_text=True,
        content=content, yjs_state=ydoc.new_doc_state(content), size=data_len,
        mime_type=mimetypes.guess_type(name)[0] or "text/plain", created_by=user_id,
    )
    db.add(f)
    await db.flush()
    return f


async def create_binary_file(db: AsyncSession, project: Project, parent_id: uuid.UUID | None, name: str,
                             data: bytes, user_id: uuid.UUID | None, check: bool = True) -> ProjectFile:
    name = _validated(name)
    await _check_parent(db, project.id, parent_id)
    await _check_unique(db, project.id, parent_id, name)
    if check:
        await check_limits(db, project.id, len(data))
    key = f"projects/{project.id}/blobs/{uuid.uuid4()}"
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    await get_storage().aput_bytes(key, data, mime)
    f = ProjectFile(
        project_id=project.id, parent_id=parent_id, name=name, kind=FileKind.file, is_text=False,
        storage_key=key, size=len(data), mime_type=mime, sha256=hashlib.sha256(data).hexdigest(), created_by=user_id,
    )
    db.add(f)
    await db.flush()
    return f


async def create_from_bytes(db: AsyncSession, project: Project, parent_id: uuid.UUID | None, name: str,
                            data: bytes, user_id: uuid.UUID | None, check: bool = True) -> ProjectFile:
    if (is_text_filename(name) or not mimetypes.guess_type(name)[0]) and looks_like_text(data):
        return await create_text_file(db, project, parent_id, name, data.decode("utf-8"), user_id, check)
    return await create_binary_file(db, project, parent_id, name, data, user_id, check)


async def ensure_folder_path(db: AsyncSession, project: Project, folder_path: str, user_id: uuid.UUID | None,
                             cache: dict[str, uuid.UUID | None] | None = None) -> uuid.UUID | None:
    if not folder_path:
        return None
    cache = cache if cache is not None else {}
    if folder_path in cache:
        return cache[folder_path]
    parent_path, _, name = folder_path.rpartition("/")
    parent_id = await ensure_folder_path(db, project, parent_path, user_id, cache)
    existing = (
        await db.execute(
            select(ProjectFile).where(
                ProjectFile.project_id == project.id,
                ProjectFile.parent_id.is_(None) if parent_id is None else ProjectFile.parent_id == parent_id,
                ProjectFile.name == name,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.kind != FileKind.folder:
            raise HTTPException(status.HTTP_409_CONFLICT, f"'{folder_path}' is a file, not a folder")
        fid = existing.id
    else:
        fid = (await create_folder(db, project, parent_id, name, user_id)).id
    cache[folder_path] = fid
    return fid


async def put_path(db: AsyncSession, project: Project, path: str, data: bytes, user_id: uuid.UUID | None,
                   cache: dict | None = None, check: bool = True, overwrite: bool = False) -> ProjectFile:
    """Create (or overwrite) a file at a relative path, creating folders as needed."""
    try:
        path = normalize_rel_path(path)
    except PathError as e:
        raise bad_request(f"{path}: {e}") from e
    folder, _, name = path.rpartition("/")
    parent_id = await ensure_folder_path(db, project, folder, user_id, cache)
    if overwrite:
        existing = (
            await db.execute(
                select(ProjectFile).where(
                    ProjectFile.project_id == project.id,
                    ProjectFile.parent_id.is_(None) if parent_id is None else ProjectFile.parent_id == parent_id,
                    ProjectFile.name == name,
                )
            )
        ).scalar_one_or_none()
        if existing is not None and existing.kind == FileKind.file:
            if existing.is_text and looks_like_text(data):
                update = await ydoc.set_text(db, existing, data.decode("utf-8"), user_id)
                if update:
                    db.info.setdefault("pending_doc_updates", []).append((existing.id, update))
                return existing
            await delete_file(db, existing, user_id)
    return await create_from_bytes(db, project, parent_id, name, data, user_id, check)


async def is_descendant(db: AsyncSession, candidate_id: uuid.UUID | None, ancestor_id: uuid.UUID) -> bool:
    cur = candidate_id
    depth = 0
    while cur is not None and depth < 100:
        if cur == ancestor_id:
            return True
        node = await db.get(ProjectFile, cur)
        cur = node.parent_id if node else None
        depth += 1
    return False


async def rename_or_move(db: AsyncSession, f: ProjectFile, name: str | None, move: bool,
                         parent_id: uuid.UUID | None) -> ProjectFile:
    new_name = _validated(name) if name is not None else f.name
    new_parent = parent_id if move else f.parent_id
    if move:
        await _check_parent(db, f.project_id, new_parent)
        if f.kind == FileKind.folder and await is_descendant(db, new_parent, f.id):
            raise bad_request("Cannot move a folder into itself")
    await _check_unique(db, f.project_id, new_parent, new_name, exclude=f.id)
    f.name = new_name
    f.parent_id = new_parent
    await db.flush()
    return f


async def _subtree(db: AsyncSession, f: ProjectFile) -> list[ProjectFile]:
    files = await list_files(db, f.project_id)
    children: dict[uuid.UUID | None, list[ProjectFile]] = {}
    for x in files:
        children.setdefault(x.parent_id, []).append(x)
    out: list[ProjectFile] = []
    stack = [f]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(children.get(cur.id, []))
    return out


async def delete_file(db: AsyncSession, f: ProjectFile, user_id: uuid.UUID | None) -> list[str]:
    """Delete a file/folder. Text files are snapshotted first so they can be recovered."""
    nodes = await _subtree(db, f)
    paths = build_paths(await list_files(db, f.project_id))
    blob_keys: list[str] = []
    for node in nodes:
        if node.kind == FileKind.file and node.is_text:
            text = await ydoc.materialize_text(db, node)
            db.add(DocumentVersion(
                project_id=node.project_id, file_id=None, path=paths.get(node.id, node.name), content=text,
                sha256=hashlib.sha256(text.encode()).hexdigest(), kind="delete", label="Before deletion",
                created_by=user_id, author_ids=[str(user_id)] if user_id else [],
            ))
        if node.storage_key:
            blob_keys.append(node.storage_key)
    project = await db.get(Project, f.project_id)
    if project and project.main_file_id in {n.id for n in nodes}:
        project.main_file_id = None
    await db.delete(f)
    await db.flush()
    db.info.setdefault("pending_blob_deletes", []).extend(blob_keys)
    return blob_keys


async def after_commit(db: AsyncSession) -> None:
    """Side effects that must only happen after a successful commit."""
    for key in db.info.pop("pending_blob_deletes", []):
        try:
            await get_storage().adelete(key)
        except Exception:  # noqa: BLE001 - orphan blobs are harmless, log-only
            pass
    for file_id, update in db.info.pop("pending_doc_updates", []):
        await get_redis().publish(ydoc.doc_channel(file_id), REST_ORIGIN + update)


async def read_bytes(db: AsyncSession, f: ProjectFile) -> bytes:
    if f.is_text:
        return (await ydoc.materialize_text(db, f)).encode("utf-8")
    if not f.storage_key:
        return b""
    return await get_storage().aget_bytes(f.storage_key)


@dataclass
class TreeEntry:
    path: str
    file: ProjectFile


async def iter_project_files(db: AsyncSession, project_id: uuid.UUID) -> AsyncIterator[tuple[str, bytes]]:
    files = await list_files(db, project_id)
    paths = build_paths(files)
    for f in sorted(files, key=lambda x: paths[x.id]):
        if f.kind == FileKind.file:
            yield paths[f.id], await read_bytes(db, f)


async def find_by_path(db: AsyncSession, project_id: uuid.UUID, path: str) -> ProjectFile | None:
    files = await list_files(db, project_id)
    paths = build_paths(files)
    for f in files:
        if paths[f.id] == path:
            return f
    return None


async def detect_main_file(db: AsyncSession, project: Project) -> ProjectFile | None:
    files = await list_files(db, project.id)
    paths = build_paths(files)
    tex = [f for f in files if f.kind == FileKind.file and f.is_text and f.name.lower().endswith(".tex")]
    if not tex:
        return None
    for f in tex:
        if paths[f.id] == "main.tex":
            return f
    roots = [f for f in tex if "\\documentclass" in (f.content or "")]
    roots.sort(key=lambda f: (paths[f.id].count("/"), paths[f.id]))
    return roots[0] if roots else sorted(tex, key=lambda f: paths[f.id])[0]

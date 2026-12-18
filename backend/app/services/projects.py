from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Compiler, FileKind, Project, ProjectFile, ProjectMember, User, WorkspaceMember
from app.services import files as fs
from app.services import ydoc
from app.storage import get_storage


async def populate_from_entries(db: AsyncSession, project: Project, entries: list[tuple[str, bytes]],
                                user_id: uuid.UUID | None, main_hint: str | None = None) -> None:
    from fastapi import HTTPException

    from app.config import get_settings

    s = get_settings()
    used, count = await fs.project_usage(db, project.id)
    if used + sum(len(d) for _, d in entries) > s.max_project_size:
        raise HTTPException(413, f"Project exceeds {s.max_project_size_mb} MB limit")
    if count + len(entries) > s.max_files_per_project:
        raise HTTPException(413, "Too many files")
    cache: dict = {}
    for path, data in entries:
        await fs.put_path(db, project, path, data, user_id, cache=cache, check=False)
    main = await fs.find_by_path(db, project.id, main_hint) if main_hint else None
    if main is None:
        main = await fs.detect_main_file(db, project)
    project.main_file_id = main.id if main else None
    await db.flush()


async def duplicate_project(db: AsyncSession, src: Project, name: str, user_id: uuid.UUID) -> Project:
    dst = Project(workspace_id=src.workspace_id, name=name, description=src.description, compiler=src.compiler,
                  bib_tool=src.bib_tool, auto_compile=src.auto_compile, settings=dict(src.settings or {}),
                  created_by=user_id)
    db.add(dst)
    await db.flush()
    files = await fs.list_files(db, src.id)
    id_map: dict[uuid.UUID, uuid.UUID] = {}
    # Parents first (sort by depth)
    paths = fs.build_paths(files)
    storage = get_storage()
    for f in sorted(files, key=lambda x: paths[x.id].count("/")):
        new = ProjectFile(project_id=dst.id, parent_id=id_map.get(f.parent_id) if f.parent_id else None,
                          name=f.name, kind=f.kind, is_text=f.is_text, size=f.size, mime_type=f.mime_type,
                          sha256=f.sha256, created_by=user_id)
        if f.kind == FileKind.file and f.is_text:
            text = await ydoc.materialize_text(db, f)
            new.content = text
            new.yjs_state = ydoc.new_doc_state(text)
            new.size = len(text.encode())
        elif f.kind == FileKind.file and f.storage_key:
            key = f"projects/{dst.id}/blobs/{uuid.uuid4()}"
            data = await storage.aget_bytes(f.storage_key)
            await storage.aput_bytes(key, data, f.mime_type or "application/octet-stream")
            new.storage_key = key
        db.add(new)
        await db.flush()
        id_map[f.id] = new.id
    if src.main_file_id:
        dst.main_file_id = id_map.get(src.main_file_id)
    await db.flush()
    return dst


async def delete_project_data(db: AsyncSession, project: Project) -> None:
    """Delete a project row and schedule its blobs/artifacts for removal after commit."""
    db.info.setdefault("pending_prefix_deletes", []).extend(
        [f"projects/{project.id}/", f"compiles/{project.id}/"]
    )
    await db.delete(project)
    await db.flush()


async def after_commit(db: AsyncSession) -> None:
    storage = get_storage()
    for prefix in db.info.pop("pending_prefix_deletes", []):
        try:
            await storage.adelete_prefix(prefix)
        except Exception:  # noqa: BLE001
            pass
    await fs.after_commit(db)


async def project_users(db: AsyncSession, project: Project) -> list[User]:
    ws_users = select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == project.workspace_id)
    pm_users = select(ProjectMember.user_id).where(ProjectMember.project_id == project.id)
    return list((await db.execute(select(User).where(User.id.in_(ws_users) | User.id.in_(pm_users)))).scalars().all())


def compiler_for(template_compiler: str | None) -> Compiler:
    try:
        return Compiler(template_compiler or "pdflatex")
    except ValueError:
        return Compiler.pdflatex

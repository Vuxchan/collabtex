from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import func, select

from app.deps import (
    DB,
    CurrentUser,
    ProjectAdmin,
    ProjectEditor,
    ProjectViewer,
    project_role,
    require_workspace_role,
)
from app.paths import content_disposition
from app.models import ROLE_RANK, Project, ProjectMember, Role, User, WorkspaceMember
from app.redis import publish_project_event
from app.schemas import (
    MemberOut,
    ProjectIn,
    ProjectMemberIn,
    ProjectOut,
    ProjectUpdate,
    PublicUser,
    StatusOut,
    TemplateOut,
)
from app.services import files as fs
from app.services import projects as svc
from app.services.archive import ArchiveError, build_zip, read_zip
from app.services.templates import get_template, list_templates

router = APIRouter(prefix="/api/projects", tags=["projects"])
templates_router = APIRouter(prefix="/api/templates", tags=["projects"])


def _out(p: Project, role: Role | None) -> ProjectOut:
    o = ProjectOut.model_validate(p)
    o.role = role
    return o


@templates_router.get("", response_model=list[TemplateOut])
async def templates():
    return [TemplateOut(id=t.id, name=t.name, description=t.description, compiler=t.compiler) for t in list_templates()]


@router.get("", response_model=list[ProjectOut])
async def list_projects(user: CurrentUser, db: DB, workspace_id: uuid.UUID | None = None, archived: bool = False):
    ws_ids = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
    pm_ids = select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)
    q = select(Project).where(Project.workspace_id.in_(ws_ids) | Project.id.in_(pm_ids))
    if workspace_id:
        q = q.where(Project.workspace_id == workspace_id)
    q = q.where(Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None))
    projects = (await db.execute(q.order_by(Project.updated_at.desc()))).scalars().all()
    return [_out(p, await project_role(db, p, user.id)) for p in projects]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectIn, user: CurrentUser, db: DB):
    await require_workspace_role(db, body.workspace_id, user, Role.editor)
    tpl = get_template(body.template or "blank")
    if body.template and tpl is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown template")
    project = Project(workspace_id=body.workspace_id, name=body.name.strip(), description=body.description,
                      compiler=body.compiler or svc.compiler_for(tpl.compiler if tpl else None), created_by=user.id)
    db.add(project)
    await db.flush()
    if tpl:
        await svc.populate_from_entries(db, project, tpl.files(), user.id, main_hint=tpl.main)
    await db.commit()
    return _out(project, await project_role(db, project, user.id))


@router.post("/import-zip", response_model=ProjectOut, status_code=201)
async def import_zip(user: CurrentUser, db: DB, workspace_id: uuid.UUID = Form(...), name: str = Form(""),
                     file: UploadFile = File(...)):
    await require_workspace_role(db, workspace_id, user, Role.editor)
    from app.config import get_settings

    limit = get_settings().max_project_size
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Archive too large")
    try:
        entries = read_zip(data)
    except ArchiveError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    if not entries:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Archive is empty")
    pname = name.strip() or (file.filename or "Imported project").removesuffix(".zip")[:200]
    project = Project(workspace_id=workspace_id, name=pname, created_by=user.id)
    db.add(project)
    await db.flush()
    await svc.populate_from_entries(db, project, entries, user.id)
    main = await db.get(fs.ProjectFile, project.main_file_id) if project.main_file_id else None
    if main and main.content and ("fontspec" in main.content or "polyglossia" in main.content):
        from app.models import Compiler

        project.compiler = Compiler.xelatex
    await db.commit()
    return _out(project, await project_role(db, project, user.id))


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(access: ProjectViewer):
    return _out(access.project, access.role)


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(body: ProjectUpdate, access: ProjectEditor, db: DB):
    p = access.project
    data = body.model_dump(exclude_unset=True)
    if "main_file_id" in data and data["main_file_id"] is not None:
        f = await fs.get_file(db, p.id, data["main_file_id"])
        if not f.is_text:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Main document must be a text file")
    for k, v in data.items():
        setattr(p, k, v)
    p.updated_at = datetime.now(UTC)
    await db.commit()
    await publish_project_event(p.id, "project.updated", {"id": str(p.id)})
    return _out(p, access.role)


@router.post("/{project_id}/duplicate", response_model=ProjectOut, status_code=201)
async def duplicate(access: ProjectViewer, user: CurrentUser, db: DB, name: str | None = None):
    await require_workspace_role(db, access.project.workspace_id, user, Role.editor)
    dst = await svc.duplicate_project(db, access.project, name or f"{access.project.name} (copy)", user.id)
    await db.commit()
    return _out(dst, await project_role(db, dst, user.id))


@router.post("/{project_id}/archive", response_model=ProjectOut)
async def archive(access: ProjectAdmin, db: DB):
    access.project.archived_at = datetime.now(UTC)
    await db.commit()
    return _out(access.project, access.role)


@router.post("/{project_id}/unarchive", response_model=ProjectOut)
async def unarchive(access: ProjectAdmin, db: DB):
    access.project.archived_at = None
    await db.commit()
    return _out(access.project, access.role)


@router.delete("/{project_id}", response_model=StatusOut)
async def delete_project(access: ProjectAdmin, db: DB):
    await svc.delete_project_data(db, access.project)
    await db.commit()
    await svc.after_commit(db)
    return StatusOut()


@router.get("/{project_id}/export.zip")
async def export_zip(access: ProjectViewer, db: DB):
    entries = [e async for e in fs.iter_project_files(db, access.project.id)]
    data = build_zip(entries)
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in access.project.name).strip() or "project"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": content_disposition("attachment", f"{safe}.zip")})


# --- Project members (explicit grants) ------------------------------------------------
@router.get("/{project_id}/members", response_model=list[MemberOut])
async def project_members(access: ProjectViewer, db: DB):
    p = access.project
    out: dict[uuid.UUID, MemberOut] = {}
    rows = (await db.execute(select(WorkspaceMember, User).join(User, User.id == WorkspaceMember.user_id)
                             .where(WorkspaceMember.workspace_id == p.workspace_id))).all()
    for m, u in rows:
        out[u.id] = MemberOut(user=PublicUser.model_validate(u), role=m.role, created_at=m.created_at)
    rows = (await db.execute(select(ProjectMember, User).join(User, User.id == ProjectMember.user_id)
                             .where(ProjectMember.project_id == p.id))).all()
    for m, u in rows:
        if u.id not in out or ROLE_RANK[m.role] > ROLE_RANK[out[u.id].role]:
            out[u.id] = MemberOut(user=PublicUser.model_validate(u), role=m.role, created_at=m.created_at)
    return list(out.values())


@router.post("/{project_id}/members", response_model=StatusOut)
async def add_project_member(body: ProjectMemberIn, access: ProjectAdmin, db: DB):
    if body.role == Role.owner or ROLE_RANK[body.role] > ROLE_RANK[access.role]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cannot grant this role")
    u = (await db.execute(select(User).where(func.lower(User.email) == body.email.lower()))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No user with this email; send an invitation link instead")
    pm = await db.get(ProjectMember, (access.project.id, u.id))
    if pm:
        pm.role = body.role
    else:
        db.add(ProjectMember(project_id=access.project.id, user_id=u.id, role=body.role))
    from app.services.notifications import flush_user_events, notify

    await notify(db, u.id, "project_shared", access.project.id,
                 {"project": access.project.name, "by": access.user.name, "role": body.role.value})
    await db.commit()
    await flush_user_events(db)
    return StatusOut()


@router.delete("/{project_id}/members/{user_id}", response_model=StatusOut)
async def remove_project_member(user_id: uuid.UUID, access: ProjectAdmin, db: DB):
    pm = await db.get(ProjectMember, (access.project.id, user_id))
    if pm is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not a project member")
    await db.delete(pm)
    await db.commit()
    return StatusOut()

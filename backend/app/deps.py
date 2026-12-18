"""Request dependencies: authentication and workspace/project authorization."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models import ROLE_RANK, AuthSession, Project, ProjectMember, Role, User, WorkspaceMember
from app.security import ACCESS_COOKIE, decode_access_token

DB = Annotated[AsyncSession, Depends(get_db)]


def extract_token(request_headers, cookies) -> str | None:
    auth = request_headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return cookies.get(ACCESS_COOKIE)


async def user_from_token(db: AsyncSession, token: str | None) -> User | None:
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload:
        return None
    try:
        user_id = uuid.UUID(payload["sub"])
        session_id = uuid.UUID(payload["sid"])
    except (KeyError, ValueError):
        return None
    sess = await db.get(AuthSession, session_id)
    if sess is None or sess.revoked_at is not None or sess.user_id != user_id:
        return None
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


async def get_current_user(request: Request, db: DB) -> User:
    token = extract_token(request.headers, request.cookies)
    user = await user_from_token(db, token)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    request.state.user_id = user.id
    request.state.session_id = uuid.UUID((decode_access_token(token) or {})["sid"])
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def role_at_least(role: Role | None, minimum: Role) -> bool:
    return role is not None and ROLE_RANK[role] >= ROLE_RANK[minimum]


def max_role(*roles: Role | None) -> Role | None:
    present = [r for r in roles if r is not None]
    return max(present, key=lambda r: ROLE_RANK[r]) if present else None


async def workspace_role(db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> Role | None:
    m = await db.get(WorkspaceMember, (workspace_id, user_id))
    return m.role if m else None


async def require_workspace_role(db: AsyncSession, workspace_id: uuid.UUID, user: User, minimum: Role) -> Role:
    role = await workspace_role(db, workspace_id, user.id)
    if role is None:
        # Do not reveal existence of workspaces the user is not part of
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    if not role_at_least(role, minimum):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient workspace permissions")
    return role


@dataclass
class ProjectAccess:
    project: Project
    role: Role
    user: User

    @property
    def can_edit(self) -> bool:
        return role_at_least(self.role, Role.editor)

    @property
    def can_admin(self) -> bool:
        return role_at_least(self.role, Role.admin)


async def project_role(db: AsyncSession, project: Project, user_id: uuid.UUID) -> Role | None:
    ws_role = await workspace_role(db, project.workspace_id, user_id)
    pm = await db.get(ProjectMember, (project.id, user_id))
    return max_role(ws_role, pm.role if pm else None)


async def load_project_access(db: AsyncSession, project_id: uuid.UUID, user: User, minimum: Role = Role.viewer) -> ProjectAccess:
    project = await db.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    role = await project_role(db, project, user.id)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if not role_at_least(role, minimum):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient project permissions")
    return ProjectAccess(project=project, role=role, user=user)


def project_access(minimum: Role):
    async def dep(project_id: uuid.UUID, user: CurrentUser, db: DB) -> ProjectAccess:
        return await load_project_access(db, project_id, user, minimum)

    return dep


ProjectViewer = Annotated[ProjectAccess, Depends(project_access(Role.viewer))]
ProjectEditor = Annotated[ProjectAccess, Depends(project_access(Role.editor))]
ProjectAdmin = Annotated[ProjectAccess, Depends(project_access(Role.admin))]


async def accessible_project_ids_query(user_id: uuid.UUID):
    ws_ids = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user_id)
    pm_ids = select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
    return select(Project).where((Project.workspace_id.in_(ws_ids)) | (Project.id.in_(pm_ids)))

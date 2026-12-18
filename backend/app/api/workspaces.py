from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from app.config import get_settings
from app.deps import DB, CurrentUser, load_project_access, require_workspace_role, role_at_least
from app.models import (
    ROLE_RANK,
    Invitation,
    Project,
    ProjectMember,
    Role,
    User,
    Workspace,
    WorkspaceMember,
)
from app.redis import rate_limit_hit
from app.schemas import (
    InvitationCreated,
    InvitationIn,
    InvitationOut,
    InvitationPreview,
    MemberOut,
    MemberRoleIn,
    PublicUser,
    StatusOut,
    WorkspaceIn,
    WorkspaceOut,
)
from app.security import hash_token, new_opaque_token
from app.services.notifications import notify

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])
inv_router = APIRouter(prefix="/api/invitations", tags=["invitations"])


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(user: CurrentUser, db: DB):
    counts = (
        select(WorkspaceMember.workspace_id, func.count().label("n")).group_by(WorkspaceMember.workspace_id).subquery()
    )
    rows = (
        await db.execute(
            select(Workspace, WorkspaceMember.role, counts.c.n)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .join(counts, counts.c.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user.id)
            .order_by(Workspace.created_at)
        )
    ).all()
    return [WorkspaceOut(id=w.id, name=w.name, created_at=w.created_at, role=r, member_count=n) for w, r, n in rows]


@router.post("", response_model=WorkspaceOut, status_code=201)
async def create_workspace(body: WorkspaceIn, user: CurrentUser, db: DB):
    ws = Workspace(name=body.name.strip(), created_by=user.id)
    db.add(ws)
    await db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=Role.owner))
    await db.commit()
    return WorkspaceOut(id=ws.id, name=ws.name, created_at=ws.created_at, role=Role.owner, member_count=1)


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(workspace_id: uuid.UUID, user: CurrentUser, db: DB):
    role = await require_workspace_role(db, workspace_id, user, Role.viewer)
    ws = await db.get(Workspace, workspace_id)
    n = (await db.execute(select(func.count()).where(WorkspaceMember.workspace_id == workspace_id))).scalar_one()
    return WorkspaceOut(id=ws.id, name=ws.name, created_at=ws.created_at, role=role, member_count=n)


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
async def rename_workspace(workspace_id: uuid.UUID, body: WorkspaceIn, user: CurrentUser, db: DB):
    role = await require_workspace_role(db, workspace_id, user, Role.admin)
    ws = await db.get(Workspace, workspace_id)
    ws.name = body.name.strip()
    await db.commit()
    return WorkspaceOut(id=ws.id, name=ws.name, created_at=ws.created_at, role=role)


@router.delete("/{workspace_id}", response_model=StatusOut)
async def delete_workspace(workspace_id: uuid.UUID, user: CurrentUser, db: DB):
    await require_workspace_role(db, workspace_id, user, Role.owner)
    from app.services.projects import delete_project_data

    projects = (await db.execute(select(Project).where(Project.workspace_id == workspace_id))).scalars().all()
    for p in projects:
        await delete_project_data(db, p)
    await db.delete(await db.get(Workspace, workspace_id))
    await db.commit()
    return StatusOut()


@router.get("/{workspace_id}/members", response_model=list[MemberOut])
async def list_members(workspace_id: uuid.UUID, user: CurrentUser, db: DB):
    await require_workspace_role(db, workspace_id, user, Role.viewer)
    rows = (
        await db.execute(
            select(WorkspaceMember, User).join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == workspace_id).order_by(WorkspaceMember.created_at)
        )
    ).all()
    return [MemberOut(user=PublicUser.model_validate(u), role=m.role, created_at=m.created_at) for m, u in rows]


async def _owner_count(db, workspace_id: uuid.UUID) -> int:
    return (
        await db.execute(
            select(func.count()).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == Role.owner)
        )
    ).scalar_one()


@router.patch("/{workspace_id}/members/{user_id}", response_model=StatusOut)
async def change_member_role(workspace_id: uuid.UUID, user_id: uuid.UUID, body: MemberRoleIn, user: CurrentUser, db: DB):
    my_role = await require_workspace_role(db, workspace_id, user, Role.admin)
    member = await db.get(WorkspaceMember, (workspace_id, user_id))
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    # Admins cannot grant/alter owner-level membership; only owners can
    if my_role != Role.owner and (body.role == Role.owner or member.role == Role.owner):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can manage owners")
    if member.role == Role.owner and body.role != Role.owner and await _owner_count(db, workspace_id) <= 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A workspace must keep at least one owner")
    member.role = body.role
    await db.commit()
    return StatusOut()


@router.delete("/{workspace_id}/members/{user_id}", response_model=StatusOut)
async def remove_member(workspace_id: uuid.UUID, user_id: uuid.UUID, user: CurrentUser, db: DB):
    if user_id == user.id:
        await require_workspace_role(db, workspace_id, user, Role.viewer)  # leaving
    else:
        my_role = await require_workspace_role(db, workspace_id, user, Role.admin)
    member = await db.get(WorkspaceMember, (workspace_id, user_id))
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    if user_id != user.id and member.role == Role.owner and my_role != Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can remove owners")
    if member.role == Role.owner and await _owner_count(db, workspace_id) <= 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A workspace must keep at least one owner")
    await db.delete(member)
    await db.commit()
    return StatusOut()


# --- Invitations -----------------------------------------------------------------------
@router.post("/{workspace_id}/invitations", response_model=InvitationCreated, status_code=201)
async def create_invitation(workspace_id: uuid.UUID, body: InvitationIn, user: CurrentUser, db: DB):
    if body.project_id is not None:
        access = await load_project_access(db, body.project_id, user, Role.admin)
        if access.project.workspace_id != workspace_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Project is not in this workspace")
        if body.role == Role.owner:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Project invitations cannot grant owner")
        my_rank = ROLE_RANK[access.role]
    else:
        my_role = await require_workspace_role(db, workspace_id, user, Role.admin)
        my_rank = ROLE_RANK[my_role]
    if ROLE_RANK[body.role] > my_rank:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cannot grant a role higher than your own")
    ok, _ = await rate_limit_hit(f"invite:{user.id}", 60)
    if not ok:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many invitations")
    token = new_opaque_token()
    inv = Invitation(
        token_hash=hash_token(token), workspace_id=workspace_id, project_id=body.project_id, role=body.role,
        email=body.email.lower() if body.email else None, created_by=user.id,
        expires_at=datetime.now(UTC) + timedelta(hours=body.expires_in_hours), max_uses=body.max_uses,
    )
    db.add(inv)
    await db.flush()
    if inv.email:
        invitee = (await db.execute(select(User).where(func.lower(User.email) == inv.email))).scalar_one_or_none()
        if invitee:
            ws = await db.get(Workspace, workspace_id)
            await notify(db, invitee.id, "invitation", inv.project_id,
                         {"workspace": ws.name, "by": user.name, "token": token, "role": inv.role.value})
    await db.commit()
    from app.services.notifications import flush_user_events

    await flush_user_events(db)
    url = f"{get_settings().public_url.rstrip('/')}/invite/{token}"
    return InvitationCreated(**InvitationOut.model_validate(inv).model_dump(), token=token, url=url)


@router.get("/{workspace_id}/invitations", response_model=list[InvitationOut])
async def list_invitations(workspace_id: uuid.UUID, user: CurrentUser, db: DB):
    await require_workspace_role(db, workspace_id, user, Role.admin)
    rows = (
        await db.execute(select(Invitation).where(Invitation.workspace_id == workspace_id).order_by(Invitation.created_at.desc()))
    ).scalars().all()
    return rows


@router.delete("/{workspace_id}/invitations/{invitation_id}", response_model=StatusOut)
async def revoke_invitation(workspace_id: uuid.UUID, invitation_id: uuid.UUID, user: CurrentUser, db: DB):
    await require_workspace_role(db, workspace_id, user, Role.admin)
    inv = await db.get(Invitation, invitation_id)
    if inv is None or inv.workspace_id != workspace_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found")
    inv.revoked_at = datetime.now(UTC)
    await db.commit()
    return StatusOut()


def _valid(inv: Invitation | None) -> bool:
    return (
        inv is not None and inv.revoked_at is None and inv.expires_at > datetime.now(UTC) and inv.use_count < inv.max_uses
    )


@inv_router.get("/{token}", response_model=InvitationPreview)
async def preview_invitation(token: str, db: DB):
    inv = (await db.execute(select(Invitation).where(Invitation.token_hash == hash_token(token)))).scalar_one_or_none()
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found")
    ws = await db.get(Workspace, inv.workspace_id)
    project = await db.get(Project, inv.project_id) if inv.project_id else None
    inviter = await db.get(User, inv.created_by) if inv.created_by else None
    return InvitationPreview(workspace_name=ws.name, project_name=project.name if project else None, role=inv.role,
                             inviter=inviter.name if inviter else None, valid=_valid(inv))


@inv_router.post("/{token}/accept")
async def accept_invitation(token: str, user: CurrentUser, db: DB):
    inv = (
        await db.execute(select(Invitation).where(Invitation.token_hash == hash_token(token)).with_for_update())
    ).scalar_one_or_none()
    if not _valid(inv):
        raise HTTPException(status.HTTP_410_GONE, "Invitation is invalid or expired")
    if inv.email and inv.email != user.email.lower():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This invitation was issued for a different email address")
    if inv.project_id:
        pm = await db.get(ProjectMember, (inv.project_id, user.id))
        if pm is None:
            db.add(ProjectMember(project_id=inv.project_id, user_id=user.id, role=inv.role))
        elif ROLE_RANK[inv.role] > ROLE_RANK[pm.role]:
            pm.role = inv.role
    else:
        m = await db.get(WorkspaceMember, (inv.workspace_id, user.id))
        if m is None:
            db.add(WorkspaceMember(workspace_id=inv.workspace_id, user_id=user.id, role=inv.role))
        elif ROLE_RANK[inv.role] > ROLE_RANK[m.role]:
            m.role = inv.role
    inv.use_count += 1
    await db.commit()
    return {"workspace_id": str(inv.workspace_id), "project_id": str(inv.project_id) if inv.project_id else None}


__all__ = ["router", "inv_router", "role_at_least"]

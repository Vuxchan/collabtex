from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.deps import DB, CurrentUser, ProjectEditor, ProjectViewer, role_at_least
from app.models import Comment, CommentReply, Notification, Role
from app.redis import publish_project_event
from app.schemas import CommentIn, CommentOut, CommentUpdate, NotificationOut, ReplyIn, StatusOut
from app.services import files as fs
from app.services.notifications import flush_user_events, notify, resolve_mentions, unread_count
from app.services.projects import project_users

router = APIRouter(prefix="/api/projects/{project_id}/comments", tags=["comments"])
notif_router = APIRouter(prefix="/api/notifications", tags=["notifications"])


async def _comment(db, project_id: uuid.UUID, comment_id: uuid.UUID) -> Comment:
    c = await db.get(Comment, comment_id)
    if c is None or c.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Comment not found")
    return c


async def _notify_thread(db, access, comment: Comment, body: str, kind: str) -> None:
    users = await project_users(db, access.project)
    mentioned = await resolve_mentions(db, body, users)
    payload = {"project": access.project.name, "by": access.user.name, "comment_id": str(comment.id),
               "excerpt": body[:200], "file_id": str(comment.file_id) if comment.file_id else None}
    notified = set()
    for u in mentioned:
        if u.id != access.user.id:
            await notify(db, u.id, "mention", access.project.id, payload)
            notified.add(u.id)
    if kind == "reply":
        participants = {comment.author_id, *[r.author_id for r in comment.replies]}
        for uid in participants:
            if uid and uid != access.user.id and uid not in notified:
                await notify(db, uid, "comment_reply", access.project.id, payload)


@router.get("", response_model=list[CommentOut])
async def list_comments(access: ProjectViewer, db: DB, file_id: uuid.UUID | None = None, resolved: bool | None = None):
    q = select(Comment).where(Comment.project_id == access.project.id)
    if file_id:
        q = q.where(Comment.file_id == file_id)
    if resolved is not None:
        q = q.where(Comment.resolved_at.is_not(None) if resolved else Comment.resolved_at.is_(None))
    return (await db.execute(q.order_by(Comment.created_at))).scalars().all()


@router.post("", response_model=CommentOut, status_code=201)
async def create_comment(body: CommentIn, access: ProjectViewer, db: DB):
    # Viewers may comment (review workflow) but not edit
    if body.file_id:
        await fs.get_file(db, access.project.id, body.file_id)
    c = Comment(project_id=access.project.id, file_id=body.file_id, author_id=access.user.id, body=body.body,
                anchor=body.anchor.model_dump() if body.anchor else None)
    db.add(c)
    await db.flush()
    await db.refresh(c, ["replies"])
    await _notify_thread(db, access, c, body.body, "comment")
    await db.commit()
    await flush_user_events(db)
    await publish_project_event(access.project.id, "comments.changed", {"comment_id": str(c.id)})
    return c


@router.patch("/{comment_id}", response_model=CommentOut)
async def update_comment(comment_id: uuid.UUID, body: CommentUpdate, access: ProjectViewer, db: DB):
    c = await _comment(db, access.project.id, comment_id)
    if body.body is not None:
        if c.author_id != access.user.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the author can edit a comment")
        c.body = body.body
    if body.resolved is not None:
        if not (access.can_edit or c.author_id == access.user.id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
        c.resolved_at = datetime.now(UTC) if body.resolved else None
        c.resolved_by = access.user.id if body.resolved else None
    await db.commit()
    await db.refresh(c, ["replies"])
    await publish_project_event(access.project.id, "comments.changed", {"comment_id": str(c.id)})
    return c


@router.delete("/{comment_id}", response_model=StatusOut)
async def delete_comment(comment_id: uuid.UUID, access: ProjectViewer, db: DB):
    c = await _comment(db, access.project.id, comment_id)
    if c.author_id != access.user.id and not role_at_least(access.role, Role.admin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
    await db.delete(c)
    await db.commit()
    await publish_project_event(access.project.id, "comments.changed", {"comment_id": str(comment_id)})
    return StatusOut()


@router.post("/{comment_id}/replies", response_model=CommentOut, status_code=201)
async def reply(comment_id: uuid.UUID, body: ReplyIn, access: ProjectViewer, db: DB):
    c = await _comment(db, access.project.id, comment_id)
    db.add(CommentReply(comment_id=c.id, author_id=access.user.id, body=body.body))
    await db.flush()
    await db.refresh(c, ["replies"])
    await _notify_thread(db, access, c, body.body, "reply")
    await db.commit()
    await flush_user_events(db)
    await publish_project_event(access.project.id, "comments.changed", {"comment_id": str(c.id)})
    return c


@router.delete("/{comment_id}/replies/{reply_id}", response_model=StatusOut)
async def delete_reply(comment_id: uuid.UUID, reply_id: uuid.UUID, access: ProjectEditor, db: DB):
    r = await db.get(CommentReply, reply_id)
    if r is None or r.comment_id != comment_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Reply not found")
    if r.author_id != access.user.id and not access.can_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
    await db.delete(r)
    await db.commit()
    await publish_project_event(access.project.id, "comments.changed", {"comment_id": str(comment_id)})
    return StatusOut()


# --- Notifications ----------------------------------------------------------------------
@notif_router.get("", response_model=list[NotificationOut])
async def list_notifications(user: CurrentUser, db: DB, unread: bool = False, limit: int = 50):
    q = select(Notification).where(Notification.user_id == user.id)
    if unread:
        q = q.where(Notification.read_at.is_(None))
    return (await db.execute(q.order_by(Notification.created_at.desc()).limit(min(limit, 200)))).scalars().all()


@notif_router.get("/unread-count")
async def notifications_unread(user: CurrentUser, db: DB):
    return {"count": await unread_count(db, user.id)}


@notif_router.post("/{notification_id}/read", response_model=StatusOut)
async def mark_read(notification_id: uuid.UUID, user: CurrentUser, db: DB):
    n = await db.get(Notification, notification_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found")
    n.read_at = datetime.now(UTC)
    await db.commit()
    return StatusOut()


@notif_router.post("/read-all", response_model=StatusOut)
async def mark_all_read(user: CurrentUser, db: DB):
    from sqlalchemy import update

    await db.execute(update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
                     .values(read_at=datetime.now(UTC)))
    await db.commit()
    return StatusOut()

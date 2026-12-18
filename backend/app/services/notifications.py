from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Notification, User

MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|[A-Za-z0-9_.-]{2,64})")


async def notify(db: AsyncSession, user_id: uuid.UUID, kind: str, project_id: uuid.UUID | None, payload: dict) -> Notification:
    n = Notification(user_id=user_id, kind=kind, project_id=project_id, payload=payload)
    db.add(n)
    await db.flush()
    db.info.setdefault("pending_user_events", []).append((user_id, n.id))
    return n


async def flush_user_events(db: AsyncSession) -> None:
    from app.redis import publish_user_event

    for user_id, nid in db.info.pop("pending_user_events", []):
        await publish_user_event(user_id, "notification", {"id": str(nid)})


async def resolve_mentions(db: AsyncSession, body: str, candidates: list[User]) -> list[User]:
    """Resolve @email or @name-handle mentions against users with project access."""
    tokens = {m.group(1).lower() for m in MENTION_RE.finditer(body)}
    if not tokens:
        return []
    out = []
    for u in candidates:
        handle = re.sub(r"\s+", "", u.name).lower()
        first = u.name.split()[0].lower() if u.name.split() else ""
        if u.email.lower() in tokens or handle in tokens or first in tokens:
            out.append(u)
    return out


async def unread_count(db: AsyncSession, user_id: uuid.UUID) -> int:
    return (
        await db.execute(select(func.count()).where(Notification.user_id == user_id, Notification.read_at.is_(None)))
    ).scalar_one()

"""WebSocket endpoints: Yjs document sync and project event stream."""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.collab.rooms import Connection, manager
from app.config import get_settings
from app.db import get_sessionmaker
from app.deps import extract_token, project_role, role_at_least, user_from_token
from app.logging import get_logger
from app.models import Project, ProjectFile, Role, User
from app.redis import dumps, get_redis, project_channel, user_channel
from app.services.files import file_path

router = APIRouter(tags=["realtime"])
log = get_logger(__name__)
MAX_MESSAGE = 4 * 1024 * 1024


def _origin_ok(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if origin is None:
        return True  # non-browser clients (no ambient credentials risk without cookies)
    allowed = {o.rstrip("/") for o in get_settings().allowed_origins}
    return origin.rstrip("/") in allowed


async def _authenticate(ws: WebSocket, db: AsyncSession) -> User | None:
    token = extract_token(ws.headers, ws.cookies) or ws.query_params.get("token")
    return await user_from_token(db, token)


def _conn_slot(user_id: uuid.UUID) -> bool:
    n = manager.user_conn_counts.get(user_id, 0)
    if n >= get_settings().rate_limit_ws_connections_per_user:
        return False
    manager.user_conn_counts[user_id] = n + 1
    return True


def _release_slot(user_id: uuid.UUID) -> None:
    n = manager.user_conn_counts.get(user_id, 1) - 1
    if n <= 0:
        manager.user_conn_counts.pop(user_id, None)
    else:
        manager.user_conn_counts[user_id] = n


@router.websocket("/ws/doc/{file_id}")
async def doc_socket(ws: WebSocket, file_id: uuid.UUID):
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    async with get_sessionmaker()() as db:
        user = await _authenticate(ws, db)
        if user is None:
            await ws.close(code=4401)
            return
        f = await db.get(ProjectFile, file_id)
        project = await db.get(Project, f.project_id) if f else None
        role = await project_role(db, project, user.id) if project else None
        if f is None or not f.is_text or role is None:
            await ws.close(code=4404)
            return
        path = await file_path(db, f)
        user_id, project_id = user.id, project.id
        can_write = role_at_least(role, Role.editor) and project.archived_at is None
    if not _conn_slot(user_id):
        await ws.close(code=4429)
        return
    await ws.accept()
    conn = Connection(ws=ws, user_id=user_id, can_write=can_write)
    room = None
    sender: asyncio.Task | None = None
    try:
        room = await manager.get(file_id, project_id, path)

        async def send_loop() -> None:
            while True:
                msg = await conn.queue.get()
                await ws.send_bytes(msg)

        sender = asyncio.create_task(send_loop())
        await room.add(conn)
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is None:
                continue
            if len(data) > MAX_MESSAGE:
                await ws.close(code=1009)
                break
            try:
                await room.handle(conn, data)
            except (ValueError, IndexError):
                log.warning("collab.bad_message", file_id=str(file_id))
    except WebSocketDisconnect:
        pass
    except LookupError:
        with contextlib.suppress(Exception):
            await ws.close(code=4404)
    finally:
        _release_slot(user_id)
        if sender:
            sender.cancel()
        if room is not None:
            await room.remove(conn)
            manager.schedule_unload(room)


# --------------------------------------------------------------------- events
PRESENCE_TTL = 45


def _presence_key(project_id: uuid.UUID) -> str:
    return f"ctx:presence:{project_id}"


async def _presence_snapshot(project_id: uuid.UUID) -> list[dict]:
    r = get_redis()
    raw = await r.hgetall(_presence_key(project_id))
    now = time.time()
    out, stale = [], []
    for k, v in raw.items():
        item = json.loads(v)
        if now - item["ts"] > PRESENCE_TTL:
            stale.append(k)
        else:
            out.append(item)
    if stale:
        await r.hdel(_presence_key(project_id), *stale)
    return out


@router.websocket("/ws/projects/{project_id}")
async def project_events(ws: WebSocket, project_id: uuid.UUID):
    """Server -> client JSON events (compile status, file tree, comments, presence, notifications)."""
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return
    async with get_sessionmaker()() as db:
        user = await _authenticate(ws, db)
        project = await db.get(Project, project_id)
        role = await project_role(db, project, user.id) if (user and project) else None
        if user is None or role is None:
            await ws.close(code=4401 if user is None else 4404)
            return
        me = {"user_id": str(user.id), "name": user.name, "color": user.avatar_color}
    if not _conn_slot(user.id):
        await ws.close(code=4429)
        return
    await ws.accept()
    conn_id = uuid.uuid4().hex
    r = get_redis()
    pubsub = r.pubsub()
    await pubsub.subscribe(project_channel(project_id), user_channel(user.id))
    pkey = _presence_key(project_id)

    async def set_presence(file_id: str | None) -> None:
        await r.hset(pkey, conn_id, dumps({**me, "conn_id": conn_id, "file_id": file_id, "ts": time.time()}))
        await r.expire(pkey, 3600)
        await r.publish(project_channel(project_id), dumps({"type": "presence.changed", "data": {}}))

    async def forward() -> None:
        async for msg in pubsub.listen():
            if msg.get("type") == "message":
                payload = msg["data"].decode() if isinstance(msg["data"], bytes) else msg["data"]
                if '"presence.changed"' in payload:
                    payload = dumps({"type": "presence", "data": await _presence_snapshot(project_id)})
                await ws.send_text(payload)

    current_file: str | None = None
    fwd = asyncio.create_task(forward())
    try:
        await set_presence(None)
        while True:
            try:
                text = await asyncio.wait_for(ws.receive_text(), timeout=20)
            except TimeoutError:
                await set_presence(current_file)  # heartbeat refresh
                continue
            if len(text) > 4096:
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if msg.get("type") == "presence":
                fid = msg.get("file_id")
                current_file = str(fid) if fid else None
                await set_presence(current_file)
            elif msg.get("type") == "ping":
                await ws.send_text('{"type":"pong"}')
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        _release_slot(user.id)
        fwd.cancel()
        with contextlib.suppress(Exception):
            await r.hdel(pkey, conn_id)
            await r.publish(project_channel(project_id), dumps({"type": "presence.changed", "data": {}}))
            await pubsub.unsubscribe()
            await pubsub.aclose()

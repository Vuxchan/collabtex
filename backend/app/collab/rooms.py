"""Collaborative document rooms.

One room per text file per API instance. A room holds the authoritative
in-memory ``pycrdt.Doc`` for connected clients, and:

* answers y-websocket sync messages,
* relays document and awareness updates to local peers immediately and to
  other API instances through Redis pub/sub,
* persists every update received from its own clients to ``document_updates``
  in small batches (Yjs clients also re-send anything the server lacks on
  reconnect, so a crash inside a batch window cannot lose acknowledged state),
* periodically refreshes the materialized text, takes version snapshots and
  compacts the update log,
* unloads itself a short while after the last client leaves.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pycrdt import Doc, Text, merge_updates
from sqlalchemy import select, update as sql_update
from starlette.websockets import WebSocket

from app.collab import protocol as p
from app.config import get_settings
from app.db import get_sessionmaker
from app.logging import get_logger
from app.models import DocumentVersion, ProjectFile
from app.redis import get_redis
from app.services import ydoc
from app.services.files import REST_ORIGIN

log = get_logger(__name__)
INSTANCE_ID = uuid.uuid4().bytes  # 16 bytes
KIND_UPDATE = b"U"
KIND_AWARENESS = b"A"
UNLOAD_GRACE_SECONDS = 10


@dataclass(eq=False)
class Connection:
    ws: WebSocket
    user_id: uuid.UUID
    can_write: bool
    client_ids: set[int] = field(default_factory=set)
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=2000))

    async def send(self, msg: bytes) -> None:
        try:
            self.queue.put_nowait(msg)
        except asyncio.QueueFull:
            # Slow consumer: drop the connection; the client will resync on reconnect.
            with contextlib.suppress(Exception):
                await self.ws.close(code=1013)


class Room:
    def __init__(self, file_id: uuid.UUID, project_id: uuid.UUID, path: str) -> None:
        self.file_id = file_id
        self.project_id = project_id
        self.path = path
        self.doc = Doc()
        self.conns: set[Connection] = set()
        self.awareness: dict[int, tuple[int, str]] = {}  # client_id -> (clock, state)
        self.pending: list[tuple[bytes, uuid.UUID | None]] = []
        self.pending_event = asyncio.Event()
        self.dirty_since_flush = False
        self.authors_since_version: set[str] = set()
        self.last_version_at = time.monotonic()
        self.updates_since_compact = 0
        self.ready = asyncio.Event()
        self.closed = False
        self.tasks: list[asyncio.Task] = []
        self.unload_handle: asyncio.TimerHandle | None = None
        self.lock = asyncio.Lock()
        self.broken = False

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.pubsub = get_redis().pubsub()
        await self.pubsub.subscribe(ydoc.doc_channel(self.file_id))
        early: list[bytes] = []
        self.tasks.append(asyncio.create_task(self._redis_listener(early)))
        async with get_sessionmaker()() as db:
            f = await db.get(ProjectFile, self.file_id)
            if f is None or not f.is_text:
                raise LookupError("file not found")
            doc, ids = await ydoc.load_doc(db, f)
            # Documents stored before line endings were normalised may still hold CRLF,
            # which shifts every browser edit; convert them once, through the CRDT.
            fix = ydoc.strip_carriage_returns(doc)
            if fix:
                fixed = ydoc.doc_text(doc)
                await ydoc.append_update(db, f.id, fix, None)
                f.content, f.size = fixed, len(fixed.encode("utf-8"))
            await db.commit()
        if fix:
            await get_redis().publish(ydoc.doc_channel(self.file_id), REST_ORIGIN + fix)
        self.doc = doc
        self.updates_since_compact = len(ids) + (1 if fix else 0)
        for msg in early:
            self._apply_remote(msg)
        early.clear()
        self.ready.set()
        self.tasks.append(asyncio.create_task(self._writer()))
        self.tasks.append(asyncio.create_task(self._sender_loop()))

    async def _sender_loop(self) -> None:
        # Periodic flush of materialized text + version snapshots
        interval = get_settings().collab_flush_interval_seconds
        while not self.closed:
            await asyncio.sleep(interval)
            try:
                await self.flush_text()
            except Exception:  # noqa: BLE001
                log.exception("collab.flush_failed", file_id=str(self.file_id))

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.pending_event.set()
        await asyncio.sleep(0)
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            with contextlib.suppress(BaseException):
                await t
        with contextlib.suppress(Exception):
            await self._persist_pending()
            await self.flush_text(final=True)
        with contextlib.suppress(Exception):
            await self.pubsub.unsubscribe()
            await self.pubsub.aclose()

    # --------------------------------------------------------- connections
    async def add(self, conn: Connection) -> None:
        if self.unload_handle:
            self.unload_handle.cancel()
            self.unload_handle = None
        self.conns.add(conn)
        await conn.send(p.sync_step1(self.doc.get_state()))
        if self.awareness:
            entries = [(cid, clock, state) for cid, (clock, state) in self.awareness.items()]
            await conn.send(p.awareness_message(p.encode_awareness(entries)))

    async def remove(self, conn: Connection) -> None:
        self.conns.discard(conn)
        if conn.client_ids:
            entries = []
            for cid in conn.client_ids:
                clock = self.awareness.pop(cid, (0, "null"))[0]
                entries.append((cid, clock + 1, "null"))
            msg = p.awareness_message(p.encode_awareness(entries))
            await self._broadcast(msg, exclude=conn)
            await self._publish(KIND_AWARENESS, p.encode_awareness(entries))

    # ------------------------------------------------------------ messages
    async def handle(self, conn: Connection, message: bytes) -> None:
        d = p.Decoder(message)
        mtype = d.var_uint()
        if mtype == p.MSG_SYNC:
            stype = d.var_uint()
            if stype == p.SYNC_STEP1:
                sv = d.var_bytes()
                await conn.send(p.sync_step2(self.doc.get_update(sv)))
            elif stype in (p.SYNC_STEP2, p.SYNC_UPDATE):
                upd = d.var_bytes()
                if not conn.can_write:
                    return  # viewers are read-only: silently ignore edits
                if upd == b"\x00\x00":
                    return
                text = self.doc.get(ydoc.TEXT_KEY, type=Text)
                before, before_len = self.doc.get_state(), len(text)
                self.doc.apply_update(upd)
                # A duplicate leaves both the state vector and the text unchanged. The state
                # vector alone is not enough: a pure deletion (select + Backspace, cut) adds no
                # new items, so it does not advance it, yet it must be stored and relayed.
                if self.doc.get_state() == before and len(text) == before_len:
                    return
                self.pending.append((upd, conn.user_id))
                self.pending_event.set()
                self.dirty_since_flush = True
                self.authors_since_version.add(str(conn.user_id))
                msg = p.sync_update(upd)
                await self._broadcast(msg, exclude=conn)
                await self._publish(KIND_UPDATE, upd)
        elif mtype == p.MSG_AWARENESS:
            raw = d.var_bytes()
            try:
                entries = p.decode_awareness(raw)
            except (ValueError, UnicodeDecodeError):
                return
            for cid, clock, state in entries:
                if p.is_null_state(state):
                    self.awareness.pop(cid, None)
                    conn.client_ids.discard(cid)
                else:
                    if len(state) > 8192:
                        return
                    self.awareness[cid] = (clock, state)
                    conn.client_ids.add(cid)
            await self._broadcast(p.awareness_message(raw), exclude=conn)
            await self._publish(KIND_AWARENESS, raw)
        elif mtype == p.MSG_QUERY_AWARENESS:
            entries = [(cid, clock, state) for cid, (clock, state) in self.awareness.items()]
            await conn.send(p.awareness_message(p.encode_awareness(entries)))

    async def _broadcast(self, msg: bytes, exclude: Connection | None = None) -> None:
        for c in list(self.conns):
            if c is not exclude:
                await c.send(msg)

    async def _publish(self, kind: bytes, payload: bytes) -> None:
        try:
            await get_redis().publish(ydoc.doc_channel(self.file_id), INSTANCE_ID + kind + payload)
        except Exception:  # noqa: BLE001
            log.warning("collab.publish_failed", file_id=str(self.file_id))

    def _apply_remote(self, data: bytes) -> bytes | None:
        origin, kind, payload = data[:16], data[16:17], data[17:]
        if origin == INSTANCE_ID:
            return None
        if origin == REST_ORIGIN:
            kind, payload = KIND_UPDATE, data[16:]
        if kind == KIND_UPDATE:
            self.doc.apply_update(payload)
            return p.sync_update(payload)
        if kind == KIND_AWARENESS:
            try:
                for cid, clock, state in p.decode_awareness(payload):
                    if p.is_null_state(state):
                        self.awareness.pop(cid, None)
                    else:
                        self.awareness[cid] = (clock, state)
            except (ValueError, UnicodeDecodeError):
                return None
            return p.awareness_message(payload)
        return None

    async def _redis_listener(self, early: list[bytes]) -> None:
        async for msg in self.pubsub.listen():
            if msg.get("type") != "message":
                continue
            data: bytes = msg["data"]
            if not self.ready.is_set():
                early.append(data)
                continue
            out = self._apply_remote(data)
            if out is not None:
                if data[16:17] == KIND_UPDATE or data[:16] == REST_ORIGIN:
                    self.dirty_since_flush = True
                await self._broadcast(out)

    # --------------------------------------------------------- persistence
    async def _writer(self) -> None:
        while not self.closed:
            await self.pending_event.wait()
            self.pending_event.clear()
            await asyncio.sleep(0.15)  # small batching window
            try:
                await self._persist_pending()
            except Exception:  # noqa: BLE001
                log.exception("collab.persist_failed", file_id=str(self.file_id))
                await asyncio.sleep(1)
                self.pending_event.set()

    async def _persist_pending(self) -> None:
        async with self.lock:
            if not self.pending:
                return
            batch = self.pending
            self.pending = []
            try:
                by_user: dict[uuid.UUID | None, list[bytes]] = {}
                for upd, uid in batch:
                    by_user.setdefault(uid, []).append(upd)
                async with get_sessionmaker()() as db:
                    for uid, ups in by_user.items():
                        merged = ups[0] if len(ups) == 1 else merge_updates(*ups)
                        await ydoc.append_update(db, self.file_id, merged, uid)
                    await db.commit()
                self.updates_since_compact += len(by_user)
            except Exception:
                self.pending = batch + self.pending  # retry later, never drop
                raise

    async def flush_text(self, final: bool = False) -> None:
        s = get_settings()
        snapshot_due = bool(self.authors_since_version) and (
            time.monotonic() - self.last_version_at >= s.version_snapshot_interval_seconds)
        if not self.dirty_since_flush and not snapshot_due and not final:
            return
        await self._persist_pending()
        text = ydoc.doc_text(self.doc)
        self.dirty_since_flush = False
        async with get_sessionmaker()() as db:
            await db.execute(sql_update(ProjectFile).where(ProjectFile.id == self.file_id).values(
                content=text, size=len(text.encode()), updated_at=datetime.now(UTC)))
            if self.authors_since_version and (snapshot_due or final):
                await self._snapshot(db, text, kind="auto")
            await db.commit()
            if self.updates_since_compact >= s.collab_compact_after_updates or (final and self.updates_since_compact):
                await ydoc.compact(db, self.file_id)
                await db.commit()
                self.updates_since_compact = 0

    async def _snapshot(self, db, text: str, kind: str, label: str | None = None,
                        user_id: uuid.UUID | None = None) -> None:
        sha = hashlib.sha256(text.encode()).hexdigest()
        last = (await db.execute(select(DocumentVersion.sha256).where(DocumentVersion.file_id == self.file_id)
                                 .order_by(DocumentVersion.created_at.desc()).limit(1))).scalar_one_or_none()
        if last != sha or label:
            f = await db.get(ProjectFile, self.file_id)
            from app.services.files import file_path

            path = await file_path(db, f) if f else self.path
            db.add(DocumentVersion(project_id=self.project_id, file_id=self.file_id, path=path, content=text,
                                   sha256=sha, kind=kind, label=label, created_by=user_id,
                                   author_ids=sorted(self.authors_since_version)))
        self.authors_since_version = set()
        self.last_version_at = time.monotonic()


class RoomManager:
    def __init__(self) -> None:
        self.rooms: dict[uuid.UUID, Room] = {}
        self._creating: dict[uuid.UUID, asyncio.Future] = {}
        self.user_conn_counts: dict[uuid.UUID, int] = {}

    async def get(self, file_id: uuid.UUID, project_id: uuid.UUID, path: str) -> Room:
        room = self.rooms.get(file_id)
        if room is not None and not room.closed:
            return room
        fut = self._creating.get(file_id)
        if fut is not None:
            return await fut
        fut = asyncio.get_running_loop().create_future()
        self._creating[file_id] = fut
        try:
            room = Room(file_id, project_id, path)
            await room.start()
            self.rooms[file_id] = room
            fut.set_result(room)
            return room
        except BaseException as e:
            fut.set_exception(e)
            fut.exception()  # mark retrieved
            raise
        finally:
            self._creating.pop(file_id, None)

    def schedule_unload(self, room: Room) -> None:
        if room.conns:
            return
        loop = asyncio.get_running_loop()

        def fire() -> None:
            if not room.conns and self.rooms.get(room.file_id) is room:
                self.rooms.pop(room.file_id, None)
                loop.create_task(room.close())

        room.unload_handle = loop.call_later(UNLOAD_GRACE_SECONDS, fire)

    async def flush_project(self, project_id: uuid.UUID) -> None:
        """Persist all pending edits of a project's open rooms (e.g. before compiling)."""
        for room in list(self.rooms.values()):
            if room.project_id == project_id:
                await room._persist_pending()

    async def close_all(self) -> None:
        rooms = list(self.rooms.values())
        self.rooms.clear()
        await asyncio.gather(*(r.close() for r in rooms), return_exceptions=True)

    async def drop_file(self, file_id: uuid.UUID) -> None:
        room = self.rooms.pop(file_id, None)
        if room:
            for c in list(room.conns):
                with contextlib.suppress(Exception):
                    await c.ws.close(code=4404)
            room.pending.clear()
            await room.close()


manager = RoomManager()

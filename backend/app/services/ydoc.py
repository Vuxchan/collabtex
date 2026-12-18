"""Yjs document persistence.

Invariants:
* Every text file has a ``yjs_state`` from the moment it is created, so all
  API instances derive the same document (never re-seeded independently,
  which would duplicate text).
* Every accepted update is appended to ``document_updates`` before it is
  broadcast; the in-memory document is never the only copy.
* Compaction folds the log into ``yjs_state`` under a row lock and deletes
  exactly the rows it folded (Yjs updates are idempotent/commutative, so late
  commits are safe).
"""
from __future__ import annotations

import uuid

from pycrdt import Doc, Text
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DocumentUpdate, ProjectFile

TEXT_KEY = "content"


def doc_channel(file_id: uuid.UUID | str) -> str:
    return f"ctx:doc:{file_id}"


def normalize_newlines(s: str) -> str:
    """Store text with LF line endings only.

    Browser editors (CodeMirror) count a CRLF line break as one character while the
    CRDT counts two, so edits to a CRLF document would land at shifted positions
    (one character per preceding line). Windows-made files are converted on the way in.
    """
    return s.replace("\r\n", "\n").replace("\r", "\n") if "\r" in s else s


def new_doc_state(content: str) -> bytes:
    content = normalize_newlines(content)
    doc = Doc()
    text = doc.get(TEXT_KEY, type=Text)
    if content:
        text.insert(0, content)
    return doc.get_update()


def doc_text(doc: Doc) -> str:
    return str(doc.get(TEXT_KEY, type=Text))


def _byte_index(s: str, i: int) -> int:
    return len(s[:i].encode("utf-8"))


def replace_text(doc: Doc, new: str) -> bytes | None:
    """Apply the minimal prefix/suffix diff to reach ``new``. Returns the update."""
    text = doc.get(TEXT_KEY, type=Text)
    old = str(text)
    if old == new:
        return None
    before = doc.get_state()
    start = 0
    max_start = min(len(old), len(new))
    while start < max_start and old[start] == new[start]:
        start += 1
    end_old, end_new = len(old), len(new)
    while end_old > start and end_new > start and old[end_old - 1] == new[end_new - 1]:
        end_old -= 1
        end_new -= 1
    with doc.transaction():
        if end_old > start:
            del text[_byte_index(old, start) : _byte_index(old, end_old)]
        if end_new > start:
            text.insert(_byte_index(old, start), new[start:end_new])
    return doc.get_update(before)


def strip_carriage_returns(doc: Doc) -> bytes | None:
    """Delete only the CR characters of a document (lone CR becomes LF). Returns the update."""
    text = doc.get(TEXT_KEY, type=Text)
    old = str(text)
    if "\r" not in old:
        return None
    before = doc.get_state()
    with doc.transaction():
        # back to front so earlier byte offsets stay valid
        for i in range(len(old) - 1, -1, -1):
            if old[i] != "\r":
                continue
            b = _byte_index(old, i)
            del text[b : b + 1]
            if i + 1 >= len(old) or old[i + 1] != "\n":
                text.insert(b, "\n")
    return doc.get_update(before)


async def ensure_state(db: AsyncSession, f: ProjectFile) -> None:
    """Initialise yjs_state for a legacy/imported text file (under row lock)."""
    if f.yjs_state is not None:
        return
    locked = (
        await db.execute(select(ProjectFile).where(ProjectFile.id == f.id).with_for_update())
    ).scalar_one()
    if locked.yjs_state is None:
        locked.yjs_state = new_doc_state(locked.content or "")
        await db.flush()


async def load_doc(db: AsyncSession, f: ProjectFile) -> tuple[Doc, list[int]]:
    """Return the current document and the ids of log rows applied on top of the snapshot."""
    await ensure_state(db, f)
    doc = Doc()
    if f.yjs_state:
        doc.apply_update(f.yjs_state)
    rows = (
        await db.execute(
            select(DocumentUpdate.id, DocumentUpdate.update)
            .where(DocumentUpdate.file_id == f.id)
            .order_by(DocumentUpdate.id)
        )
    ).all()
    for _id, upd in rows:
        doc.apply_update(upd)
    return doc, [r[0] for r in rows]


async def materialize_text(db: AsyncSession, f: ProjectFile) -> str:
    if not f.is_text:
        raise ValueError("not a text file")
    doc, ids = await load_doc(db, f)
    return doc_text(doc) if (ids or f.yjs_state) else (f.content or "")


async def append_update(db: AsyncSession, file_id: uuid.UUID, update: bytes, user_id: uuid.UUID | None) -> int:
    row = DocumentUpdate(file_id=file_id, update=update, user_id=user_id)
    db.add(row)
    await db.flush()
    return row.id


async def compact(db: AsyncSession, file_id: uuid.UUID) -> str | None:
    """Fold the update log into the snapshot and refresh materialized text."""
    f = (
        await db.execute(select(ProjectFile).where(ProjectFile.id == file_id).with_for_update())
    ).scalar_one_or_none()
    if f is None or not f.is_text:
        return None
    doc, ids = await load_doc(db, f)
    text = doc_text(doc)
    f.yjs_state = doc.get_update()
    f.content = text
    f.size = len(text.encode("utf-8"))
    if ids:
        await db.execute(delete(DocumentUpdate).where(DocumentUpdate.id.in_(ids)))
    await db.flush()
    return text


async def set_text(db: AsyncSession, f: ProjectFile, new: str, user_id: uuid.UUID | None) -> bytes | None:
    """Replace a file's text through the CRDT so live editors merge it, not lose it.

    Caller must commit and then publish the returned update on doc_channel.
    """
    new = normalize_newlines(new)
    doc, _ = await load_doc(db, f)
    update = replace_text(doc, new)
    if update is None:
        return None
    await append_update(db, f.id, update, user_id)
    f.content = new
    f.size = len(new.encode("utf-8"))
    await db.flush()
    return update

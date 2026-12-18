"""Real-time collaboration over the y-websocket protocol (real server, real CRDT clients)."""
from __future__ import annotations

import asyncio
import json
import random
import subprocess
import sys
import time

import httpx
import pytest
import websockets
from pycrdt import Doc, Text

from app.collab import protocol as p
from tests.conftest import BACKEND, Client, _free_port


class YClient:
    """Minimal y-websocket client built on pycrdt."""

    def __init__(self, base: str, file_id: str, token: str, name: str = "c") -> None:
        self.url = base.replace("http", "ws") + f"/ws/doc/{file_id}"
        self.token = token
        self.name = name
        self.doc = Doc()
        self.text = self.doc.get("content", type=Text)
        self.ws = None
        self.synced = asyncio.Event()
        self.awareness: dict[int, dict | None] = {}
        self.task: asyncio.Task | None = None
        self.close_code: int | None = None

    async def connect(self) -> "YClient":
        self.synced = asyncio.Event()
        self.ws = await websockets.connect(self.url, additional_headers={"Authorization": f"Bearer {self.token}"})
        await self.ws.send(p.sync_step1(self.doc.get_state()))
        self.task = asyncio.create_task(self._recv())
        return self

    async def _recv(self) -> None:
        try:
            async for msg in self.ws:
                d = p.Decoder(msg)
                t = d.var_uint()
                if t == p.MSG_SYNC:
                    st = d.var_uint()
                    payload = d.var_bytes()
                    if st == p.SYNC_STEP1:
                        await self.ws.send(p.sync_step2(self.doc.get_update(payload)))
                    else:
                        self.doc.apply_update(payload)
                        if st == p.SYNC_STEP2:
                            self.synced.set()
                elif t == p.MSG_AWARENESS:
                    for cid, _clock, state in p.decode_awareness(d.var_bytes()):
                        self.awareness[cid] = json.loads(state)
        except websockets.ConnectionClosed as e:
            self.close_code = e.code

    async def edit(self, fn) -> None:
        before = self.doc.get_state()
        with self.doc.transaction():
            fn(self.text)
        upd = self.doc.get_update(before)
        if self.ws is not None and self.ws.state.name == "OPEN":
            await self.ws.send(p.sync_update(upd))

    async def insert(self, index_chars: int, s: str) -> None:
        cur = str(self.text)
        b = len(cur[:index_chars].encode())
        await self.edit(lambda t: t.insert(b, s))

    async def set_awareness(self, clock: int, state: dict) -> None:
        await self.ws.send(p.awareness_message(p.encode_awareness([(self.doc.client_id, clock, json.dumps(state))])))

    async def close(self) -> None:
        if self.ws is not None:
            await self.ws.close()
        if self.task:
            await asyncio.wait([self.task], timeout=2)
        self.ws = None

    @property
    def value(self) -> str:
        return str(self.text)


async def wait_for(pred, timeout: float = 10.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(interval)
    return pred()


def _setup(make_client):
    owner = make_client("Owner")
    editor = make_client("Editor")
    wid = owner.workspace_id()
    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "editor"}).json()
    editor.post(f"/api/invitations/{inv['token']}/accept")
    pid = owner.create_project("blank")["id"]
    fid = owner.files(pid)["main.tex"]["id"]
    return owner, editor, pid, fid


async def test_concurrent_editing_converges(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token, "a").connect()
    b = await YClient(server, fid, editor.token, "b").connect()
    await asyncio.wait_for(asyncio.gather(a.synced.wait(), b.synced.wait()), 10)
    initial = a.value
    assert initial == b.value and "documentclass" in initial

    rnd = random.Random(42)
    inserted = []

    async def typist(c: YClient, tag: str):
        for i in range(60):
            token = f"<{tag}{i}>"
            inserted.append(token)
            # insert whole lines at line boundaries so tokens are never split by the other typist
            v = c.value
            starts = [0] + [k + 1 for k, ch in enumerate(v) if ch == "\n"]
            await c.insert(rnd.choice(starts), token + "\n")
            if i % 7 == 0:
                await asyncio.sleep(0.01)

    await asyncio.gather(typist(a, "A"), typist(b, "B"))
    assert await wait_for(lambda: a.value == b.value, 10), "clients diverged"
    for tok in inserted:
        assert tok in a.value, f"lost edit {tok}"
    final = a.value
    await a.close()
    await b.close()
    # Server persisted the merged document
    assert await wait_for(lambda: owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"] == final, 10)


async def test_late_joiner_and_persistence(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    await a.synced.wait()
    await a.insert(0, "% persisted header\n")
    await asyncio.sleep(0.5)
    await a.close()
    await asyncio.sleep(0.3)
    c = await YClient(server, fid, editor.token).connect()
    await asyncio.wait_for(c.synced.wait(), 10)
    assert c.value.startswith("% persisted header\n")
    await c.close()


async def test_offline_edits_merge_on_reconnect(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    b = await YClient(server, fid, editor.token).connect()
    await asyncio.gather(a.synced.wait(), b.synced.wait())
    await a.close()  # A goes offline
    await a.insert(0, "OFFLINE-A ")  # edit while disconnected (kept locally)
    await b.insert(len(b.value), "\nONLINE-B")
    await asyncio.sleep(0.3)
    await a.connect()  # reconnect: two-way sync step exchange recovers state
    assert await wait_for(lambda: a.value == b.value and "OFFLINE-A" in b.value and "ONLINE-B" in a.value, 10)
    await a.close()
    await b.close()


async def test_viewer_is_read_only(make_client, server):
    owner = make_client("Owner")
    viewer = make_client("Viewer")
    wid = owner.workspace_id()
    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "viewer"}).json()
    viewer.post(f"/api/invitations/{inv['token']}/accept")
    pid = owner.create_project("blank")["id"]
    fid = owner.files(pid)["main.tex"]["id"]
    o = await YClient(server, fid, owner.token).connect()
    v = await YClient(server, fid, viewer.token).connect()
    await asyncio.gather(o.synced.wait(), v.synced.wait())
    await v.insert(0, "VIEWER-EDIT")
    await o.insert(0, "OWNER-EDIT ")
    assert await wait_for(lambda: "OWNER-EDIT" in v.value, 5)
    await asyncio.sleep(0.5)
    assert "VIEWER-EDIT" not in o.value
    await o.close()
    await v.close()
    assert "VIEWER-EDIT" not in owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"]


async def test_unauthorized_socket_rejected(make_client, server):
    owner, _, pid, fid = _setup(make_client)
    stranger = make_client("Stranger")
    c = YClient(server, fid, stranger.token)
    with pytest.raises(websockets.exceptions.InvalidStatus):
        await c.connect()
    c2 = YClient(server, fid, "invalid-token")
    with pytest.raises(websockets.exceptions.InvalidStatus):
        await c2.connect()


async def test_awareness_presence(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    b = await YClient(server, fid, editor.token).connect()
    await asyncio.gather(a.synced.wait(), b.synced.wait())
    await a.set_awareness(1, {"user": {"name": "Owner", "color": "#f00"}, "cursor": {"anchor": 3, "head": 5}})
    assert await wait_for(lambda: any(s and s.get("user", {}).get("name") == "Owner" for s in b.awareness.values()), 5)
    # Late joiner receives existing awareness states
    c = await YClient(server, fid, editor.token).connect()
    assert await wait_for(lambda: any(s and s.get("user", {}).get("name") == "Owner" for s in c.awareness.values()), 5)
    # Disconnect broadcasts removal
    await a.close()
    assert await wait_for(lambda: b.awareness.get(a.doc.client_id, "x") is None, 5)
    await b.close()
    await c.close()


async def test_rest_write_merges_with_live_session(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    await a.synced.wait()
    await a.insert(0, "LIVE ")
    await asyncio.sleep(0.4)
    current = owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"]
    assert current.startswith("LIVE ")
    owner.put(f"/api/projects/{pid}/files/{fid}/content", json={"content": current + "% appended via REST\n"})
    assert await wait_for(lambda: a.value.endswith("% appended via REST\n") and a.value.startswith("LIVE "), 5)
    await a.close()


async def test_multiple_files_simultaneously(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    f2 = owner.post(f"/api/projects/{pid}/files", json={"name": "other.tex", "content": "other"}).json()["id"]
    a = await YClient(server, fid, owner.token).connect()
    b = await YClient(server, f2, editor.token).connect()
    await asyncio.gather(a.synced.wait(), b.synced.wait())
    await a.insert(0, "MAIN-EDIT ")
    await b.insert(0, "OTHER-EDIT ")
    await asyncio.sleep(0.6)
    await a.close()
    await b.close()
    assert await wait_for(lambda: owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"].startswith("MAIN-EDIT"))
    assert owner.get(f"/api/projects/{pid}/files/{f2}/content").json()["content"] == "OTHER-EDIT other"


async def test_version_snapshots_from_live_edits(make_client, server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    await a.synced.wait()
    await a.insert(0, "% v1\n")
    await asyncio.sleep(1.5)  # snapshot interval is 1s in tests
    await a.insert(0, "% v2\n")
    await asyncio.sleep(0.2)
    await a.close()
    await asyncio.sleep(1.0)
    versions = owner.get(f"/api/projects/{pid}/versions?file_id={fid}").json()
    assert versions, "no automatic versions recorded"
    assert owner.user["id"] in versions[0]["author_ids"]
    v = owner.get(f"/api/projects/{pid}/versions/{versions[-1]['id']}").json()
    assert "% v1" in v["content"]
    diff = owner.get(f"/api/projects/{pid}/versions/{versions[-1]['id']}/diff").json()["diff"]
    assert diff.startswith("---")


@pytest.fixture
def second_server(stack_env, server):
    port = _free_port()
    env = {**stack_env["env"]}
    log = open(stack_env["tmp"] / "api2.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                            cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base
    proc.terminate()
    proc.wait(timeout=20)


async def test_cross_instance_sync(make_client, server, second_server):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    b = await YClient(second_server, fid, editor.token).connect()  # different API instance
    await asyncio.gather(a.synced.wait(), b.synced.wait())
    await a.insert(0, "FROM-INSTANCE-1 ")
    await b.insert(len(b.value), "FROM-INSTANCE-2")
    assert await wait_for(lambda: a.value == b.value and "FROM-INSTANCE-1" in b.value and "FROM-INSTANCE-2" in a.value, 10)
    await a.close()
    await b.close()


async def test_compile_includes_live_edits(make_client, server, worker):
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token).connect()
    await a.synced.wait()
    idx = a.value.index("\\begin{document}") + len("\\begin{document}")
    await a.insert(idx, "\n\\typeout{LIVE-EDIT-MARKER}")
    loop = asyncio.get_running_loop()
    job = await loop.run_in_executor(None, lambda: owner.compile_and_wait(pid))  # immediately, socket still open
    assert job["status"] == "success", job
    log = owner.get(f"/api/projects/{pid}/compiles/{job['id']}/artifacts/log").text
    assert "LIVE-EDIT-MARKER" in log
    await a.close()


def test_events_socket_presence(make_client, server):
    owner, editor, pid, fid = _setup(make_client)

    async def run():
        url = server.replace("http", "ws") + f"/ws/projects/{pid}"
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {owner.token}"}) as w1, \
                websockets.connect(url, additional_headers={"Authorization": f"Bearer {editor.token}"}) as w2:
            await w2.send(json.dumps({"type": "presence", "file_id": fid}))
            seen = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = json.loads(await asyncio.wait_for(w1.recv(), 5))
                if msg["type"] == "presence" and any(x["file_id"] == fid for x in msg["data"]):
                    seen = msg["data"]
                    break
            assert seen and {x["name"] for x in seen} >= {"Editor"}
            # file tree events are pushed too
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: owner.post(f"/api/projects/{pid}/files", json={"name": "new.tex"}))
            deadline = time.monotonic() + 5
            got = False
            while time.monotonic() < deadline and not got:
                msg = json.loads(await asyncio.wait_for(w2.recv(), 5))
                got = msg["type"] == "files.changed"
            assert got

    asyncio.run(run())


_ = Client


async def test_crlf_files_are_normalised_and_edits_land_in_place(make_client, server):
    """Windows (CRLF) files: browser editors count a line break as one character, so the
    stored text must use LF or every edit shifts by one position per preceding line."""
    import psycopg2

    from app.services import ydoc
    from tests.conftest import TEST_DB

    owner, editor, pid, fid = _setup(make_client)
    # 1. Upload / import: CRLF and lone CR are stored as LF
    r = owner.post(f"/api/projects/{pid}/files/upload",
                   files={"files": ("win.tex", "Dòng một\r\nDòng hai\rDòng ba\r\n".encode())})
    assert r.status_code < 300, r.text
    win = owner.files(pid)["win.tex"]["id"]
    assert owner.get(f"/api/projects/{pid}/files/{win}/content").json()["content"] == "Dòng một\nDòng hai\nDòng ba\n"

    # 2. A document stored with CRLF before this fix is converted when it is opened
    legacy = "".join(f"line {i} tiếng Việt\r\n" for i in range(50))
    with psycopg2.connect(TEST_DB) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM document_updates WHERE file_id = %s", (fid,))
        doc = Doc()
        doc.get("content", type=Text).insert(0, legacy)  # bypass normalisation on purpose
        cur.execute("UPDATE project_files SET yjs_state = %s, content = %s WHERE id = %s",
                    (doc.get_update(), legacy, fid))
    a = await YClient(server, fid, owner.token).connect()
    await asyncio.wait_for(a.synced.wait(), 10)
    assert "\r" not in a.value and a.value.count("\n") == 50
    # an edit at the start of line 40 (as a browser would compute it) lands exactly there
    pos = a.value.index("line 40 ")
    await a.insert(pos, "INSERTED ")
    await a.close()
    expected = legacy.replace("\r\n", "\n").replace("line 40 ", "INSERTED line 40 ")
    assert await wait_for(lambda: owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"] == expected, 10)
    assert ydoc.normalize_newlines("a\r\nb\rc") == "a\nb\nc"


async def test_pure_deletions_are_saved_and_relayed(make_client, server):
    """Deleting text adds no new CRDT items, so it does not move the state vector;
    it must still be persisted, sent to other editors, and used by the next compile."""
    owner, editor, pid, fid = _setup(make_client)
    a = await YClient(server, fid, owner.token, "a").connect()
    b = await YClient(server, fid, editor.token, "b").connect()
    await asyncio.wait_for(asyncio.gather(a.synced.wait(), b.synced.wait()), 10)
    await a.insert(0, "% DELETE-ME marker line\n")
    assert await wait_for(lambda: "DELETE-ME" in b.value)
    # now a selection + Backspace: one update containing only a deletion
    start = len(a.value[: a.value.index("% DELETE-ME")].encode())
    n = len("% DELETE-ME marker line\n".encode())
    await a.edit(lambda t: t.__delitem__(slice(start, start + n)))
    assert "DELETE-ME" not in a.value
    assert await wait_for(lambda: "DELETE-ME" not in b.value), "deletion not relayed to the other editor"
    await a.close()
    await b.close()
    content = lambda: owner.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"]  # noqa: E731
    assert await wait_for(lambda: "DELETE-ME" not in content(), 10), "deletion not persisted"
    # a fresh client (after the room may have unloaded) does not get it back either
    c = await YClient(server, fid, owner.token).connect()
    await asyncio.wait_for(c.synced.wait(), 10)
    assert "DELETE-ME" not in c.value
    await c.close()

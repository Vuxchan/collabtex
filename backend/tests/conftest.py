"""Integration test harness.

Spins up the real stack: a freshly migrated PostgreSQL database, Redis, a
uvicorn API server and an ARQ compile worker (local sandbox running the real
TeX Live toolchain). Nothing is mocked.

Required: PostgreSQL + Redis reachable at TEST_DATABASE_URL / TEST_REDIS_URL,
and TeX Live (latexmk, pdflatex, xelatex, lualatex, biber) on PATH for the
compile tests.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import psycopg2
import pytest

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/collabtex_test")
TEST_REDIS = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
TEST_SECRET = "test-secret-key-for-pytest-only-0123456789abcdef"

# In-process imports of app modules (unit tests) need a valid configuration too.
os.environ.setdefault("COLLABTEX_DATABASE_URL", TEST_DB)
os.environ.setdefault("COLLABTEX_REDIS_URL", TEST_REDIS)
os.environ.setdefault("COLLABTEX_SECRET_KEY", TEST_SECRET)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _reset_db() -> None:
    conn = psycopg2.connect(TEST_DB)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    conn.close()


@pytest.fixture(scope="session")
def stack_env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("collabtex")
    port = _free_port()
    env = {
        **os.environ,
        "COLLABTEX_ENV": "test",
        "COLLABTEX_DATABASE_URL": TEST_DB,
        "COLLABTEX_REDIS_URL": TEST_REDIS,
        "COLLABTEX_SECRET_KEY": "test-secret-key-" + uuid.uuid4().hex,
        "COLLABTEX_PUBLIC_URL": f"http://127.0.0.1:{port}",
        "COLLABTEX_STORAGE_BACKEND": "local",
        "COLLABTEX_STORAGE_LOCAL_PATH": str(tmp / "storage"),
        "COLLABTEX_COMPILE_WORK_DIR": str(tmp / "compile"),
        # TEST_COMPILE_SANDBOX=docker runs every compile in the real TeX Live
        # container sandbox (needs Docker and the collabtex-texlive image).
        "COLLABTEX_COMPILE_SANDBOX": os.environ.get("TEST_COMPILE_SANDBOX", "local"),
        "COLLABTEX_COMPILE_DOCKER_IMAGE": os.environ.get("TEST_COMPILE_DOCKER_IMAGE", "collabtex-texlive:latest"),
        "COLLABTEX_COMPILE_TIMEOUT_SECONDS": "45",
        "COLLABTEX_WORKER_CONCURRENCY": "4",
        "COLLABTEX_LOG_JSON": "true",
        "COLLABTEX_LOG_LEVEL": "WARNING",
        "COLLABTEX_RATE_LIMIT_AUTH_PER_MINUTE": "1000",
        "COLLABTEX_COLLAB_FLUSH_INTERVAL_SECONDS": "0.5",
        "COLLABTEX_VERSION_SNAPSHOT_INTERVAL_SECONDS": "1",
        "COLLABTEX_MAX_FILE_SIZE_MB": "5",
        "COLLABTEX_MAX_PROJECT_SIZE_MB": "20",
        "COLLABTEX_TEXMFVAR": str(Path(tempfile.gettempdir()) / "collabtex-texmf-var"),
        "PYTHONPATH": str(BACKEND),
    }
    return {"env": env, "port": port, "tmp": tmp}


@pytest.fixture(scope="session")
def server(stack_env):
    env, port = stack_env["env"], stack_env["port"]
    _reset_db()
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env, check=True, capture_output=True
    )
    import redis as _r

    _r.Redis.from_url(TEST_REDIS).flushdb()
    log = open(stack_env["tmp"] / "api.log", "w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError("API did not start: " + (stack_env["tmp"] / "api.log").read_text())
    yield base
    proc.terminate()
    proc.wait(timeout=20)


@pytest.fixture(scope="session")
def worker(stack_env, server):
    if not shutil.which("latexmk"):
        pytest.skip("TeX Live not installed")
    log = open(stack_env["tmp"] / "worker.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "arq", "app.worker.main.WorkerSettings"], cwd=BACKEND,
                            env=stack_env["env"], stdout=log, stderr=subprocess.STDOUT)
    time.sleep(1.5)
    yield proc
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()


class Client:
    """Small authenticated client for tests."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.http = httpx.Client(base_url=base, timeout=60)
        self.user: dict | None = None
        self.token: str | None = None

    def register(self, name: str | None = None) -> "Client":
        email = f"{uuid.uuid4().hex[:10]}@example.com"
        r = self.http.post("/api/auth/register", json={"email": email, "name": name or "Test User",
                                                       "password": "correct horse battery"})
        assert r.status_code == 201, r.text
        self.user = r.json()["user"]
        self.token = r.json()["access_token"]
        return self

    def __getattr__(self, item):
        return getattr(self.http, item)

    def workspace_id(self) -> str:
        return self.http.get("/api/workspaces").json()[0]["id"]

    def create_project(self, template: str = "article", name: str = "Paper", **kw) -> dict:
        r = self.http.post("/api/projects", json={"workspace_id": self.workspace_id(), "name": name,
                                                  "template": template, **kw})
        assert r.status_code == 201, r.text
        return r.json()

    def files(self, pid: str) -> dict[str, dict]:
        return {f["path"]: f for f in self.http.get(f"/api/projects/{pid}/files").json()}

    def compile_and_wait(self, pid: str, timeout: float = 150, **body) -> dict:
        r = self.http.post(f"/api/projects/{pid}/compile", json=body)
        assert r.status_code == 202, r.text
        job_id = r.json()["id"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.http.get(f"/api/projects/{pid}/compiles/{job_id}").json()
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.5)
        raise AssertionError(f"compile {job_id} did not finish")


@pytest.fixture
def client(server) -> Client:
    return Client(server).register("Alice Example")


@pytest.fixture
def make_client(server):
    def factory(name: str = "User") -> Client:
        return Client(server).register(name)

    return factory


EXAMPLES = REPO / "examples"

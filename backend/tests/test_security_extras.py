"""Additional security behaviour: session revocation, invitation limits, download headers,
rate limiting."""
from __future__ import annotations

import uuid

import httpx
import psycopg2
import pytest

from tests.conftest import TEST_DB, TEST_REDIS, Client


def test_password_change_revokes_other_sessions(server):
    a = Client(server).register("Pat")
    email = a.user["email"]
    # A second, independent session (e.g. another device or an attacker's stolen cookie).
    other = httpx.Client(base_url=server)
    assert other.post("/api/auth/login", json={"email": email, "password": "correct horse battery"}).status_code == 200
    assert other.get("/api/auth/me").status_code == 200

    bad = a.post("/api/users/me/password", json={"current_password": "wrong-password", "new_password": "x" * 12})
    assert bad.status_code == 400
    ok = a.post("/api/users/me/password",
                json={"current_password": "correct horse battery", "new_password": "a brand new passphrase"})
    assert ok.status_code == 200

    # The caller stays signed in; every other session is gone (access and refresh).
    assert a.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me").status_code == 401
    assert other.post("/api/auth/refresh").status_code == 401
    # Old password no longer works, new one does.
    assert httpx.post(f"{server}/api/auth/login",
                      json={"email": email, "password": "correct horse battery"}).status_code == 401
    assert httpx.post(f"{server}/api/auth/login",
                      json={"email": email, "password": "a brand new passphrase"}).status_code == 200


def test_invitation_role_ceiling_and_expiry(make_client):
    owner, admin, joiner = make_client("Owner"), make_client("Admin"), make_client("Joiner")
    wid = owner.post("/api/workspaces", json={"name": "Ceiling"}).json()["id"]
    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "admin"}).json()
    assert admin.post(f"/api/invitations/{inv['token']}/accept").status_code == 200

    # An admin cannot mint an invitation above their own role.
    assert admin.post(f"/api/workspaces/{wid}/invitations", json={"role": "owner"}).status_code == 403
    assert admin.post(f"/api/workspaces/{wid}/invitations", json={"role": "editor"}).status_code == 201

    # Expired invitations cannot be accepted.
    inv2 = admin.post(f"/api/workspaces/{wid}/invitations", json={"role": "viewer"}).json()
    with psycopg2.connect(TEST_DB) as conn, conn.cursor() as cur:
        cur.execute("UPDATE invitations SET expires_at = now() - interval '1 minute' WHERE id = %s", (inv2["id"],))
    assert joiner.get(f"/api/invitations/{inv2['token']}").json()["valid"] is False
    assert joiner.post(f"/api/invitations/{inv2['token']}/accept").status_code == 410
    assert joiner.get(f"/api/workspaces/{wid}").status_code == 404


def test_download_headers_prevent_content_sniffing(client):
    pid = client.create_project("blank")["id"]
    files = {"files": ("evil.html", b"<script>alert(1)</script>", "text/html")}
    up = client.post(f"/api/projects/{pid}/files/upload", files=files)
    assert up.status_code in (200, 201), up.text
    fid = client.files(pid)["evil.html"]["id"]
    r = client.get(f"/api/projects/{pid}/files/{fid}/download?inline=true")
    assert r.status_code == 200
    # HTML is never rendered inline from our origin, even when inline is requested.
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    client.post(f"/api/projects/{pid}/files/upload", files={"files": ("img.png", png, "image/png")})
    fid = client.files(pid)["img.png"]["id"]
    assert client.get(f"/api/projects/{pid}/files/{fid}/download").headers["content-disposition"].startswith("attachment")
    r = client.get(f"/api/projects/{pid}/files/{fid}/download?inline=true")
    assert r.headers["content-disposition"].startswith("inline")
    assert "sandbox" in r.headers.get("content-security-policy", "")


@pytest.mark.asyncio
async def test_fixed_window_rate_limiter():
    import os

    os.environ["COLLABTEX_REDIS_URL"] = TEST_REDIS
    from app.redis import rate_limit_hit

    key = f"test:{uuid.uuid4().hex}"
    results = [await rate_limit_hit(key, 5) for _ in range(7)]
    assert [ok for ok, _ in results] == [True] * 5 + [False] * 2
    assert 0 < results[-1][1] <= 60  # Retry-After seconds

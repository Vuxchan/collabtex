"""Authentication, workspaces, invitations and authorization / isolation."""
from __future__ import annotations

import httpx

from tests.conftest import Client


def test_register_login_logout(server):
    c = Client(server).register("Bob")
    me = c.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["name"] == "Bob"
    email = me.json()["email"]
    # login with wrong password fails
    bad = httpx.post(f"{server}/api/auth/login", json={"email": email, "password": "nope-nope"})
    assert bad.status_code == 401
    c2 = httpx.Client(base_url=server)
    ok = c2.post("/api/auth/login", json={"email": email.upper(), "password": "correct horse battery"})
    assert ok.status_code == 200
    assert c2.get("/api/auth/me").status_code == 200
    # refresh rotates tokens and keeps the session
    assert c2.post("/api/auth/refresh").status_code == 200
    assert c2.post("/api/auth/logout").status_code == 200
    assert c2.post("/api/auth/refresh").status_code == 401


def test_unauthenticated_rejected(server):
    assert httpx.get(f"{server}/api/projects").status_code == 401
    assert httpx.get(f"{server}/api/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_duplicate_email_and_weak_password(server):
    c = Client(server).register()
    r = httpx.post(f"{server}/api/auth/register",
                   json={"email": c.user["email"], "name": "X", "password": "another password"})
    assert r.status_code == 409
    r = httpx.post(f"{server}/api/auth/register", json={"email": "short@example.com", "name": "X", "password": "short"})
    assert r.status_code == 422


def test_bearer_token_auth(server):
    c = Client(server).register()
    r = httpx.get(f"{server}/api/auth/me", headers={"Authorization": f"Bearer {c.token}"})
    assert r.status_code == 200


def test_personal_workspace_and_profile(client):
    ws = client.get("/api/workspaces").json()
    assert len(ws) == 1 and ws[0]["role"] == "owner"
    r = client.patch("/api/users/me", json={"name": "Alice Renamed", "avatar_color": "#112233"})
    assert r.status_code == 200 and r.json()["avatar_color"] == "#112233"


def test_cross_origin_post_rejected(client):
    r = client.post("/api/workspaces", json={"name": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_invitation_flow_and_roles(make_client):
    owner = make_client("Owner")
    member = make_client("Member")
    outsider = make_client("Outsider")
    ws = owner.post("/api/workspaces", json={"name": "Lab"}).json()
    wid = ws["id"]
    project = owner.post("/api/projects", json={"workspace_id": wid, "name": "Shared", "template": "blank"}).json()

    # Outsider cannot see the workspace or project (404, not 403: no existence leak)
    assert outsider.get(f"/api/workspaces/{wid}").status_code == 404
    assert outsider.get(f"/api/projects/{project['id']}").status_code == 404

    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "viewer"}).json()
    assert inv["url"].endswith(inv["token"])
    preview = member.get(f"/api/invitations/{inv['token']}").json()
    assert preview["workspace_name"] == "Lab" and preview["valid"]
    assert member.post(f"/api/invitations/{inv['token']}/accept").status_code == 200
    # single-use link
    assert outsider.post(f"/api/invitations/{inv['token']}/accept").status_code == 410

    # Viewer can read but not edit
    pid = project["id"]
    assert member.get(f"/api/projects/{pid}").json()["role"] == "viewer"
    files = member.files(pid)
    main = files["main.tex"]
    assert member.get(f"/api/projects/{pid}/files/{main['id']}/content").status_code == 200
    assert member.put(f"/api/projects/{pid}/files/{main['id']}/content", json={"content": "x"}).status_code == 403
    assert member.post(f"/api/projects/{pid}/compile", json={}).status_code == 403
    assert member.delete(f"/api/projects/{pid}").status_code == 403

    # Promote to editor -> can edit
    assert owner.patch(f"/api/workspaces/{wid}/members/{member.user['id']}", json={"role": "editor"}).status_code == 200
    assert member.put(f"/api/projects/{pid}/files/{main['id']}/content",
                      json={"content": "\\documentclass{article}\\begin{document}Hi\\end{document}"}).status_code == 200
    # Editor cannot manage members or invite
    assert member.post(f"/api/workspaces/{wid}/invitations", json={"role": "viewer"}).status_code == 403
    # Admin cannot create owners
    assert owner.patch(f"/api/workspaces/{wid}/members/{member.user['id']}", json={"role": "admin"}).status_code == 200
    assert member.patch(f"/api/workspaces/{wid}/members/{owner.user['id']}", json={"role": "viewer"}).status_code == 403
    # Last owner cannot leave
    assert owner.delete(f"/api/workspaces/{wid}/members/{owner.user['id']}").status_code == 400


def test_email_bound_invitation(make_client):
    owner = make_client("Owner")
    invited = make_client("Invited")
    other = make_client("Other")
    wid = owner.workspace_id()
    inv = owner.post(f"/api/workspaces/{wid}/invitations",
                     json={"role": "editor", "email": invited.user["email"], "max_uses": 5}).json()
    assert other.post(f"/api/invitations/{inv['token']}/accept").status_code == 403
    assert invited.post(f"/api/invitations/{inv['token']}/accept").status_code == 200
    notes = invited.get("/api/notifications").json()
    assert any(n["kind"] == "invitation" for n in notes)


def test_project_level_invitation(make_client):
    owner = make_client("Owner")
    guest = make_client("Guest")
    wid = owner.workspace_id()
    p1 = owner.create_project("blank", "Visible")
    p2 = owner.create_project("blank", "Hidden")
    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "editor", "project_id": p1["id"]}).json()
    assert guest.post(f"/api/invitations/{inv['token']}/accept").status_code == 200
    ids = {p["id"] for p in guest.get("/api/projects").json()}
    assert p1["id"] in ids and p2["id"] not in ids
    assert guest.get(f"/api/projects/{p2['id']}").status_code == 404
    assert guest.get(f"/api/workspaces/{wid}").status_code == 404  # no workspace access


def test_revoked_invitation(make_client):
    owner = make_client("Owner")
    joiner = make_client("Joiner")
    wid = owner.workspace_id()
    inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": "viewer"}).json()
    assert owner.delete(f"/api/workspaces/{wid}/invitations/{inv['id']}").status_code == 200
    assert joiner.post(f"/api/invitations/{inv['token']}/accept").status_code == 410

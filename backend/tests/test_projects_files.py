"""Project CRUD, file operations, uploads, ZIP import/export, archive protection."""
from __future__ import annotations

import io
import zipfile

import pytest

from tests.conftest import EXAMPLES


def test_templates_listed(client):
    ids = [t["id"] for t in client.get("/api/templates").json()]
    assert {"blank", "article", "thesis", "vietnamese", "beamer", "tikz"} <= set(ids)


def test_project_crud(client):
    p = client.create_project("thesis", "My Thesis")
    pid = p["id"]
    files = client.files(pid)
    assert {"main.tex", "custom.sty", "references.bib", "chapters/introduction.tex",
            "figures/architecture.png", "tables/results.tex", "README.md"} <= set(files)
    assert files["chapters"]["kind"] == "folder"
    assert p["main_file_id"] == files["main.tex"]["id"]
    assert files["figures/architecture.png"]["is_text"] is False

    r = client.patch(f"/api/projects/{pid}", json={"name": "Renamed", "compiler": "lualatex", "auto_compile": True})
    assert r.status_code == 200 and r.json()["name"] == "Renamed" and r.json()["compiler"] == "lualatex"

    dup = client.post(f"/api/projects/{pid}/duplicate").json()
    assert dup["name"] == "Renamed (copy)"
    dup_files = client.files(dup["id"])
    assert set(dup_files) == set(files)
    png_a = client.get(f"/api/projects/{pid}/files/{files['figures/architecture.png']['id']}/download").content
    png_b = client.get(f"/api/projects/{dup['id']}/files/{dup_files['figures/architecture.png']['id']}/download").content
    assert png_a == png_b and png_a.startswith(b"\x89PNG")

    assert client.post(f"/api/projects/{pid}/archive").json()["archived_at"]
    assert pid not in {x["id"] for x in client.get("/api/projects").json()}
    assert pid in {x["id"] for x in client.get("/api/projects?archived=true").json()}
    assert client.post(f"/api/projects/{pid}/unarchive").json()["archived_at"] is None

    assert client.delete(f"/api/projects/{dup['id']}").status_code == 200
    assert client.get(f"/api/projects/{dup['id']}").status_code == 404


def test_file_operations(client):
    pid = client.create_project("blank")["id"]
    folder = client.post(f"/api/projects/{pid}/files", json={"name": "chapters", "kind": "folder"}).json()
    f = client.post(f"/api/projects/{pid}/files",
                    json={"name": "intro.tex", "parent_id": folder["id"], "content": "Intro text"}).json()
    assert f["path"] == "chapters/intro.tex"
    # duplicate name conflict
    r = client.post(f"/api/projects/{pid}/files", json={"name": "intro.tex", "parent_id": folder["id"]})
    assert r.status_code == 409
    # rename + move to root
    r = client.patch(f"/api/projects/{pid}/files/{f['id']}", json={"name": "introduction.tex", "move": True,
                                                                     "parent_id": None})
    assert r.json()["path"] == "introduction.tex"
    # cannot move folder into itself
    sub = client.post(f"/api/projects/{pid}/files", json={"name": "sub", "kind": "folder",
                                                          "parent_id": folder["id"]}).json()
    r = client.patch(f"/api/projects/{pid}/files/{folder['id']}", json={"move": True, "parent_id": sub["id"]})
    assert r.status_code == 400
    # content round-trip with Unicode
    text = "Tiếng Việt — 😀 — \\section{Ä}"
    assert client.put(f"/api/projects/{pid}/files/{f['id']}/content", json={"content": text}).status_code == 200
    assert client.get(f"/api/projects/{pid}/files/{f['id']}/content").json()["content"] == text
    # delete folder recursively
    assert client.delete(f"/api/projects/{pid}/files/{folder['id']}").status_code == 200
    assert set(client.files(pid)) == {"main.tex", "introduction.tex"}


@pytest.mark.parametrize("bad", ["../evil.tex", "a/../../b.tex", "/etc/passwd", "con:tent.tex", "a\\..\\b"])
def test_path_traversal_rejected(client, bad):
    pid = client.create_project("blank")["id"]
    r = client.post(f"/api/projects/{pid}/files/upload", files={"files": (bad, b"x")})
    assert r.status_code == 400, (bad, r.text)
    r = client.post(f"/api/projects/{pid}/files", json={"name": bad})
    assert r.status_code in (400, 422)


def test_upload_with_folders_and_binary(client):
    pid = client.create_project("blank")["id"]
    r = client.post(f"/api/projects/{pid}/files/upload", files=[
        ("files", ("figures/plot.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 100, "image/png")),
        ("files", ("sections/a.tex", "Hello é".encode(), "text/plain")),
        ("files", ("data/table.csv", b"a,b\n1,2\n", "text/csv")),
    ])
    assert r.status_code == 201, r.text
    files = client.files(pid)
    assert files["figures/plot.png"]["is_text"] is False
    assert files["sections/a.tex"]["is_text"] is True
    assert files["data/table.csv"]["is_text"] is True
    # conflict without overwrite
    r = client.post(f"/api/projects/{pid}/files/upload", files={"files": ("sections/a.tex", b"new")})
    assert r.status_code == 409
    r = client.post(f"/api/projects/{pid}/files/upload", files={"files": ("sections/a.tex", b"new")},
                    data={"overwrite": "true"})
    assert r.status_code == 201
    fid = client.files(pid)["sections/a.tex"]["id"]
    assert client.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"] == "new"


def test_file_size_limit(client):
    pid = client.create_project("blank")["id"]
    big = b"0" * (6 * 1024 * 1024)  # test limit is 5 MB
    r = client.post(f"/api/projects/{pid}/files/upload", files={"files": ("big.bin", big)})
    assert r.status_code == 413


def _zip(entries: dict[str, bytes], compression=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for k, v in entries.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_zip_import_export_roundtrip(client):
    src = EXAMPLES / "custom-class"
    entries = {f"custom-class/{p.relative_to(src).as_posix()}": p.read_bytes() for p in src.rglob("*") if p.is_file()}
    entries["custom-class/__MACOSX/._junk"] = b"junk"
    entries["custom-class/main.aux"] = b"build artefact"
    r = client.post("/api/projects/import-zip", data={"workspace_id": client.workspace_id()},
                    files={"file": ("custom-class.zip", _zip(entries), "application/zip")})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    files = client.files(pid)
    assert {"main.tex", "mythesis.cls", "styles/notation.sty", "mystyle.bst", "refs.bib"} <= set(files)
    assert "main.aux" not in files and not any("MACOSX" in k for k in files)
    assert r.json()["main_file_id"] == files["main.tex"]["id"]
    exported = client.get(f"/api/projects/{pid}/export.zip")
    assert exported.status_code == 200
    names = set(zipfile.ZipFile(io.BytesIO(exported.content)).namelist())
    assert {"main.tex", "styles/notation.sty"} <= names


def test_malicious_zip_rejected(client):
    wid = client.workspace_id()
    traversal = _zip({"../../etc/evil.tex": b"x"})
    r = client.post("/api/projects/import-zip", data={"workspace_id": wid},
                    files={"file": ("t.zip", traversal, "application/zip")})
    assert r.status_code == 400 and "Unsafe path" in r.json()["detail"]
    bomb = _zip({"bomb.tex": b"\x00" * (4 * 1024 * 1024)})  # ratio >> 200
    r = client.post("/api/projects/import-zip", data={"workspace_id": wid},
                    files={"file": ("b.zip", bomb, "application/zip")})
    assert r.status_code == 400
    r = client.post("/api/projects/import-zip", data={"workspace_id": wid},
                    files={"file": ("n.zip", b"not a zip", "application/zip")})
    assert r.status_code == 400
    # Symlink entries (e.g. main.tex -> /etc/passwd) are rejected outright.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.tex", "\\documentclass{article}")
        link = zipfile.ZipInfo("secret.tex")
        link.create_system = 3  # Unix
        link.external_attr = (0o120777 << 16)  # S_IFLNK
        zf.writestr(link, "/etc/passwd")
    r = client.post("/api/projects/import-zip", data={"workspace_id": wid},
                    files={"file": ("s.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 400 and "Symbolic link" in r.json()["detail"]


def test_workspace_isolation_of_files(make_client):
    a = make_client("A")
    b = make_client("B")
    pa = a.create_project("article")
    fa = a.files(pa["id"])["main.tex"]
    pb = b.create_project("article")
    # B cannot read A's file via own project id either
    assert b.get(f"/api/projects/{pb['id']}/files/{fa['id']}/content").status_code == 404
    assert b.get(f"/api/projects/{pa['id']}/files/{fa['id']}/content").status_code == 404
    assert b.get(f"/api/projects/{pa['id']}/export.zip").status_code == 404


def test_deleted_file_recoverable(client):
    pid = client.create_project("article")["id"]
    bib = client.files(pid)["references.bib"]
    original = client.get(f"/api/projects/{pid}/files/{bib['id']}/content").json()["content"]
    client.delete(f"/api/projects/{pid}/files/{bib['id']}")
    deleted = client.get(f"/api/projects/{pid}/versions?deleted=true").json()
    assert deleted and deleted[0]["path"] == "references.bib"
    r = client.post(f"/api/projects/{pid}/versions/{deleted[0]['id']}/restore")
    assert r.status_code == 200
    restored = client.files(pid)["references.bib"]
    assert client.get(f"/api/projects/{pid}/files/{restored['id']}/content").json()["content"] == original

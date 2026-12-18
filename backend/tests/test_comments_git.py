"""Comments, replies, mentions, notifications; GitHub sync logic; unit tests for parsers."""
from __future__ import annotations

import base64
import io
import json
import zipfile

import httpx
import pytest

from app.paths import PathError, normalize_rel_path
from app.services.texlog import parse_blg, parse_latex_log


def test_comment_thread_mentions_and_resolve(make_client):
    owner = make_client("Owner Person")
    bob = make_client("Bob Builder")
    viewer = make_client("Vera Viewer")
    wid = owner.workspace_id()
    for c, role in ((bob, "editor"), (viewer, "viewer")):
        inv = owner.post(f"/api/workspaces/{wid}/invitations", json={"role": role}).json()
        c.post(f"/api/invitations/{inv['token']}/accept")
    pid = owner.create_project("article")["id"]
    fid = owner.files(pid)["main.tex"]["id"]

    # inline comment anchored to a source range
    r = owner.post(f"/api/projects/{pid}/comments", json={
        "body": f"@{bob.user['email']} please check this equation",
        "file_id": fid, "anchor": {"start": "AQID", "end": "BAUG", "line": 24, "quote": "e^{i\\pi}"}})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["anchor"]["line"] == 24
    # project-level discussion (no file)
    assert owner.post(f"/api/projects/{pid}/comments", json={"body": "General discussion"}).status_code == 201

    notes = bob.get("/api/notifications").json()
    assert any(n["kind"] == "mention" and n["payload"]["comment_id"] == cid for n in notes)
    assert bob.get("/api/notifications/unread-count").json()["count"] >= 1

    # viewers can take part in review threads
    r = viewer.post(f"/api/projects/{pid}/comments/{cid}/replies", json={"body": "Looks fine to me @Bob"})
    assert r.status_code == 201 and len(r.json()["replies"]) == 1
    owner_notes = owner.get("/api/notifications").json()
    assert any(n["kind"] == "comment_reply" for n in owner_notes)

    # viewer (not author) cannot resolve; editor can; reopen works
    assert viewer.patch(f"/api/projects/{pid}/comments/{cid}", json={"resolved": True}).status_code == 403
    assert bob.patch(f"/api/projects/{pid}/comments/{cid}", json={"resolved": True}).json()["resolved_at"]
    assert len(owner.get(f"/api/projects/{pid}/comments?resolved=false").json()) == 1
    assert bob.patch(f"/api/projects/{pid}/comments/{cid}", json={"resolved": False}).json()["resolved_at"] is None
    # only author edits body
    assert bob.patch(f"/api/projects/{pid}/comments/{cid}", json={"body": "hijack"}).status_code == 403
    assert len(owner.get(f"/api/projects/{pid}/comments?file_id={fid}").json()) == 1

    assert bob.post("/api/notifications/read-all").status_code == 200
    assert bob.get("/api/notifications/unread-count").json()["count"] == 0
    # outsiders see nothing
    stranger = make_client("Stranger")
    assert stranger.get(f"/api/projects/{pid}/comments").status_code == 404


def test_manual_version_and_restore(client):
    pid = client.create_project("article")["id"]
    fid = client.files(pid)["main.tex"]["id"]
    original = client.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"]
    v = client.post(f"/api/projects/{pid}/files/{fid}/versions", json={"label": "Submitted draft"}).json()
    assert v["label"] == "Submitted draft"
    client.put(f"/api/projects/{pid}/files/{fid}/content", json={"content": "oops, everything deleted"})
    assert client.post(f"/api/projects/{pid}/versions/{v['id']}/restore").status_code == 200
    assert client.get(f"/api/projects/{pid}/files/{fid}/content").json()["content"] == original
    # the overwritten state was itself preserved before restoring
    kinds = [x["kind"] for x in client.get(f"/api/projects/{pid}/versions?file_id={fid}").json()]
    assert "restore" in kinds and "manual" in kinds


# ---------------------------------------------------------------- GitHub (API contract)
class FakeGitHub:
    """In-process stand-in for the GitHub REST API used to verify the push/import call sequence."""

    def __init__(self) -> None:
        self.refs = {"main": "c0"}
        self.trees: dict[str, list] = {}
        self.commits: dict[str, dict] = {"c0": {"tree": None, "parents": []}}
        self.blobs: dict[str, bytes] = {}
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append(f"{method} {path}")
        assert request.headers["authorization"] == "Bearer ghp_test"
        if path == "/repos/me/paper" and method == "GET":
            return httpx.Response(200, json={"default_branch": "main"})
        if path.startswith("/repos/me/paper/git/ref/heads/"):
            br = path.rsplit("/", 1)[1]
            if br in self.refs:
                return httpx.Response(200, json={"object": {"sha": self.refs[br]}})
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/me/paper/git/blobs":
            sha = f"b{len(self.blobs)}"
            self.blobs[sha] = base64.b64decode(json.loads(request.content)["content"])
            return httpx.Response(201, json={"sha": sha})
        if path == "/repos/me/paper/git/trees":
            sha = f"t{len(self.trees)}"
            self.trees[sha] = json.loads(request.content)["tree"]
            return httpx.Response(201, json={"sha": sha})
        if path == "/repos/me/paper/git/commits":
            body = json.loads(request.content)
            sha = f"c{len(self.commits)}"
            self.commits[sha] = body
            return httpx.Response(201, json={"sha": sha})
        if path.startswith("/repos/me/paper/git/refs/heads/") and method == "PATCH":
            self.refs[path.rsplit("/", 1)[1]] = json.loads(request.content)["sha"]
            return httpx.Response(200, json={})
        if path == "/repos/me/paper/git/refs" and method == "POST":
            body = json.loads(request.content)
            self.refs[body["ref"].split("/")[-1]] = body["sha"]
            return httpx.Response(201, json={})
        if path == "/repos/me/paper/zipball/main":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("me-paper-abc123/main.tex", "\\documentclass{article}\\begin{document}GH\\end{document}")
                z.writestr("me-paper-abc123/figs/a.png", b"\x89PNG\r\n\x1a\n\x00\x01")
            return httpx.Response(200, content=buf.getvalue())
        return httpx.Response(404, json={"message": f"unhandled {method} {path}"})


@pytest.fixture
def fake_github(monkeypatch):
    fake = FakeGitHub()
    from app.services import github as gh

    def client(token):
        return httpx.AsyncClient(base_url="https://api.github.test", headers=gh._headers(token),
                                 transport=httpx.MockTransport(fake.handler))

    monkeypatch.setattr(gh, "_client", client)
    return fake


async def test_github_push_snapshot(fake_github):
    from app.services import github as gh

    files = [("main.tex", b"\\documentclass{article}"), ("figs/a.png", b"\x89PNG\x00\x01")]
    sha = await gh.push_snapshot("me/paper", "main", "ghp_test", files, "msg")
    assert fake_github.refs["main"] == sha
    commit = fake_github.commits[sha]
    assert commit["parents"] == ["c0"] and commit["message"] == "msg"
    tree = fake_github.trees[commit["tree"]]
    by_path = {t["path"]: t for t in tree}
    assert by_path["main.tex"]["content"] == "\\documentclass{article}"  # text inline
    assert fake_github.blobs[by_path["figs/a.png"]["sha"]] == b"\x89PNG\x00\x01"  # binary as blob
    # new branch is created from the default branch
    sha2 = await gh.push_snapshot("me/paper", "draft", "ghp_test", files, "msg2")
    assert fake_github.refs["draft"] == sha2 and fake_github.commits[sha2]["parents"] == [sha]


async def test_github_download(fake_github):
    from app.services import github as gh
    from app.services.archive import read_zip

    data, ref = await gh.download_zip("me/paper", None, "ghp_test")
    entries = dict(read_zip(data))
    assert ref == "main" and set(entries) == {"main.tex", "figs/a.png"}


# ---------------------------------------------------------------- unit tests
@pytest.mark.parametrize("path,ok", [
    ("main.tex", "main.tex"), ("./a/b.tex", "a/b.tex"), ("a//b.tex", "a/b.tex"),
    ("../x", None), ("/etc/passwd", None), ("a/../../x", None), ("C:/x", None), ("a\x00b", None),
])
def test_normalize_rel_path(path, ok):
    if ok is None:
        with pytest.raises(PathError):
            normalize_rel_path(path)
    else:
        assert normalize_rel_path(path) == ok


def test_log_parser():
    log = """This is pdfTeX
(./main.tex
LaTeX2e <2023-11-01>
(/usr/share/texlive/texmf-dist/tex/latex/base/article.cls
Document Class: article 2023/05/17 v1.4n Standard LaTeX document class
) (./chapters/intro.tex
./chapters/intro.tex:7: Undefined control sequence.
l.7 \\foo
         {bar}
LaTeX Warning: Citation `x' on page 1 undefined on input line 9.
)
Overfull \\hbox (12.0pt too wide) in paragraph at lines 20--22
! LaTeX Error: Environment foo undefined.

See the LaTeX manual or LaTeX Companion for explanation.
l.30 \\begin{foo}

Package hyperref Warning: Token not allowed in a PDF string (Unicode):
(hyperref)                removing `math shift' on input line 41.

)"""
    d = parse_latex_log(log)
    errs = [x for x in d if x.severity == "error"]
    assert errs[0].file == "chapters/intro.tex" and errs[0].line == 7 and errs[0].context == "\\foo"
    assert errs[1].message.startswith("LaTeX Error: Environment foo") and errs[1].file == "main.tex" and errs[1].line == 30
    warns = [x for x in d if x.severity == "warning"]
    assert warns[0].file == "chapters/intro.tex" and warns[0].line == 9
    assert warns[1].message.startswith("hyperref:") and warns[1].line == 41 and "removing" in warns[1].message
    assert any(x.severity == "info" and x.line == 20 and x.file == "main.tex" for x in d)


def test_blg_parsers():
    biber = "[0] Config.pm:307> INFO - This is Biber 2.19\n[12] Biber.pm:1> ERROR - Cannot find 'refs.bib'!\n[13] Utils.pm:1> WARN - Duplicate entry key 'a'"
    d = parse_blg(biber, "biber")
    assert [x.severity for x in d] == ["error", "warning"]
    bib = "This is BibTeX\nI couldn't open database file refs.bib\nWarning--empty year in doe"
    d = parse_blg(bib, "bibtex")
    assert [x.severity for x in d] == ["error", "warning"]


def test_latexmk_output_surfaces_tool_failures():
    """Real output from an ARM64 host where biber could not unpack itself: the TeX
    log has no errors, so without this the job showed "0 errors"."""
    from app.services.texlog import parse_latexmk_output

    out = (
        "Latexmk: Run number 1 of rule 'biber Report_DACN'\n"
        "IO error: write error during copy : No space left on device\n at -e line 614.\n"
        "Warning: unable to close filehandle $fh properly: No space left on device at PAR.pm line 626.\n"
        "Can't extract script/main.pl:  at /loader/PAR.pm line 626.\n"
        "Latexmk: Error return from 'biber Report_DACN'\n"
        "Latexmk: Could not open biber log file 'Report_DACN.blg'\n"
        "Latexmk: Run number 2 of rule 'pdflatex'\n"
        "Latexmk: Error return from 'biber Report_DACN'\n"
    )
    diags = parse_latexmk_output(out)
    assert len(diags) == 1  # deduplicated per rule
    d = diags[0]
    assert d.severity == "error" and d.source == "biber"
    assert "Can't extract" in d.message or "No space left" in d.message
    assert parse_latexmk_output("Latexmk: All targets are up-to-date\n") == []

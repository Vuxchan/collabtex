"""Real compilation through the queue + worker + sandboxed TeX Live (no fakes)."""
from __future__ import annotations

import concurrent.futures
import gzip
import os
import signal
import subprocess
import sys
import time

import pytest

from tests.conftest import BACKEND, EXAMPLES

pytestmark = pytest.mark.usefixtures("worker")


def _upload_example(client, folder: str, compiler: str | None = None) -> str:
    pid = client.create_project("blank", name=folder, **({"compiler": compiler} if compiler else {}))["id"]
    main = client.files(pid)["main.tex"]
    client.delete(f"/api/projects/{pid}/files/{main['id']}")
    root = EXAMPLES / folder
    files = [("files", (p.relative_to(root).as_posix(), p.read_bytes())) for p in root.rglob("*") if p.is_file()]
    assert client.post(f"/api/projects/{pid}/files/upload", files=files).status_code == 201
    new_main = client.files(pid)["main.tex"]
    client.patch(f"/api/projects/{pid}", json={"main_file_id": new_main["id"]})
    return pid


def _pdf(client, pid, job) -> bytes:
    r = client.get(f"/api/projects/{pid}/compiles/{job['id']}/artifacts/pdf")
    assert r.status_code == 200
    assert r.content.startswith(b"%PDF")
    return r.content


def _log(client, pid, job) -> str:
    return client.get(f"/api/projects/{pid}/compiles/{job['id']}/artifacts/log").text


def test_pdflatex_bibtex_article(client):
    pid = client.create_project("article")["id"]
    job = client.compile_and_wait(pid)
    assert job["status"] == "success", job
    _pdf(client, pid, job)
    log = _log(client, pid, job)
    assert "Citation `knuth1984' undefined" not in log  # bibtex ran and LaTeX was re-run
    assert "There were undefined references" not in log
    kinds = {a["kind"] for a in job["artifacts"]}
    assert {"pdf", "log", "synctex", "output"} <= kinds


def test_thesis_biber_tikz_multifile(client):
    pid = client.create_project("thesis")["id"]
    job = client.compile_and_wait(pid)
    assert job["status"] == "success", job
    pdf = _pdf(client, pid, job)
    assert len(pdf) > 10000
    log = _log(client, pid, job)
    assert "undefined" not in log.lower().split("biblatex")[-1] or "Please (re)run Biber" not in log
    assert any(a["kind"] == "blg" for a in job["artifacts"])  # biber log captured


def test_xelatex_vietnamese(client):
    # Non-ASCII project name: exercises Content-Disposition encoding (RFC 5987).
    p = client.create_project("vietnamese", name="Báo cáo tiếng Việt")
    assert p["compiler"] == "xelatex"
    job = client.compile_and_wait(p["id"])
    assert job["status"] == "success", job
    _pdf(client, p["id"], job)
    r = client.get(f"/api/projects/{p['id']}/compiles/{job['id']}/artifacts/pdf?download=true")
    assert "filename*=UTF-8''B%C3%A1o" in r.headers["content-disposition"]
    assert client.get(f"/api/projects/{p['id']}/export.zip").status_code == 200
    assert "Missing character" not in _log(client, p["id"], job)


def test_lualatex_tikz_pgfplots(client):
    p = client.create_project("tikz")
    assert p["compiler"] == "lualatex"
    job = client.compile_and_wait(p["id"])
    assert job["status"] == "success", job
    _pdf(client, p["id"], job)


def test_lualatex_unicode(client):
    pid = _upload_example(client, "unicode-lualatex", "lualatex")
    job = client.compile_and_wait(pid)
    assert job["status"] == "success", job
    assert "Missing character" not in _log(client, pid, job)


def test_custom_class_sty_bst(client):
    pid = _upload_example(client, "custom-class")
    job = client.compile_and_wait(pid)
    assert job["status"] == "success", job
    log = _log(client, pid, job)
    assert "mythesis.cls" in log and "notation.sty" in log


def test_beamer(client):
    pid = client.create_project("beamer")["id"]
    assert client.compile_and_wait(pid)["status"] == "success"


def test_failure_diagnostics_and_previous_pdf_preserved(client):
    pid = client.create_project("blank")["id"]
    ok = client.compile_and_wait(pid)
    assert ok["status"] == "success"
    main = client.files(pid)["main.tex"]
    broken = "\\documentclass{article}\n\\begin{document}\nHello \\undefinedmacro{x}.\nSee \\ref{nope}.\n\\end{document}\n"
    client.put(f"/api/projects/{pid}/files/{main['id']}/content", json={"content": broken})
    bad = client.compile_and_wait(pid)
    assert bad["status"] == "failed"
    errors = [d for d in bad["diagnostics"] if d["severity"] == "error"]
    assert errors and errors[0]["file"] == "main.tex" and errors[0]["line"] == 3
    assert "Undefined control sequence" in errors[0]["message"]
    warnings = [d for d in bad["diagnostics"] if d["severity"] == "warning"]
    assert any("nope" in w["message"] for w in warnings)
    # nonstopmode skipped the error and still produced a PDF, which is kept
    assert any(a["kind"] == "pdf" for a in bad["artifacts"])
    _pdf(client, pid, bad)
    # the last successful PDF is still retrievable
    latest_ok = client.get(f"/api/projects/{pid}/compiles/latest?successful=true").json()
    assert latest_ok["id"] == ok["id"]
    _pdf(client, pid, latest_ok)


def test_errors_in_included_file_point_to_that_file(client):
    pid = client.create_project("thesis")["id"]
    f = client.files(pid)["chapters/methodology.tex"]
    client.put(f"/api/projects/{pid}/files/{f['id']}/content",
               json={"content": "\\chapter{Methodology}\nLine two\n\\badcommand\n"})
    job = client.compile_and_wait(pid)
    err = next(d for d in job["diagnostics"] if d["severity"] == "error")
    assert err["file"] == "chapters/methodology.tex" and err["line"] == 3


def test_security_probe_blocked(client):
    pid = _upload_example(client, "security-probe")
    job = client.compile_and_wait(pid)
    assert job["status"] == "failed"
    log = _log(client, pid, job)
    # The probe really inspected its environment...
    assert "PROBE-ENV:" in log
    # ...and found no application configuration or secrets in it (the worker
    # runs with COLLABTEX_SECRET_KEY=test-secret-key-..., a DB URL, Redis URL).
    for leaked in ("COLLABTEX_", "test-secret-key", "postgresql", "redis://", "S3_SECRET"):
        assert leaked not in log, f"{leaked!r} leaked into the compile sandbox"
    # Shell escape disabled; writing outside the project is refused.
    assert "runsystem(touch pwned-by-shell-escape)...disabled" in log
    assert any("can't write on file" in d["message"] for d in job["diagnostics"])


def test_main_file_in_subfolder(client):
    pid = client.create_project("blank")["id"]
    folder = client.post(f"/api/projects/{pid}/files", json={"name": "paper", "kind": "folder"}).json()
    client.post(f"/api/projects/{pid}/files", json={"name": "body.tex", "parent_id": folder["id"],
                                                     "content": "Body from \\texttt{paper/body.tex}."})
    m = client.post(f"/api/projects/{pid}/files", json={
        "name": "root.tex", "parent_id": folder["id"],
        "content": "\\documentclass{article}\\begin{document}\\input{body}\\end{document}"}).json()
    job = client.compile_and_wait(pid, main_file_id=m["id"])
    assert job["status"] == "success", job
    assert job["main_file"] == "paper/root.tex"


def test_concurrent_compiles(make_client):
    clients = [make_client(f"U{i}") for i in range(6)]
    pids = [c.create_project("article")["id"] for c in clients]
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        jobs = list(ex.map(lambda cp: cp[0].compile_and_wait(cp[1]), zip(clients, pids)))
    assert all(j["status"] == "success" for j in jobs), [j["status"] for j in jobs]
    # Jobs overlapped (worker concurrency 4): at least two were running at the same time
    spans = sorted((j["started_at"], j["finished_at"]) for j in jobs)
    assert any(spans[i + 1][0] < spans[i][1] for i in range(len(spans) - 1))
    assert time.time() - t0 < 150


def test_no_compile_quota(client):
    pid = client.create_project("blank")["id"]
    statuses = [client.compile_and_wait(pid)["status"] for _ in range(8)]
    assert statuses == ["success"] * 8


def test_superseded_jobs_coalesced(client):
    pid = client.create_project("article")["id"]
    ids = [client.post(f"/api/projects/{pid}/compile", json={}).json()["id"] for _ in range(5)]
    deadline = time.time() + 120
    while time.time() < deadline:
        jobs = {j["id"]: j for j in client.get(f"/api/projects/{pid}/compiles").json()}
        if all(jobs[i]["status"] not in ("queued", "running") for i in ids):
            break
        time.sleep(0.5)
    assert jobs[ids[-1]]["status"] == "success"
    assert sum(1 for i in ids if jobs[i]["status"] == "cancelled") >= 1


def test_synctex_forward_and_inverse(client):
    pid = client.create_project("article")["id"]
    job = client.compile_and_wait(pid)
    assert job["status"] == "success"
    raw = client.get(f"/api/projects/{pid}/compiles/{job['id']}/artifacts/synctex").content
    assert gzip.decompress(raw).startswith(b"SyncTeX")
    fwd = client.post(f"/api/projects/{pid}/compiles/{job['id']}/synctex/forward",
                      json={"file": "main.tex", "line": 24}).json()
    assert fwd["boxes"] and fwd["boxes"][0]["page"] == 1
    box = fwd["boxes"][0]
    inv = client.post(f"/api/projects/{pid}/compiles/{job['id']}/synctex/inverse",
                      json={"page": 1, "x": box["x"] + 5, "y": box["y"] + box["height"] / 2}).json()
    assert inv["file"] == "main.tex" and abs(inv["line"] - 24) <= 2


def test_timeout_kills_runaway_compile(client, stack_env):
    pid = _upload_example(client, "infinite-loop")
    job = client.compile_and_wait(pid, timeout=200)
    assert job["status"] == "timeout"
    assert not any(stack_env["tmp"].joinpath("compile").glob("*/main.tex"))  # workspace cleaned up


def test_stale_build_files_from_another_install_are_ignored(client):
    """Users often upload their whole local folder, including MiKTeX/TeX Live build
    leftovers. The compile must still succeed and must not reuse the old output."""
    pid = client.create_project("blank")["id"]
    client.delete(f"/api/projects/{pid}/files/{client.files(pid)['main.tex']['id']}")
    main = (r"\documentclass{article}\usepackage[backend=biber]{biblatex}\addbibresource{refs.bib}"
            r"\begin{document}\tableofcontents\section{Fresh}Cite \cite{k}.\printbibliography\end{document}")
    files = [
        ("files", ("report/Report.tex", main.encode())),
        ("files", ("report/refs.bib", b"@book{k, author={A. Author}, title={T}, year={2020}}")),
        # Corrupt / foreign leftovers that break a compile if they are used:
        ("files", ("report/Report.aux", rb"\relax \thisMacroDoesNotExist \@writefile{toc}{\contentsline")),
        ("files", ("report/Report.toc", rb"\contentsline {section}{\numberline {1}Stale}{1}{")),
        ("files", ("report/Report.bbl", rb"\begin{refcontext}[sorting=nty]{}\stalegarbage")),
        ("files", ("report/Report.bcf", b"<?xml version='1.0'?><bcf:controlfile version='0.1'>")),
        ("files", ("report/Report.fdb_latexmk", b"# Fdb version 3\n[\"pdflatex\"] 0 \"x\" \"y\" \"pdflatex\" 0\n")),
        ("files", ("report/Report.pdf", b"%PDF-1.5 stale output from another machine")),
    ]
    assert client.post(f"/api/projects/{pid}/files/upload", files=files).status_code == 201
    fid = client.files(pid)["report/Report.tex"]["id"]
    job = client.compile_and_wait(pid, main_file_id=fid)
    assert job["status"] == "success", job
    pdf = _pdf(client, pid, job)
    assert b"stale output" not in pdf
    log = _log(client, pid, job)
    assert "thisMacroDoesNotExist" not in log


def test_stale_build_file_filter():
    from app.worker.compiler import is_stale_build_file as stale

    for p in ("r/Report.aux", "Report.fdb_latexmk", "x.fls", "x.log", "x.bcf", "x.run.xml",
              "x.toc", "x.lof", "x.synctex.gz", "X.AUX"):
        assert stale(p, "r/Report", has_bib=False), p
    assert stale("r/Report.pdf", "r/Report", has_bib=False)          # old main output
    assert not stale("figures/plot.pdf", "r/Report", has_bib=False)  # PDF figures are inputs
    assert stale("r/Report.bbl", "r/Report", has_bib=True)           # regenerated from .bib
    assert not stale("r/Report.bbl", "r/Report", has_bib=False)      # arXiv-style: .bbl is the source
    for p in ("main.tex", "refs.bib", "style.sty", "my.cls", "plain.bst", "img.png"):
        assert not stale(p, "main", has_bib=True), p


# Keep last: it kills the shared worker process.
def test_worker_crash_recovery(client, stack_env, worker):
    """Kill the worker mid-compile; a new worker must pick the job up and finish it."""
    pid = client.create_project("thesis")["id"]
    worker.send_signal(signal.SIGKILL)
    worker.wait()
    job_id = client.post(f"/api/projects/{pid}/compile", json={}).json()["id"]
    log = open(stack_env["tmp"] / "worker2.log", "w")
    w2 = subprocess.Popen([sys.executable, "-m", "arq", "app.worker.main.WorkerSettings"], cwd=BACKEND,
                          env=stack_env["env"], stdout=log, stderr=subprocess.STDOUT)
    try:
        # Wait until it is running, then crash this worker too
        deadline = time.time() + 60
        while time.time() < deadline:
            if client.get(f"/api/projects/{pid}/compiles/{job_id}").json()["status"] == "running":
                break
            time.sleep(0.2)
        os.kill(w2.pid, signal.SIGKILL)
        w2.wait()
        w3 = subprocess.Popen([sys.executable, "-m", "arq", "app.worker.main.WorkerSettings"], cwd=BACKEND,
                              env={**stack_env["env"]}, stdout=log, stderr=subprocess.STDOUT)
        # Reaper (startup + cron) requeues the stale job once its heartbeat expires
        deadline = time.time() + 400
        status = None
        while time.time() < deadline:
            job = client.get(f"/api/projects/{pid}/compiles/{job_id}").json()
            status = job["status"]
            if status not in ("queued", "running"):
                break
            time.sleep(1)
        assert status == "success", job
        assert job["error_message"] is None
    finally:
        for p in (w2, locals().get("w3")):
            if p and p.poll() is None:
                p.terminate()
                p.wait(timeout=30)

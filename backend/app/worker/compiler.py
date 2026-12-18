"""Compile job execution (runs inside the worker process, never in the API)."""
from __future__ import annotations

import asyncio
import os
import shutil
import socket
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.logging import get_logger
from app.models import CompilationArtifact, CompilationJob, FileKind, JobStatus
from app.paths import PathError, normalize_rel_path
from app.redis import publish_project_event
from app.services import files as fs
from app.services.texlog import parse_blg, parse_latex_log, parse_latexmk_output
from app.storage import Storage
from app.worker.sandbox import Sandbox, latexmk_command

log = get_logger(__name__)
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
MAX_ATTEMPTS = 3
TERMINAL = {JobStatus.success, JobStatus.failed, JobStatus.error, JobStatus.timeout, JobStatus.cancelled}


def safe_join(root: Path, rel: str) -> Path:
    rel = normalize_rel_path(rel)
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise PathError(f"Path escapes workspace: {rel}")
    return p


# Auxiliary files a previous (often local, e.g. MiKTeX) build left behind. They
# are always regenerated, and stale copies from another TeX distribution or
# biblatex version break latexmk/biber, so they are never fed to a compile.
STALE_BUILD_EXTS = (
    ".aux", ".fdb_latexmk", ".fls", ".log", ".blg", ".bcf", ".run.xml", ".out", ".toc",
    ".lof", ".lot", ".lol", ".loa", ".nav", ".snm", ".vrb", ".synctex.gz", ".synctex", ".xdv",
)


def is_stale_build_file(path: str, main_stem: str | None, has_bib: bool) -> bool:
    name = path.lower()
    if name.endswith(STALE_BUILD_EXTS):
        return True
    # A .bbl is regenerated when the project has its bibliography sources; keep
    # it otherwise (e.g. arXiv-style projects that ship only the .bbl).
    if has_bib and name.endswith(".bbl"):
        return True
    # A PDF named like the main document is the old output, not an input.
    return main_stem is not None and name == f"{main_stem}.pdf".lower()


async def write_sources(db: AsyncSession, project_id: uuid.UUID, root: Path,
                        main_file: str | None = None) -> int:
    """Materialize the project's current files (including live CRDT edits) into ``root``."""
    files = await fs.list_files(db, project_id)
    paths = fs.build_paths(files)
    has_bib = any(p.lower().endswith(".bib") for p in paths.values())
    main_stem = os.path.splitext(main_file)[0] if main_file else None
    total = 0
    for f in files:
        if f.kind != FileKind.folder and is_stale_build_file(paths[f.id], main_stem, has_bib):
            continue
        target = safe_join(root, paths[f.id])
        if f.kind == FileKind.folder:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        data = await fs.read_bytes(db, f)
        total += len(data)
        target.write_bytes(data)
    return total


def dir_size(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())


class CompileRunner:
    def __init__(self, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession], storage: Storage) -> None:
        self.s = settings
        self.sm = sessionmaker
        self.storage = storage
        self.sandbox = Sandbox(settings)

    async def _set(self, job_id: uuid.UUID, **values) -> CompilationJob | None:
        async with self.sm() as db:
            job = await db.get(CompilationJob, job_id)
            if job is None:
                return None
            for k, v in values.items():
                setattr(job, k, v)
            await db.commit()
            return job

    async def _status(self, job_id: uuid.UUID) -> JobStatus | None:
        async with self.sm() as db:
            return (await db.execute(select(CompilationJob.status).where(CompilationJob.id == job_id))).scalar_one_or_none()

    async def run(self, job_id: uuid.UUID) -> str:
        # --- claim -----------------------------------------------------------
        async with self.sm() as db:
            job = (await db.execute(select(CompilationJob).where(CompilationJob.id == job_id).with_for_update())).scalar_one_or_none()
            if job is None:
                return "missing"
            if job.status in TERMINAL:
                return f"skip:{job.status.value}"
            if job.attempt >= MAX_ATTEMPTS:
                job.status = JobStatus.error
                job.error_message = "Compilation failed repeatedly (worker crashed or was restarted)"
                job.finished_at = datetime.now(UTC)
                await db.commit()
                await publish_project_event(job.project_id, "compile.finished", {"job_id": str(job.id), "status": "error"})
                return "error:max-attempts"
            job.status = JobStatus.running
            job.attempt += 1
            job.worker_id = WORKER_ID
            job.started_at = datetime.now(UTC)
            job.heartbeat_at = job.started_at
            await db.commit()
            project_id, compiler, main_file, draft = job.project_id, job.compiler.value, job.main_file, job.draft
        await publish_project_event(project_id, "compile.started", {"job_id": str(job_id)})
        log.info("compile.start", job_id=str(job_id), project_id=str(project_id), compiler=compiler)

        workdir = Path(self.s.compile_work_dir).resolve() / str(job_id)
        t0 = time.monotonic()
        heartbeat = asyncio.create_task(self._heartbeat(job_id))
        try:
            return await self._compile(job_id, project_id, compiler, main_file, draft, workdir, t0)
        except asyncio.CancelledError:
            # Graceful shutdown: put the job back so another worker can take it
            await self._set(job_id, status=JobStatus.queued, worker_id=None)
            raise
        except Exception as e:  # noqa: BLE001 - infrastructure error, never a fake success
            log.exception("compile.error", job_id=str(job_id))
            await self._finish(job_id, project_id, JobStatus.error, t0, error_message=f"Internal error: {e}")
            return "error"
        finally:
            heartbeat.cancel()
            shutil.rmtree(workdir, ignore_errors=True)

    async def _heartbeat(self, job_id: uuid.UUID) -> None:
        while True:
            await asyncio.sleep(10)
            try:
                await self._set(job_id, heartbeat_at=datetime.now(UTC))
            except Exception:  # noqa: BLE001
                log.warning("compile.heartbeat_failed", job_id=str(job_id))

    async def _compile(self, job_id, project_id, compiler, main_file, draft, workdir: Path, t0: float) -> str:
        if workdir.exists():
            shutil.rmtree(workdir)
        workdir.mkdir(parents=True)
        async with self.sm() as db:
            total = await write_sources(db, project_id, workdir, main_file)
            await db.rollback()
        if total > self.s.max_project_size:
            await self._finish(job_id, project_id, JobStatus.error, t0, error_message="Project exceeds maximum size")
            return "error"
        main_path = safe_join(workdir, main_file)
        if not main_path.is_file():
            await self._finish(job_id, project_id, JobStatus.failed, t0,
                               error_message=f"Main document '{main_file}' not found")
            return "failed"

        # latexmk is run from the main file's directory so relative \input paths behave as in a normal repo
        rel_dir = os.path.dirname(main_file)
        cwd = workdir / rel_dir if rel_dir else workdir
        cmd = latexmk_command(compiler, os.path.basename(main_file), draft)

        async def cancelled() -> bool:
            return (await self._status(job_id)) == JobStatus.cancelled

        result = await self.sandbox.run(str(cwd) if self.s.compile_sandbox == "local" else str(workdir),
                                        cmd if self.s.compile_sandbox == "local" or not rel_dir
                                        else ["sh", "-c", f'cd "$1" && shift && exec "$@"', "sh", rel_dir, *cmd],
                                        str(job_id), cancelled)
        if result.cancelled:
            return "cancelled"

        stem = os.path.splitext(os.path.basename(main_file))[0]
        pdf = cwd / f"{stem}.pdf"
        logf = cwd / f"{stem}.log"
        synctex = cwd / f"{stem}.synctex.gz"
        diagnostics = []
        log_text = logf.read_text("utf-8", "replace") if logf.is_file() else ""
        diagnostics += [d.to_dict() for d in parse_latex_log(log_text)]
        for tool, ext in (("biber", ".blg"), ("bibtex", ".blg")):
            blg = cwd / f"{stem}{ext}"
            if blg.is_file():
                content = blg.read_text("utf-8", "replace")
                actual = "biber" if "biber" in content.lower()[:500] else "bibtex"
                if actual == tool:
                    diagnostics += [d.to_dict() for d in parse_blg(content, tool)]
        diagnostics += [d.to_dict() for d in parse_latexmk_output(result.output)]
        # Make paths relative to the project root (latexmk ran in main file's dir)
        if rel_dir:
            for d in diagnostics:
                if d.get("file"):
                    d["file"] = os.path.normpath(os.path.join(rel_dir, d["file"]))

        out_size = dir_size(workdir)
        if out_size > self.s.compile_max_output_mb * 1024 * 1024:
            await self._finish(job_id, project_id, JobStatus.error, t0, diagnostics=diagnostics,
                               error_message="Compilation output exceeded the configured size limit")
            return "error"

        # --- store artifacts ------------------------------------------------
        prefix = f"compiles/{project_id}/{job_id}"
        artifacts: list[CompilationArtifact] = []
        for kind, path, ctype in (
            ("pdf", pdf, "application/pdf"),
            ("log", logf, "text/plain; charset=utf-8"),
            ("synctex", synctex, "application/gzip"),
        ):
            if path.is_file():
                key = f"{prefix}/{path.name}"
                await asyncio.to_thread(self.storage.put_file, key, str(path), ctype)
                artifacts.append(CompilationArtifact(job_id=job_id, kind=kind, name=path.name, storage_key=key,
                                                     size=path.stat().st_size, content_type=ctype))
        output_key = f"{prefix}/output.txt"
        await asyncio.to_thread(self.storage.put_bytes, output_key, result.output.encode(), "text/plain; charset=utf-8")
        artifacts.append(CompilationArtifact(job_id=job_id, kind="output", name="output.txt", storage_key=output_key,
                                             size=len(result.output.encode()), content_type="text/plain; charset=utf-8"))
        for blg in cwd.glob("*.blg"):
            key = f"{prefix}/{blg.name}"
            await asyncio.to_thread(self.storage.put_file, key, str(blg), "text/plain; charset=utf-8")
            artifacts.append(CompilationArtifact(job_id=job_id, kind="blg", name=blg.name, storage_key=key,
                                                 size=blg.stat().st_size, content_type="text/plain; charset=utf-8"))

        has_errors = any(d["severity"] == "error" for d in diagnostics)
        if result.timed_out:
            status_ = JobStatus.timeout
            msg = f"Compilation exceeded the {self.s.compile_timeout_seconds}s time limit"
        elif pdf.is_file() and result.exit_code == 0 and not has_errors:
            status_, msg = JobStatus.success, None
        else:
            status_ = JobStatus.failed
            msg = None if has_errors else (
                "Compilation failed" + ("" if pdf.is_file() else " (no PDF produced)") + f", exit code {result.exit_code}"
            )
            if result.exit_code < 0 or result.exit_code in (137, 139):
                msg = "The compiler was terminated (memory or resource limit reached?)"
        await self._finish(job_id, project_id, status_, t0, diagnostics=diagnostics, exit_code=result.exit_code,
                           error_message=msg, artifacts=artifacts)
        return status_.value

    async def _finish(self, job_id, project_id, status_: JobStatus, t0: float, diagnostics=None, exit_code=None,
                      error_message=None, artifacts=None) -> None:
        async with self.sm() as db:
            job = (await db.execute(select(CompilationJob).where(CompilationJob.id == job_id).with_for_update())).scalar_one()
            if job.status == JobStatus.cancelled:
                return
            job.status = status_
            job.diagnostics = diagnostics or []
            job.exit_code = exit_code
            job.error_message = error_message
            job.finished_at = datetime.now(UTC)
            job.duration_ms = int((time.monotonic() - t0) * 1000)
            for a in artifacts or []:
                db.add(a)
            await db.commit()
            await self._prune(db, project_id)
        await publish_project_event(project_id, "compile.finished", {"job_id": str(job_id), "status": status_.value})
        log.info("compile.finish", job_id=str(job_id), status=status_.value, duration_ms=int((time.monotonic() - t0) * 1000))

    async def _prune(self, db: AsyncSession, project_id: uuid.UUID) -> None:
        """Keep the last N jobs per project (and always the latest successful one)."""
        keep = self.s.compile_history_keep
        jobs = (await db.execute(
            select(CompilationJob).where(CompilationJob.project_id == project_id).order_by(CompilationJob.created_at.desc())
        )).scalars().all()
        latest_success = next((j.id for j in jobs if j.status == JobStatus.success), None)
        old = [j for j in jobs[keep:] if j.id != latest_success and j.status in TERMINAL]
        for j in old:
            await asyncio.to_thread(self.storage.delete_prefix, f"compiles/{project_id}/{j.id}/")
            await db.delete(j)
        if old:
            await db.commit()

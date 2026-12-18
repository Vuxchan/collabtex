"""Isolated execution of untrusted TeX workloads.

Two backends:

``docker`` (recommended for production)
    Each compile runs in a fresh, ephemeral container: no network, read-only
    root filesystem, all capabilities dropped, ``no-new-privileges``, non-root
    uid, memory/CPU/pids/file-size limits and a wall-clock timeout. Only the
    job directory is mounted. The Docker socket is used by the (trusted) worker
    process only and is never visible inside the compile container.

``local``
    Runs the TeX toolchain as a subprocess of the worker with POSIX rlimits
    (address space, CPU time, file size, process count, no core dumps), its own
    session/process group (killed as a whole on timeout), a scrubbed
    environment and, when the worker runs as root, a dedicated unprivileged
    uid/gid. Intended for development, CI and single-tenant installs. The
    worker container itself must run without secrets in its environment and on
    a network that only reaches Redis/Postgres/object storage.
"""
from __future__ import annotations

import asyncio
import os
import resource
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.config import Settings
from app.logging import get_logger

log = get_logger(__name__)

# TeX hardening via kpathsea environment overrides:
#  * no \write18 (shell escape) at all
#  * "paranoid" file access: no absolute paths, no "..", no hidden files
#  * long log lines so the parser sees complete messages
TEX_ENV = {
    "shell_escape": "f",
    "openout_any": "p",
    "openin_any": "p",
    "max_print_line": "10000",
    "error_line": "254",
    "half_error_line": "238",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "SOURCE_DATE_EPOCH": "",
}


@dataclass
class SandboxResult:
    exit_code: int
    timed_out: bool
    cancelled: bool
    output: str


def latexmk_command(compiler: str, main_file: str, draft: bool = False) -> list[str]:
    engine_flag = {"pdflatex": "-pdf", "xelatex": "-xelatex", "lualatex": "-lualatex"}[compiler]
    cmd = [
        "latexmk",
        "-norc",  # never execute project-supplied latexmkrc (Perl code)
        engine_flag,
        "-f",
        "-interaction=nonstopmode",
        "-file-line-error",
        "-synctex=1",
        "-no-shell-escape",
        "-bibtex",
        "-quiet",
    ]
    if draft:
        # Fast draft: images replaced by boxes (no PDF image inclusion)
        cmd.append("-usepretex=\\PassOptionsToPackage{draft}{graphicx}")
    cmd.append(main_file)
    return cmd


class Sandbox:
    def __init__(self, settings: Settings) -> None:
        self.s = settings

    async def run(self, workdir: str, cmd: list[str], job_id: str,
                  is_cancelled: Callable[[], Awaitable[bool]] | None = None) -> SandboxResult:
        if self.s.compile_sandbox == "docker":
            return await self._run_docker(workdir, cmd, job_id, is_cancelled)
        return await self._run_local(workdir, cmd, is_cancelled)

    # ------------------------------------------------------------------ local
    def _preexec(self) -> Callable[[], None]:
        s = self.s
        mem = s.compile_memory_mb * 1024 * 1024
        fsize = s.compile_disk_mb * 1024 * 1024
        cpu = int(s.compile_timeout_seconds * max(1.0, s.compile_cpus)) + 5
        uid, gid = s.compile_uid, s.compile_gid

        def fn() -> None:
            os.setsid()
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
            if os.geteuid() == 0 and uid is not None:
                os.setgroups([])
                os.setgid(gid if gid is not None else uid)
                os.setuid(uid)
            if os.geteuid() != 0:
                try:
                    resource.setrlimit(resource.RLIMIT_NPROC, (s.compile_pids_limit, s.compile_pids_limit))
                except (ValueError, OSError):
                    pass
            os.umask(0o077)

        return fn

    def _local_env(self, workdir: str) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("COLLABTEX_TEX_PATH", "/usr/local/texlive/bin/x86_64-linux:/usr/local/bin:/usr/bin:/bin"),
            "HOME": workdir,
            "TMPDIR": workdir,
            "TEXMFOUTPUT": workdir,
            **TEX_ENV,
        }
        cache = os.environ.get("COLLABTEX_TEXMFVAR")
        if cache:
            env["TEXMFVAR"] = cache
        return {k: v for k, v in env.items() if v != ""}

    async def _run_local(self, workdir, cmd, is_cancelled) -> SandboxResult:
        if self.s.compile_uid is not None and os.geteuid() == 0:
            os.chown(workdir, self.s.compile_uid, self.s.compile_gid or self.s.compile_uid)
            for root, dirs, files in os.walk(workdir):
                for n in dirs + files:
                    os.chown(os.path.join(root, n), self.s.compile_uid, self.s.compile_gid or self.s.compile_uid)
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=workdir, env=self._local_env(workdir), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, preexec_fn=self._preexec(),
        )

        def kill() -> None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        return await self._supervise(proc, kill, is_cancelled)

    async def _supervise(self, proc, kill, is_cancelled) -> SandboxResult:
        out_chunks: list[bytes] = []
        max_out = 2 * 1024 * 1024

        async def reader():
            assert proc.stdout is not None
            total = 0
            while True:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                if total < max_out:
                    out_chunks.append(chunk[: max_out - total])
                total += len(chunk)

        read_task = asyncio.create_task(reader())
        deadline = asyncio.get_running_loop().time() + self.s.compile_timeout_seconds
        timed_out = cancelled = False
        while True:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
                break
            except TimeoutError:
                pass
            if asyncio.get_running_loop().time() > deadline:
                timed_out = True
            elif is_cancelled is not None and await is_cancelled():
                cancelled = True
            if timed_out or cancelled:
                kill()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=10)
                except TimeoutError:
                    pass
                break
        try:
            await asyncio.wait_for(read_task, timeout=5)
        except TimeoutError:
            read_task.cancel()
        return SandboxResult(proc.returncode if proc.returncode is not None else -9, timed_out, cancelled,
                             b"".join(out_chunks).decode("utf-8", "replace"))

    # ----------------------------------------------------------------- docker
    def docker_args(self, workdir: str, cmd: list[str], job_id: str) -> list[str]:
        s = self.s
        host_dir = workdir
        if s.compile_host_work_dir:
            rel = os.path.relpath(workdir, os.path.abspath(s.compile_work_dir))
            host_dir = os.path.join(s.compile_host_work_dir, rel)
        uid = s.compile_uid if s.compile_uid is not None else 1000
        gid = s.compile_gid if s.compile_gid is not None else uid
        args = [
            "docker", "run", "--rm", "--name", f"ctx-compile-{job_id}",
            "--network", "none",
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=256m",
            # biber (PAR-packed) must unpack and exec its own interpreter. TeX
            # cannot write here (openout_any=p forbids absolute paths). The
            # unpacked size is ~118 MB on x86_64 and larger on aarch64, so leave
            # generous headroom; tmpfs only uses memory for what is written.
            "--tmpfs", "/var/tmp/par:rw,exec,nosuid,nodev,size=512m,mode=1777",
            "-e", "PAR_GLOBAL_TEMP=/var/tmp/par",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(s.compile_pids_limit),
            "--memory", f"{s.compile_memory_mb}m",
            "--memory-swap", f"{s.compile_memory_mb}m",
            "--cpus", str(s.compile_cpus),
            "--ulimit", f"fsize={s.compile_disk_mb * 1024 * 1024}",
            "--ulimit", "core=0",
            "--user", f"{uid}:{gid}",
            "--label", "collabtex.compile=1",
            "-v", f"{host_dir}:/work:rw",
            "-w", "/work",
            "-e", "HOME=/tmp",
            "-e", "TEXMFOUTPUT=/work",
        ]
        if s.compile_docker_runtime:
            args += ["--runtime", s.compile_docker_runtime]
        for k, v in TEX_ENV.items():
            if v:
                args += ["-e", f"{k}={v}"]
        args.append(s.compile_docker_image)
        return args + cmd

    async def _run_docker(self, workdir, cmd, job_id, is_cancelled) -> SandboxResult:
        uid = self.s.compile_uid if self.s.compile_uid is not None else 1000
        gid = self.s.compile_gid if self.s.compile_gid is not None else uid
        for root, dirs, files in os.walk(workdir):
            for n in [root, *[os.path.join(root, d) for d in dirs], *[os.path.join(root, f) for f in files]]:
                try:
                    os.chown(n, uid, gid)
                except PermissionError:
                    os.chmod(n, 0o777 if os.path.isdir(n) else 0o666)
        args = self.docker_args(workdir, cmd, job_id)
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        name = f"ctx-compile-{job_id}"

        def kill() -> None:
            asyncio.get_running_loop().create_task(
                (asyncio.create_subprocess_exec("docker", "kill", name, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.DEVNULL))
            )
            try:
                proc.kill()
            except ProcessLookupError:
                pass

        return await self._supervise(proc, kill, is_cancelled)

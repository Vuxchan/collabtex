"""ZIP import/export with protection against malicious archives.

Defences: entry-count limit, total uncompressed size limit (measured while
streaming, not trusted from headers), per-entry compression-ratio limit,
path-traversal / absolute-path / symlink rejection, and skipping of OS junk.
"""
from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Iterable

from app.config import get_settings
from app.paths import PathError, normalize_rel_path

SKIP_PREFIXES = ("__MACOSX/",)
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
BUILD_EXTS = {".aux", ".log", ".out", ".toc", ".fls", ".fdb_latexmk", ".synctex.gz", ".blg", ".bcf", ".run.xml",
              ".lof", ".lot", ".xdv"}


class ArchiveError(ValueError):
    pass


def _strip_common_root(names: list[str]) -> str:
    """If every entry lives under one top-level folder, return that prefix."""
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) == 1 and all("/" in n for n in names):
        return next(iter(tops)) + "/"
    return ""


def read_zip(data: bytes, skip_build_files: bool = True) -> list[tuple[str, bytes]]:
    s = get_settings()
    max_total = s.max_zip_uncompressed_mb * 1024 * 1024
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ArchiveError("Not a valid ZIP archive") from e
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > s.max_zip_entries:
        raise ArchiveError(f"Archive has too many entries (max {s.max_zip_entries})")
    candidates = []
    for info in infos:
        name = info.filename.replace("\\", "/")
        parts = name.split("/")
        if any(part + "/" in SKIP_PREFIXES for part in parts) or parts[-1] in SKIP_NAMES:
            continue
        mode = info.external_attr >> 16
        if mode and stat.S_ISLNK(mode):
            raise ArchiveError(f"Symbolic links are not allowed: {name}")
        if info.flag_bits & 0x1:
            raise ArchiveError("Encrypted archives are not supported")
        candidates.append((name, info))
    root = _strip_common_root([n for n, _ in candidates])
    out: list[tuple[str, bytes]] = []
    total = 0
    for name, info in candidates:
        rel = name[len(root):] if root else name
        if not rel:
            continue
        try:
            rel = normalize_rel_path(rel)
        except PathError as e:
            raise ArchiveError(f"Unsafe path in archive: {name} ({e})") from e
        if skip_build_files and any(rel.endswith(ext) for ext in BUILD_EXTS):
            continue
        if info.file_size > s.max_file_size:
            raise ArchiveError(f"{rel} exceeds the {s.max_file_size_mb} MB file limit")
        if info.compress_size and info.file_size / max(info.compress_size, 1) > s.max_zip_ratio:
            raise ArchiveError(f"Suspicious compression ratio for {rel}")
        buf = bytearray()
        with zf.open(info) as fh:
            while True:
                chunk = fh.read(1 << 16)
                if not chunk:
                    break
                buf.extend(chunk)
                total += len(chunk)
                if len(buf) > s.max_file_size or total > max_total:
                    raise ArchiveError("Archive expands beyond the allowed size")
        out.append((rel, bytes(buf)))
    return out


def build_zip(entries: Iterable[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in entries:
            zf.writestr(path, data)
    return buf.getvalue()

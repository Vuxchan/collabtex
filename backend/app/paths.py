"""Safe path handling for user-supplied file names and archive entries."""
from __future__ import annotations

import posixpath
import re
import unicodedata

MAX_NAME_LEN = 255
MAX_PATH_LEN = 1024
MAX_DEPTH = 32
_FORBIDDEN_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')

TEXT_EXTENSIONS = {
    ".tex", ".bib", ".sty", ".cls", ".bst", ".bbx", ".cbx", ".lbx", ".dbx", ".clo", ".cfg", ".def", ".fd",
    ".ltx", ".dtx", ".ins", ".txt", ".md", ".markdown", ".csv", ".tsv", ".dat", ".tikz", ".pgf", ".json",
    ".yaml", ".yml", ".xml", ".svg", ".lua", ".py", ".r", ".m", ".gitignore", ".latexmkrc", ".bbl", ".ist",
    ".glo", ".nlo", ".asy", ".mp", ".rst", ".html", ".css", ".js", ".sh", ".toml", ".ini", ".gnuplot", ".plt",
}


class PathError(ValueError):
    pass


def validate_name(name: str) -> str:
    """Validate a single path component (file or folder name)."""
    name = unicodedata.normalize("NFC", name.strip())
    if not name or name in (".", ".."):
        raise PathError("Invalid name")
    if len(name.encode()) > MAX_NAME_LEN:
        raise PathError("Name too long")
    if _FORBIDDEN_CHARS.search(name):
        raise PathError("Name contains forbidden characters")
    return name


def normalize_rel_path(path: str) -> str:
    """Normalize a relative POSIX path, rejecting traversal and absolute paths."""
    if not path or len(path) > MAX_PATH_LEN:
        raise PathError("Invalid path")
    path = path.replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise PathError("Absolute paths are not allowed")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts:
        raise PathError("Invalid path")
    if any(p == ".." for p in parts):
        raise PathError("Path traversal is not allowed")
    if len(parts) > MAX_DEPTH:
        raise PathError("Path too deep")
    norm = "/".join(validate_name(p) for p in parts)
    # Defence in depth: the normalized form must stay inside the root
    if posixpath.normpath("/" + norm) != "/" + norm:
        raise PathError("Invalid path")
    return norm


def is_text_filename(name: str) -> bool:
    lower = name.lower()
    if lower in ("readme", "license", "makefile", ".gitignore", "latexmkrc", ".latexmkrc"):
        return True
    ext = posixpath.splitext(lower)[1]
    return ext in TEXT_EXTENSIONS


def looks_like_text(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def content_disposition(disposition: str, filename: str) -> str:
    """Build a header-safe Content-Disposition value (RFC 6266 / RFC 5987).

    HTTP headers are latin-1 only, so non-ASCII names (e.g. Vietnamese project
    titles) are sent via ``filename*`` with an ASCII fallback for old clients.
    """
    import unicodedata
    from urllib.parse import quote

    ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    ascii_name = "".join(c if c.isalnum() or c in "-_. " else "_" for c in ascii_name).strip() or "download"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"

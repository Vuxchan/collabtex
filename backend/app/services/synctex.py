"""Minimal SyncTeX reader for forward (source -> PDF) and inverse (PDF -> source) search.

Coordinates returned are PDF points (1/72 in) measured from the *top-left*
corner of the page, which is what the PDF.js viewport expects after flipping.
"""
from __future__ import annotations

import gzip
import os
import re
from collections import OrderedDict
from dataclasses import dataclass, field

SP_PER_BP = 65781.76
_REC = re.compile(r"^([\[\(hvxkg$])(\d+),(\d+)(?::(-?\d+),(-?\d+)(?::(-?\d+)(?:,(-?\d+),(-?\d+))?)?)?")


@dataclass
class Record:
    kind: str
    tag: int
    line: int
    x: float
    y: float
    w: float = 0.0
    h: float = 0.0
    d: float = 0.0


@dataclass
class SyncTexData:
    inputs: dict[int, str] = field(default_factory=dict)  # tag -> project-relative path
    pages: dict[int, list[Record]] = field(default_factory=dict)


def _rel_path(path: str, job_marker: str | None) -> str | None:
    p = path.replace("\\", "/")
    if job_marker and f"/{job_marker}/" in p:
        p = p.split(f"/{job_marker}/", 1)[1]
    elif p.startswith("/work/"):
        p = p[len("/work/"):]
    elif p.startswith("/"):
        return None
    p = os.path.normpath(p)
    if p.startswith(".."):
        return None
    return p


def parse(raw: bytes, job_marker: str | None = None) -> SyncTexData:
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8", "replace")
    data = SyncTexData()
    unit = 1.0
    x_off = y_off = 0.0
    mag = 1000.0
    page: int | None = None
    scale = 1.0
    in_content = False
    for line in text.splitlines():
        if not in_content:
            if line.startswith("Input:"):
                _, tag, path = line.split(":", 2)
                rel = _rel_path(path, job_marker)
                if rel:
                    data.inputs[int(tag)] = rel
            elif line.startswith("Unit:"):
                unit = float(line[5:])
            elif line.startswith("Magnification:"):
                mag = float(line[14:])
            elif line.startswith("X Offset:"):
                x_off = float(line[9:])
            elif line.startswith("Y Offset:"):
                y_off = float(line[9:])
            elif line.startswith("Content:"):
                in_content = True
                scale = unit * (mag / 1000.0) / SP_PER_BP
            continue
        if line.startswith("Input:"):
            _, tag, path = line.split(":", 2)
            rel = _rel_path(path, job_marker)
            if rel:
                data.inputs[int(tag)] = rel
            continue
        if not line:
            continue
        c = line[0]
        if c == "{":
            try:
                page = int(line[1:])
            except ValueError:
                page = None
            if page is not None:
                data.pages.setdefault(page, [])
            continue
        if c == "}":
            page = None
            continue
        if page is None:
            continue
        m = _REC.match(line)
        if not m:
            continue
        kind, tag, ln, x, y, w, h, d = m.groups()
        if x is None:
            continue
        data.pages[page].append(Record(
            kind=kind, tag=int(tag), line=int(ln),
            x=(float(x) + x_off) * scale, y=(float(y) + y_off) * scale,
            w=float(w) * scale if w else 0.0, h=float(h) * scale if h else 0.0, d=float(d) * scale if d else 0.0,
        ))
    return data


def forward(data: SyncTexData, file: str, line: int) -> list[dict]:
    """Source position -> list of highlight boxes {page,x,y,width,height} (top-left origin)."""
    file = os.path.normpath(file)
    tags = {t for t, p in data.inputs.items() if p == file}
    if not tags:
        return []
    # Find the closest line at or after the requested one that produced output
    candidates: dict[int, list[tuple[int, Record]]] = {}
    for pg, recs in data.pages.items():
        for r in recs:
            if r.tag in tags:
                candidates.setdefault(r.line, []).append((pg, r))
    if not candidates:
        return []
    lines = sorted(candidates)
    target = next((ln for ln in lines if ln >= line), lines[-1])
    hits = candidates[target]
    first_page = min(pg for pg, _ in hits)
    boxes: list[dict] = []
    for pg, r in hits:
        if pg != first_page:
            continue
        if r.kind in "[(hv" and r.w > 0:
            boxes.append({"page": pg, "x": r.x, "y": r.y - r.h, "width": r.w, "height": max(r.h + r.d, 1.0)})
    if not boxes:
        r = hits[0][1]
        boxes.append({"page": first_page, "x": r.x, "y": r.y - 10, "width": 30.0, "height": 12.0})
    # Merge into a single bounding box per page for a clean highlight
    xs = [b["x"] for b in boxes]
    ys = [b["y"] for b in boxes]
    x2 = [b["x"] + b["width"] for b in boxes]
    y2 = [b["y"] + b["height"] for b in boxes]
    return [{"page": first_page, "x": min(xs), "y": min(ys), "width": max(x2) - min(xs), "height": max(y2) - min(ys)}]


def inverse(data: SyncTexData, page: int, x: float, y: float) -> dict | None:
    """PDF point (top-left origin, PDF points) -> {file, line}."""
    recs = [r for r in data.pages.get(page, []) if r.tag in data.inputs]
    if not recs:
        return None
    best: Record | None = None
    best_score = float("inf")
    for r in recs:
        if r.kind in "[(hv" and r.w > 0:
            top, bottom = r.y - r.h, r.y + r.d
            if r.x <= x <= r.x + r.w and top <= y <= bottom:
                score = r.w * max(r.h + r.d, 0.1) * 1e-6  # smallest containing box wins
            else:
                dx = max(r.x - x, 0, x - (r.x + r.w))
                dy = max(top - y, 0, y - bottom)
                score = dx * dx + dy * dy + 1.0
        else:
            score = (r.x - x) ** 2 + (r.y - y) ** 2 + 1.0
        if score < best_score:
            best, best_score = r, score
    if best is None:
        return None
    return {"file": data.inputs[best.tag], "line": best.line}


class _Cache:
    def __init__(self, size: int = 16) -> None:
        self.size = size
        self.items: OrderedDict[str, SyncTexData] = OrderedDict()

    def get(self, key: str) -> SyncTexData | None:
        if key in self.items:
            self.items.move_to_end(key)
            return self.items[key]
        return None

    def put(self, key: str, value: SyncTexData) -> None:
        self.items[key] = value
        self.items.move_to_end(key)
        while len(self.items) > self.size:
            self.items.popitem(last=False)


cache = _Cache()

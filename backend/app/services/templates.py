"""Built-in project templates (folders under app/templates_data)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates_data"


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    description: str
    compiler: str
    main: str
    order: int
    root: Path

    def files(self) -> list[tuple[str, bytes]]:
        out = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.name != "template.json":
                out.append((p.relative_to(self.root).as_posix(), p.read_bytes()))
        return out


@lru_cache
def list_templates() -> list[Template]:
    items = []
    for d in TEMPLATES_DIR.iterdir():
        meta_path = d / "template.json"
        if d.is_dir() and meta_path.is_file():
            meta = json.loads(meta_path.read_text("utf-8"))
            items.append(Template(id=d.name, name=meta["name"], description=meta.get("description", ""),
                                  compiler=meta.get("compiler", "pdflatex"), main=meta.get("main", "main.tex"),
                                  order=meta.get("order", 100), root=d))
    return sorted(items, key=lambda t: (t.order, t.id))


def get_template(template_id: str) -> Template | None:
    return next((t for t in list_templates() if t.id == template_id), None)

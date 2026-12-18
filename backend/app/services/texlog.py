"""Parser for TeX/LaTeX logs (and BibTeX/Biber .blg) into structured diagnostics.

The compiler runs with ``-file-line-error`` and ``max_print_line=10000`` so
lines are not wrapped; we still track the file stack via parentheses for
warnings that don't carry a file name.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

FILE_LINE_ERROR = re.compile(r"^(?P<file>(?:\.{0,2}/)?[^:\s][^:]*?\.\w+):(?P<line>\d+): (?P<msg>.*)$")
LINE_NO = re.compile(r"^l\.(\d+)(.*)$")
LATEX_WARNING = re.compile(r"^(?:LaTeX|Package|Class)(?: (?P<pkg>[\w-]+))? Warning: (?P<msg>.*)$")
ON_INPUT_LINE = re.compile(r"on input line (\d+)")
BOX_WARNING = re.compile(r"^(?P<msg>(?:Over|Under)full \\[hv]box .*?)(?: (?:in paragraph |detected )?at lines? (?P<line>\d+)(?:--\d+)?)?$")
FILE_OPEN = re.compile(r"\((?P<path>(?:\.{0,2}/|/)?[^\s()]+?\.(?:tex|sty|cls|cfg|def|clo|fd|bbl|aux|toc|ltx|ldf|dict|out|lof|lot|nav|snm|tikz|pgf|ind|gls))(?=[\s)]|$)")


@dataclass
class Diagnostic:
    severity: str  # error | warning | info
    message: str
    file: str | None = None
    line: int | None = None
    source: str = "latex"
    context: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _clean_file(path: str | None) -> str | None:
    if not path:
        return None
    if path.startswith("./"):
        path = path[2:]
    if path.startswith("/"):
        return None  # system file (package in TEXMF) - not editable by user
    return path


def parse_latex_log(text: str) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    lines = text.splitlines()
    stack: list[str] = []
    i = 0
    seen: set[tuple] = set()

    def add(d: Diagnostic) -> None:
        key = (d.severity, d.message, d.file, d.line)
        if key not in seen:
            seen.add(key)
            diags.append(d)

    def current_file() -> str | None:
        for f in reversed(stack):
            c = _clean_file(f)
            if c:
                return c
        return None

    while i < len(lines):
        line = lines[i]
        m = FILE_LINE_ERROR.match(line)
        if m and not line.startswith("l."):
            msg = m.group("msg").strip()
            context = None
            # Look ahead for "l.<n> ..." context
            for j in range(i + 1, min(i + 8, len(lines))):
                lm = LINE_NO.match(lines[j])
                if lm:
                    context = lm.group(2).strip() or None
                    break
            add(Diagnostic("error", msg, _clean_file(m.group("file")), int(m.group("line")), context=context))
            i += 1
            continue
        if line.startswith("! "):
            msg = line[2:].strip()
            ln = None
            context = None
            for j in range(i + 1, min(i + 12, len(lines))):
                lm = LINE_NO.match(lines[j])
                if lm:
                    ln = int(lm.group(1))
                    context = lm.group(2).strip() or None
                    break
            add(Diagnostic("error", msg, current_file(), ln, context=context))
            i += 1
            continue
        wm = LATEX_WARNING.match(line)
        if wm:
            msg = wm.group("msg").strip()
            # Continuation lines are indented with "(pkg)" or spaces
            j = i + 1
            while j < len(lines) and lines[j].strip() and (lines[j].startswith(" ") or lines[j].startswith("(")) \
                    and not FILE_OPEN.match(lines[j]):
                msg += " " + re.sub(r"^\([\w-]+\)\s*", "", lines[j].strip())
                j += 1
            lm = ON_INPUT_LINE.search(msg)
            pkg = wm.group("pkg")
            full = f"{pkg}: {msg}" if pkg else msg
            add(Diagnostic("warning", full.rstrip("."), current_file(), int(lm.group(1)) if lm else None))
            i = j
            continue
        bm = BOX_WARNING.match(line)
        if bm:
            ln = int(bm.group("line")) if bm.group("line") else None
            add(Diagnostic("info", bm.group("msg"), current_file(), ln, source="typesetting"))
        # Track file stack: "(" + path opens, ")" closes
        pos = 0
        while pos < len(line):
            ch = line[pos]
            if ch == "(":
                fm = FILE_OPEN.match(line, pos)
                if fm:
                    stack.append(fm.group("path"))
                    pos = fm.end()
                    continue
                stack.append("")
            elif ch == ")" and stack:
                stack.pop()
            pos += 1
        i += 1
    if "No pages of output." in text and not any(d.severity == "error" for d in diags):
        add(Diagnostic("error", "No pages of output were produced."))
    return diags


def parse_blg(text: str, tool: str) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    for line in text.splitlines():
        s = line.strip()
        if tool == "biber":
            if " ERROR - " in s:
                diags.append(Diagnostic("error", s.split(" ERROR - ", 1)[1], source="biber"))
            elif " WARN - " in s:
                diags.append(Diagnostic("warning", s.split(" WARN - ", 1)[1], source="biber"))
        else:
            if s.startswith("I couldn't open") or s.startswith("I found no") or "---line" in s:
                diags.append(Diagnostic("error", s, source="bibtex"))
            elif s.startswith("Warning--"):
                diags.append(Diagnostic("warning", s[len("Warning--"):], source="bibtex"))
    return diags


_LATEXMK_RULE_ERR = re.compile(r"^Latexmk: Error return from '([^']+)'", re.M)


def parse_latexmk_output(text: str) -> list[Diagnostic]:
    """Surface failures of auxiliary tools (biber, bibtex, makeindex, ...) that
    latexmk reports only in its own output, not in the TeX log or the .blg.

    Without this a failed bibliography step shows up as "0 errors" with
    undefined citations, which hides the real cause.
    """
    diags: list[Diagnostic] = []
    seen: set[str] = set()
    for m in _LATEXMK_RULE_ERR.finditer(text):
        rule = m.group(1)
        if rule in seen:
            continue
        seen.add(rule)
        tool = rule.split()[0]
        # The tool's own last error line just before latexmk's message, if any.
        before = text[: m.start()].strip().splitlines()[-40:]
        reason = next((ln.strip() for ln in reversed(before)
                       if re.search(r"error|cannot|can't|not found|no space|denied|killed", ln, re.I)
                       and not ln.startswith("Latexmk:")), None)
        msg = f"{tool} failed" + (f": {reason}" if reason else "")
        diags.append(Diagnostic("error", msg, source=tool, context=reason))
    return diags

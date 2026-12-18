# Example LaTeX projects

Used by the automated test-suite (`backend/tests/test_compile.py`) and handy for manual testing
(import any folder as a ZIP). The built-in templates in `backend/app/templates_data/` are also
exercised by the tests (article/BibTeX, thesis/BibLaTeX+Biber+TikZ+multi-file, Vietnamese XeLaTeX,
TikZ+PGFPlots with LuaLaTeX, Beamer).

| Folder | Purpose |
|---|---|
| `custom-class/` | user-supplied `.cls`, `.sty` in a sub-folder, custom `.bst` |
| `unicode-lualatex/` | multilingual Unicode text with LuaLaTeX + fontspec |
| `failing/` | intentionally broken document (diagnostics + previous-PDF preservation) |
| `security-probe/` | tries shell-escape and reading files outside the project — must be blocked |
| `infinite-loop/` | never terminates — must be killed by the timeout |

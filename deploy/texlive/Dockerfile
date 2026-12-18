# CollabTeX compile image: the ONLY image that ever runs user-provided LaTeX.
#
# * Full TeX Live (scheme-full) so any CTAN package/class/font is available.
# * No application code, no Python app, no credentials, no Docker client.
# * Runs as an unprivileged user; the worker additionally starts it with
#   --network none --read-only --cap-drop ALL --security-opt no-new-privileges
#   and memory/CPU/PID/file-size limits (see backend/app/worker/sandbox.py).
#
# Extra packages / fonts: build a derived image, e.g.
#   FROM collabtex-texlive:latest
#   USER root
#   RUN tlmgr install <package> && luaotfload-tool -u --force
#   USER tex
# and point COLLABTEX_COMPILE_DOCKER_IMAGE at it. See docs/DEPLOYMENT.md.
ARG TEXLIVE_IMAGE=texlive/texlive:latest
FROM ${TEXLIVE_IMAGE}

USER root
RUN set -eux; \
    if ! getent passwd 1000 >/dev/null; then useradd --uid 1000 --create-home --shell /usr/sbin/nologin tex; fi; \
    # Vietnamese & general Unicode fonts beyond TeX Live's own (DejaVu etc. are in TL already).
    (apt-get update && apt-get install -y --no-install-recommends fonts-noto-core && rm -rf /var/lib/apt/lists/*) || true; \
    # Pre-build the system font caches so LuaLaTeX/XeLaTeX don't rebuild them per compile
    # (the container root is read-only and HOME is a tmpfs at runtime).
    fc-cache -f; \
    luaotfload-tool -u --force || true; \
    # Prove the toolchain is complete at build time.
    for b in pdflatex xelatex lualatex latexmk bibtex biber makeindex; do command -v "$b"; done

# Kpathsea hardening defaults (also passed explicitly by the worker).
# biber is a PAR-packed binary that unpacks itself and exec()s from a temp dir;
# the worker mounts a small exec-enabled tmpfs here (everything else is noexec).
ENV PAR_GLOBAL_TEMP=/var/tmp/par \
    shell_escape=f \
    openout_any=p \
    openin_any=p \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    HOME=/tmp

WORKDIR /work
USER 1000:1000
CMD ["latexmk", "-v"]

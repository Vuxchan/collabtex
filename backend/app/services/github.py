"""GitHub integration over the REST API (no git binary, no stored credentials).

Tokens are supplied per request by the user (fine-grained PAT with Contents
read/write) and never persisted or logged.
"""
from __future__ import annotations

import base64

import httpx

from app.config import get_settings


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _headers(token: str | None) -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "CollabTeX"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _client(token: str | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=get_settings().github_api_url, headers=_headers(token), timeout=60,
                             follow_redirects=True)


def _raise(resp: httpx.Response, what: str) -> None:
    if resp.status_code >= 400:
        try:
            msg = resp.json().get("message", resp.text[:200])
        except ValueError:
            msg = resp.text[:200]
        status = 404 if resp.status_code == 404 else (401 if resp.status_code in (401, 403) else 400)
        raise GitHubError(f"GitHub {what} failed: {msg}", status)


async def download_zip(repo: str, branch: str | None, token: str | None) -> tuple[bytes, str]:
    async with _client(token) as c:
        r = await c.get(f"/repos/{repo}")
        _raise(r, "repository lookup")
        ref = branch or r.json()["default_branch"]
        z = await c.get(f"/repos/{repo}/zipball/{ref}")
        _raise(z, "download")
        limit = get_settings().max_project_size
        if len(z.content) > limit:
            raise GitHubError("Repository archive exceeds maximum project size", 413)
        return z.content, ref


async def list_commits(repo: str, branch: str, token: str | None, limit: int = 30) -> list[dict]:
    async with _client(token) as c:
        r = await c.get(f"/repos/{repo}/commits", params={"sha": branch, "per_page": limit})
        _raise(r, "commit listing")
        return [{"sha": x["sha"], "message": x["commit"]["message"], "author": x["commit"]["author"]["name"],
                 "date": x["commit"]["author"]["date"], "url": x["html_url"]} for x in r.json()]


async def push_snapshot(repo: str, branch: str, token: str, files: list[tuple[str, bytes]], message: str,
                        create_repo: bool = False, private: bool = True) -> str:
    """Commit the full project snapshot as one commit on ``branch``. Returns the commit sha."""
    async with _client(token) as c:
        r = await c.get(f"/repos/{repo}")
        if r.status_code == 404 and create_repo:
            owner, name = repo.split("/", 1)
            me = await c.get("/user")
            _raise(me, "user lookup")
            url = "/user/repos" if me.json()["login"].lower() == owner.lower() else f"/orgs/{owner}/repos"
            cr = await c.post(url, json={"name": name, "private": private, "auto_init": True})
            _raise(cr, "repository creation")
            r = await c.get(f"/repos/{repo}")
        _raise(r, "repository lookup")
        default_branch = r.json()["default_branch"]

        parent: str | None = None
        ref = await c.get(f"/repos/{repo}/git/ref/heads/{branch}")
        branch_exists = ref.status_code == 200
        if branch_exists:
            parent = ref.json()["object"]["sha"]
        else:
            dref = await c.get(f"/repos/{repo}/git/ref/heads/{default_branch}")
            if dref.status_code == 200:
                parent = dref.json()["object"]["sha"]
            else:
                # Empty repository: the Git Data API needs one commit; create it via the contents API
                init = await c.put(f"/repos/{repo}/contents/.gitkeep",
                                   json={"message": "Initialize repository", "content": "", "branch": branch})
                _raise(init, "repository initialization")
                parent = init.json()["commit"]["sha"]
                branch_exists = True

        tree = []
        for path, data in files:
            try:
                text = data.decode("utf-8")
                if "\x00" in text:
                    raise UnicodeDecodeError("utf-8", b"", 0, 1, "nul")
                tree.append({"path": path, "mode": "100644", "type": "blob", "content": text})
            except UnicodeDecodeError:
                b = await c.post(f"/repos/{repo}/git/blobs",
                                 json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
                _raise(b, f"blob upload ({path})")
                tree.append({"path": path, "mode": "100644", "type": "blob", "sha": b.json()["sha"]})
        t = await c.post(f"/repos/{repo}/git/trees", json={"tree": tree})
        _raise(t, "tree creation")
        commit = await c.post(f"/repos/{repo}/git/commits",
                              json={"message": message, "tree": t.json()["sha"], "parents": [parent] if parent else []})
        _raise(commit, "commit creation")
        sha = commit.json()["sha"]
        if branch_exists:
            u = await c.patch(f"/repos/{repo}/git/refs/heads/{branch}", json={"sha": sha, "force": False})
            if u.status_code == 422:
                raise GitHubError("Branch has moved on GitHub; pull first to merge remote changes", 409)
            _raise(u, "branch update")
        else:
            u = await c.post(f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha})
            _raise(u, "branch creation")
        return sha

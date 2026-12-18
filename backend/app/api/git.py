from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.deps import DB, CurrentUser, ProjectAdmin, ProjectEditor, ProjectViewer, project_role, require_workspace_role
from app.models import Project, Role
from app.redis import publish_project_event
from app.schemas import GitHubImportIn, GitHubPullIn, GitHubPushIn, ProjectOut
from app.services import files as fs
from app.services import github as gh
from app.services import projects as svc
from app.services.archive import ArchiveError, read_zip

router = APIRouter(prefix="/api", tags=["git"])


def _http(e: gh.GitHubError) -> HTTPException:
    return HTTPException(e.status, str(e))


@router.post("/github/import", response_model=ProjectOut, status_code=201)
async def github_import(body: GitHubImportIn, user: CurrentUser, db: DB):
    await require_workspace_role(db, body.workspace_id, user, Role.editor)
    try:
        data, ref = await gh.download_zip(body.repo, body.branch, body.token)
        entries = read_zip(data)
    except gh.GitHubError as e:
        raise _http(e) from e
    except ArchiveError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    project = Project(workspace_id=body.workspace_id, name=body.name or body.repo.split("/")[1], created_by=user.id,
                      github_repo=body.repo, github_branch=ref)
    db.add(project)
    await db.flush()
    await svc.populate_from_entries(db, project, entries, user.id)
    await db.commit()
    o = ProjectOut.model_validate(project)
    o.role = await project_role(db, project, user.id)
    return o


@router.post("/projects/{project_id}/github/push")
async def github_push(body: GitHubPushIn, access: ProjectAdmin, db: DB):
    from app.collab.rooms import manager

    await manager.flush_project(access.project.id)
    entries = [e async for e in fs.iter_project_files(db, access.project.id)]
    try:
        sha = await gh.push_snapshot(body.repo, body.branch, body.token, entries, body.message, body.create_repo,
                                     body.private)
    except gh.GitHubError as e:
        raise _http(e) from e
    access.project.github_repo = body.repo
    access.project.github_branch = body.branch
    access.project.github_last_commit = sha
    await db.commit()
    return {"commit": sha, "url": f"https://github.com/{body.repo}/commit/{sha}"}


@router.post("/projects/{project_id}/github/pull")
async def github_pull(body: GitHubPullIn, access: ProjectEditor, db: DB):
    """Merge the linked repository into the project. Text files are applied as CRDT edits
    (live collaborators see them); files only present locally are kept, never deleted."""
    p = access.project
    if not p.github_repo:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Project is not linked to a GitHub repository")
    try:
        data, ref = await gh.download_zip(p.github_repo, p.github_branch, body.token)
        entries = read_zip(data)
    except gh.GitHubError as e:
        raise _http(e) from e
    except ArchiveError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    cache: dict = {}
    changed = 0
    for path, content in entries:
        existing = await fs.find_by_path(db, p.id, path)
        if existing is not None and not existing.is_text and existing.sha256:
            import hashlib

            if hashlib.sha256(content).hexdigest() == existing.sha256:
                continue
        await fs.put_path(db, p, path, content, access.user.id, cache=cache, overwrite=True)
        changed += 1
    await db.commit()
    await fs.after_commit(db)
    await publish_project_event(p.id, "files.changed", {})
    return {"updated": changed, "branch": ref}


@router.post("/projects/{project_id}/github/commits")
async def github_commits(body: GitHubPullIn, access: ProjectViewer):
    """List commits of the linked repository (token in the body, never in the URL)."""
    p = access.project
    if not p.github_repo:
        return []
    try:
        return await gh.list_commits(p.github_repo, p.github_branch or "main", body.token)
    except gh.GitHubError as e:
        raise _http(e) from e

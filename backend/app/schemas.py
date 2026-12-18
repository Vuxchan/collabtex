"""API request/response contracts."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import BibTool, Compiler, FileKind, JobStatus, Role


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Auth / users -------------------------------------------------------------
class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=256)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(ORM):
    id: uuid.UUID
    email: str
    name: str
    avatar_color: str
    created_at: datetime


class PublicUser(ORM):
    id: uuid.UUID
    name: str
    email: str
    avatar_color: str


class UserUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    avatar_color: str | None = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=256)


class AuthOut(BaseModel):
    user: UserOut
    access_token: str


# --- Workspaces ----------------------------------------------------------------
class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspaceOut(ORM):
    id: uuid.UUID
    name: str
    created_at: datetime
    role: Role | None = None
    member_count: int = 0


class MemberOut(BaseModel):
    user: PublicUser
    role: Role
    created_at: datetime


class MemberRoleIn(BaseModel):
    role: Role


class InvitationIn(BaseModel):
    role: Role = Role.editor
    email: EmailStr | None = None
    project_id: uuid.UUID | None = None
    expires_in_hours: int = Field(168, ge=1, le=24 * 90)
    max_uses: int = Field(1, ge=1, le=1000)


class InvitationOut(ORM):
    id: uuid.UUID
    workspace_id: uuid.UUID
    project_id: uuid.UUID | None
    role: Role
    email: str | None
    expires_at: datetime
    max_uses: int
    use_count: int
    revoked_at: datetime | None
    created_at: datetime


class InvitationCreated(InvitationOut):
    token: str
    url: str


class InvitationPreview(BaseModel):
    workspace_name: str
    project_name: str | None
    role: Role
    inviter: str | None
    valid: bool


# --- Projects --------------------------------------------------------------------
class ProjectIn(BaseModel):
    workspace_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)
    template: str | None = "article"
    compiler: Compiler | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=5000)
    compiler: Compiler | None = None
    bib_tool: BibTool | None = None
    main_file_id: uuid.UUID | None = None
    auto_compile: bool | None = None
    settings: dict[str, Any] | None = None


class ProjectOut(ORM):
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    description: str
    main_file_id: uuid.UUID | None
    compiler: Compiler
    bib_tool: BibTool
    auto_compile: bool
    settings: dict[str, Any]
    github_repo: str | None
    github_branch: str | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    role: Role | None = None


class ProjectMemberIn(BaseModel):
    email: EmailStr
    role: Role = Role.editor


class TemplateOut(BaseModel):
    id: str
    name: str
    description: str
    compiler: Compiler


# --- Files ---------------------------------------------------------------------
class FileOut(ORM):
    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    path: str = ""
    kind: FileKind
    is_text: bool
    size: int
    mime_type: str | None
    updated_at: datetime


class FileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: uuid.UUID | None = None
    kind: FileKind = FileKind.file
    content: str | None = ""


class FileUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    parent_id: uuid.UUID | None = None
    move: bool = False  # set True to apply parent_id (allows moving to root with null)


class FileContentIn(BaseModel):
    content: str


class FileContentOut(BaseModel):
    id: uuid.UUID
    content: str


# --- Compilation ---------------------------------------------------------------
class CompileIn(BaseModel):
    compiler: Compiler | None = None
    main_file_id: uuid.UUID | None = None
    draft: bool = False


class ArtifactOut(ORM):
    id: uuid.UUID
    kind: str
    name: str
    size: int
    content_type: str


class JobOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    status: JobStatus
    compiler: Compiler
    main_file: str
    requested_by: uuid.UUID | None
    exit_code: int | None
    error_message: str | None
    diagnostics: list[dict[str, Any]]
    duration_ms: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    artifacts: list[ArtifactOut] = []


class SyncTexForwardIn(BaseModel):
    file: str
    line: int = Field(ge=1)
    column: int = 0


class SyncTexInverseIn(BaseModel):
    page: int = Field(ge=1)
    x: float
    y: float


# --- Versions -------------------------------------------------------------------
class VersionOut(ORM):
    id: uuid.UUID
    file_id: uuid.UUID | None
    path: str
    kind: str
    label: str | None
    author_ids: list[Any]
    created_by: uuid.UUID | None
    created_at: datetime
    size: int = 0


class VersionDetail(VersionOut):
    content: str


class VersionCreate(BaseModel):
    label: str | None = Field(None, max_length=200)


# --- Comments ----------------------------------------------------------------------
class CommentAnchor(BaseModel):
    start: str | None = None  # base64 Yjs RelativePosition
    end: str | None = None
    line: int | None = None
    quote: str | None = Field(None, max_length=2000)


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=20000)
    file_id: uuid.UUID | None = None
    anchor: CommentAnchor | None = None


class CommentUpdate(BaseModel):
    body: str | None = Field(None, min_length=1, max_length=20000)
    resolved: bool | None = None


class ReplyIn(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class ReplyOut(ORM):
    id: uuid.UUID
    author_id: uuid.UUID | None
    body: str
    created_at: datetime


class CommentOut(ORM):
    id: uuid.UUID
    project_id: uuid.UUID
    file_id: uuid.UUID | None
    author_id: uuid.UUID | None
    body: str
    anchor: dict[str, Any] | None
    resolved_at: datetime | None
    resolved_by: uuid.UUID | None
    created_at: datetime
    replies: list[ReplyOut] = []


class NotificationOut(ORM):
    id: uuid.UUID
    kind: str
    project_id: uuid.UUID | None
    payload: dict[str, Any]
    read_at: datetime | None
    created_at: datetime


# --- Git ---------------------------------------------------------------------------
class GitHubImportIn(BaseModel):
    workspace_id: uuid.UUID
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    branch: str | None = Field(None, max_length=200)
    token: str | None = Field(None, max_length=400)
    name: str | None = Field(None, max_length=200)


class GitHubPushIn(BaseModel):
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    branch: str = Field("main", max_length=200)
    token: str = Field(min_length=1, max_length=400)
    message: str = Field("Update from CollabTeX", max_length=2000)
    create_repo: bool = False
    private: bool = True


class GitHubPullIn(BaseModel):
    token: str | None = Field(None, max_length=400)


class StatusOut(BaseModel):
    status: Literal["ok"] = "ok"

export type Role = "owner" | "admin" | "editor" | "viewer";
export type Compiler = "pdflatex" | "xelatex" | "lualatex";
export type JobStatus = "queued" | "running" | "success" | "failed" | "error" | "timeout" | "cancelled";

export interface User {
  id: string;
  email: string;
  name: string;
  avatar_color: string;
  created_at?: string;
}

export interface Workspace {
  id: string;
  name: string;
  role: Role | null;
  member_count: number;
  created_at: string;
}

export interface Member {
  user: User;
  role: Role;
  created_at: string;
}

export interface Project {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  main_file_id: string | null;
  compiler: Compiler;
  bib_tool: "auto" | "bibtex" | "biber";
  auto_compile: boolean;
  settings: Record<string, unknown>;
  github_repo: string | null;
  github_branch: string | null;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  role: Role | null;
}

export interface Template {
  id: string;
  name: string;
  description: string;
  compiler: Compiler;
}

export interface FileNode {
  id: string;
  parent_id: string | null;
  name: string;
  path: string;
  kind: "file" | "folder";
  is_text: boolean;
  size: number;
  mime_type: string | null;
  updated_at: string;
}

export interface Diagnostic {
  severity: "error" | "warning" | "info";
  message: string;
  file: string | null;
  line: number | null;
  source: string;
  context: string | null;
}

export interface Artifact {
  id: string;
  kind: string;
  name: string;
  size: number;
  content_type: string;
}

export interface Job {
  id: string;
  project_id: string;
  status: JobStatus;
  compiler: Compiler;
  main_file: string;
  requested_by: string | null;
  exit_code: number | null;
  error_message: string | null;
  diagnostics: Diagnostic[];
  duration_ms: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  artifacts: Artifact[];
}

export interface Version {
  id: string;
  file_id: string | null;
  path: string;
  kind: string;
  label: string | null;
  author_ids: string[];
  created_by: string | null;
  created_at: string;
  size: number;
  content?: string;
}

export interface CommentAnchor {
  start?: string | null;
  end?: string | null;
  line?: number | null;
  quote?: string | null;
}

export interface Reply {
  id: string;
  author_id: string | null;
  body: string;
  created_at: string;
}

export interface Comment {
  id: string;
  project_id: string;
  file_id: string | null;
  author_id: string | null;
  body: string;
  anchor: CommentAnchor | null;
  resolved_at: string | null;
  resolved_by: string | null;
  created_at: string;
  replies: Reply[];
}

export interface Notification {
  id: string;
  kind: string;
  project_id: string | null;
  payload: Record<string, string | null>;
  read_at: string | null;
  created_at: string;
}

export interface Invitation {
  id: string;
  workspace_id: string;
  project_id: string | null;
  role: Role;
  email: string | null;
  expires_at: string;
  max_uses: number;
  use_count: number;
  revoked_at: string | null;
  created_at: string;
  token?: string;
  url?: string;
}

export interface PresenceEntry {
  user_id: string;
  name: string;
  color: string;
  conn_id: string;
  file_id: string | null;
}

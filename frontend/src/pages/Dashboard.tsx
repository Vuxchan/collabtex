import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import {
  Archive, ArchiveRestore, Copy, Download, FileArchive, FilePlus2, GitBranch, MoreHorizontal, Pencil, Plus, Search, Trash2, Users,
} from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import type { Project, Template, Workspace } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { AppHeader } from "@/components/AppHeader";
import { MembersDialog } from "@/components/MembersDialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Dropdown, DropdownContent, DropdownItem, DropdownSeparator, DropdownTrigger } from "@/components/ui/dropdown";
import { Input, Label } from "@/components/ui/input";
import { Badge, Empty, Spinner } from "@/components/ui/misc";

export default function Dashboard() {
  const { workspaceId } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: () => api.get<Workspace[]>("/api/workspaces") });
  const current = workspaces.data?.find((w) => w.id === workspaceId) ?? workspaces.data?.[0];
  const [archived, setArchived] = useState(false);
  const [filter, setFilter] = useState("");
  const projects = useQuery({
    queryKey: ["projects", current?.id, archived],
    queryFn: () => api.get<Project[]>(`/api/projects?workspace_id=${current!.id}&archived=${archived}`),
    enabled: !!current,
  });
  const shared = useQuery({ queryKey: ["projects-all"], queryFn: () => api.get<Project[]>("/api/projects") });
  const wsIds = new Set(workspaces.data?.map((w) => w.id));
  const sharedWithMe = shared.data?.filter((p) => !wsIds.has(p.workspace_id)) ?? [];

  const [newOpen, setNewOpen] = useState(false);
  const [wsOpen, setWsOpen] = useState(false);
  const [membersOpen, setMembersOpen] = useState(false);
  const [ghOpen, setGhOpen] = useState(false);
  const zipRef = useRef<HTMLInputElement>(null);
  const canEdit = current?.role && current.role !== "viewer";

  useEffect(() => {
    if (!workspaceId && current) nav(`/w/${current.id}`, { replace: true });
  }, [workspaceId, current, nav]);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["projects"] });
    void qc.invalidateQueries({ queryKey: ["projects-all"] });
  };
  const act = async (fn: () => Promise<unknown>, msg?: string) => {
    try {
      await fn();
      if (msg) toast.success(msg);
      refresh();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const importZip = async (file: File) => {
    const form = new FormData();
    form.append("workspace_id", current!.id);
    form.append("file", file);
    const t = toast.loading("Importing project…");
    try {
      const p = await api.upload<Project>("/api/projects/import-zip", form);
      toast.success("Project imported", { id: t });
      nav(`/project/${p.id}`);
    } catch (e) {
      toast.error(errorMessage(e), { id: t });
    }
  };

  const list = (projects.data ?? []).filter((p) => p.name.toLowerCase().includes(filter.toLowerCase()));

  return (
    <div className="flex h-full flex-col">
      <AppHeader />
      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-60 shrink-0 flex-col border-r border-border p-3 md:flex">
          <div className="mb-2 flex items-center justify-between px-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Workspaces
            <Button size="icon" variant="ghost" className="size-6" onClick={() => setWsOpen(true)} aria-label="New workspace"><Plus /></Button>
          </div>
          <nav className="space-y-0.5">
            {workspaces.data?.map((w) => (
              <Link key={w.id} to={`/w/${w.id}`} className={cn("flex items-center justify-between rounded-md px-2 py-1.5 text-sm hover:bg-muted", w.id === current?.id && "bg-accent font-medium")}>
                <span className="truncate">{w.name}</span>
                <span className="text-xs text-muted-foreground">{w.member_count}</span>
              </Link>
            ))}
          </nav>
          {sharedWithMe.length > 0 && (
            <>
              <div className="mb-2 mt-6 px-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">Shared with me</div>
              {sharedWithMe.map((p) => <Link key={p.id} to={`/project/${p.id}`} className="block truncate rounded-md px-2 py-1.5 text-sm hover:bg-muted">{p.name}</Link>)}
            </>
          )}
        </aside>
        <main className="min-w-0 flex-1 overflow-y-auto p-6">
          {!current ? <Spinner /> : (
            <>
              <div className="mb-5 flex flex-wrap items-center gap-3">
                <h1 className="mr-auto text-2xl font-semibold tracking-tight">{current.name}</h1>
                <Button variant="outline" onClick={() => setMembersOpen(true)}><Users />Members</Button>
                {canEdit && (
                  <>
                    <Dropdown>
                      <DropdownTrigger asChild><Button variant="outline"><FileArchive />Import</Button></DropdownTrigger>
                      <DropdownContent align="end">
                        <DropdownItem onSelect={() => zipRef.current?.click()}><FileArchive />Upload ZIP archive</DropdownItem>
                        <DropdownItem onSelect={() => setGhOpen(true)}><GitBranch />Import from GitHub</DropdownItem>
                      </DropdownContent>
                    </Dropdown>
                    <Button onClick={() => setNewOpen(true)}><FilePlus2 />New project</Button>
                  </>
                )}
                <input ref={zipRef} type="file" accept=".zip,application/zip" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) void importZip(f); e.target.value = ""; }} />
              </div>
              <div className="mb-4 flex items-center gap-3">
                <div className="relative max-w-xs flex-1">
                  <Search className="absolute left-2.5 top-2.5 size-4 text-muted-foreground" />
                  <Input placeholder="Search projects" value={filter} onChange={(e) => setFilter(e.target.value)} className="pl-8" />
                </div>
                <div className="flex rounded-md border border-border p-0.5 text-sm">
                  <button className={cn("rounded px-3 py-1", !archived && "bg-muted font-medium")} onClick={() => setArchived(false)}>Active</button>
                  <button className={cn("rounded px-3 py-1", archived && "bg-muted font-medium")} onClick={() => setArchived(true)}>Archived</button>
                </div>
              </div>
              {projects.isLoading ? <Spinner /> : list.length === 0 ? (
                <Empty title={archived ? "No archived projects" : "No projects yet"}>{!archived && canEdit && <Button className="mt-2" onClick={() => setNewOpen(true)}><Plus />Create your first project</Button>}</Empty>
              ) : (
                <div className="overflow-hidden rounded-lg border border-border">
                  <table className="w-full text-sm">
                    <thead className="bg-muted/60 text-left text-xs text-muted-foreground">
                      <tr><th className="px-4 py-2 font-medium">Name</th><th className="hidden px-4 py-2 font-medium sm:table-cell">Compiler</th><th className="hidden px-4 py-2 font-medium md:table-cell">Last modified</th><th className="w-10" /></tr>
                    </thead>
                    <tbody>
                      {list.map((p) => (
                        <tr key={p.id} className="border-t border-border hover:bg-muted/40">
                          <td className="px-4 py-2.5"><Link to={`/project/${p.id}`} className="font-medium hover:text-primary">{p.name}</Link>{p.github_repo && <Badge className="ml-2"><GitBranch className="mr-1 size-3" />{p.github_repo}</Badge>}</td>
                          <td className="hidden px-4 py-2.5 text-muted-foreground sm:table-cell">{p.compiler}</td>
                          <td className="hidden px-4 py-2.5 text-muted-foreground md:table-cell">{timeAgo(p.updated_at)}</td>
                          <td className="px-2">
                            <ProjectMenu project={p} canEdit={!!canEdit} act={act} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </main>
      </div>
      {current && <NewProjectDialog open={newOpen} onOpenChange={setNewOpen} workspaceId={current.id} />}
      {current && <GitHubImportDialog open={ghOpen} onOpenChange={setGhOpen} workspaceId={current.id} />}
      <NewWorkspaceDialog open={wsOpen} onOpenChange={setWsOpen} />
      {current && <MembersDialog open={membersOpen} onOpenChange={setMembersOpen} workspaceId={current.id} myRole={current.role} />}
    </div>
  );
}

function ProjectMenu({ project: p, canEdit, act }: { project: Project; canEdit: boolean; act: (fn: () => Promise<unknown>, msg?: string) => Promise<void> }) {
  const isAdmin = p.role === "owner" || p.role === "admin";
  return (
    <Dropdown>
      <DropdownTrigger asChild><Button size="icon" variant="ghost" aria-label="Project actions"><MoreHorizontal /></Button></DropdownTrigger>
      <DropdownContent align="end">
        {canEdit && <DropdownItem onSelect={() => { const name = prompt("Rename project", p.name); if (name) void act(() => api.patch(`/api/projects/${p.id}`, { name }), "Renamed"); }}><Pencil />Rename</DropdownItem>}
        {canEdit && <DropdownItem onSelect={() => void act(() => api.post(`/api/projects/${p.id}/duplicate`), "Project duplicated")}><Copy />Duplicate</DropdownItem>}
        <DropdownItem asChild><a href={`/api/projects/${p.id}/export.zip`}><Download />Download ZIP</a></DropdownItem>
        {isAdmin && (
          <>
            <DropdownSeparator />
            {p.archived_at
              ? <DropdownItem onSelect={() => void act(() => api.post(`/api/projects/${p.id}/unarchive`), "Restored")}><ArchiveRestore />Unarchive</DropdownItem>
              : <DropdownItem onSelect={() => void act(() => api.post(`/api/projects/${p.id}/archive`), "Archived")}><Archive />Archive</DropdownItem>}
            <DropdownItem danger onSelect={() => { if (confirm(`Delete “${p.name}” permanently? This cannot be undone.`)) void act(() => api.del(`/api/projects/${p.id}`), "Project deleted"); }}><Trash2 />Delete</DropdownItem>
          </>
        )}
      </DropdownContent>
    </Dropdown>
  );
}

function NewProjectDialog({ open, onOpenChange, workspaceId }: { open: boolean; onOpenChange: (o: boolean) => void; workspaceId: string }) {
  const nav = useNavigate();
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api.get<Template[]>("/api/templates"), enabled: open });
  const [name, setName] = useState("");
  const [template, setTemplate] = useState("article");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const p = await api.post<Project>("/api/projects", { workspace_id: workspaceId, name: name || "Untitled project", template });
      nav(`/project/${p.id}`);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New project" className="max-w-2xl">
        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-1.5"><Label>Project name</Label><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="My paper" /></div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {templates.data?.map((t) => (
              <button type="button" key={t.id} onClick={() => setTemplate(t.id)} className={cn("rounded-lg border p-3 text-left transition-colors hover:bg-muted/60", t.id === template ? "border-primary ring-1 ring-primary" : "border-border")}>
                <div className="flex items-center justify-between"><span className="text-sm font-medium">{t.name}</span><Badge>{t.compiler}</Badge></div>
                <p className="mt-1 text-xs text-muted-foreground">{t.description}</p>
              </button>
            ))}
          </div>
          <div className="flex justify-end"><Button type="submit" disabled={busy}>{busy && <Spinner />}Create project</Button></div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function NewWorkspaceDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    try {
      const w = await api.post<Workspace>("/api/workspaces", { name });
      await qc.invalidateQueries({ queryKey: ["workspaces"] });
      onOpenChange(false);
      setName("");
      nav(`/w/${w.id}`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New workspace" description="Workspaces group projects and the team members who can access them.">
        <form onSubmit={submit} className="space-y-4">
          <Input autoFocus required value={name} onChange={(e) => setName(e.target.value)} placeholder="Research group" />
          <div className="flex justify-end"><Button type="submit">Create</Button></div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function GitHubImportDialog({ open, onOpenChange, workspaceId }: { open: boolean; onOpenChange: (o: boolean) => void; workspaceId: string }) {
  const nav = useNavigate();
  const [form, setForm] = useState({ repo: "", branch: "", token: "" });
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const p = await api.post<Project>("/api/github/import", { workspace_id: workspaceId, repo: form.repo.trim(), branch: form.branch || null, token: form.token || null });
      nav(`/project/${p.id}`);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Import from GitHub" description="The repository structure is preserved. Tokens are used for this request only and never stored.">
        <form onSubmit={submit} className="space-y-3">
          <div className="space-y-1.5"><Label>Repository (owner/name)</Label><Input required pattern="[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+" value={form.repo} onChange={(e) => setForm({ ...form, repo: e.target.value })} placeholder="octocat/my-thesis" /></div>
          <div className="space-y-1.5"><Label>Branch (optional)</Label><Input value={form.branch} onChange={(e) => setForm({ ...form, branch: e.target.value })} placeholder="default branch" /></div>
          <div className="space-y-1.5"><Label>Access token (private repositories)</Label><Input type="password" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} placeholder="github_pat_…" /></div>
          <div className="flex justify-end"><Button type="submit" disabled={busy}>{busy && <Spinner />}Import</Button></div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

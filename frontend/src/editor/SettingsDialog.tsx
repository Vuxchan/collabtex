import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { GitBranch } from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import type { FileNode, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input, Label, Select } from "@/components/ui/input";
import { Spinner, Switch } from "@/components/ui/misc";

export function SettingsDialog({ open, onOpenChange, project, files, canEdit }: {
  open: boolean; onOpenChange: (o: boolean) => void; project: Project; files: FileNode[]; canEdit: boolean;
}) {
  const qc = useQueryClient();
  const update = async (patch: Partial<Project>) => {
    try {
      await api.patch(`/api/projects/${project.id}`, patch);
      void qc.invalidateQueries({ queryKey: ["project", project.id] });
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const texFiles = files.filter((f) => f.kind === "file" && f.is_text && f.name.endsWith(".tex"));
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Project settings" className="max-w-xl">
        <div className="space-y-4">
          <div className="space-y-1.5"><Label>Name</Label><Input defaultValue={project.name} disabled={!canEdit} onBlur={(e) => e.target.value !== project.name && void update({ name: e.target.value })} /></div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5"><Label>Compiler</Label>
              <Select className="w-full" value={project.compiler} disabled={!canEdit} onChange={(e) => void update({ compiler: e.target.value as Project["compiler"] })}>
                <option value="pdflatex">pdfLaTeX</option><option value="xelatex">XeLaTeX</option><option value="lualatex">LuaLaTeX</option>
              </Select>
            </div>
            <div className="space-y-1.5"><Label>Main document</Label>
              <Select className="w-full" value={project.main_file_id ?? ""} disabled={!canEdit} onChange={(e) => void update({ main_file_id: e.target.value || null })}>
                <option value="">(auto-detect)</option>
                {texFiles.map((f) => <option key={f.id} value={f.id}>{f.path}</option>)}
              </Select>
            </div>
          </div>
          <div className="space-y-1.5"><Label>Bibliography</Label>
            <Select className="w-full" value={project.bib_tool} disabled={!canEdit} onChange={(e) => void update({ bib_tool: e.target.value as Project["bib_tool"] })}>
              <option value="auto">Automatic (BibTeX or Biber, detected by latexmk)</option><option value="bibtex">BibTeX</option><option value="biber">Biber (BibLaTeX)</option>
            </Select>
          </div>
          <label className="flex items-center justify-between rounded-md border border-border p-3">
            <span><span className="text-sm font-medium">Auto-compile</span><span className="block text-xs text-muted-foreground">Recompile automatically a couple of seconds after you stop typing.</span></span>
            <Switch checked={project.auto_compile} disabled={!canEdit} onCheckedChange={(v) => void update({ auto_compile: v })} />
          </label>
          <p className="rounded-md bg-muted p-3 text-xs text-muted-foreground">
            Compilation is not metered: there is no daily or per-user compile limit. Only server-side resource protections apply
            (time, memory, CPU and output size per job).
          </p>
          <GitHubSection project={project} canEdit={canEdit} />
        </div>
      </DialogContent>
    </Dialog>
  );
}

function GitHubSection({ project, canEdit }: { project: Project; canEdit: boolean }) {
  const qc = useQueryClient();
  const [repo, setRepo] = useState(project.github_repo ?? "");
  const [branch, setBranch] = useState(project.github_branch ?? "main");
  const [token, setToken] = useState("");
  const [message, setMessage] = useState("Update from CollabTeX");
  const [create, setCreate] = useState(false);
  const [busy, setBusy] = useState<"push" | "pull" | null>(null);
  const isAdmin = project.role === "owner" || project.role === "admin";
  const push = async () => {
    setBusy("push");
    try {
      const r = await api.post<{ commit: string; url: string }>(`/api/projects/${project.id}/github/push`, { repo, branch, token, message, create_repo: create });
      toast.success(`Pushed ${r.commit.slice(0, 7)} to ${repo}`);
      void qc.invalidateQueries({ queryKey: ["project", project.id] });
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  const pull = async () => {
    setBusy("pull");
    try {
      const r = await api.post<{ updated: number }>(`/api/projects/${project.id}/github/pull`, { token: token || null });
      toast.success(`Pulled ${r.updated} changed file(s) from GitHub`);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="space-y-3 rounded-md border border-border p-3">
      <div className="flex items-center gap-2 text-sm font-medium"><GitBranch className="size-4" />GitHub synchronisation</div>
      <div className="grid grid-cols-[1fr_8rem] gap-2">
        <Input placeholder="owner/repository" value={repo} onChange={(e) => setRepo(e.target.value)} disabled={!isAdmin} />
        <Input placeholder="branch" value={branch} onChange={(e) => setBranch(e.target.value)} disabled={!isAdmin} />
      </div>
      <Input type="password" placeholder="Personal access token (Contents: read & write) — not stored" value={token} onChange={(e) => setToken(e.target.value)} />
      <Input placeholder="Commit message" value={message} onChange={(e) => setMessage(e.target.value)} disabled={!isAdmin} />
      <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={create} onChange={(e) => setCreate(e.target.checked)} disabled={!isAdmin} />Create the repository (private) if it does not exist</label>
      <div className="flex gap-2">
        <Button size="sm" onClick={push} disabled={!isAdmin || !repo || !token || !!busy}>{busy === "push" && <Spinner />}Push snapshot</Button>
        <Button size="sm" variant="secondary" onClick={pull} disabled={!canEdit || !project.github_repo || !!busy}>{busy === "pull" && <Spinner />}Pull changes</Button>
      </div>
      <p className="text-[11px] text-muted-foreground">Push commits the full project tree as one commit. Pull merges remote changes into the live documents (as collaborative edits) and never deletes local files.</p>
    </div>
  );
}

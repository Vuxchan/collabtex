import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ArrowLeft, ChevronDown, CircleAlert, CloudOff, Cloud, Columns2, Crosshair, FileText, Loader2, MessageSquarePlus, PanelLeft, Play,
  Settings, Share2, Square, X,
} from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import type { Comment, FileNode, Job, Member, Project } from "@/lib/types";
import { cn, modKey } from "@/lib/utils";
import { useAuth } from "@/stores/app";
import { useProjectEvents } from "@/hooks/useProjectEvents";
import { NotificationBell, ThemeToggle } from "@/components/AppHeader";
import { MembersDialog } from "@/components/MembersDialog";
import { Split } from "@/components/Split";
import { Button } from "@/components/ui/button";
import { Dropdown, DropdownContent, DropdownItem, DropdownLabel, DropdownSeparator, DropdownTrigger } from "@/components/ui/dropdown";
import { Avatar, Spinner, Tooltip } from "@/components/ui/misc";
import { CodeEditor, decodeRelPos, type EditorHandle } from "./CodeEditor";
import { FileTree } from "./FileTree";
import { extractSymbols, type ProjectSymbols } from "./latex";
import { CommentsPanel, HistoryPanel, LogsPanel } from "./Panels";
import { PdfViewer } from "./PdfViewer";
import { SettingsDialog } from "./SettingsDialog";
import { diagnosticsForFile, useEditor } from "./store";

const ACTIVE = new Set(["queued", "running"]);

function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mql = window.matchMedia(query);
    const onChange = () => setMatches(mql.matches);
    mql.addEventListener("change", onChange);
    onChange();
    return () => mql.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}

export default function EditorPage() {
  const { projectId = "" } = useParams();
  const [params] = useSearchParams();
  const qc = useQueryClient();
  const me = useAuth((s) => s.user);
  const ed = useEditor();
  const handles = useRef(new Map<string, EditorHandle>());

  const project = useQuery({ queryKey: ["project", projectId], queryFn: () => api.get<Project>(`/api/projects/${projectId}`) });
  const files = useQuery({ queryKey: ["files", projectId], queryFn: () => api.get<FileNode[]>(`/api/projects/${projectId}/files`) });
  const jobs = useQuery({
    queryKey: ["jobs", projectId],
    queryFn: () => api.get<Job[]>(`/api/projects/${projectId}/compiles?limit=10`),
    refetchInterval: (q) => (q.state.data?.some((j) => ACTIVE.has(j.status)) ? 1500 : false),
  });
  const lastOk = useQuery({
    queryKey: ["jobs", projectId, "lastOk"],
    queryFn: () => api.get<Job | null>(`/api/projects/${projectId}/compiles/latest?successful=true`),
  });
  const comments = useQuery({ queryKey: ["comments", projectId], queryFn: () => api.get<Comment[]>(`/api/projects/${projectId}/comments`) });
  const members = useQuery({ queryKey: ["members", `/api/projects/${projectId}/members`], queryFn: () => api.get<Member[]>(`/api/projects/${projectId}/members`) });

  useProjectEvents(projectId);
  useEffect(() => () => useEditor.getState().reset(), [projectId]);

  const p = project.data;
  const canEdit = !!p && p.role !== "viewer" && !p.archived_at;
  const fileList = useMemo(() => files.data ?? [], [files.data]);
  const byId = useMemo(() => new Map(fileList.map((f) => [f.id, f])), [fileList]);
  const latestJob = jobs.data?.[0];
  const compiling = !!latestJob && ACTIVE.has(latestJob.status);
  // Like a local nonstopmode run: if the newest finished compile still produced a PDF
  // (errors were skipped), show it; otherwise fall back to the last successful one.
  const lastOkJob = lastOk.data ?? (jobs.data?.find((j) => j.status === "success") || null);
  const newestWithPdf = jobs.data?.find((j) => !ACTIVE.has(j.status) && j.artifacts.some((a) => a.kind === "pdf")) ?? null;
  const pdfJob = newestWithPdf && (!lastOkJob || newestWithPdf.created_at >= lastOkJob.created_at) ? newestWithPdf : lastOkJob;
  const pdfHasErrors = !!pdfJob && pdfJob.status !== "success";
  const activeFile = ed.activeFileId ? byId.get(ed.activeFileId) : undefined;

  // Open the main document (or a comment's file) on first load
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || !p || !files.data) return;
    opened.current = true;
    const commentId = params.get("comment");
    const c = commentId ? comments.data?.find((x) => x.id === commentId) : undefined;
    const target = (c?.file_id && byId.get(c.file_id)) || (p.main_file_id && byId.get(p.main_file_id)) || fileList.find((f) => f.is_text);
    if (target) ed.openFile(target.id);
    if (commentId) {
      ed.setRightTab("comments");
      ed.setFocusComment(commentId);
    }
  }, [p, files.data, byId, fileList, comments.data, params, ed]);

  useEffect(() => {
    if (files.data) ed.pruneTabs(new Set(files.data.map((f) => f.id)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [files.data]);

  useEffect(() => {
    if (latestJob?.status === "success") void qc.invalidateQueries({ queryKey: ["jobs", projectId, "lastOk"] });
  }, [latestJob?.id, latestJob?.status, qc, projectId]);

  // Project symbols for \ref / \cite / \input completion
  const symbolSources = useQuery({
    queryKey: ["symbols", projectId, fileList.map((f) => f.id + f.updated_at).join()],
    queryFn: async () => {
      const texts = fileList.filter((f) => f.is_text && /\.(tex|bib)$/.test(f.name)).slice(0, 60);
      const res = await Promise.all(texts.map((f) => api.get<{ content: string }>(`/api/projects/${projectId}/files/${f.id}/content`).then((r) => ({ path: f.path, content: r.content })).catch(() => null)));
      return res.filter(Boolean) as { path: string; content: string }[];
    },
    enabled: fileList.length > 0,
    staleTime: 60_000,
  });
  const symbolsRef = useRef<ProjectSymbols>({ labels: [], citations: [], files: [] });
  useEffect(() => {
    const live = [...handles.current.entries()].map(([id, h]) => ({ path: byId.get(id)?.path ?? "", content: h.ytext.toString() }));
    const livePaths = new Set(live.map((l) => l.path));
    symbolsRef.current = extractSymbols([...live, ...(symbolSources.data ?? []).filter((s) => !livePaths.has(s.path))], fileList.filter((f) => f.kind === "file").map((f) => f.path));
  }, [symbolSources.data, fileList, byId, ed.activeFileId]);
  const getSymbols = useCallback(() => symbolsRef.current, []);

  // --- Compile -------------------------------------------------------------------------
  const compile = useCallback(async (opts: { compiler?: string; draft?: boolean } = {}) => {
    if (!canEdit) return;
    try {
      await api.post(`/api/projects/${projectId}/compile`, opts);
      void qc.invalidateQueries({ queryKey: ["jobs", projectId] });
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }, [canEdit, projectId, qc]);
  const stop = async () => {
    if (latestJob) await api.post(`/api/projects/${projectId}/compiles/${latestJob.id}/cancel`).catch((e) => toast.error(errorMessage(e)));
    void qc.invalidateQueries({ queryKey: ["jobs", projectId] });
  };

  // Auto-compile with debounce after local edits settle
  useEffect(() => {
    if (!p?.auto_compile || !canEdit) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsub = useEditor.subscribe((s, prev) => {
      const changed = Object.entries(s.syncState).some(([k, v]) => v === "saving" && prev.syncState[k] !== "saving");
      if (changed) {
        clearTimeout(timer);
        timer = setTimeout(() => void compile(), 2500);
      }
    });
    return () => {
      clearTimeout(timer);
      unsub();
    };
  }, [p?.auto_compile, canEdit, compile]);

  // --- SyncTeX ------------------------------------------------------------------------
  const forwardSync = useCallback(async (line?: number) => {
    const f = useEditor.getState().activeFileId ? byId.get(useEditor.getState().activeFileId!) : undefined;
    if (!pdfJob || !f) return toast.info("Compile the project first");
    try {
      const r = await api.post<{ boxes: { page: number; x: number; y: number; width: number; height: number }[] }>(
        `/api/projects/${projectId}/compiles/${pdfJob.id}/synctex/forward`, { file: f.path, line: line ?? useEditor.getState().cursorLine });
      if (r.boxes[0]) useEditor.getState().showInPdf(r.boxes[0]);
      else toast.info("No matching location in the PDF");
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }, [pdfJob, byId, projectId]);
  const inverseSync = useCallback(async (page: number, x: number, y: number) => {
    if (!pdfJob) return;
    try {
      const r = await api.post<{ file: string; line: number }>(`/api/projects/${projectId}/compiles/${pdfJob.id}/synctex/inverse`, { page, x, y });
      const f = fileList.find((x) => x.path === r.file);
      if (f) useEditor.getState().goto(f.id, r.line);
    } catch {
      /* clicked on empty space */
    }
  }, [pdfJob, projectId, fileList]);

  const jumpToComment = (c: Comment) => {
    if (!c.file_id) return;
    const h = handles.current.get(c.file_id);
    let line = c.anchor?.line ?? 1;
    if (h && c.anchor?.start) {
      const pos = decodeRelPos(h.ytext.doc!, c.anchor.start);
      if (pos != null) line = h.view.state.doc.lineAt(Math.min(pos, h.view.state.doc.length)).number;
    }
    ed.goto(c.file_id, line);
  };
  const startComment = () => {
    const h = ed.activeFileId ? handles.current.get(ed.activeFileId) : undefined;
    (h?.view as unknown as { startComment?: () => void } | undefined)?.startComment?.();
  };

  const [shareOpen, setShareOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [sidebar, setSidebar] = useState(true);
  const [mobileView, setMobileView] = useState<"editor" | "pdf">("editor");
  const isDesktop = useMediaQuery("(min-width: 768px)");

  if (project.isError) return <div className="p-8 text-sm">Project not found or you do not have access. <Link className="text-primary" to="/">Back</Link></div>;
  if (!p || !files.data) return <div className="flex h-full items-center justify-center"><Spinner className="size-6" /></div>;

  const fileSync = ed.activeFileId ? ed.syncState[ed.activeFileId] : undefined;
  const anyOffline = Object.values(ed.syncState).includes("offline");
  const anySaving = Object.values(ed.syncState).includes("saving");
  const presenceUsers = [...new Map(ed.presence.map((x) => [x.user_id, x])).values()];
  const failedSinceOk = latestJob && !ACTIVE.has(latestJob.status) && latestJob.status !== "success" && latestJob.status !== "cancelled";
  const errorCount = latestJob?.diagnostics.filter((d) => d.severity === "error").length ?? 0;

  const editorArea = (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-end overflow-x-auto border-b border-border bg-muted/30 scrollbar-thin" role="tablist">
        {ed.openTabs.map((id) => {
          const f = byId.get(id);
          if (!f) return null;
          const st = ed.syncState[id];
          return (
            <div key={id} role="tab" aria-selected={id === ed.activeFileId} onClick={() => ed.openFile(id)} onAuxClick={(e) => e.button === 1 && ed.closeTab(id)}
              className={cn("group flex h-8 shrink-0 cursor-pointer items-center gap-1.5 border-r border-border px-3 text-xs", id === ed.activeFileId ? "bg-background font-medium" : "text-muted-foreground hover:bg-background/60")}>
              <FileText className="size-3.5" />
              <span className="max-w-40 truncate">{f.name}</span>
              {(st === "saving" || st === "offline") && <span className={cn("size-1.5 rounded-full", st === "offline" ? "bg-amber-500" : "bg-primary")} title={st === "offline" ? "Unsynced (offline)" : "Saving"} />}
              <button onClick={(e) => { e.stopPropagation(); ed.closeTab(id); }} className="rounded p-0.5 opacity-60 hover:bg-muted hover:opacity-100" aria-label={`Close ${f.name}`}><X className="size-3" /></button>
            </div>
          );
        })}
      </div>
      <div className="relative min-h-0 flex-1">
        {ed.openTabs.map((id) => {
          const f = byId.get(id);
          if (!f) return null;
          if (!f.is_text) return id === ed.activeFileId ? <BinaryPreview key={id} projectId={projectId} file={f} /> : null;
          return (
            <CodeEditor key={id} fileId={id} fileName={f.name} path={f.path} active={id === ed.activeFileId} readOnly={!canEdit}
              diagnostics={diagnosticsForFile(latestJob?.diagnostics, f.path)} comments={comments.data ?? []}
              onCompile={() => void compile()} onForwardSync={(l) => void forwardSync(l)} getSymbols={getSymbols}
              onReady={(h) => (h ? handles.current.set(id, h) : handles.current.delete(id))} />
          );
        })}
        {ed.openTabs.length === 0 && <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Select a file to start editing</div>}
      </div>
    </div>
  );

  const rightPanel = (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2 text-xs" role="tablist">
        {(["pdf", "logs", "comments", "history"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={ed.rightTab === t} onClick={() => ed.setRightTab(t)}
            className={cn("flex items-center gap-1 rounded px-2.5 py-1 capitalize", ed.rightTab === t ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/60")}>
            {t === "logs" ? "Logs" : t === "pdf" ? "PDF" : t}
            {t === "logs" && errorCount > 0 && <span className="rounded-full bg-danger px-1.5 text-[10px] text-white">{errorCount}</span>}
            {t === "comments" && !!comments.data?.filter((c) => !c.resolved_at).length && <span className="rounded-full bg-muted-foreground/20 px-1.5 text-[10px]">{comments.data.filter((c) => !c.resolved_at).length}</span>}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">
        {ed.rightTab === "pdf" && (
          <PdfViewer url={pdfJob ? `/api/projects/${projectId}/compiles/${pdfJob.id}/artifacts/pdf` : null}
            downloadUrl={pdfJob ? `/api/projects/${projectId}/compiles/${pdfJob.id}/artifacts/pdf?download=true` : null}
            onInverseSync={(pg, x, y) => void inverseSync(pg, x, y)}
            banner={failedSinceOk ? (
              <button onClick={() => ed.setRightTab("logs")} className="flex w-full items-center gap-2 border-b border-danger/30 bg-danger/10 px-3 py-1.5 text-left text-xs text-danger">
                <CircleAlert className="size-4" />Last compile {latestJob!.status}{errorCount ? ` with ${errorCount} error${errorCount > 1 ? "s" : ""}` : ""}. {pdfHasErrors ? "PDF was still produced with errors skipped (may be incomplete)." : pdfJob ? "Showing the last successful PDF." : ""} View logs →
              </button>
            ) : null} />
        )}
        {ed.rightTab === "logs" && <LogsPanel projectId={projectId} job={latestJob} files={fileList} />}
        {ed.rightTab === "comments" && <CommentsPanel projectId={projectId} comments={comments.data ?? []} members={members.data ?? []} files={fileList} canEdit={canEdit} activeFileId={ed.activeFileId} onJump={jumpToComment} />}
        {ed.rightTab === "history" && <HistoryPanel projectId={projectId} file={activeFile?.is_text ? activeFile : undefined} members={members.data ?? []} canEdit={canEdit}
          getCurrentText={() => (ed.activeFileId ? handles.current.get(ed.activeFileId)?.ytext.toString() ?? null : null)} />}
      </div>
    </div>
  );

  return (
    <div className="flex h-full flex-col">
      {/* Toolbar */}
      <header className="flex h-12 shrink-0 items-center gap-1.5 border-b border-border px-2">
        <Tooltip content="All projects"><Button asChild size="icon" variant="ghost"><Link to={`/w/${p.workspace_id}`} aria-label="Back to projects"><ArrowLeft /></Link></Button></Tooltip>
        <Tooltip content="Toggle file tree"><Button size="icon" variant="ghost" onClick={() => setSidebar((s) => !s)} aria-label="Toggle file tree"><PanelLeft /></Button></Tooltip>
        <h1 className="ml-1 max-w-56 truncate text-sm font-semibold" title={p.name}>{p.name}</h1>
        {p.archived_at && <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] text-amber-600">archived · read-only</span>}
        {p.role === "viewer" && <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">view only</span>}
        <span className="ml-2 hidden items-center gap-1 text-xs text-muted-foreground sm:flex" data-testid="save-status">
          {anyOffline ? <><CloudOff className="size-3.5 text-amber-500" />Offline — edits kept locally, will sync on reconnect</> :
            anySaving ? <><Loader2 className="size-3.5 animate-spin" />Saving…</> :
              fileSync === "connecting" ? <><Loader2 className="size-3.5 animate-spin" />Connecting…</> : <><Cloud className="size-3.5" />All changes saved</>}
        </span>
        <div className="flex-1" />
        <div className="mr-1 hidden items-center -space-x-1.5 md:flex" data-testid="presence">
          {presenceUsers.slice(0, 6).map((u) => (
            <Tooltip key={u.user_id} content={`${u.name}${u.user_id === me?.id ? " (you)" : ""}${u.file_id && byId.get(u.file_id) ? ` — ${byId.get(u.file_id)!.path}` : ""}`}>
              <button onClick={() => u.file_id && byId.get(u.file_id) && ed.openFile(u.file_id)}><Avatar name={u.name} color={u.color} size={26} ring /></button>
            </Tooltip>
          ))}
          {presenceUsers.length > 6 && <span className="ml-2 text-xs text-muted-foreground">+{presenceUsers.length - 6}</span>}
        </div>
        <Tooltip content={`Add comment (${modKey}+Shift+M)`}><Button size="icon" variant="ghost" onClick={startComment} disabled={!activeFile?.is_text} aria-label="Add comment"><MessageSquarePlus /></Button></Tooltip>
        <Tooltip content={`Show in PDF (${modKey}+Alt+J or ${modKey}+Alt+click)`}><Button size="icon" variant="ghost" onClick={() => void forwardSync()} disabled={!pdfJob} aria-label="Show in PDF"><Crosshair /></Button></Tooltip>
        <div className="flex">
          {compiling ? (
            <Button onClick={stop} variant="secondary" className="rounded-r-none" data-testid="stop-button"><Square className="fill-current" />Stop</Button>
          ) : (
            <Tooltip content={`Compile (${modKey}+Enter)`}>
              <Button onClick={() => void compile()} disabled={!canEdit} className="rounded-r-none" data-testid="compile-button"><Play className="fill-current" />Compile</Button>
            </Tooltip>
          )}
          <Dropdown>
            <DropdownTrigger asChild><Button variant={compiling ? "secondary" : "default"} className="rounded-l-none border-l border-white/20 px-1.5" disabled={!canEdit} aria-label="Compile options"><ChevronDown /></Button></DropdownTrigger>
            <DropdownContent align="end">
              <DropdownLabel>Compile with</DropdownLabel>
              {(["pdflatex", "xelatex", "lualatex"] as const).map((c) => (
                <DropdownItem key={c} onSelect={() => void api.patch(`/api/projects/${projectId}`, { compiler: c }).then(() => qc.invalidateQueries({ queryKey: ["project", projectId] }))}>
                  <span className={cn("size-2 rounded-full", p.compiler === c ? "bg-primary" : "bg-transparent")} />{{ pdflatex: "pdfLaTeX", xelatex: "XeLaTeX", lualatex: "LuaLaTeX" }[c]}
                </DropdownItem>
              ))}
              <DropdownSeparator />
              <DropdownItem onSelect={() => void compile({ draft: true })}>Fast draft compile (no images)</DropdownItem>
              <DropdownItem onSelect={() => void api.patch(`/api/projects/${projectId}`, { auto_compile: !p.auto_compile }).then(() => qc.invalidateQueries({ queryKey: ["project", projectId] }))}>
                <span className={cn("size-2 rounded-full", p.auto_compile ? "bg-primary" : "bg-muted-foreground/30")} />Auto-compile {p.auto_compile ? "on" : "off"}
              </DropdownItem>
            </DropdownContent>
          </Dropdown>
        </div>
        <span className="hidden w-24 text-xs text-muted-foreground lg:block" data-testid="compile-status">
          {latestJob ? (ACTIVE.has(latestJob.status) ? <span className="flex items-center gap-1"><Spinner className="size-3" />{latestJob.status}…</span> : <span className={latestJob.status === "success" ? "text-emerald-600" : latestJob.status === "cancelled" ? "" : "text-danger"}>{latestJob.status}{latestJob.duration_ms ? ` · ${(latestJob.duration_ms / 1000).toFixed(1)}s` : ""}</span>) : null}
        </span>
        <Tooltip content="Share"><Button size="icon" variant="ghost" onClick={() => setShareOpen(true)} aria-label="Share"><Share2 /></Button></Tooltip>
        <Tooltip content="Project settings"><Button size="icon" variant="ghost" onClick={() => setSettingsOpen(true)} aria-label="Project settings"><Settings /></Button></Tooltip>
        <Tooltip content="Toggle editor / PDF"><Button size="icon" variant="ghost" className="md:hidden" onClick={() => setMobileView((v) => (v === "editor" ? "pdf" : "editor"))} aria-label="Toggle editor or PDF"><Columns2 /></Button></Tooltip>
        <ThemeToggle />
        <NotificationBell />
      </header>

      {/* Desktop: sidebar | editor | right panel. Mobile: one pane at a time.
          Only one layout is mounted so each open file has a single collab connection. */}
      {isDesktop ? <div className="flex min-h-0 flex-1">
        <Split storageKey="ctx-sidebar" initial={240} min={170} minSecond={500} collapsed={!sidebar} className="flex-1"
          first={<FileTree projectId={projectId} files={fileList} activeFileId={ed.activeFileId} mainFileId={p.main_file_id} canEdit={canEdit} presence={ed.presence}
            onOpen={(f) => ed.openFile(f.id)} onSetMain={(f) => void api.patch(`/api/projects/${projectId}`, { main_file_id: f.id }).then(() => qc.invalidateQueries({ queryKey: ["project", projectId] }))}
            onChanged={() => void qc.invalidateQueries({ queryKey: ["files", projectId] })} />}
          second={<Split storageKey="ctx-editor" initial={Math.round(window.innerWidth * 0.42)} min={300} minSecond={300} className="h-full" first={editorArea} second={rightPanel} />}
        />
      </div> : <div className="flex min-h-0 flex-1 flex-col">
        {/* Both panes stay mounted (editor keeps its connection, PDF keeps its scroll); only visibility toggles. */}
        <div className="min-h-0 flex-1" style={{ display: mobileView === "editor" ? "block" : "none" }}>{editorArea}</div>
        <div className="min-h-0 flex-1" style={{ display: mobileView === "pdf" ? "flex" : "none" }}>{rightPanel}</div>
      </div>}

      <MembersDialog open={shareOpen} onOpenChange={setShareOpen} workspaceId={p.workspace_id} projectId={projectId} myRole={p.role} />
      <SettingsDialog open={settingsOpen} onOpenChange={setSettingsOpen} project={p} files={fileList} canEdit={canEdit} />
    </div>
  );
}

function BinaryPreview({ projectId, file }: { projectId: string; file: FileNode }) {
  const url = `/api/projects/${projectId}/files/${file.id}/download`;
  const isImage = /^image\/(png|jpeg|gif|webp)$/.test(file.mime_type ?? "");
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 overflow-auto p-6 text-sm">
      {isImage ? <img src={`${url}?inline=true`} alt={file.name} className="max-h-[70vh] max-w-full rounded border border-border bg-white object-contain" /> : <FileText className="size-10 text-muted-foreground" />}
      <div className="text-muted-foreground">{file.path} · {(file.size / 1024).toFixed(1)} KB · {file.mime_type}</div>
      <Button asChild variant="outline" size="sm"><a href={url}>Download</a></Button>
    </div>
  );
}

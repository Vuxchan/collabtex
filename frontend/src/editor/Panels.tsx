import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AlertCircle, AlertTriangle, Check, History, Info, MessageSquarePlus, RotateCcw, Save, Trash2, Undo2 } from "lucide-react";
import { EditorState } from "@codemirror/state";
import { EditorView, lineNumbers } from "@codemirror/view";
import { unifiedMergeView } from "@codemirror/merge";
import { api, errorMessage } from "@/lib/api";
import type { Comment, FileNode, Job, Member, Version } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { useAuth } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Textarea, Input } from "@/components/ui/input";
import { Avatar, Badge, Empty, Spinner } from "@/components/ui/misc";
import { useEditor } from "./store";

// ------------------------------------------------------------------ Logs / diagnostics
export function LogsPanel({ projectId, job, files }: { projectId: string; job: Job | undefined; files: FileNode[] }) {
  const [filter, setFilter] = useState<"all" | "error" | "warning" | "info">("all");
  const [showRaw, setShowRaw] = useState(false);
  const goto = useEditor((s) => s.goto);
  const raw = useQuery({
    queryKey: ["log", job?.id],
    queryFn: () => api.get<string>(`/api/projects/${projectId}/compiles/${job!.id}/artifacts/log`),
    enabled: !!job && showRaw && job.artifacts.some((a) => a.kind === "log"),
  });
  const output = useQuery({
    queryKey: ["output", job?.id],
    queryFn: () => api.get<string>(`/api/projects/${projectId}/compiles/${job!.id}/artifacts/output`),
    enabled: !!job && showRaw && !job.artifacts.some((a) => a.kind === "log") && job.artifacts.some((a) => a.kind === "output"),
  });
  if (!job) return <Empty title="No compilation yet" />;
  const diags = job.diagnostics.filter((d) => filter === "all" || d.severity === filter);
  const count = (s: string) => job.diagnostics.filter((d) => d.severity === s).length;
  const byPath = new Map(files.map((f) => [f.path, f]));
  const icon = { error: <AlertCircle className="size-4 shrink-0 text-danger" />, warning: <AlertTriangle className="size-4 shrink-0 text-amber-500" />, info: <Info className="size-4 shrink-0 text-sky-500" /> };
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-border p-2 text-xs">
        {(["all", "error", "warning", "info"] as const).map((f) => (
          <button key={f} onClick={() => setFilter(f)} className={cn("rounded px-2 py-1", filter === f ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/60")}>
            {f === "all" ? `All (${job.diagnostics.length})` : `${f[0].toUpperCase() + f.slice(1)}s (${count(f)})`}
          </button>
        ))}
        <div className="flex-1" />
        <button onClick={() => setShowRaw((r) => !r)} className="rounded px-2 py-1 text-muted-foreground hover:bg-muted/60">{showRaw ? "Diagnostics" : "Raw log"}</button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2 scrollbar-thin" data-testid="logs-panel">
        <div className={cn("mb-2 rounded-md border p-2 text-xs", job.status === "success" ? "border-emerald-500/40 bg-emerald-500/10" : job.status === "running" || job.status === "queued" ? "border-border" : "border-danger/40 bg-danger/10")}>
          <b className="capitalize">{job.status}</b> · {job.compiler} · {job.main_file}
          {job.duration_ms != null && <> · {(job.duration_ms / 1000).toFixed(1)}s</>}
          {job.error_message && <div className="mt-1">{job.error_message}</div>}
        </div>
        {showRaw ? (
          raw.isLoading || output.isLoading ? <Spinner /> : <pre className="whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed">{raw.data ?? output.data ?? "No log available."}</pre>
        ) : diags.length === 0 ? <Empty title={job.status === "success" ? "No problems found" : "No diagnostics"} /> : diags.map((d, i) => {
          const f = d.file ? byPath.get(d.file) : undefined;
          return (
            <button key={i} disabled={!f || !d.line} onClick={() => f && d.line && goto(f.id, d.line)}
              className="mb-1 flex w-full items-start gap-2 rounded-md border border-border p-2 text-left text-xs hover:bg-muted/60 disabled:cursor-default">
              {icon[d.severity]}
              <div className="min-w-0 flex-1">
                <div className="break-words font-medium">{d.message}</div>
                {(d.file || d.context) && <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">{d.file}{d.line ? `:${d.line}` : ""}{d.context ? ` — ${d.context}` : ""}</div>}
              </div>
              <Badge className="shrink-0">{d.source}</Badge>
            </button>
          );
        })}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Comments
export function CommentsPanel({ projectId, comments, members, files, canEdit, activeFileId, onJump }: {
  projectId: string; comments: Comment[]; members: Member[]; files: FileNode[]; canEdit: boolean; activeFileId: string | null;
  onJump: (c: Comment) => void;
}) {
  const me = useAuth((s) => s.user);
  const qc = useQueryClient();
  const { commentDraft, setCommentDraft, focusCommentId } = useEditor();
  const [scope, setScope] = useState<"file" | "all" | "resolved">("all");
  const [draftBody, setDraftBody] = useState("");
  const [general, setGeneral] = useState("");
  const users = useMemo(() => new Map(members.map((m) => [m.user.id, m.user])), [members]);
  const fileName = (id: string | null) => files.find((f) => f.id === id)?.path;
  const refresh = () => void qc.invalidateQueries({ queryKey: ["comments", projectId] });
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (focusCommentId) listRef.current?.querySelector(`[data-cid="${focusCommentId}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [focusCommentId]);

  const post = async (body: string, fileId: string | null, anchor: unknown) => {
    try {
      await api.post(`/api/projects/${projectId}/comments`, { body, file_id: fileId, anchor });
      refresh();
      return true;
    } catch (e) {
      toast.error(errorMessage(e));
      return false;
    }
  };

  const shown = comments.filter((c) =>
    scope === "resolved" ? !!c.resolved_at : !c.resolved_at && (scope === "all" || c.file_id === activeFileId),
  );

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-1 border-b border-border p-2 text-xs">
        {(["all", "file", "resolved"] as const).map((s) => (
          <button key={s} onClick={() => setScope(s)} className={cn("rounded px-2 py-1", scope === s ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/60")}>
            {s === "all" ? "Open" : s === "file" ? "This file" : "Resolved"}
          </button>
        ))}
      </div>
      {commentDraft && (
        <div className="border-b border-border bg-accent/40 p-2">
          <div className="mb-1 text-xs text-muted-foreground">Comment on {fileName(commentDraft.fileId)}:{commentDraft.anchor.line}</div>
          {commentDraft.anchor.quote && <blockquote className="mb-2 max-h-16 overflow-hidden border-l-2 border-amber-400 pl-2 font-mono text-[11px] text-muted-foreground">{commentDraft.anchor.quote}</blockquote>}
          <Textarea autoFocus rows={3} value={draftBody} onChange={(e) => setDraftBody(e.target.value)} placeholder="Write a comment… use @name to mention" data-testid="comment-draft" />
          <div className="mt-2 flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => { setCommentDraft(null); setDraftBody(""); }}>Cancel</Button>
            <Button size="sm" disabled={!draftBody.trim()} onClick={async () => { if (await post(draftBody, commentDraft.fileId, commentDraft.anchor)) { setCommentDraft(null); setDraftBody(""); } }}>Comment</Button>
          </div>
        </div>
      )}
      <div ref={listRef} className="min-h-0 flex-1 space-y-2 overflow-y-auto p-2 scrollbar-thin">
        {shown.length === 0 && <Empty title="No comments" icon={<MessageSquarePlus className="size-6" />}>Select text in the editor and press Ctrl/⌘+Shift+M to comment.</Empty>}
        {shown.map((c) => (
          <CommentThread key={c.id} c={c} users={users} me={me?.id} canEdit={canEdit} projectId={projectId} fileName={fileName(c.file_id)}
            focused={c.id === focusCommentId} onJump={() => onJump(c)} onChanged={refresh} />
        ))}
      </div>
      <div className="shrink-0 border-t border-border p-2">
        <div className="flex gap-2">
          <Input value={general} onChange={(e) => setGeneral(e.target.value)} placeholder="Project discussion…" onKeyDown={async (e) => { if (e.key === "Enter" && general.trim() && (await post(general, null, null))) setGeneral(""); }} />
          <Button size="sm" disabled={!general.trim()} onClick={async () => { if (await post(general, null, null)) setGeneral(""); }}>Post</Button>
        </div>
      </div>
    </div>
  );
}

function CommentThread({ c, users, me, canEdit, projectId, fileName, focused, onJump, onChanged }: {
  c: Comment; users: Map<string, Member["user"]>; me?: string; canEdit: boolean; projectId: string; fileName?: string; focused: boolean;
  onJump: () => void; onChanged: () => void;
}) {
  const [reply, setReply] = useState("");
  const author = c.author_id ? users.get(c.author_id) : undefined;
  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      onChanged();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  return (
    <div data-cid={c.id} className={cn("rounded-md border border-border bg-card p-2 text-sm", focused && "ring-2 ring-amber-400")}>
      <div className="flex items-center gap-2">
        <Avatar name={author?.name ?? "?"} color={author?.avatar_color ?? "#888"} size={22} />
        <span className="font-medium">{author?.name ?? "Unknown"}</span>
        <span className="text-xs text-muted-foreground">{timeAgo(c.created_at)}</span>
        <div className="flex-1" />
        {(canEdit || c.author_id === me) && (
          c.resolved_at
            ? <Button size="xs" variant="ghost" onClick={() => void act(() => api.patch(`/api/projects/${projectId}/comments/${c.id}`, { resolved: false }))}><Undo2 />Reopen</Button>
            : <Button size="xs" variant="ghost" onClick={() => void act(() => api.patch(`/api/projects/${projectId}/comments/${c.id}`, { resolved: true }))}><Check />Resolve</Button>
        )}
        {c.author_id === me && <Button size="xs" variant="ghost" onClick={() => confirm("Delete this thread?") && void act(() => api.del(`/api/projects/${projectId}/comments/${c.id}`))} aria-label="Delete comment"><Trash2 /></Button>}
      </div>
      {fileName && (
        <button onClick={onJump} className="mt-1 block max-w-full truncate text-left font-mono text-[11px] text-primary hover:underline">
          {fileName}{c.anchor?.line ? `:${c.anchor.line}` : ""}{c.anchor?.quote ? ` — “${c.anchor.quote.slice(0, 60)}”` : ""}
        </button>
      )}
      <p className="mt-1 whitespace-pre-wrap break-words">{c.body}</p>
      {c.replies.map((r) => {
        const ra = r.author_id ? users.get(r.author_id) : undefined;
        return (
          <div key={r.id} className="mt-2 border-l-2 border-border pl-2">
            <div className="flex items-center gap-1.5 text-xs"><Avatar name={ra?.name ?? "?"} color={ra?.avatar_color ?? "#888"} size={16} /><b>{ra?.name ?? "Unknown"}</b><span className="text-muted-foreground">{timeAgo(r.created_at)}</span></div>
            <p className="whitespace-pre-wrap break-words text-sm">{r.body}</p>
          </div>
        );
      })}
      {!c.resolved_at && (
        <div className="mt-2 flex gap-1">
          <Input className="h-7 text-xs" value={reply} onChange={(e) => setReply(e.target.value)} placeholder="Reply…"
            onKeyDown={(e) => { if (e.key === "Enter" && reply.trim()) void act(() => api.post(`/api/projects/${projectId}/comments/${c.id}/replies`, { body: reply })).then(() => setReply("")); }} />
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ History
function DiffView({ original, current, dark }: { original: string; current: string; dark: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: current,
        extensions: [lineNumbers(), EditorView.editable.of(false), EditorState.readOnly.of(true), EditorView.lineWrapping,
          unifiedMergeView({ original, mergeControls: false, gutter: true }), EditorView.theme({}, { dark })],
      }),
    });
    return () => view.destroy();
  }, [original, current, dark]);
  return <div ref={host} className="h-full overflow-auto text-xs" />;
}

export function HistoryPanel({ projectId, file, members, canEdit, getCurrentText }: {
  projectId: string; file: FileNode | undefined; members: Member[]; canEdit: boolean; getCurrentText: () => string | null;
}) {
  const qc = useQueryClient();
  const [showDeleted, setShowDeleted] = useState(false);
  const [selected, setSelected] = useState<Version | null>(null);
  const [label, setLabel] = useState("");
  const users = useMemo(() => new Map(members.map((m) => [m.user.id, m.user])), [members]);
  const url = showDeleted ? `/api/projects/${projectId}/versions?deleted=true` : file ? `/api/projects/${projectId}/versions?file_id=${file.id}` : null;
  const versions = useQuery({ queryKey: ["versions", url], queryFn: () => api.get<Version[]>(url!), enabled: !!url, refetchInterval: 20_000 });
  const detail = useQuery({ queryKey: ["version", selected?.id], queryFn: () => api.get<Version>(`/api/projects/${projectId}/versions/${selected!.id}`), enabled: !!selected });
  const dark = document.documentElement.classList.contains("dark");

  const saveVersion = async () => {
    if (!file) return;
    try {
      await api.post(`/api/projects/${projectId}/files/${file.id}/versions`, { label: label || null });
      setLabel("");
      toast.success("Version saved");
      void versions.refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const restore = async (v: Version) => {
    if (!confirm(`Restore ${v.path} to the version from ${new Date(v.created_at).toLocaleString()}? The current text is saved as a version first.`)) return;
    try {
      await api.post(`/api/projects/${projectId}/versions/${v.id}/restore`);
      toast.success("Version restored");
      setSelected(null);
      void qc.invalidateQueries({ queryKey: ["files", projectId] });
      void versions.refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };

  if (selected) {
    const current = selected.file_id && file && selected.file_id === file.id ? getCurrentText() ?? "" : "";
    return (
      <div className="flex h-full min-h-0 flex-col">
        <div className="flex shrink-0 items-center gap-2 border-b border-border p-2 text-xs">
          <Button size="xs" variant="ghost" onClick={() => setSelected(null)}>← Back</Button>
          <span className="flex-1 truncate">{selected.path} · {new Date(selected.created_at).toLocaleString()} <span className="text-muted-foreground">(red = this version, green = current)</span></span>
          {canEdit && <Button size="xs" onClick={() => void restore(selected)}><RotateCcw />Restore</Button>}
        </div>
        <div className="min-h-0 flex-1">{detail.data?.content != null ? <DiffView original={detail.data.content} current={current} dark={dark} /> : <Spinner />}</div>
      </div>
    );
  }
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-1 border-b border-border p-2 text-xs">
        <button onClick={() => setShowDeleted(false)} className={cn("rounded px-2 py-1", !showDeleted ? "bg-muted font-medium" : "text-muted-foreground")}>{file ? file.name : "Current file"}</button>
        <button onClick={() => setShowDeleted(true)} className={cn("rounded px-2 py-1", showDeleted ? "bg-muted font-medium" : "text-muted-foreground")}>Deleted files</button>
      </div>
      {!showDeleted && file && canEdit && (
        <div className="flex shrink-0 gap-1 border-b border-border p-2">
          <Input className="h-8 text-xs" placeholder="Label (optional), e.g. “Submitted”" value={label} onChange={(e) => setLabel(e.target.value)} />
          <Button size="sm" onClick={saveVersion}><Save />Save version</Button>
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto p-2 scrollbar-thin">
        {!url ? <Empty title="Open a file to see its history" icon={<History className="size-6" />} /> : versions.isLoading ? <Spinner /> :
          !versions.data?.length ? <Empty title="No versions yet">Versions are saved automatically while you edit.</Empty> :
          versions.data.map((v) => (
            <button key={v.id} onClick={() => setSelected(v)} className="mb-1 block w-full rounded-md border border-border p-2 text-left text-xs hover:bg-muted/60">
              <div className="flex items-center gap-2">
                <span className="font-medium">{new Date(v.created_at).toLocaleString()}</span>
                <Badge>{v.kind}</Badge>
                {v.label && <span className="truncate text-primary">{v.label}</span>}
              </div>
              <div className="mt-1 flex items-center gap-1 text-muted-foreground">
                {showDeleted && <span className="font-mono">{v.path} · </span>}
                {v.author_ids.map((a) => users.get(a)).filter(Boolean).map((u) => <Avatar key={u!.id} name={u!.name} color={u!.avatar_color} size={16} />)}
                <span>{(v.size / 1024).toFixed(1)} KB</span>
              </div>
            </button>
          ))}
      </div>
    </div>
  );
}

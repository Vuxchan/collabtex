import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ChevronDown, ChevronRight, Download, File, FileCode2, FilePlus, FileText, Folder, FolderOpen, FolderPlus, Image as ImageIcon,
  MoreVertical, Pencil, Star, Trash2, Upload,
} from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import type { FileNode } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Dropdown, DropdownContent, DropdownItem, DropdownSeparator, DropdownTrigger } from "@/components/ui/dropdown";
import { Tooltip } from "@/components/ui/misc";
import type { PresenceEntry } from "@/lib/types";

interface TreeNode extends FileNode { children: TreeNode[] }

function buildTree(files: FileNode[]): TreeNode[] {
  const map = new Map<string, TreeNode>(files.map((f) => [f.id, { ...f, children: [] }]));
  const roots: TreeNode[] = [];
  for (const n of map.values()) {
    const parent = n.parent_id ? map.get(n.parent_id) : undefined;
    (parent ? parent.children : roots).push(n);
  }
  const sort = (a: TreeNode[]) => {
    a.sort((x, y) => (x.kind === y.kind ? x.name.localeCompare(y.name) : x.kind === "folder" ? -1 : 1));
    a.forEach((c) => sort(c.children));
  };
  sort(roots);
  return roots;
}

function iconFor(n: FileNode, open: boolean) {
  if (n.kind === "folder") return open ? <FolderOpen className="size-4 text-amber-500" /> : <Folder className="size-4 text-amber-500" />;
  if (/\.(png|jpe?g|gif|svg|webp|eps|pdf)$/i.test(n.name)) return <ImageIcon className="size-4 text-emerald-500" />;
  if (/\.(tex|sty|cls|ltx)$/i.test(n.name)) return <FileCode2 className="size-4 text-indigo-500" />;
  if (/\.bib$/i.test(n.name)) return <FileText className="size-4 text-rose-500" />;
  return <File className="size-4 text-muted-foreground" />;
}

/** Recursively read dropped folders (webkitGetAsEntry) into File objects with relative paths. */
async function filesFromDrop(dt: DataTransfer): Promise<{ file: File; path: string }[]> {
  const out: { file: File; path: string }[] = [];
  const walk = async (entry: FileSystemEntry, prefix: string): Promise<void> => {
    if (entry.isFile) {
      const file = await new Promise<File>((res, rej) => (entry as FileSystemFileEntry).file(res, rej));
      out.push({ file, path: prefix + entry.name });
    } else if (entry.isDirectory) {
      const reader = (entry as FileSystemDirectoryEntry).createReader();
      let batch: FileSystemEntry[];
      do {
        batch = await new Promise<FileSystemEntry[]>((res, rej) => reader.readEntries(res, rej));
        for (const e of batch) await walk(e, `${prefix}${entry.name}/`);
      } while (batch.length > 0);
    }
  };
  const entries = Array.from(dt.items).map((i) => i.webkitGetAsEntry?.()).filter(Boolean) as FileSystemEntry[];
  if (entries.length) for (const e of entries) await walk(e, "");
  else for (const f of Array.from(dt.files)) out.push({ file: f, path: f.name });
  return out;
}

interface Props {
  projectId: string;
  files: FileNode[];
  activeFileId: string | null;
  mainFileId: string | null;
  canEdit: boolean;
  presence: PresenceEntry[];
  onOpen: (f: FileNode) => void;
  onSetMain: (f: FileNode) => void;
  onChanged: () => void;
}

export function FileTree({ projectId, files, activeFileId, mainFileId, canEdit, presence, onOpen, onSetMain, onChanged }: Props) {
  const tree = useMemo(() => buildTree(files), [files]);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [dropTarget, setDropTarget] = useState<string | "root" | null>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const uploadParent = useRef<string | null>(null);

  const run = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      onChanged();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };

  const upload = async (items: { file: File; path: string }[], parentId: string | null) => {
    if (!items.length) return;
    const form = new FormData();
    for (const it of items) form.append("files", it.file, it.path);
    if (parentId) form.append("parent_id", parentId);
    const t = toast.loading(`Uploading ${items.length} file${items.length > 1 ? "s" : ""}…`);
    try {
      await api.upload(`/api/projects/${projectId}/files/upload`, form);
      toast.success("Upload complete", { id: t });
      onChanged();
    } catch (e) {
      if (e instanceof Error && /already exists/.test(e.message) && confirm(`${e.message}. Overwrite existing files?`)) {
        form.append("overwrite", "true");
        await api.upload(`/api/projects/${projectId}/files/upload`, form).then(onChanged, (err) => toast.error(errorMessage(err)));
        toast.dismiss(t);
      } else toast.error(errorMessage(e), { id: t });
    }
  };

  const create = (parentId: string | null, kind: "file" | "folder") => {
    const name = prompt(kind === "file" ? "New file name (e.g. chapter.tex)" : "New folder name");
    if (name) void run(() => api.post(`/api/projects/${projectId}/files`, { name, parent_id: parentId, kind }));
  };

  const onDrop = async (e: React.DragEvent, folderId: string | null) => {
    e.preventDefault();
    e.stopPropagation();
    setDropTarget(null);
    if (!canEdit) return;
    const moved = e.dataTransfer.getData("application/x-ctx-file");
    if (moved) {
      if (moved !== folderId) await run(() => api.patch(`/api/projects/${projectId}/files/${moved}`, { move: true, parent_id: folderId }));
      return;
    }
    await upload(await filesFromDrop(e.dataTransfer), folderId);
  };

  const viewersOf = (id: string) => presence.filter((p) => p.file_id === id);

  const renderNode = (n: TreeNode, depth: number) => {
    const open = !collapsed.has(n.id);
    const viewers = n.kind === "file" ? viewersOf(n.id) : [];
    return (
      <div key={n.id}>
        <div
          className={cn(
            "group flex h-7 cursor-pointer select-none items-center gap-1 rounded pr-1 text-sm hover:bg-muted",
            n.id === activeFileId && "bg-accent font-medium",
            dropTarget === n.id && "ring-1 ring-primary",
          )}
          style={{ paddingLeft: depth * 12 + 4 }}
          draggable={canEdit}
          onDragStart={(e) => e.dataTransfer.setData("application/x-ctx-file", n.id)}
          onDragOver={(e) => { if (n.kind === "folder" && canEdit) { e.preventDefault(); e.stopPropagation(); setDropTarget(n.id); } }}
          onDragLeave={() => setDropTarget(null)}
          onDrop={(e) => n.kind === "folder" && void onDrop(e, n.id)}
          onClick={() => (n.kind === "folder" ? setCollapsed((s) => { const c = new Set(s); if (c.has(n.id)) c.delete(n.id); else c.add(n.id); return c; }) : onOpen(n))}
          data-testid={`tree-${n.path}`}
        >
          {n.kind === "folder" ? (open ? <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" /> : <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />) : <span className="w-3.5 shrink-0" />}
          {iconFor(n, open)}
          <span className="min-w-0 flex-1 truncate">{n.name}</span>
          {n.id === mainFileId && <Tooltip content="Main document"><Star className="size-3 shrink-0 fill-amber-400 text-amber-400" /></Tooltip>}
          {viewers.slice(0, 3).map((v) => <span key={v.conn_id} title={v.name} className="size-2 shrink-0 rounded-full" style={{ background: v.color }} />)}
          <Dropdown>
            <DropdownTrigger asChild>
              <button className="rounded p-0.5 opacity-0 hover:bg-background group-hover:opacity-100 data-[state=open]:opacity-100" onClick={(e) => e.stopPropagation()} aria-label={`Actions for ${n.name}`}>
                <MoreVertical className="size-3.5" />
              </button>
            </DropdownTrigger>
            <DropdownContent align="start" onClick={(e) => e.stopPropagation()}>
              {n.kind === "folder" && canEdit && (
                <>
                  <DropdownItem onSelect={() => create(n.id, "file")}><FilePlus />New file</DropdownItem>
                  <DropdownItem onSelect={() => create(n.id, "folder")}><FolderPlus />New folder</DropdownItem>
                  <DropdownItem onSelect={() => { uploadParent.current = n.id; uploadRef.current?.click(); }}><Upload />Upload here</DropdownItem>
                  <DropdownSeparator />
                </>
              )}
              {n.kind === "file" && n.is_text && n.name.endsWith(".tex") && canEdit && <DropdownItem onSelect={() => onSetMain(n)}><Star />Set as main document</DropdownItem>}
              {n.kind === "file" && <DropdownItem asChild><a href={`/api/projects/${projectId}/files/${n.id}/download`}><Download />Download</a></DropdownItem>}
              {canEdit && (
                <>
                  <DropdownItem onSelect={() => { const name = prompt("Rename", n.name); if (name && name !== n.name) void run(() => api.patch(`/api/projects/${projectId}/files/${n.id}`, { name })); }}><Pencil />Rename</DropdownItem>
                  <DropdownItem danger onSelect={() => { if (confirm(`Delete ${n.path}${n.kind === "folder" ? " and everything inside it" : ""}? Text files can be recovered from History.`)) void run(() => api.del(`/api/projects/${projectId}/files/${n.id}`)); }}><Trash2 />Delete</DropdownItem>
                </>
              )}
            </DropdownContent>
          </Dropdown>
        </div>
        {n.kind === "folder" && open && n.children.map((c) => renderNode(c, depth + 1))}
      </div>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center justify-between border-b border-border px-2">
        <span className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Files</span>
        {canEdit && (
          <div className="flex">
            <Tooltip content="New file"><Button size="icon" variant="ghost" className="size-7" onClick={() => create(null, "file")} aria-label="New file"><FilePlus /></Button></Tooltip>
            <Tooltip content="New folder"><Button size="icon" variant="ghost" className="size-7" onClick={() => create(null, "folder")} aria-label="New folder"><FolderPlus /></Button></Tooltip>
            <Tooltip content="Upload files"><Button size="icon" variant="ghost" className="size-7" onClick={() => { uploadParent.current = null; uploadRef.current?.click(); }} aria-label="Upload files"><Upload /></Button></Tooltip>
          </div>
        )}
        <input ref={uploadRef} type="file" multiple hidden data-testid="upload-input"
          onChange={(e) => { const fl = Array.from(e.target.files ?? []); void upload(fl.map((f) => ({ file: f, path: f.name })), uploadParent.current); e.target.value = ""; }} />
      </div>
      <div
        className={cn("min-h-0 flex-1 overflow-y-auto p-1 scrollbar-thin", dropTarget === "root" && "bg-accent/50")}
        onDragOver={(e) => { if (canEdit) { e.preventDefault(); setDropTarget("root"); } }}
        onDragLeave={(e) => { if (e.currentTarget === e.target) setDropTarget(null); }}
        onDrop={(e) => void onDrop(e, null)}
      >
        {tree.map((n) => renderNode(n, 0))}
        {canEdit && <div className="mt-3 px-2 text-[11px] leading-snug text-muted-foreground">Drag files or folders here to upload. Drag items onto folders to move them.</div>}
      </div>
    </div>
  );
}

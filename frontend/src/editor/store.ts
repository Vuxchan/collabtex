import { create } from "zustand";
import type { CommentAnchor, Diagnostic, PresenceEntry } from "@/lib/types";

export type SyncState = "connecting" | "synced" | "saving" | "offline";

export interface PdfTarget {
  page: number;
  x: number;
  y: number;
  width: number;
  height: number;
  nonce: number;
}

interface EditorState {
  openTabs: string[];
  activeFileId: string | null;
  syncState: Record<string, SyncState>;
  gotoRequest: { fileId: string; line: number; nonce: number } | null;
  pdfTarget: PdfTarget | null;
  rightTab: "pdf" | "logs" | "comments" | "history";
  presence: PresenceEntry[];
  commentDraft: { fileId: string; anchor: CommentAnchor } | null;
  focusCommentId: string | null;
  cursorLine: number;
  openFile: (id: string) => void;
  closeTab: (id: string) => void;
  setSync: (id: string, s: SyncState) => void;
  goto: (fileId: string, line: number) => void;
  showInPdf: (t: Omit<PdfTarget, "nonce">) => void;
  setRightTab: (t: EditorState["rightTab"]) => void;
  setPresence: (p: PresenceEntry[]) => void;
  setCommentDraft: (d: EditorState["commentDraft"]) => void;
  setFocusComment: (id: string | null) => void;
  setCursorLine: (n: number) => void;
  pruneTabs: (existing: Set<string>) => void;
  reset: () => void;
}

export const useEditor = create<EditorState>((set, get) => ({
  openTabs: [],
  activeFileId: null,
  syncState: {},
  gotoRequest: null,
  pdfTarget: null,
  rightTab: "pdf",
  presence: [],
  commentDraft: null,
  focusCommentId: null,
  cursorLine: 1,
  openFile: (id) => set((s) => ({ openTabs: s.openTabs.includes(id) ? s.openTabs : [...s.openTabs, id], activeFileId: id })),
  closeTab: (id) =>
    set((s) => {
      const idx = s.openTabs.indexOf(id);
      const openTabs = s.openTabs.filter((t) => t !== id);
      const activeFileId = s.activeFileId === id ? (openTabs[Math.max(0, idx - 1)] ?? null) : s.activeFileId;
      return { openTabs, activeFileId };
    }),
  setSync: (id, st) => set((s) => (s.syncState[id] === st ? s : { syncState: { ...s.syncState, [id]: st } })),
  goto: (fileId, line) => {
    get().openFile(fileId);
    set({ gotoRequest: { fileId, line, nonce: Date.now() } });
  },
  showInPdf: (t) => set({ pdfTarget: { ...t, nonce: Date.now() }, rightTab: "pdf" }),
  setRightTab: (rightTab) => set({ rightTab }),
  setPresence: (presence) => set({ presence }),
  setCommentDraft: (commentDraft) => set({ commentDraft, rightTab: commentDraft ? "comments" : get().rightTab }),
  setFocusComment: (focusCommentId) => set({ focusCommentId }),
  setCursorLine: (cursorLine) => set({ cursorLine }),
  pruneTabs: (existing) =>
    set((s) => {
      const openTabs = s.openTabs.filter((t) => existing.has(t));
      if (openTabs.length === s.openTabs.length) return s;
      return { openTabs, activeFileId: s.activeFileId && existing.has(s.activeFileId) ? s.activeFileId : (openTabs[0] ?? null) };
    }),
  reset: () => set({ openTabs: [], activeFileId: null, syncState: {}, gotoRequest: null, pdfTarget: null, presence: [], commentDraft: null, focusCommentId: null }),
}));

export function diagnosticsForFile(diags: Diagnostic[] | undefined, path: string | undefined): Diagnostic[] {
  if (!diags || !path) return [];
  // typesetting "info" (over/underfull boxes) stays in the Logs panel, not the gutter
  return diags.filter((d) => d.file === path && d.line && d.severity !== "info");
}

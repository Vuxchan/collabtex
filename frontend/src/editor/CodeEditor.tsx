import { useEffect, useRef } from "react";
import * as Y from "yjs";
import { WebsocketProvider } from "y-websocket";
import { yCollab, yUndoManagerKeymap } from "y-codemirror.next";
import { Compartment, EditorState, Prec, StateEffect, StateField, type Extension } from "@codemirror/state";
import {
  Decoration, type DecorationSet, EditorView, crosshairCursor, drawSelection, dropCursor, highlightActiveLine,
  highlightActiveLineGutter, highlightSpecialChars, keymap, lineNumbers, rectangularSelection,
} from "@codemirror/view";
import { defaultKeymap, indentWithTab } from "@codemirror/commands";
import { bracketMatching, foldGutter, foldKeymap, indentOnInput, syntaxHighlighting, HighlightStyle } from "@codemirror/language";
import { autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap } from "@codemirror/autocomplete";
import { highlightSelectionMatches, search, searchKeymap } from "@codemirror/search";
import { lintGutter, lintKeymap, setDiagnostics, type Diagnostic as CMDiagnostic } from "@codemirror/lint";
import { tags as t } from "@lezer/highlight";
import { wsUrl } from "@/lib/api";
import type { Comment, Diagnostic } from "@/lib/types";
import { useAuth, useTheme } from "@/stores/app";
import { languageForFile, latexCompletions, type ProjectSymbols } from "./latex";
import { useEditor } from "./store";

export interface EditorHandle {
  view: EditorView;
  ytext: Y.Text;
}

const lightHighlight = HighlightStyle.define([
  { tag: [t.keyword, t.tagName], color: "#7c3aed" },
  { tag: [t.atom, t.bracket], color: "#0369a1" },
  { tag: t.comment, color: "#64748b", fontStyle: "italic" },
  { tag: [t.string, t.special(t.string)], color: "#15803d" },
  { tag: [t.number, t.bool], color: "#b45309" },
  { tag: [t.variableName, t.propertyName], color: "#0f766e" },
  { tag: t.heading, fontWeight: "bold" },
  { tag: t.invalid, color: "#dc2626" },
]);
const darkHighlight = HighlightStyle.define([
  { tag: [t.keyword, t.tagName], color: "#c4b5fd" },
  { tag: [t.atom, t.bracket], color: "#7dd3fc" },
  { tag: t.comment, color: "#7c8aa5", fontStyle: "italic" },
  { tag: [t.string, t.special(t.string)], color: "#86efac" },
  { tag: [t.number, t.bool], color: "#fcd34d" },
  { tag: [t.variableName, t.propertyName], color: "#5eead4" },
  { tag: t.heading, fontWeight: "bold" },
  { tag: t.invalid, color: "#f87171" },
]);

function themeFor(dark: boolean): Extension {
  return [
    EditorView.theme(
      {
        "&": { backgroundColor: "var(--bg)", color: "var(--fg)" },
        ".cm-gutters": { backgroundColor: "var(--bg)", color: "var(--muted-fg)", borderRight: "1px solid var(--border)" },
        ".cm-activeLine": { backgroundColor: dark ? "#ffffff08" : "#0000000a" },
        ".cm-activeLineGutter": { backgroundColor: dark ? "#ffffff0d" : "#0000000d" },
        "&.cm-focused .cm-selectionBackground, .cm-selectionBackground, ::selection": { backgroundColor: dark ? "#3b4a7a !important" : "#c7d2fe !important" },
        ".cm-cursor": { borderLeftColor: "var(--fg)" },
        ".cm-panels": { backgroundColor: "var(--muted)", color: "var(--fg)" },
        ".cm-tooltip": { backgroundColor: "var(--card)", border: "1px solid var(--border)" },
        ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--primary)", color: "var(--primary-fg)" },
        ".cm-searchMatch": { backgroundColor: dark ? "#854d0e88" : "#fde68a" },
      },
      { dark },
    ),
    syntaxHighlighting(dark ? darkHighlight : lightHighlight),
  ];
}

// --- Inline comment highlights --------------------------------------------------------
const setCommentRanges = StateEffect.define<{ from: number; to: number; id: string }[]>();
const commentField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(deco, tr) {
    deco = deco.map(tr.changes);
    for (const e of tr.effects) {
      if (e.is(setCommentRanges)) {
        const ranges = e.value
          .filter((r) => r.to > r.from && r.to <= tr.state.doc.length)
          .sort((a, b) => a.from - b.from)
          .map((r) => Decoration.mark({ class: "cm-comment-range", attributes: { "data-comment-id": r.id } }).range(r.from, r.to));
        deco = Decoration.set(ranges, true);
      }
    }
    return deco;
  },
  provide: (f) => EditorView.decorations.from(f),
});

export function encodeRelPos(ytext: Y.Text, index: number): string {
  const rel = Y.createRelativePositionFromTypeIndex(ytext, index);
  const bytes = Y.encodeRelativePosition(rel);
  return btoa(String.fromCharCode(...bytes));
}

export function decodeRelPos(doc: Y.Doc, b64: string): number | null {
  try {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const abs = Y.createAbsolutePositionFromRelativePosition(Y.decodeRelativePosition(bytes), doc);
    return abs ? abs.index : null;
  } catch {
    return null;
  }
}

function toCMDiagnostics(view: EditorView, diags: Diagnostic[]): CMDiagnostic[] {
  const doc = view.state.doc;
  return diags
    .filter((d) => d.line && d.line <= doc.lines)
    .map((d) => {
      const line = doc.line(d.line!);
      let from = line.from;
      let to = line.to;
      if (d.context) {
        const idx = line.text.indexOf(d.context.trim().split(/\s+/).pop() ?? "");
        if (idx >= 0) {
          from = line.from + idx;
          to = Math.min(line.to, from + Math.max(1, (d.context.trim().split(/\s+/).pop() ?? "").length));
        }
      }
      return { from, to: Math.max(to, from), severity: d.severity === "info" ? "info" : d.severity, message: d.message, source: d.source };
    });
}

interface Props {
  fileId: string;
  fileName: string;
  path: string;
  readOnly: boolean;
  active: boolean;
  diagnostics: Diagnostic[];
  comments: Comment[];
  onCompile: () => void;
  onForwardSync: (line: number) => void;
  getSymbols: () => ProjectSymbols;
  onReady?: (h: EditorHandle | null) => void;
}

export function CodeEditor(props: Props) {
  const host = useRef<HTMLDivElement>(null);
  const viewRef = useRef<EditorView | null>(null);
  const docRef = useRef<Y.Doc | null>(null);
  const ytextRef = useRef<Y.Text | null>(null);
  const propsRef = useRef(props);
  propsRef.current = props;
  const themeComp = useRef(new Compartment());
  const readOnlyComp = useRef(new Compartment());
  const dark = useTheme((s) => s.theme === "dark");
  const user = useAuth((s) => s.user);
  const setSync = useEditor((s) => s.setSync);

  // Create document, provider and view once per file
  useEffect(() => {
    const ydoc = new Y.Doc();
    const ytext = ydoc.getText("content");
    const provider = new WebsocketProvider(wsUrl("/ws/doc"), props.fileId, ydoc, { disableBc: true, maxBackoffTime: 5000 });
    const color = user?.avatar_color ?? "#6366f1";
    provider.awareness.setLocalStateField("user", { name: user?.name ?? "Anonymous", color, colorLight: color + "33", id: user?.id });
    const undoManager = new Y.UndoManager(ytext);
    docRef.current = ydoc;
    ytextRef.current = ytext;

    // Save-state tracking: y-websocket has no acks, so "saved" means connected + synced + quiet for a moment.
    let quietTimer: ReturnType<typeof setTimeout> | undefined;
    const fid = props.fileId;
    setSync(fid, "connecting");
    const refreshSync = () => {
      if (!provider.wsconnected) setSync(fid, "offline");
      else if (provider.synced) setSync(fid, "synced");
    };
    provider.on("status", () => refreshSync());
    provider.on("sync", () => refreshSync());
    ydoc.on("update", (_u: Uint8Array, origin: unknown) => {
      if (origin === provider) return;
      if (!provider.wsconnected) return setSync(fid, "offline");
      setSync(fid, "saving");
      clearTimeout(quietTimer);
      quietTimer = setTimeout(refreshSync, 700);
    });

    const lang = languageForFile(props.fileName);
    const extensions: Extension[] = [
      lineNumbers(), highlightActiveLineGutter(), highlightSpecialChars(), foldGutter(), drawSelection(), dropCursor(),
      EditorState.allowMultipleSelections.of(true), indentOnInput(), bracketMatching(), closeBrackets(),
      autocompletion({ override: lang ? [latexCompletions(() => propsRef.current.getSymbols())] : [], activateOnTyping: true }),
      rectangularSelection(), crosshairCursor(), highlightActiveLine(), highlightSelectionMatches(), search({ top: true }), lintGutter(),
      EditorView.lineWrapping,
      Prec.highest(keymap.of([
        { key: "Mod-Enter", run: () => { propsRef.current.onCompile(); return true; } },
        { key: "Mod-s", run: () => { propsRef.current.onCompile(); return true; }, preventDefault: true },
        { key: "Mod-Alt-j", run: (v) => { propsRef.current.onForwardSync(v.state.doc.lineAt(v.state.selection.main.head).number); return true; } },
        { key: "Mod-Shift-m", run: (v) => { startComment(v); return true; } },
      ])),
      keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap, ...foldKeymap, ...completionKeymap, ...lintKeymap, ...yUndoManagerKeymap, indentWithTab]),
      yCollab(ytext, provider.awareness, { undoManager }),
      commentField,
      themeComp.current.of(themeFor(dark)),
      readOnlyComp.current.of([EditorState.readOnly.of(props.readOnly), EditorView.editable.of(!props.readOnly)]),
      EditorView.updateListener.of((u) => {
        if (u.selectionSet || u.docChanged) {
          if (propsRef.current.active) useEditor.getState().setCursorLine(u.state.doc.lineAt(u.state.selection.main.head).number);
        }
      }),
      EditorView.domEventHandlers({
        click: (e, v) => {
          const el = (e.target as HTMLElement).closest("[data-comment-id]");
          if (el) useEditor.getState().setFocusComment(el.getAttribute("data-comment-id"));
          if ((e.ctrlKey || e.metaKey) && e.altKey) {
            const pos = v.posAtCoords({ x: e.clientX, y: e.clientY });
            if (pos != null) propsRef.current.onForwardSync(v.state.doc.lineAt(pos).number);
          }
          return false;
        },
      }),
    ];
    if (lang) extensions.push(lang);

    const view = new EditorView({ state: EditorState.create({ doc: ytext.toString(), extensions }), parent: host.current! });
    viewRef.current = view;
    propsRef.current.onReady?.({ view, ytext });

    function startComment(v: EditorView) {
      const sel = v.state.selection.main;
      const from = sel.empty ? v.state.doc.lineAt(sel.head).from : sel.from;
      const to = sel.empty ? v.state.doc.lineAt(sel.head).to : sel.to;
      useEditor.getState().setCommentDraft({
        fileId: propsRef.current.fileId,
        anchor: {
          start: encodeRelPos(ytext, from), end: encodeRelPos(ytext, to),
          line: v.state.doc.lineAt(from).number, quote: v.state.sliceDoc(from, to).slice(0, 500),
        },
      });
    }
    (view as unknown as { startComment: () => void }).startComment = () => startComment(view);

    return () => {
      clearTimeout(quietTimer);
      propsRef.current.onReady?.(null);
      view.destroy();
      provider.destroy();
      ydoc.destroy();
      viewRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.fileId]);

  useEffect(() => {
    viewRef.current?.dispatch({ effects: themeComp.current.reconfigure(themeFor(dark)) });
  }, [dark]);

  useEffect(() => {
    viewRef.current?.dispatch({ effects: readOnlyComp.current.reconfigure([EditorState.readOnly.of(props.readOnly), EditorView.editable.of(!props.readOnly)]) });
  }, [props.readOnly]);

  // Compile diagnostics -> lint markers
  useEffect(() => {
    const v = viewRef.current;
    if (v) v.dispatch(setDiagnostics(v.state, toCMDiagnostics(v, props.diagnostics)));
  }, [props.diagnostics]);

  // Inline comment ranges (anchored with Yjs relative positions, so they follow concurrent edits)
  useEffect(() => {
    const v = viewRef.current;
    const ydoc = docRef.current;
    if (!v || !ydoc) return;
    const apply = () => {
      const ranges = props.comments
        .filter((c) => c.file_id === props.fileId && !c.resolved_at && c.anchor?.start && c.anchor?.end)
        .map((c) => ({ id: c.id, from: decodeRelPos(ydoc, c.anchor!.start!) ?? -1, to: decodeRelPos(ydoc, c.anchor!.end!) ?? -1 }))
        .filter((r) => r.from >= 0 && r.to >= 0);
      v.dispatch({ effects: setCommentRanges.of(ranges) });
    };
    apply();
    const t = setTimeout(apply, 800); // after initial sync
    return () => clearTimeout(t);
  }, [props.comments, props.fileId]);

  // Go-to-line requests (diagnostics, SyncTeX inverse search, comments)
  const gotoRequest = useEditor((s) => s.gotoRequest);
  useEffect(() => {
    const v = viewRef.current;
    if (!v || !gotoRequest || gotoRequest.fileId !== props.fileId) return;
    const go = () => {
      const line = v.state.doc.line(Math.min(Math.max(1, gotoRequest.line), v.state.doc.lines));
      v.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: "center" }) });
      v.focus();
    };
    // the document may still be syncing right after opening
    if (v.state.doc.length === 0) setTimeout(go, 600);
    else go();
  }, [gotoRequest, props.fileId]);

  useEffect(() => {
    if (props.active) requestAnimationFrame(() => viewRef.current?.requestMeasure());
  }, [props.active]);

  return <div ref={host} className="h-full min-h-0 overflow-hidden" style={{ display: props.active ? "block" : "none" }} data-testid={`editor-${props.path}`} />;
}

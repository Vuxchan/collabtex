import { useCallback, useEffect, useRef, useState } from "react";
import * as pdfjs from "pdfjs-dist";
import type { PDFDocumentProxy, PDFPageProxy } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { ChevronDown, ChevronUp, Download, Maximize2, Minus, Plus, Search, X } from "lucide-react";
import { fetchBinary } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Spinner, Tooltip } from "@/components/ui/misc";
import { useEditor } from "./store";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

interface Props {
  url: string | null;
  downloadUrl: string | null;
  onInverseSync: (page: number, x: number, y: number) => void;
  banner?: React.ReactNode;
}

interface PageInfo { width: number; height: number }

export function PdfViewer({ url, downloadUrl, onInverseSync, banner }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [pages, setPages] = useState<PageInfo[]>([]);
  const [scale, setScale] = useState<number | "fit">("fit");
  const [effectiveScale, setEffectiveScale] = useState(1);
  const [current, setCurrent] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<{ page: number; item: number }[]>([]);
  const [hitIdx, setHitIdx] = useState(0);
  const textCache = useRef<Map<number, string[]>>(new Map());
  const scrollRestore = useRef<number | null>(null);
  const pdfTarget = useEditor((s) => s.pdfTarget);

  // Load document (keeps relative scroll position across recompiles)
  const taskRef = useRef<ReturnType<typeof pdfjs.getDocument> | null>(null);
  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    const el = container.current;
    if (el && el.scrollHeight > 0) scrollRestore.current = el.scrollTop / el.scrollHeight;
    fetchBinary(url)
      .then(async (buf) => {
        if (cancelled) return;
        const task = pdfjs.getDocument({ data: new Uint8Array(buf) });
        const d = await task.promise;
        if (cancelled) return void task.destroy();
        const infos: PageInfo[] = [];
        for (let i = 1; i <= d.numPages; i++) {
          const pg = await d.getPage(i);
          const vp = pg.getViewport({ scale: 1 });
          infos.push({ width: vp.width, height: vp.height });
        }
        textCache.current = new Map();
        const old = taskRef.current;
        taskRef.current = task;
        setPages(infos);
        setDoc(d);
        // destroy the previous document after the new one is displayed
        setTimeout(() => void old?.destroy(), 1000);
      })
      .catch((e) => !cancelled && setError(String(e?.message ?? e)))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [url]);
  useEffect(() => () => void taskRef.current?.destroy(), []);

  // Fit-to-width scale
  const computeScale = useCallback(() => {
    if (scale !== "fit") return setEffectiveScale(scale);
    const w = container.current?.clientWidth ?? 800;
    const pw = pages[0]?.width ?? 612;
    setEffectiveScale(Math.max(0.3, Math.min(4, (w - 32) / pw)));
  }, [scale, pages]);
  useEffect(() => {
    computeScale();
    const ro = new ResizeObserver(() => computeScale());
    if (container.current) ro.observe(container.current);
    return () => ro.disconnect();
  }, [computeScale]);

  useEffect(() => {
    if (scrollRestore.current != null && container.current && pages.length) {
      const el = container.current;
      requestAnimationFrame(() => {
        el.scrollTop = scrollRestore.current! * el.scrollHeight;
        scrollRestore.current = null;
      });
    }
  }, [doc, pages.length, effectiveScale]);

  const onScroll = () => {
    const el = container.current;
    if (!el) return;
    const mid = el.scrollTop + el.clientHeight / 3;
    const children = Array.from(el.querySelectorAll<HTMLElement>("[data-page]"));
    for (const c of children) {
      if (c.offsetTop + c.offsetHeight > mid) {
        setCurrent(Number(c.dataset.page));
        break;
      }
    }
  };

  const goToPage = (n: number, offsetY = 0) => {
    const el = container.current?.querySelector<HTMLElement>(`[data-page="${n}"]`);
    if (el && container.current) container.current.scrollTo({ top: el.offsetTop - 12 + offsetY, behavior: "smooth" });
  };

  // SyncTeX forward: scroll to + flash highlight
  useEffect(() => {
    if (!pdfTarget || !pages.length) return;
    goToPage(pdfTarget.page, Math.max(0, pdfTarget.y * effectiveScale - 80));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pdfTarget]);

  // Search across text content
  const runSearch = async (q: string) => {
    setQuery(q);
    if (!doc || q.trim().length < 2) return setHits([]);
    const found: { page: number; item: number }[] = [];
    const needle = q.toLowerCase();
    for (let i = 1; i <= doc.numPages; i++) {
      let items = textCache.current.get(i);
      if (!items) {
        const tc = await (await doc.getPage(i)).getTextContent();
        items = tc.items.map((it) => ("str" in it ? it.str : ""));
        textCache.current.set(i, items);
      }
      items.forEach((s, idx) => s.toLowerCase().includes(needle) && found.push({ page: i, item: idx }));
    }
    setHits(found);
    setHitIdx(0);
    if (found[0]) goToPage(found[0].page);
  };
  const stepHit = (d: number) => {
    if (!hits.length) return;
    const n = (hitIdx + d + hits.length) % hits.length;
    setHitIdx(n);
    goToPage(hits[n].page);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "f" && container.current?.matches(":hover")) {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const zoom = (f: number) => setScale(Math.max(0.3, Math.min(4, effectiveScale * f)));

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2 text-xs">
        <Tooltip content="Zoom out"><Button size="icon" variant="ghost" className="size-7" onClick={() => zoom(1 / 1.15)} aria-label="Zoom out"><Minus /></Button></Tooltip>
        <span className="w-12 text-center tabular-nums">{Math.round(effectiveScale * 100)}%</span>
        <Tooltip content="Zoom in"><Button size="icon" variant="ghost" className="size-7" onClick={() => zoom(1.15)} aria-label="Zoom in"><Plus /></Button></Tooltip>
        <Tooltip content="Fit width"><Button size="icon" variant="ghost" className="size-7" onClick={() => setScale("fit")} aria-label="Fit width"><Maximize2 /></Button></Tooltip>
        <div className="mx-2 flex items-center gap-1">
          <input
            className="h-6 w-10 rounded border border-border bg-background text-center tabular-nums"
            value={current}
            onChange={(e) => { const n = Number(e.target.value); if (n >= 1 && n <= pages.length) goToPage(n); setCurrent(n || 1); }}
            aria-label="Page number"
          />
          <span className="text-muted-foreground">/ {pages.length || "–"}</span>
        </div>
        <div className="flex-1" />
        {loading && <Spinner className="size-3.5" />}
        <Tooltip content="Search PDF"><Button size="icon" variant="ghost" className="size-7" onClick={() => setSearchOpen((o) => !o)} aria-label="Search PDF"><Search /></Button></Tooltip>
        {downloadUrl && <Tooltip content="Download PDF"><Button size="icon" variant="ghost" className="size-7" asChild><a href={downloadUrl} aria-label="Download PDF"><Download /></a></Button></Tooltip>}
      </div>
      {searchOpen && (
        <div className="flex items-center gap-1 border-b border-border px-2 py-1">
          <input autoFocus className="h-7 flex-1 rounded border border-border bg-background px-2 text-xs" placeholder="Search in PDF" value={query}
            onChange={(e) => void runSearch(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") stepHit(e.shiftKey ? -1 : 1); if (e.key === "Escape") setSearchOpen(false); }} />
          <span className="w-16 text-center text-xs text-muted-foreground">{hits.length ? `${hitIdx + 1}/${hits.length}` : "0"}</span>
          <Button size="icon" variant="ghost" className="size-7" onClick={() => stepHit(-1)} aria-label="Previous match"><ChevronUp /></Button>
          <Button size="icon" variant="ghost" className="size-7" onClick={() => stepHit(1)} aria-label="Next match"><ChevronDown /></Button>
          <Button size="icon" variant="ghost" className="size-7" onClick={() => { setSearchOpen(false); setHits([]); setQuery(""); }} aria-label="Close search"><X /></Button>
        </div>
      )}
      {banner}
      <div ref={container} onScroll={onScroll} className="relative min-h-0 flex-1 overflow-auto bg-muted/60 scrollbar-thin" data-testid="pdf-container">
        {error && <div className="p-4 text-sm text-danger">Could not load PDF: {error}</div>}
        {!url && !loading && <div className="p-8 text-center text-sm text-muted-foreground">No PDF yet. Press <b>Compile</b> to build the document.</div>}
        {doc && pages.map((p, i) => (
          <PdfPage key={`${url}-${i}`} doc={doc} pageNumber={i + 1} info={p} scale={effectiveScale}
            hits={hits.filter((h) => h.page === i + 1).map((h) => h.item)} currentHit={hits[hitIdx]?.page === i + 1 ? hits[hitIdx].item : -1}
            highlight={pdfTarget && pdfTarget.page === i + 1 ? pdfTarget : null} onInverseSync={onInverseSync} />
        ))}
      </div>
    </div>
  );
}

function PdfPage({ doc, pageNumber, info, scale, hits, currentHit, highlight, onInverseSync }: {
  doc: PDFDocumentProxy; pageNumber: number; info: PageInfo; scale: number; hits: number[]; currentHit: number;
  highlight: { x: number; y: number; width: number; height: number; nonce: number } | null;
  onInverseSync: (page: number, x: number, y: number) => void;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const textRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(pageNumber <= 2);
  const [rendered, setRendered] = useState<number | null>(null);

  useEffect(() => {
    const io = new IntersectionObserver(([e]) => e.isIntersecting && setVisible(true), { rootMargin: "800px" });
    if (wrap.current) io.observe(wrap.current);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (!visible || rendered === scale) return;
    let cancelled = false;
    let task: ReturnType<PDFPageProxy["render"]> | null = null;
    (async () => {
      const page = await doc.getPage(pageNumber);
      if (cancelled) return;
      const vp = page.getViewport({ scale });
      const dpr = window.devicePixelRatio || 1;
      const canvas = canvasRef.current!;
      canvas.width = Math.floor(vp.width * dpr);
      canvas.height = Math.floor(vp.height * dpr);
      canvas.style.width = `${vp.width}px`;
      canvas.style.height = `${vp.height}px`;
      task = page.render({ canvas, viewport: page.getViewport({ scale: scale * dpr }) });
      await task.promise.catch(() => undefined);
      if (cancelled || !textRef.current) return;
      textRef.current.replaceChildren();
      textRef.current.style.setProperty("--scale-factor", String(scale));
      const tl = new pdfjs.TextLayer({ textContentSource: page.streamTextContent(), container: textRef.current, viewport: vp });
      await tl.render().catch(() => undefined);
      setRendered(scale);
    })();
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [visible, scale, doc, pageNumber, rendered]);

  useEffect(() => {
    const spans = textRef.current?.querySelectorAll<HTMLSpanElement>(":scope > span");
    if (!spans) return;
    spans.forEach((s, i) => {
      s.classList.toggle("search-hit", hits.includes(i));
      s.classList.toggle("current", i === currentHit);
    });
  }, [hits, currentHit, rendered]);

  const onDoubleClick = (e: React.MouseEvent) => {
    const r = wrap.current!.getBoundingClientRect();
    onInverseSync(pageNumber, (e.clientX - r.left) / scale, (e.clientY - r.top) / scale);
  };

  return (
    <div ref={wrap} data-page={pageNumber} className="pdf-page" style={{ width: info.width * scale, height: info.height * scale }} onDoubleClick={onDoubleClick}>
      <canvas ref={canvasRef} />
      <div ref={textRef} className="pdf-text-layer" />
      {highlight && (
        <div key={highlight.nonce} className="synctex-highlight"
          style={{ left: highlight.x * scale - 2, top: highlight.y * scale - 2, width: highlight.width * scale + 4, height: highlight.height * scale + 4 }} />
      )}
    </div>
  );
}

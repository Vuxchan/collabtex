import { useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/** Two-pane horizontal split with a draggable divider. Size of the first pane persists in localStorage. */
export function Split({ storageKey, initial, min = 160, minSecond = 240, first, second, className, collapsed }: {
  storageKey: string; initial: number; min?: number; minSecond?: number; first: ReactNode; second: ReactNode; className?: string; collapsed?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<number>(() => Number(localStorage.getItem(storageKey)) || initial);
  const [dragging, setDragging] = useState(false);
  const onPointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    setDragging(true);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    if (!dragging || !ref.current) return;
    const r = ref.current.getBoundingClientRect();
    const next = Math.max(min, Math.min(r.width - minSecond, e.clientX - r.left));
    setSize(next);
  };
  const onPointerUp = () => {
    setDragging(false);
    localStorage.setItem(storageKey, String(Math.round(size)));
  };
  return (
    <div ref={ref} className={cn("flex min-h-0 min-w-0", className, dragging && "select-none")}>
      {!collapsed && <div className="min-h-0 min-w-0 shrink-0" style={{ width: size }}>{first}</div>}
      {!collapsed && (
        <div role="separator" aria-orientation="vertical" tabIndex={0}
          className={cn("w-1 shrink-0 cursor-col-resize bg-border transition-colors hover:bg-primary/50", dragging && "bg-primary")}
          onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
          onKeyDown={(e) => { if (e.key === "ArrowLeft") setSize((s) => Math.max(min, s - 24)); if (e.key === "ArrowRight") setSize((s) => s + 24); }} />
      )}
      <div className="min-h-0 min-w-0 flex-1">{second}</div>
      {dragging && <div className="fixed inset-0 z-50 cursor-col-resize" onPointerMove={onPointerMove} onPointerUp={onPointerUp} />}
    </div>
  );
}

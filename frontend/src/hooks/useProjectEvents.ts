import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { wsUrl } from "@/lib/api";
import type { PresenceEntry } from "@/lib/types";
import { useEditor } from "@/editor/store";

type Handler = (type: string, data: Record<string, unknown>) => void;

/** Subscribes to the project event stream with automatic reconnect (exponential backoff). */
export function useProjectEvents(projectId: string, onEvent?: Handler) {
  const qc = useQueryClient();
  const setPresence = useEditor((s) => s.setPresence);
  const wsRef = useRef<WebSocket | null>(null);
  const handlerRef = useRef(onEvent);
  handlerRef.current = onEvent;

  useEffect(() => {
    let closed = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const connect = () => {
      const ws = new WebSocket(wsUrl(`/ws/projects/${projectId}`));
      wsRef.current = ws;
      ws.onopen = () => {
        attempt = 0;
        const fileId = useEditor.getState().activeFileId;
        ws.send(JSON.stringify({ type: "presence", file_id: fileId }));
      };
      ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data) as { type: string; data: Record<string, unknown> };
        switch (msg.type) {
          case "files.changed":
            void qc.invalidateQueries({ queryKey: ["files", projectId] });
            break;
          case "project.updated":
            void qc.invalidateQueries({ queryKey: ["project", projectId] });
            break;
          case "compile.queued":
          case "compile.started":
          case "compile.finished":
            void qc.invalidateQueries({ queryKey: ["jobs", projectId] });
            break;
          case "comments.changed":
            void qc.invalidateQueries({ queryKey: ["comments", projectId] });
            break;
          case "notification":
            void qc.invalidateQueries({ queryKey: ["notif-count"] });
            break;
          case "presence":
            setPresence(msg.data as unknown as PresenceEntry[]);
            break;
        }
        handlerRef.current?.(msg.type, msg.data);
      };
      ws.onclose = () => {
        if (closed) return;
        attempt += 1;
        timer = setTimeout(connect, Math.min(15000, 500 * 2 ** attempt));
      };
    };
    connect();
    const unsub = useEditor.subscribe((s, prev) => {
      if (s.activeFileId !== prev.activeFileId && wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "presence", file_id: s.activeFileId }));
      }
    });
    return () => {
      closed = true;
      clearTimeout(timer);
      unsub();
      wsRef.current?.close();
    };
  }, [projectId, qc, setPresence]);
}

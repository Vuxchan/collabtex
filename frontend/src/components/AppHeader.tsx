import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, LogOut, Moon, Sun, UserRound } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "@/lib/api";
import type { Notification } from "@/lib/types";
import { timeAgo } from "@/lib/utils";
import { useAuth, useTheme } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Dropdown, DropdownContent, DropdownItem, DropdownLabel, DropdownSeparator, DropdownTrigger } from "@/components/ui/dropdown";
import { Avatar, Tooltip } from "@/components/ui/misc";

export function ThemeToggle() {
  const { theme, toggle } = useTheme();
  return (
    <Tooltip content="Toggle theme">
      <Button variant="ghost" size="icon" onClick={toggle} aria-label="Toggle theme">{theme === "dark" ? <Sun /> : <Moon />}</Button>
    </Tooltip>
  );
}

function describe(n: Notification): string {
  const p = n.payload;
  switch (n.kind) {
    case "mention": return `${p.by} mentioned you in ${p.project}: “${p.excerpt}”`;
    case "comment_reply": return `${p.by} replied in ${p.project}: “${p.excerpt}”`;
    case "project_shared": return `${p.by} shared “${p.project}” with you (${p.role})`;
    case "invitation": return `${p.by} invited you to ${p.workspace} (${p.role})`;
    default: return n.kind;
  }
}

export function NotificationBell() {
  const qc = useQueryClient();
  const nav = useNavigate();
  const { data: count } = useQuery({ queryKey: ["notif-count"], queryFn: () => api.get<{ count: number }>("/api/notifications/unread-count"), refetchInterval: 30_000 });
  const { data: items, refetch } = useQuery({ queryKey: ["notifications"], queryFn: () => api.get<Notification[]>("/api/notifications?limit=20"), enabled: false });
  const open = async (n: Notification) => {
    if (!n.read_at) await api.post(`/api/notifications/${n.id}/read`);
    void qc.invalidateQueries({ queryKey: ["notif-count"] });
    if (n.kind === "invitation" && n.payload.token) nav(`/invite/${n.payload.token}`);
    else if (n.project_id) nav(`/project/${n.project_id}${n.payload.comment_id ? `?comment=${n.payload.comment_id}` : ""}`);
  };
  return (
    <Dropdown onOpenChange={(o) => o && void refetch()}>
      <DropdownTrigger asChild>
        <Button variant="ghost" size="icon" className="relative" aria-label="Notifications">
          <Bell />
          {!!count?.count && <span className="absolute right-1 top-1 flex size-4 items-center justify-center rounded-full bg-danger text-[10px] font-bold text-white">{count.count > 9 ? "9+" : count.count}</span>}
        </Button>
      </DropdownTrigger>
      <DropdownContent align="end" className="w-80">
        <div className="flex items-center justify-between px-2 py-1">
          <span className="text-xs font-medium text-muted-foreground">Notifications</span>
          <button className="text-xs text-primary hover:underline" onClick={async () => { await api.post("/api/notifications/read-all"); void qc.invalidateQueries({ queryKey: ["notif-count"] }); void refetch(); }}>Mark all read</button>
        </div>
        <DropdownSeparator />
        {!items?.length && <div className="p-3 text-center text-xs text-muted-foreground">You're all caught up.</div>}
        {items?.map((n) => (
          <DropdownItem key={n.id} onSelect={() => void open(n)} className="flex-col items-start gap-0.5">
            <span className={n.read_at ? "text-muted-foreground" : "font-medium"}>{describe(n)}</span>
            <span className="text-[11px] text-muted-foreground">{timeAgo(n.created_at)}</span>
          </DropdownItem>
        ))}
      </DropdownContent>
    </Dropdown>
  );
}

export function UserMenu() {
  const { user, logout } = useAuth();
  const nav = useNavigate();
  if (!user) return null;
  return (
    <Dropdown>
      <DropdownTrigger asChild>
        <button className="rounded-full focus:outline-none focus-visible:ring-2 focus-visible:ring-primary" aria-label="Account menu"><Avatar name={user.name} color={user.avatar_color} /></button>
      </DropdownTrigger>
      <DropdownContent align="end">
        <DropdownLabel>{user.email}</DropdownLabel>
        <DropdownItem onSelect={() => nav("/profile")}><UserRound />Profile</DropdownItem>
        <DropdownSeparator />
        <DropdownItem onSelect={async () => { await logout(); nav("/login"); }}><LogOut />Sign out</DropdownItem>
      </DropdownContent>
    </Dropdown>
  );
}

export function AppHeader({ children }: { children?: React.ReactNode }) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border px-4">
      <Link to="/" className="flex items-center gap-2 font-semibold tracking-tight"><img src="/favicon.svg" alt="" className="size-6" />CollabTeX</Link>
      <div className="flex-1">{children}</div>
      <ThemeToggle />
      <NotificationBell />
      <UserMenu />
    </header>
  );
}

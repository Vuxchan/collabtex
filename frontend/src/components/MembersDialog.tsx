import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Copy, Link2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import type { Invitation, Member, Role } from "@/lib/types";
import { useAuth } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input, Label, Select } from "@/components/ui/input";
import { Avatar, Badge } from "@/components/ui/misc";

const ROLES: Role[] = ["viewer", "editor", "admin", "owner"];

/** Workspace members + invitation links; or, with projectId, sharing for a single project. */
export function MembersDialog({ open, onOpenChange, workspaceId, projectId, myRole }: {
  open: boolean; onOpenChange: (o: boolean) => void; workspaceId: string; projectId?: string; myRole: Role | null;
}) {
  const me = useAuth((s) => s.user);
  const qc = useQueryClient();
  const isAdmin = myRole === "owner" || myRole === "admin";
  const membersUrl = projectId ? `/api/projects/${projectId}/members` : `/api/workspaces/${workspaceId}/members`;
  const members = useQuery({ queryKey: ["members", membersUrl], queryFn: () => api.get<Member[]>(membersUrl), enabled: open });
  const invites = useQuery({ queryKey: ["invites", workspaceId], queryFn: () => api.get<Invitation[]>(`/api/workspaces/${workspaceId}/invitations`), enabled: open && isAdmin && !projectId });
  const [role, setRole] = useState<Role>("editor");
  const [email, setEmail] = useState("");
  const [maxUses, setMaxUses] = useState(1);
  const [link, setLink] = useState<string | null>(null);

  const createInvite = async () => {
    try {
      const inv = await api.post<Invitation>(`/api/workspaces/${workspaceId}/invitations`, {
        role, email: email || null, project_id: projectId ?? null, max_uses: maxUses,
      });
      setLink(inv.url ?? null);
      await navigator.clipboard?.writeText(inv.url ?? "").catch(() => undefined);
      toast.success("Invitation link created and copied");
      void qc.invalidateQueries({ queryKey: ["invites", workspaceId] });
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const addDirect = async () => {
    if (!projectId || !email) return;
    try {
      await api.post(`/api/projects/${projectId}/members`, { email, role });
      toast.success("Access granted");
      setEmail("");
      void members.refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const changeRole = async (userId: string, r: Role) => {
    try {
      await api.patch(`/api/workspaces/${workspaceId}/members/${userId}`, { role: r });
      void members.refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };
  const remove = async (userId: string) => {
    try {
      if (projectId) await api.del(`/api/projects/${projectId}/members/${userId}`);
      else await api.del(`/api/workspaces/${workspaceId}/members/${userId}`);
      void members.refetch();
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title={projectId ? "Share project" : "Workspace members"} description={projectId ? "Workspace members have access automatically. Invite collaborators to just this project here." : "Members can access all projects in this workspace according to their role."} className="max-w-xl">
        {isAdmin && (
          <div className="space-y-3 rounded-md border border-border p-3">
            <div className="grid grid-cols-[1fr_auto] gap-2">
              <div className="space-y-1"><Label className="text-xs">Email (optional — restricts the link to this person)</Label><Input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="colleague@university.edu" type="email" /></div>
              <div className="space-y-1"><Label className="text-xs">Role</Label>
                <Select value={role} onChange={(e) => setRole(e.target.value as Role)}>
                  {ROLES.filter((r) => (projectId ? r !== "owner" : true)).map((r) => <option key={r} value={r}>{r}</option>)}
                </Select>
              </div>
            </div>
            <div className="flex flex-wrap items-end gap-2">
              <div className="space-y-1"><Label className="text-xs">Max uses</Label><Input type="number" min={1} max={1000} value={maxUses} onChange={(e) => setMaxUses(Number(e.target.value))} className="w-24" /></div>
              <Button onClick={createInvite}><Link2 />Create invitation link</Button>
              {projectId && <Button variant="secondary" onClick={addDirect} disabled={!email}>Add registered user</Button>}
            </div>
            {link && (
              <div className="flex items-center gap-2 rounded bg-muted p-2 text-xs">
                <code className="flex-1 truncate">{link}</code>
                <Button size="xs" variant="ghost" onClick={() => navigator.clipboard?.writeText(link)}><Copy />Copy</Button>
              </div>
            )}
          </div>
        )}
        <div className="mt-4 space-y-1">
          {members.data?.map((m) => (
            <div key={m.user.id} className="flex items-center gap-3 rounded px-1 py-1.5 hover:bg-muted/50">
              <Avatar name={m.user.name} color={m.user.avatar_color} />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{m.user.name}{m.user.id === me?.id && <span className="text-muted-foreground"> (you)</span>}</div>
                <div className="truncate text-xs text-muted-foreground">{m.user.email}</div>
              </div>
              {isAdmin && !projectId && m.user.id !== me?.id ? (
                <Select value={m.role} onChange={(e) => void changeRole(m.user.id, e.target.value as Role)} className="h-8 text-xs">
                  {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                </Select>
              ) : <Badge>{m.role}</Badge>}
              {(isAdmin && m.user.id !== me?.id) && (
                <Button size="icon" variant="ghost" onClick={() => void remove(m.user.id)} aria-label="Remove"><Trash2 /></Button>
              )}
            </div>
          ))}
        </div>
        {!!invites.data?.length && (
          <div className="mt-4">
            <div className="mb-1 text-xs font-medium text-muted-foreground">Invitation links</div>
            {invites.data.map((i) => (
              <div key={i.id} className="flex items-center gap-2 py-1 text-xs">
                <Badge>{i.role}</Badge>
                <span className="flex-1 truncate">{i.email ?? "anyone with the link"} · {i.use_count}/{i.max_uses} used · expires {new Date(i.expires_at).toLocaleDateString()}</span>
                {i.revoked_at ? <span className="text-muted-foreground">revoked</span> : (
                  <Button size="xs" variant="ghost" onClick={async () => { await api.del(`/api/workspaces/${workspaceId}/invitations/${i.id}`); void invites.refetch(); }}>Revoke</Button>
                )}
              </div>
            ))}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

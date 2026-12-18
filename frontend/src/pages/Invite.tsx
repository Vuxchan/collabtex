import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import { useAuth } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/misc";

interface Preview { workspace_name: string; project_name: string | null; role: string; inviter: string | null; valid: boolean }

export default function InvitePage() {
  const { token = "" } = useParams();
  const { user, loading } = useAuth();
  const nav = useNavigate();
  const [busy, setBusy] = useState(false);
  const q = useQuery({ queryKey: ["invite", token], queryFn: () => api.get<Preview>(`/api/invitations/${token}`) });
  const accept = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ workspace_id: string; project_id: string | null }>(`/api/invitations/${token}/accept`);
      toast.success("Invitation accepted");
      nav(r.project_id ? `/project/${r.project_id}` : `/w/${r.workspace_id}`);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const next = encodeURIComponent(`/invite/${token}`);
  return (
    <div className="flex min-h-full items-center justify-center bg-muted/40 p-4">
      <div className="w-full max-w-md rounded-xl border border-border bg-card p-6 shadow-sm">
        {q.isLoading || loading ? <Spinner /> : q.isError ? (
          <p className="text-sm text-danger">This invitation link is not valid.</p>
        ) : q.data && (
          <>
            <h1 className="text-lg font-semibold">You're invited</h1>
            <p className="mt-2 text-sm text-muted-foreground">
              {q.data.inviter ?? "Someone"} invited you to {q.data.project_name ? <>the project <b className="text-foreground">{q.data.project_name}</b> in </> : null}
              the workspace <b className="text-foreground">{q.data.workspace_name}</b> as <b className="text-foreground">{q.data.role}</b>.
            </p>
            {!q.data.valid ? <p className="mt-4 text-sm text-danger">This invitation has expired or was already used.</p> : user ? (
              <Button className="mt-5 w-full" onClick={accept} disabled={busy}>{busy && <Spinner />}Accept invitation as {user.name}</Button>
            ) : (
              <div className="mt-5 flex gap-2">
                <Button asChild className="flex-1"><Link to={`/login?next=${next}`}>Sign in</Link></Button>
                <Button asChild variant="outline" className="flex-1"><Link to={`/register?next=${next}`}>Create account</Link></Button>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

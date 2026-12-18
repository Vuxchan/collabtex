import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { ArrowLeft } from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import type { User } from "@/lib/types";
import { useAuth } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Avatar } from "@/components/ui/misc";

const COLORS = ["#6366f1", "#ec4899", "#14b8a6", "#f59e0b", "#ef4444", "#8b5cf6", "#0ea5e9", "#22c55e", "#f97316"];

export default function ProfilePage() {
  const { user, setUser } = useAuth();
  const [name, setName] = useState(user!.name);
  const [color, setColor] = useState(user!.avatar_color);
  const [pw, setPw] = useState({ current_password: "", new_password: "" });
  const save = async (e: FormEvent) => {
    e.preventDefault();
    try {
      setUser(await api.patch<User>("/api/users/me", { name, avatar_color: color }));
      toast.success("Profile updated");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  const changePw = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await api.post("/api/users/me/password", pw);
      setPw({ current_password: "", new_password: "" });
      toast.success("Password changed");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  return (
    <div className="mx-auto max-w-xl p-6">
      <Link to="/" className="mb-6 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="size-4" />Back to projects</Link>
      <h1 className="mb-6 text-2xl font-semibold">Profile</h1>
      <form onSubmit={save} className="space-y-4 rounded-lg border border-border p-5">
        <div className="flex items-center gap-3"><Avatar name={name} color={color} size={44} /><div className="text-sm text-muted-foreground">{user!.email}</div></div>
        <div className="space-y-1.5"><Label>Name</Label><Input value={name} onChange={(e) => setName(e.target.value)} required /></div>
        <div className="space-y-1.5">
          <Label>Cursor & avatar colour</Label>
          <div className="flex gap-2">{COLORS.map((c) => (
            <button type="button" key={c} onClick={() => setColor(c)} className={`size-7 rounded-full ${c === color ? "ring-2 ring-offset-2 ring-primary ring-offset-background" : ""}`} style={{ background: c }} aria-label={c} />
          ))}</div>
        </div>
        <Button type="submit">Save</Button>
      </form>
      <form onSubmit={changePw} className="mt-6 space-y-4 rounded-lg border border-border p-5">
        <h2 className="font-medium">Change password</h2>
        <div className="space-y-1.5"><Label>Current password</Label><Input type="password" value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} required /></div>
        <div className="space-y-1.5"><Label>New password</Label><Input type="password" minLength={8} value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} required /></div>
        <Button type="submit" variant="secondary">Change password</Button>
      </form>
    </div>
  );
}

import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "@/lib/api";
import type { User } from "@/lib/types";
import { useAuth } from "@/stores/app";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Spinner } from "@/components/ui/misc";

function Shell({ title, children, footer }: { title: string; children: React.ReactNode; footer: React.ReactNode }) {
  return (
    <div className="flex min-h-full items-center justify-center bg-muted/40 p-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex items-center justify-center gap-2">
          <img src="/favicon.svg" alt="" className="size-8" />
          <span className="text-xl font-semibold tracking-tight">CollabTeX</span>
        </div>
        <div className="rounded-xl border border-border bg-card p-6 shadow-sm">
          <h1 className="mb-4 text-lg font-semibold">{title}</h1>
          {children}
        </div>
        <p className="mt-4 text-center text-sm text-muted-foreground">{footer}</p>
      </div>
    </div>
  );
}

function useAfterAuth() {
  const nav = useNavigate();
  const [params] = useSearchParams();
  const setUser = useAuth((s) => s.setUser);
  return (user: User) => {
    setUser(user);
    const next = params.get("next");
    nav(next && next.startsWith("/") && !next.startsWith("//") ? next : "/", { replace: true });
  };
}

export function LoginPage() {
  const done = useAfterAuth();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.post<{ user: User }>("/api/auth/login", { email, password });
      done(r.user);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const next = params.get("next");
  return (
    <Shell title="Sign in" footer={<>No account? <Link className="text-primary hover:underline" to={`/register${next ? `?next=${encodeURIComponent(next)}` : ""}`}>Create one</Link></>}>
      <form onSubmit={submit} className="space-y-3">
        <div className="space-y-1.5"><Label htmlFor="email">Email</Label><Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} /></div>
        <div className="space-y-1.5"><Label htmlFor="password">Password</Label><Input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></div>
        {error && <p className="text-sm text-danger" role="alert">{error}</p>}
        <Button className="w-full" disabled={busy} type="submit">{busy && <Spinner />}Sign in</Button>
      </form>
    </Shell>
  );
}

export function RegisterPage() {
  const done = useAfterAuth();
  const [params] = useSearchParams();
  const [form, setForm] = useState({ name: "", email: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.post<{ user: User }>("/api/auth/register", form);
      done(r.user);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const next = params.get("next");
  return (
    <Shell title="Create your account" footer={<>Already registered? <Link className="text-primary hover:underline" to={`/login${next ? `?next=${encodeURIComponent(next)}` : ""}`}>Sign in</Link></>}>
      <form onSubmit={submit} className="space-y-3">
        <div className="space-y-1.5"><Label htmlFor="name">Name</Label><Input id="name" required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
        <div className="space-y-1.5"><Label htmlFor="email">Email</Label><Input id="email" type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></div>
        <div className="space-y-1.5"><Label htmlFor="password">Password</Label><Input id="password" type="password" minLength={8} required autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /><p className="text-xs text-muted-foreground">At least 8 characters.</p></div>
        {error && <p className="text-sm text-danger" role="alert">{error}</p>}
        <Button className="w-full" disabled={busy} type="submit">{busy && <Spinner />}Create account</Button>
      </form>
    </Shell>
  );
}

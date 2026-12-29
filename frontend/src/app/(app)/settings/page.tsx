"use client";

import { useEffect, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { api } from "@/lib/api";
import type { SystemReadiness, User } from "@/lib/types";
import { useAuth } from "@/components/AuthProvider";
import { ErrorBanner } from "@/components/States";

export default function SettingsPage() {
  const { user } = useAuth();
  const [readiness, setReadiness] = useState<SystemReadiness | null>(null);
  const [users, setUsers] = useState<User[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    api.ready().then(setReadiness).catch((e) => setError(e.message));
    if (user?.role === "admin") {
      api.listUsers().then(setUsers).catch((e) => setError(e.message));
    }
  }, [user]);

  const handleRoleChange = async (userId: string, role: "admin" | "analyst" | "viewer") => {
    try {
      const updated = await api.updateUserRole(userId, role);
      setUsers((prev) => prev.map((u) => (u.id === userId ? updated : u)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update role");
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Settings</h1>
        <p className="text-sm text-muted">Account details, runtime security status, and role administration</p>
      </div>

      {error && <ErrorBanner message={error} onDismiss={() => setError("")} />}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="card space-y-2 p-5 text-sm">
          <h2 className="text-base font-semibold">Profile</h2>
          <p><span className="text-muted">Name:</span> {user?.full_name}</p>
          <p><span className="text-muted">Email:</span> {user?.email}</p>
          <p><span className="text-muted">Role:</span> <span className="capitalize font-medium">{user?.role}</span></p>
        </div>

        <div className="card space-y-2 p-5 text-sm">
          <h2 className="flex items-center gap-1.5 text-base font-semibold">
            <ShieldCheck className="h-4 w-4 text-emerald-500" /> System &amp; Sandbox Status
          </h2>
          {readiness ? (
            <>
              <p><span className="text-muted">Database:</span> {readiness.database}</p>
              <p><span className="text-muted">Redis Queue:</span> {readiness.redis}</p>
              <p><span className="text-muted">LLM Provider:</span> <code className="font-mono text-xs">{readiness.llm_provider_effective}</code></p>
              <p><span className="text-muted">Sandbox Mode:</span> <code className="font-mono text-xs">{readiness.sandbox_mode}</code></p>
              <p><span className="text-muted">Version:</span> {readiness.version}</p>
            </>
          ) : (
            <p className="text-muted">Checking readiness...</p>
          )}
        </div>
      </div>

      {user?.role === "admin" && (
        <div className="card overflow-x-auto p-5">
          <h2 className="mb-3 text-base font-semibold">User Role Management (Admin)</h2>
          <table className="w-full text-left text-sm">
            <thead className="border-b bg-surface-elevated text-xs uppercase text-muted">
              <tr>
                <th className="px-3 py-2">Name</th>
                <th className="px-3 py-2">Email</th>
                <th className="px-3 py-2">Role</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {users.map((u) => (
                <tr key={u.id}>
                  <td className="px-3 py-2">{u.full_name}</td>
                  <td className="px-3 py-2 text-muted">{u.email}</td>
                  <td className="px-3 py-2">
                    <select
                      className="input max-w-[140px] !py-1 text-xs"
                      value={u.role}
                      onChange={(e) => void handleRoleChange(u.id, e.target.value as "admin" | "analyst" | "viewer")}
                    >
                      <option value="viewer">Viewer</option>
                      <option value="analyst">Analyst</option>
                      <option value="admin">Admin</option>
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../lib/api";
import { fmtLocalTime, LoadingState } from "../../components/Ui";

export function AuditLogSection() {
  const [filter, setFilter] = useState<"ALL" | "LOGIN">("LOGIN");

  const { data: auditData, isLoading } = useQuery({
    queryKey: ["audit-events"],
    queryFn: () =>
      apiFetch<{
        items: { id: string; actor_label: string; action: string; entity_kind: string; entity_id: string; occurred_at: string }[];
      }>("/audit-events?limit=80"),
  });

  const rows = (auditData?.items || []).filter((ev) =>
    filter === "LOGIN" ? ev.action.toLowerCase().includes("login") || ev.action.toLowerCase().includes("auth") : true,
  );

  return (
    <div className="card stack">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
        <h2 style={{ margin: 0, fontSize: "1.05rem" }}>
          {filter === "LOGIN" ? "User login audit" : "Recent activity audit"}
        </h2>
        <div className="row" style={{ gap: "0.4rem" }}>
          <button
            type="button"
            className={`btn btn-sm ${filter === "LOGIN" ? "btn-primary" : ""}`}
            onClick={() => setFilter("LOGIN")}
          >
            Logins
          </button>
          <button
            type="button"
            className={`btn btn-sm ${filter === "ALL" ? "btn-primary" : ""}`}
            onClick={() => setFilter("ALL")}
          >
            All activity
          </button>
        </div>
      </div>

      {isLoading ? <LoadingState /> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time</th><th>User</th><th>Action</th></tr></thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={3} className="muted">No audit events recorded yet.</td></tr>
              ) : rows.map((ev) => (
                <tr key={ev.id}>
                  <td className="small">{fmtLocalTime(ev.occurred_at)}</td>
                  <td className="small">{ev.actor_label}</td>
                  <td><code>{ev.action}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function AuditSettingsPage() {
  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Login & activity audit</h1>
          <p>Track user sign-ins and recent administrative actions.</p>
        </div>
      </div>
      <AuditLogSection />
    </div>
  );
}

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../lib/api";
import { fmtLocalTime, LoadingState } from "../../components/Ui";

interface AuditEventRow {
  id: string;
  actor_label: string;
  action: string;
  entity_kind: string;
  entity_id: string;
  details?: Record<string, unknown> | null;
  occurred_at: string;
}

function formatAuditDetails(ev: AuditEventRow): string {
  const d = ev.details || {};
  if (ev.action === "report.downloaded") {
    const file = typeof d.filename === "string" ? d.filename : "";
    const workDate = typeof d.work_date === "string" ? d.work_date : "";
    if (file) return file;
    if (workDate) return workDate;
  }
  if (typeof d.reason === "string" && d.reason) return d.reason;
  if (typeof d.email === "string" && d.email) return d.email;
  return "—";
}

export function AuditLogSection() {
  const [filter, setFilter] = useState<"ALL" | "LOGIN">("LOGIN");

  const { data: auditData, isLoading } = useQuery({
    queryKey: ["audit-events"],
    queryFn: () =>
      apiFetch<{
        items: AuditEventRow[];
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
            <thead>
              <tr>
                <th>Time</th>
                <th>User</th>
                <th>Action</th>
                {filter === "ALL" && <th>Details</th>}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={filter === "ALL" ? 4 : 3} className="muted">No audit events recorded yet.</td></tr>
              ) : rows.map((ev) => (
                <tr key={ev.id}>
                  <td className="small">{fmtLocalTime(ev.occurred_at)}</td>
                  <td className="small">{ev.actor_label}</td>
                  <td><code>{ev.action}</code></td>
                  {filter === "ALL" && <td className="small muted">{formatAuditDetails(ev)}</td>}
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

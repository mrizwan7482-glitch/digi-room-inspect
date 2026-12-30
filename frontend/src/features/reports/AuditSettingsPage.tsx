import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../lib/api";
import { fmtLocalTime, LoadingState, todayIsoDate } from "../../components/Ui";

interface AuditEventRow {
  id: string;
  actor_label: string;
  property_id?: string | null;
  action: string;
  entity_kind: string;
  entity_id: string;
  details?: Record<string, unknown> | null;
  occurred_at: string;
}

const LOGIN_ACTION_OPTIONS: { value: string; label: string }[] = [
  { value: "auth.login", label: "Sign in (auth.login)" },
  { value: "auth.logout", label: "Sign out (auth.logout)" },
  { value: "auth.email_verified", label: "Email verified (auth.email_verified)" },
  { value: "auth.password_set", label: "Password set (auth.password_set)" },
];

const ACTIVITY_CATEGORY_OPTIONS: { value: string; label: string }[] = [
  { value: "auth.", label: "Auth & login (auth.*)" },
  { value: "inspection.", label: "Inspections (inspection.*)" },
  { value: "roster.", label: "Rooms & exclusions (roster.*)" },
  { value: "shift.", label: "Shifts (shift.*)" },
  { value: "report.", label: "Daily reports (report.*)" },
  { value: "user.", label: "Users & assignments (user.*)" },
  { value: "property.", label: "Properties (property.*)" },
  { value: "photos.", label: "Photo retention (photos.*)" },
];

function localIsoDate(iso: string): string | null {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  } catch {
    return null;
  }
}

function localDayBoundsIso(isoDate: string): { from: string; to: string } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!m) return null;
  const start = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0, 0);
  const end = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59, 999);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return null;
  return { from: start.toISOString(), to: end.toISOString() };
}

function formatAuditDetails(ev: AuditEventRow, propertyNames: Map<string, string>): string {
  const d = ev.details || {};
  const parts: string[] = [];
  if (ev.property_id && propertyNames.has(ev.property_id)) {
    parts.push(propertyNames.get(ev.property_id)!);
  }
  if (ev.action === "report.downloaded") {
    const file = typeof d.filename === "string" ? d.filename : "";
    const workDate = typeof d.work_date === "string" ? d.work_date : "";
    if (file) parts.push(file);
    else if (workDate) parts.push(workDate);
  } else if (typeof d.reason === "string" && d.reason) {
    parts.push(d.reason);
  } else if (typeof d.email === "string" && d.email) {
    parts.push(d.email);
  } else if (typeof d.room_number === "string" && d.room_number) {
    parts.push(`Room ${d.room_number}`);
  } else if (typeof d.work_date === "string" && d.work_date) {
    parts.push(d.work_date);
  }
  return parts.length > 0 ? parts.join(" · ") : "—";
}

export function AuditLogSection() {
  const [filter, setFilter] = useState<"ALL" | "LOGIN">("LOGIN");
  const [userSearch, setUserSearch] = useState("");
  const [dateFilter, setDateFilter] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [propertyFilter, setPropertyFilter] = useState("");

  const { data: propsData } = useQuery({
    queryKey: ["properties"],
    queryFn: () => apiFetch<{ items: { id: string; name: string }[] }>("/properties"),
  });
  const properties = propsData?.items || [];
  const propertyNames = useMemo(
    () => new Map(properties.map((p) => [p.id, p.name])),
    [properties],
  );

  const dayBounds = useMemo(() => localDayBoundsIso(dateFilter), [dateFilter]);
  const activePropertyId = filter === "ALL" ? propertyFilter : "";

  const auditUrl = useMemo(() => {
    const params = new URLSearchParams({ limit: "200" });
    if (activePropertyId) params.set("property_id", activePropertyId);
    if (actionFilter) params.set("action", actionFilter);
    if (userSearch.trim()) params.set("actor", userSearch.trim());
    if (dayBounds) {
      params.set("occurred_from", dayBounds.from);
      params.set("occurred_to", dayBounds.to);
    }
    return `/audit-events?${params.toString()}`;
  }, [activePropertyId, actionFilter, userSearch, dayBounds]);

  const { data: auditData, isLoading } = useQuery({
    queryKey: ["audit-events", activePropertyId, actionFilter, userSearch.trim(), dateFilter],
    queryFn: () => apiFetch<{ items: AuditEventRow[] }>(auditUrl),
    placeholderData: (prev) => prev,
  });

  const specificActions = useMemo(() => {
    const set = new Set<string>();
    for (const ev of auditData?.items || []) {
      set.add(ev.action);
    }
    return Array.from(set).sort();
  }, [auditData]);

  const rows = (auditData?.items || []).filter((ev) => {
    if (
      filter === "LOGIN" &&
      !ev.action.toLowerCase().includes("login") &&
      !ev.action.toLowerCase().includes("auth")
    ) {
      return false;
    }
    if (activePropertyId && ev.property_id !== activePropertyId) return false;
    if (actionFilter) {
      const target = actionFilter.toLowerCase();
      const evAction = ev.action.toLowerCase();
      if (target.endsWith(".") ? !evAction.startsWith(target) : evAction !== target) {
        return false;
      }
    }
    if (userSearch.trim()) {
      const q = userSearch.trim().toLowerCase();
      if (!ev.actor_label.toLowerCase().includes(q)) return false;
    }
    if (dateFilter && localIsoDate(ev.occurred_at) !== dateFilter) {
      return false;
    }
    return true;
  });

  const hasActiveFilters = Boolean(
    userSearch.trim() || dateFilter || actionFilter || (filter === "ALL" && propertyFilter),
  );

  const switchMode = (next: "ALL" | "LOGIN") => {
    setFilter(next);
    if (next === "LOGIN") {
      setPropertyFilter("");
      if (actionFilter && !actionFilter.toLowerCase().startsWith("auth.")) {
        setActionFilter("");
      }
    }
  };

  return (
    <div className="card stack">
      <div className="audit-header">
        <h2 style={{ margin: 0, fontSize: "1.05rem" }}>
          {filter === "LOGIN" ? "User login audit" : "Recent activity audit"}
        </h2>
        <div className="admin-header-controls admin-header-tabs">
          <button
            type="button"
            className={`btn btn-sm ${filter === "LOGIN" ? "btn-primary" : ""}`}
            onClick={() => switchMode("LOGIN")}
          >
            Logins
          </button>
          <button
            type="button"
            className={`btn btn-sm ${filter === "ALL" ? "btn-primary" : ""}`}
            onClick={() => switchMode("ALL")}
          >
            All activity
          </button>
        </div>
      </div>

      <div className="filter-bar">
        <input
          className="input filter-search"
          placeholder="Search user..."
          aria-label="Filter by user"
          value={userSearch}
          onChange={(e) => setUserSearch(e.target.value)}
        />
        <input
          type="date"
          className="input filter-select"
          aria-label="Filter by date"
          max={todayIsoDate()}
          value={dateFilter}
          onChange={(e) => setDateFilter(e.target.value)}
        />
        <select
          className="select filter-select"
          aria-label="Filter by action"
          value={actionFilter}
          onChange={(e) => setActionFilter(e.target.value)}
        >
          <option value="">All actions</option>
          {filter === "LOGIN" ? (
            LOGIN_ACTION_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>{opt.label}</option>
            ))
          ) : (
            <>
              <optgroup label="By category">
                {ACTIVITY_CATEGORY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </optgroup>
              {specificActions.length > 0 && (
                <optgroup label="Specific actions">
                  {specificActions.map((act) => (
                    <option key={act} value={act}>{act}</option>
                  ))}
                </optgroup>
              )}
            </>
          )}
        </select>
        {filter === "ALL" && properties.length > 0 && (
          <select
            className="select filter-select filter-select-full"
            aria-label="Filter by property"
            value={propertyFilter}
            onChange={(e) => setPropertyFilter(e.target.value)}
          >
            <option value="">All properties</option>
            {properties.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
        )}
        {hasActiveFilters && (
          <button
            type="button"
            className="btn btn-sm filter-select-full"
            onClick={() => {
              setUserSearch("");
              setDateFilter("");
              setActionFilter("");
              setPropertyFilter("");
            }}
          >
            Clear filters
          </button>
        )}
      </div>

      {isLoading && !auditData ? <LoadingState /> : (
        <div className="table-wrap responsive-table-wrap">
          <table className="responsive-table">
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
                <tr>
                  <td colSpan={filter === "ALL" ? 4 : 3} className="muted">
                    {hasActiveFilters ? "No audit events match the selected filters." : "No audit events recorded yet."}
                  </td>
                </tr>
              ) : rows.map((ev) => (
                <tr key={ev.id}>
                  <td data-label="Time" className="small">{fmtLocalTime(ev.occurred_at)}</td>
                  <td data-label="User" className="small">{ev.actor_label}</td>
                  <td data-label="Action"><code>{ev.action}</code></td>
                  {filter === "ALL" && (
                    <td data-label="Details" className="small muted">
                      {formatAuditDetails(ev, propertyNames)}
                    </td>
                  )}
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

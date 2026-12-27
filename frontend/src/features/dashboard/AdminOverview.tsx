import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import {
  ErrorBanner,
  fmtDate,
  fmtPct,
  LoadingState,
  readSessionPref,
  resolvePropertyId,
  StatusBadge,
  writeSessionPref,
} from "../../components/Ui";

interface PropertyRow {
  property_id: string;
  property_code: string;
  property_name: string;
  timezone: string;
  work_date: string;
  due: number;
  inspected: number;
  approved: number;
  requires_correction: number;
  pending: number;
  excluded: number;
  submitted_visits: number;
  open_issues: number;
  completion_pct: number | null;
  approval_rate_pct: number | null;
  last_report_state: string | null;
  last_email_state: string | null;
}

interface PortfolioData {
  totals: Omit<PropertyRow, "property_id" | "property_code" | "property_name" | "timezone" | "work_date" | "last_report_state" | "last_email_state">;
  properties: PropertyRow[];
}

export function AdminOverview() {
  const [selectedDate, setSelectedDate] = useState("");
  const [selectedProperty, setSelectedProperty] = useState(() => readSessionPref("overview_property_id"));
  const navigate = useNavigate();

  const { data, isLoading, error } = useQuery({
    queryKey: ["portfolio-dashboard", selectedDate],
    queryFn: () =>
      apiFetch<PortfolioData>(
        selectedDate ? `/dashboard?date=${encodeURIComponent(selectedDate)}` : "/dashboard",
      ),
  });

  if (isLoading) return <LoadingState label="Loading daily overview..." />;
  if (error) return <ErrorBanner message={(error as Error).message} />;
  if (!data) return null;

  const activePropId = resolvePropertyId(
    data.properties.map((p) => ({ id: p.property_id })),
    selectedProperty,
    "",
  );
  const activeProp = activePropId
    ? data.properties.find((p) => p.property_id === activePropId) || null
    : null;
  const display = activeProp || data.totals;
  const goRoster = (statusFilter?: string) => {
    const qs = new URLSearchParams();
    if (activePropId) qs.set("property_id", activePropId);
    if (selectedDate) qs.set("date", selectedDate);
    if (statusFilter) qs.set("status", statusFilter);
    navigate(`/admin/roster?${qs.toString()}`);
  };

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Daily overview</h1>
          <p>Portfolio status across properties using each property's local calendar day.</p>
        </div>
        <div className="row">
          <select
            className="select"
            aria-label="Filter property"
            value={activePropId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSelectedProperty(nextId);
              writeSessionPref("overview_property_id", nextId);
            }}
            style={{ width: "auto" }}
          >
            <option value="">All properties</option>
            {data.properties.map((p) => (
              <option key={p.property_id} value={p.property_id}>
                {p.property_name}
              </option>
            ))}
          </select>
          <input
            type="date"
            className="input"
            aria-label="Work date"
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            style={{ width: "auto" }}
          />
          {selectedDate && (
            <button type="button" className="btn btn-sm" onClick={() => setSelectedDate("")}>
              Today
            </button>
          )}
          <Link to="/admin/roster" className="btn btn-sm">
            Inspections
          </Link>
        </div>
      </div>

      <div className="kpi-grid">
        <button type="button" className="kpi-tile" onClick={() => goRoster()}>
          <span className="kpi-num">{display.due}</span>
          <span className="kpi-label">Due rooms</span>
        </button>
        <button type="button" className="kpi-tile" onClick={() => goRoster("INSPECTED")}>
          <span className="kpi-num">{display.inspected}</span>
          <span className="kpi-label">Inspected ({fmtPct(display.completion_pct)})</span>
        </button>
        <button type="button" className="kpi-tile ok" onClick={() => goRoster("APPROVED")}>
          <span className="kpi-num">{display.approved}</span>
          <span className="kpi-label">Check-in ready ({fmtPct(display.approval_rate_pct)})</span>
        </button>
        <button type="button" className="kpi-tile warn" onClick={() => goRoster("REQUIRES_CORRECTION")}>
          <span className="kpi-num">{display.requires_correction}</span>
          <span className="kpi-label">With corrections</span>
        </button>
        <button type="button" className="kpi-tile warn" onClick={() => goRoster("PENDING")}>
          <span className="kpi-num">{display.pending}</span>
          <span className="kpi-label">Pending</span>
        </button>
        <button type="button" className="kpi-tile" onClick={() => goRoster("EXCLUDED")}>
          <span className="kpi-num">{display.excluded}</span>
          <span className="kpi-label">Excluded</span>
        </button>
      </div>

      <div className="row muted small" style={{ gap: "1rem" }}>
        <span>Submitted visits: <strong>{display.submitted_visits}</strong></span>
        <span>Open unresolved issues (all days): <strong>{display.open_issues}</strong></span>
      </div>

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Property</th>
              <th>Local date</th>
              <th>Due</th>
              <th>Inspected</th>
              <th>Check-in ready</th>
              <th>Correction</th>
              <th>Pending</th>
              <th>Excluded</th>
              <th>Open issues</th>
              <th>Last email</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {data.properties.length === 0 ? (
              <tr>
                <td colSpan={11} className="muted">
                  No properties yet. <Link to="/admin/properties">Create your first property</Link>.
                </td>
              </tr>
            ) : (
              data.properties.map((p) => (
                <tr key={p.property_id}>
                  <td>
                    <strong>{p.property_name}</strong>
                    <div className="small muted">{p.timezone}</div>
                  </td>
                  <td>{fmtDate(p.work_date)}</td>
                  <td>{p.due}</td>
                  <td>{p.inspected}</td>
                  <td>{p.approved}</td>
                  <td>{p.requires_correction}</td>
                  <td>{p.pending}</td>
                  <td>{p.excluded}</td>
                  <td>{p.open_issues}</td>
                  <td>
                    {p.last_email_state ? (
                      <StatusBadge status={p.last_email_state} />
                    ) : (
                      <span className="muted small">—</span>
                    )}
                  </td>
                  <td>
                    <Link className="btn btn-sm" to={`/admin/roster?property_id=${p.property_id}&date=${p.work_date}`}>
                      Inspections
                    </Link>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import {
  ErrorBanner,
  fmtPct,
  LoadingState,
  readSessionPref,
  resolvePropertyId,
  StatusBadge,
  todayIsoDate,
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
  const [todayWorkDate, setTodayWorkDate] = useState("");
  const [selectedProperty, setSelectedProperty] = useState(() => readSessionPref("overview_property_id"));
  const navigate = useNavigate();

  const { data, isLoading, error } = useQuery({
    queryKey: ["portfolio-dashboard", selectedDate],
    queryFn: () =>
      apiFetch<PortfolioData>(
        selectedDate ? `/dashboard?date=${encodeURIComponent(selectedDate)}` : "/dashboard",
      ),
    placeholderData: (prev) => prev,
  });

  useEffect(() => {
    if (!selectedDate && data?.properties?.length) {
      setTodayWorkDate(data.properties[0].work_date);
    }
  }, [selectedDate, data]);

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
  const fallbackToday = todayWorkDate || todayIsoDate();
  const currentServerToday = activeProp?.work_date || data.properties[0]?.work_date;
  const maxWorkDate = (!selectedDate ? currentServerToday : undefined) || fallbackToday;
  const defaultWorkDate = currentServerToday || fallbackToday;
  const effectiveDate = selectedDate || defaultWorkDate;
  const isPastDate = Boolean(selectedDate && maxWorkDate && selectedDate < maxWorkDate);
  const display = activeProp || data.totals;
  const goRoster = (statusFilter?: string) => {
    const qs = new URLSearchParams();
    if (activePropId) qs.set("property_id", activePropId);
    if (effectiveDate) qs.set("date", effectiveDate);
    if (statusFilter) qs.set("status", statusFilter);
    navigate(`/admin/roster?${qs.toString()}`);
  };
  const headerRosterQs = new URLSearchParams();
  if (activePropId) headerRosterQs.set("property_id", activePropId);
  if (effectiveDate) headerRosterQs.set("date", effectiveDate);
  const headerRosterTo = headerRosterQs.toString() ? `/admin/roster?${headerRosterQs.toString()}` : "/admin/roster";

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Daily overview</h1>
          <p>Portfolio status across properties for the selected date.</p>
        </div>
        <div className="admin-header-controls overview-header-controls">
          <select
            className="select"
            aria-label="Filter property"
            value={activePropId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSelectedProperty(nextId);
              writeSessionPref("overview_property_id", nextId);
            }}
          >
            <option value="">All properties</option>
            {data.properties.map((p) => (
              <option key={p.property_id} value={p.property_id}>
                {p.property_name}
              </option>
            ))}
          </select>
          <div className={`overview-date-group${isPastDate ? "" : " overview-date-single"}`}>
            <input
              type="date"
              className="input"
              aria-label="Work date"
              max={maxWorkDate}
              value={effectiveDate}
              onChange={(e) => {
                const next = e.target.value;
                if (!next || next === maxWorkDate) {
                  setSelectedDate("");
                  return;
                }
                if (maxWorkDate && next > maxWorkDate) return;
                setSelectedDate(next);
              }}
            />
            {isPastDate && (
              <button
                type="button"
                className="btn btn-sm overview-today-btn"
                onClick={() => setSelectedDate("")}
              >
                Today
              </button>
            )}
          </div>
          <Link to={headerRosterTo} className="btn btn-primary btn-sm">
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

      <div className="table-wrap responsive-table-wrap">
        <table className="responsive-table">
          <thead>
            <tr>
              <th>Property</th>
              <th>Due</th>
              <th>Inspected</th>
              <th>Check-in ready</th>
              <th>Correction</th>
              <th>Pending</th>
              <th>Excluded</th>
              <th>Last email</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {data.properties.length === 0 ? (
              <tr>
                <td colSpan={9} className="muted">
                  No properties yet. <Link to="/admin/properties">Create your first property</Link>.
                </td>
              </tr>
            ) : (
              data.properties.map((p) => (
                <tr key={p.property_id}>
                  <td data-label="Property" className="responsive-cell-primary">
                    <strong>{p.property_name}</strong>
                    <div className="small muted">{p.timezone}</div>
                  </td>
                  <td data-label="Due">{p.due}</td>
                  <td data-label="Inspected">{p.inspected}</td>
                  <td data-label="Check-in ready">{p.approved}</td>
                  <td data-label="Correction">{p.requires_correction}</td>
                  <td data-label="Pending">{p.pending}</td>
                  <td data-label="Excluded">{p.excluded}</td>
                  <td data-label="Last email">
                    {p.last_email_state ? (
                      <StatusBadge status={p.last_email_state} />
                    ) : (
                      <span className="muted small">—</span>
                    )}
                  </td>
                  <td data-label="Actions" className="responsive-cell-actions">
                    <div className="responsive-actions">
                      <Link className="btn btn-sm" to={`/admin/roster?property_id=${p.property_id}&date=${p.work_date}`}>
                        Inspections
                      </Link>
                    </div>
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

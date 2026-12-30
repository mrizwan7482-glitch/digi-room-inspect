import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import {
  ErrorBanner,
  fmtDate,
  fmtLocalTime,
  LoadingState,
  readSessionPref,
  resolvePropertyId,
  StatusBadge,
  todayIsoDate,
  writeSessionPref,
} from "../../components/Ui";

interface AdminUserRow {
  id: string;
  name: string;
  email: string;
  role: "ADMIN" | "SUPERVISOR";
  active: boolean;
  verified: boolean;
  is_super_admin?: boolean;
}

interface DeliveryRow {
  id: string;
  address_snapshot: string;
  send_no: number;
  state: string;
  attachment_mode: string;
  attempts: number;
  accepted_at: string | null;
  last_error: string | null;
  reason: string | null;
}

interface ReportRow {
  id: string;
  property_name: string;
  property_code: string;
  kind: "DAILY" | "SHIFT";
  work_date: string | null;
  shift_id: string | null;
  revision: number;
  state: string;
  filename: string;
  byte_count: number | null;
  generated_at: string | null;
  last_error: string | null;
  deliveries: DeliveryRow[];
}

export function ReportsPage() {
  const { reportId } = useParams();
  const qc = useQueryClient();
  const [propertyId, setPropertyId] = useState(() => readSessionPref("reports_property_id"));
  const [workDate, setWorkDate] = useState("");
  const [filterDate, setFilterDate] = useState("");
  const [resendReason, setResendReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [sendTarget, setSendTarget] = useState<ReportRow | null>(null);

  const { data: usersData } = useQuery({
    queryKey: ["users", "recipients"],
    queryFn: () => apiFetch<{ items: AdminUserRow[] }>("/users"),
  });
  const activeAdmins = (usersData?.items || []).filter((u) => u.role === "ADMIN" && u.active && !u.is_super_admin);

  const { data: propsData } = useQuery({
    queryKey: ["properties"],
    queryFn: () =>
      apiFetch<{ items: { id: string; name: string; code: string; local_date: string; timezone?: string }[] }>(
        "/properties",
      ),
  });
  const propsList = propsData?.items || [];
  const activePropId = resolvePropertyId(propsList, propertyId, propsList[0]?.id || "");
  const activeProp = propsList.find((p) => p.id === activePropId);
  const effectiveWorkDate = workDate || activeProp?.local_date || todayIsoDate(activeProp?.timezone);

  const { data: singleReport } = useQuery({
    queryKey: ["report", reportId],
    enabled: Boolean(reportId),
    queryFn: () => apiFetch<{ report: ReportRow }>(`/reports/${reportId}`),
    refetchInterval: (query) => {
      const r = query.state.data?.report;
      const isBuilding = r?.state === "QUEUED" || r?.state === "GENERATING";
      const hasPendingDelivery = r?.deliveries.some((d) => d.state === "QUEUED" || d.state === "SENDING");
      return isBuilding || hasPendingDelivery ? 2000 : false;
    },
  });

  const { data: listData, isLoading } = useQuery({
    queryKey: ["reports", activePropId, filterDate],
    enabled: Boolean(activePropId) && !reportId,
    queryFn: () =>
      apiFetch<{ items: ReportRow[] }>(
        filterDate
          ? `/properties/${activePropId}/reports?work_date=${encodeURIComponent(filterDate)}`
          : `/properties/${activePropId}/reports`,
      ),
    refetchInterval: (query) => {
      const items = query.state.data?.items || [];
      const hasPending = items.some(
        (r) =>
          r.state === "QUEUED" ||
          r.state === "GENERATING" ||
          r.deliveries.some((d) => d.state === "QUEUED" || d.state === "SENDING"),
      );
      return hasPending ? 2000 : false;
    },
  });

  const generateMut = useMutation({
    mutationFn: () =>
      apiJson(`/properties/${activePropId}/reports`, "POST", {
        kind: "DAILY",
        work_date: effectiveWorkDate,
        force_new_revision: true,
      }),
    onSuccess: () => {
      setNotice("Daily PDF generation queued. The worker will render it shortly.");
      qc.invalidateQueries({ queryKey: ["reports", activePropId] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not queue report."),
  });

  const retryMut = useMutation({
    mutationFn: (id: string) => apiJson(`/reports/${id}/retry`, "POST"),
    onSuccess: () => {
      setNotice("Retry queued.");
      qc.invalidateQueries({ queryKey: ["reports"] });
      qc.invalidateQueries({ queryKey: ["report", reportId] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Retry failed."),
  });

  const resendMut = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) =>
      apiJson(`/reports/${id}/resend`, "POST", { reason }),
    onSuccess: () => {
      setResendReason("");
      setNotice("Authorized resend queued.");
      qc.invalidateQueries({ queryKey: ["report", reportId] });
      qc.invalidateQueries({ queryKey: ["reports"] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Resend failed."),
  });

  if (reportId) {
    const rep = singleReport?.report;
    return (
      <div className="stack">
        <div className="page-header">
          <div>
            <h1>Report detail</h1>
            {rep && <p>{rep.property_name} · {fmtDate(rep.work_date)}</p>}
          </div>
          {rep && rep.state === "READY" && (
            <div className="admin-header-controls admin-header-tabs">
              <button type="button" className="btn" onClick={() => { setError(null); setSendTarget(rep); }}>
                Send to admins
              </button>
              <a className="btn btn-primary" href={`/api/v1/reports/${rep.id}/download`}>
                Download PDF
              </a>
            </div>
          )}
        </div>
        <ErrorBanner message={error} />
        {notice && <div className="banner banner-ok">{notice}</div>}
        {!rep ? <LoadingState /> : (
          <>
            <div className="card stack">
              <div className="row">
                <StatusBadge status={rep.state} />
                <span className="small muted">Generated: {fmtLocalTime(rep.generated_at)}</span>
                {rep.byte_count && <span className="small muted">{Math.round(rep.byte_count / 1024)} KB</span>}
              </div>
              {rep.last_error && <ErrorBanner message={rep.last_error} />}
              {rep.kind === "DAILY" && rep.state === "READY" && (
                <div className="filter-bar">
                  <input className="input filter-search" placeholder="Reason for authorized resend..." value={resendReason} onChange={(e) => setResendReason(e.target.value)} />
                  <button
                    type="button"
                    className="btn filter-select filter-select-full"
                    disabled={resendReason.trim().length < 3}
                    onClick={() => resendMut.mutate({ id: rep.id, reason: resendReason.trim() })}
                  >
                    Resend email
                  </button>
                </div>
              )}
              {(rep.state === "FAILED" || rep.deliveries.some((d) => d.state === "FAILED")) && (
                <button type="button" className="btn btn-sm" onClick={() => retryMut.mutate(rep.id)}>
                  Retry failed task
                </button>
              )}
            </div>

            <div className="table-wrap responsive-table-wrap">
              <table className="responsive-table">
                <thead><tr><th>Recipient</th><th>Send #</th><th>Delivery state</th><th>Mode</th><th>Accepted</th><th>Error</th></tr></thead>
                <tbody>
                  {rep.deliveries.length === 0 ? (
                    <tr><td colSpan={6} className="muted">No email deliveries recorded for this report.</td></tr>
                  ) : rep.deliveries.map((d) => (
                    <tr key={d.id}>
                      <td data-label="Recipient" className="responsive-cell-primary">
                        <span>{d.address_snapshot}</span>
                        {d.reason && <div className="small muted">Reason: {d.reason}</div>}
                      </td>
                      <td data-label="Send #">{d.send_no}</td>
                      <td data-label="Delivery state"><StatusBadge status={d.state} /></td>
                      <td data-label="Mode" className="small">{d.attachment_mode}</td>
                      <td data-label="Accepted" className="small">{fmtLocalTime(d.accepted_at)}</td>
                      <td data-label="Error" className="small field-error">{d.last_error || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {sendTarget && (
          <SendReportModal
            report={sendTarget}
            admins={activeAdmins}
            onClose={() => setSendTarget(null)}
            onSent={(msg) => {
              setSendTarget(null);
              setError(null);
              setNotice(msg);
            }}
          />
        )}
      </div>
    );
  }

  return (
    <div className="stack">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div>
          <h1>Daily reports</h1>
          <p>Download daily PDFs, check generation state separately from email delivery.</p>
        </div>
        <select
          className="select reports-prop-select"
          aria-label="Property"
          value={activePropId}
          onChange={(e) => {
            const nextId = e.target.value;
            setPropertyId(nextId);
            writeSessionPref("reports_property_id", nextId);
          }}
        >
          {(propsData?.items || []).map((p) => (
            <option key={p.id} value={p.id}>{p.name}</option>
          ))}
        </select>
      </div>

      <div className="card reports-toolbar">
        <div className="reports-tool-group">
          <label htmlFor="reports-filter-date" className="reports-tool-label">
            Filter list by date
          </label>
          <div className={`reports-tool-controls ${filterDate ? "" : "reports-tool-controls-single"}`}>
            <input
              id="reports-filter-date"
              type="date"
              className="input"
              aria-label="Filter reports by date"
              max={activeProp?.local_date || todayIsoDate(activeProp?.timezone)}
              value={filterDate}
              onChange={(e) => setFilterDate(e.target.value)}
            />
            {filterDate && (
              <button type="button" className="btn btn-sm" onClick={() => setFilterDate("")}>
                All dates
              </button>
            )}
          </div>
        </div>

        <div className="reports-tool-group">
          <label htmlFor="reports-generate-date" className="reports-tool-label">
            Generate daily PDF
          </label>
          <div className="reports-tool-controls reports-tool-controls-even">
            <input
              id="reports-generate-date"
              type="date"
              className="input"
              aria-label="Work date"
              max={activeProp?.local_date || todayIsoDate(activeProp?.timezone)}
              value={effectiveWorkDate}
              onChange={(e) => setWorkDate(e.target.value)}
            />
            <button
              type="button"
              className="btn btn-primary"
              disabled={!activePropId || generateMut.isPending}
              onClick={() => generateMut.mutate()}
              style={{ whiteSpace: "nowrap" }}
            >
              {generateMut.isPending ? "Generating..." : "Generate PDF"}
            </button>
          </div>
        </div>
      </div>
      <ErrorBanner message={error} />
      {notice && <div className="banner banner-ok">{notice}</div>}
      {isLoading ? <LoadingState /> : (() => {
        const dailyReports = (listData?.items || []).filter(
          (r) => r.kind === "DAILY" && (!filterDate || r.work_date === filterDate),
        );
        return (
        <div className="table-wrap responsive-table-wrap">
          <table className="responsive-table">
            <thead><tr><th>File</th><th>Date</th><th>PDF state</th><th>Email state</th><th>Generated</th><th>Actions</th></tr></thead>
            <tbody>
              {dailyReports.length === 0 ? (
                <tr>
                  <td colSpan={6} className="muted">
                    {filterDate
                      ? `No daily reports found for ${fmtDate(filterDate)}.`
                      : "No daily reports generated yet."}
                  </td>
                </tr>
              ) : dailyReports.map((r) => (
                <tr key={r.id}>
                  <td data-label="File" className="responsive-cell-primary"><strong>{r.filename}</strong></td>
                  <td data-label="Date">{fmtDate(r.work_date)}</td>
                  <td data-label="PDF state"><StatusBadge status={r.state} /></td>
                  <td data-label="Email state">
                    {r.deliveries.length > 0 ? <StatusBadge status={r.deliveries[0].state} /> : <span className="muted small">—</span>}
                  </td>
                  <td data-label="Generated" className="small">{fmtLocalTime(r.generated_at)}</td>
                  <td data-label="Actions" className="responsive-cell-actions">
                    <div className="responsive-actions">
                      {r.state === "READY" && <a className="btn btn-sm btn-primary" href={`/api/v1/reports/${r.id}/download`}>Download</a>}
                      {r.state === "READY" && (
                        <button type="button" className="btn btn-sm" onClick={() => { setError(null); setNotice(null); setSendTarget(r); }}>
                          Send email
                        </button>
                      )}
                      <a className="btn btn-sm" href={`/admin/reports/${r.id}`}>Details</a>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        );
      })()}

      {sendTarget && (
        <SendReportModal
          report={sendTarget}
          admins={activeAdmins}
          onClose={() => setSendTarget(null)}
          onSent={(msg) => {
            setSendTarget(null);
            setError(null);
            setNotice(msg);
          }}
        />
      )}
    </div>
  );
}

function SendReportModal({
  report,
  admins,
  onClose,
  onSent,
}: {
  report: ReportRow;
  admins: AdminUserRow[];
  onClose: () => void;
  onSent: (msg: string) => void;
}) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const toggle = (id: string) => {
    setSelectedIds((curr) =>
      curr.includes(id) ? curr.filter((x) => x !== id) : [...curr, id],
    );
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (selectedIds.length === 0) {
      setError("Select at least one verified Admin recipient.");
      return;
    }
    setSending(true);
    try {
      const res = await apiJson<{ sent_to: string[]; failed: { email: string; error: string }[] }>(
        `/reports/${report.id}/send-to-admins`,
        "POST",
        { recipient_user_ids: selectedIds, note: note.trim() || null },
      );
      if (res.failed.length > 0) {
        onSent(
          `Sent to ${res.sent_to.join(", ")}. Failed for: ${res.failed.map((f) => f.email).join(", ")}.`,
        );
      } else {
        onSent(`Sent ${report.filename} to ${res.sent_to.join(", ")}.`);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send report email.");
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={`Send ${report.filename}`}>
      <form className="modal-card stack" onSubmit={onSubmit}>
        <h2 style={{ margin: 0, fontSize: "1.15rem" }}>Send report PDF</h2>
        <div className="small muted">
          <strong>{report.filename}</strong> · {report.property_name}
        </div>
        <ErrorBanner message={error} />
        <div className="stack" style={{ gap: "0.4rem" }}>
          <strong className="small">Select Admin recipient(s)</strong>
          {admins.length === 0 ? (
            <span className="small muted">No active Admin accounts found.</span>
          ) : (
            admins.map((a) => {
              const disabled = !a.verified;
              return (
                <label
                  key={a.id}
                  className="row small"
                  style={{ cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.65 : 1 }}
                >
                  <input
                    type="checkbox"
                    disabled={disabled}
                    checked={selectedIds.includes(a.id)}
                    onChange={() => toggle(a.id)}
                  />
                  <span>
                    {a.name} ({a.email})
                    {disabled && (
                      <>
                        {" "}· <span style={{ color: "var(--warn)" }}>Verify in </span>
                        <Link to="/admin/users" onClick={onClose}>Users</Link>
                      </>
                    )}
                  </span>
                </label>
              );
            })
          )}
        </div>
        <div className="field">
          <label htmlFor="send-rep-note">Message / note (optional)</label>
          <textarea
            id="send-rep-note"
            className="textarea"
            maxLength={500}
            placeholder="Optional note included in the email body"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </div>
        <div className="row" style={{ justifyContent: "flex-end", marginTop: "0.5rem" }}>
          <button type="button" className="btn" onClick={onClose} disabled={sending}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={sending || selectedIds.length === 0}>
            {sending ? "Sending..." : "Send report"}
          </button>
        </div>
      </form>
    </div>
  );
}

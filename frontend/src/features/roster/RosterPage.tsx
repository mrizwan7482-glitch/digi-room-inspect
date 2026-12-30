import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import {
  ConfirmModal,
  ErrorBanner,
  fmtLocalTime,
  LoadingState,
  readSessionPref,
  resolvePropertyId,
  StatusBadge,
  writeSessionPref,
} from "../../components/Ui";

interface RosterItem {
  id: string;
  room_id: string;
  room_number: string;
  wing?: string | null;
  floor: string;
  room_type_code: string;
  room_type_label: string;
  status: string;
  excluded: boolean;
  exclusion_reason: string | null;
  excluded_sub_rooms?: { sub_room: string; reason: string }[];
  access_note: string | null;
  submitted_visits_count: number;
  latest_inspection: { id: string; supervisor_name: string; submitted_at: string } | null;
  active_draft: { id: string; supervisor_name: string } | null;
  open_issue: { id: string; latest_failed_visit: string } | null;
}

export function RosterPage() {
  const [params, setParams] = useSearchParams();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<RosterItem | null>(null);
  const [restoreSelected, setRestoreSelected] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [roomTypeFilter, setRoomTypeFilter] = useState("");
  const [savedPropId, setSavedPropId] = useState(() => readSessionPref("roster_property_id"));
  const statusFilter = params.get("status") || "";

  const { data: propsData } = useQuery({
    queryKey: ["properties"],
    queryFn: () => apiFetch<{ items: { id: string; name: string; code: string; local_date: string }[] }>("/properties"),
  });
  const props = propsData?.items || [];
  const urlPropId = params.get("property_id");
  const propertyId = resolvePropertyId(props, urlPropId || savedPropId, props[0]?.id || "");
  const workDate = params.get("date") || "";

  const { data: rosterData, isLoading } = useQuery({
    queryKey: ["roster", propertyId, workDate],
    enabled: Boolean(propertyId),
    queryFn: () =>
      apiFetch<{ work_date: string; totals: Record<string, number>; items: RosterItem[] }>(
        `/properties/${propertyId}/roster${workDate ? `?date=${encodeURIComponent(workDate)}` : ""}`,
      ),
  });

  const updateRoster = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Record<string, unknown> }) =>
      apiJson(`/properties/${propertyId}/roster/${id}`, "PATCH", body),
    onSuccess: () => {
      setError(null);
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
      qc.invalidateQueries({ queryKey: ["portfolio-dashboard"] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not update roster."),
  });

  const releaseDraft = useMutation({
    mutationFn: (draftId: string) =>
      apiJson(`/inspections/${draftId}/discard`, "POST", { reason: "Released by administrator" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["roster", propertyId] }),
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not release draft."),
  });

  const allItems = rosterData?.items || [];
  const totals = rosterData?.totals || {};
  const activeProp = props.find((p) => p.id === propertyId);
  const effectiveDate = workDate || rosterData?.work_date || activeProp?.local_date || "";
  const isPastDate = Boolean(effectiveDate && activeProp?.local_date && effectiveDate < activeProp.local_date);
  const roomTypeOptions = Array.from(
    new Map(allItems.map((i) => [i.room_type_code, i.room_type_label])).entries(),
  ).sort((a, b) => a[1].localeCompare(b[1]));

  const items = allItems.filter((item) => {
    const hasPartial = (item.excluded_sub_rooms?.length ?? 0) > 0;
    if (statusFilter === "EXCLUDED") {
      if (!item.excluded && !hasPartial) return false;
    } else if (statusFilter === "INSPECTED") {
      if (item.status !== "APPROVED" && item.status !== "REQUIRES_CORRECTION") return false;
    } else if (statusFilter === "REQUIRES_CORRECTION") {
      if (item.status !== "REQUIRES_CORRECTION" && !item.open_issue) return false;
    } else if (statusFilter) {
      if (item.status !== statusFilter) return false;
    }
    if (roomTypeFilter && item.room_type_code !== roomTypeFilter) return false;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      const ref = item.latest_inspection ? item.latest_inspection.id.slice(0, 8).toLowerCase() : "";
      if (!item.room_number.toLowerCase().includes(q) && !ref.includes(q)) return false;
    }
    return true;
  });

  const setParam = (key: string, val: string) => {
    const next = new URLSearchParams(params);
    if (val) next.set(key, val);
    else next.delete(key);
    setParams(next);
  };

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Inspections</h1>
          <p>Review room status, submitted inspections, exclusions, and open drafts.</p>
        </div>
        <div className="admin-header-controls">
          <select
            className="select"
            aria-label="Property"
            value={propertyId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSavedPropId(nextId);
              writeSessionPref("roster_property_id", nextId);
              setParam("property_id", nextId);
            }}
          >
            {props.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
          <input
            type="date"
            className="input"
            aria-label="Date"
            value={workDate || rosterData?.work_date || ""}
            onChange={(e) => setParam("date", e.target.value)}
          />
        </div>
      </div>

      <div className="kpi-grid">
        <div
          className="kpi-tile warn"
          style={{ padding: "0.55rem", borderColor: statusFilter === "PENDING" ? "var(--warn)" : undefined }}
          onClick={() => setParam("status", statusFilter === "PENDING" ? "" : "PENDING")}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.pending ?? 0}</span>
          <span className="kpi-label">Pending</span>
        </div>
        <div
          className="kpi-tile danger"
          style={{ padding: "0.55rem", borderColor: statusFilter === "REQUIRES_CORRECTION" ? "var(--danger)" : undefined }}
          onClick={() => setParam("status", statusFilter === "REQUIRES_CORRECTION" ? "" : "REQUIRES_CORRECTION")}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.requires_correction ?? 0}</span>
          <span className="kpi-label">Fix</span>
        </div>
        <div
          className="kpi-tile ok"
          style={{ padding: "0.55rem", borderColor: statusFilter === "APPROVED" ? "var(--ok)" : undefined }}
          onClick={() => setParam("status", statusFilter === "APPROVED" ? "" : "APPROVED")}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.approved ?? 0}</span>
          <span className="kpi-label">Done</span>
        </div>
        <div
          className="kpi-tile"
          style={{ padding: "0.55rem", borderColor: statusFilter === "EXCLUDED" ? "var(--primary)" : undefined }}
          onClick={() => setParam("status", statusFilter === "EXCLUDED" ? "" : "EXCLUDED")}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.excluded ?? 0}</span>
          <span className="kpi-label">Excluded</span>
        </div>
      </div>

      <div className="filter-bar">
        <input
          className="input filter-search"
          placeholder="Search room or ref..."
          aria-label="Search room or ref"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <select
          className="select filter-select filter-select-full"
          aria-label="Filter by room type"
          value={roomTypeFilter}
          onChange={(e) => setRoomTypeFilter(e.target.value)}
        >
          <option value="">All room types</option>
          {roomTypeOptions.map(([code, label]) => (
            <option key={code} value={code}>{label}</option>
          ))}
        </select>
      </div>

      <ErrorBanner message={error} />

      {isLoading ? (
        <LoadingState label="Loading roster..." />
      ) : (
        <div className="table-wrap responsive-table-wrap">
          <table className="responsive-table">
            <thead>
              <tr>
                <th>Room</th>
                <th>Type</th>
                <th>Status</th>
                <th>Supervisor</th>
                <th>Submitted</th>
                <th>Ref</th>
                <th>Visits</th>
                <th>Notes</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 ? (
                <tr>
                  <td colSpan={9} className="muted">No rooms match the selected filters.</td>
                </tr>
              ) : items.map((item) => {
                const hasNotes = Boolean(item.exclusion_reason || item.access_note);
                const hasActions = Boolean(
                  item.latest_inspection ||
                  item.active_draft ||
                  item.excluded ||
                  (item.excluded_sub_rooms?.length ?? 0) > 0,
                );
                return (
                <tr key={item.id}>
                  <td data-label="Room" className="responsive-cell-primary">
                    <strong>{item.room_number}</strong>
                    <div className="small muted">Floor {item.floor}</div>
                    {item.open_issue && <span className="badge badge-danger">Open issue</span>}
                  </td>
                  <td data-label="Type">{item.room_type_label}</td>
                  <td data-label="Status">
                    <div>
                      <StatusBadge status={item.status} />
                      {item.active_draft && (
                        <div className="small muted">Draft by {item.active_draft.supervisor_name}</div>
                      )}
                    </div>
                  </td>
                  <td data-label="Supervisor" className="small">{item.latest_inspection?.supervisor_name || "—"}</td>
                  <td data-label="Submitted" className="small">{item.latest_inspection ? fmtLocalTime(item.latest_inspection.submitted_at) : "—"}</td>
                  <td data-label="Ref" className="small">
                    {item.latest_inspection ? <code>{item.latest_inspection.id.slice(0, 8).toUpperCase()}</code> : "—"}
                  </td>
                  <td data-label="Visits">{item.submitted_visits_count}</td>
                  <td data-label="Notes" className={`small${hasNotes ? "" : " responsive-hide-empty"}`}>
                    <div>
                      {item.exclusion_reason && <div><strong>Excluded:</strong> {item.exclusion_reason}</div>}
                      {item.access_note && <div><strong>Exclusion note:</strong> {item.access_note}</div>}
                    </div>
                  </td>
                  <td data-label="Actions" className={`responsive-cell-actions${hasActions ? "" : " responsive-hide-empty"}`}>
                    <div className="responsive-actions">
                      {item.latest_inspection && (
                        <Link className="btn btn-sm" to={`/admin/inspections/${item.latest_inspection.id}`}>
                          View
                        </Link>
                      )}
                      {item.active_draft && (
                        <button type="button" className="btn btn-sm" onClick={() => releaseDraft.mutate(item.active_draft!.id)}>
                          Release draft
                        </button>
                      )}
                      {(item.excluded || (item.excluded_sub_rooms?.length ?? 0) > 0) && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={isPastDate}
                          onClick={() => {
                            if (isPastDate) return;
                            const exSubs = item.excluded_sub_rooms || [];
                            setRestoreTarget(item);
                            setRestoreSelected(exSubs.map((e) => e.sub_room));
                          }}
                        >
                          Restore
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {restoreTarget && (() => {
        const exSubs = restoreTarget.excluded_sub_rooms || [];
        if (exSubs.length === 0) {
          return (
            <ConfirmModal
              title={`Restore Room ${restoreTarget.room_number}?`}
              body="This will include the room back into today's inspection list."
              confirmLabel="Restore"
              onCancel={() => {
                setRestoreTarget(null);
                setRestoreSelected([]);
              }}
              onConfirm={() => {
                const id = restoreTarget.id;
                setRestoreTarget(null);
                setRestoreSelected([]);
                updateRoster.mutate({ id, body: { excluded: false } });
              }}
            />
          );
        }
        return (
          <ConfirmModal
            title={`Restore rooms in ${restoreTarget.room_number}`}
            body="Select the room(s) you want to restore for inspection today."
            confirmLabel={
              restoreSelected.length > 0
                ? `Restore ${restoreSelected.length} room(s)`
                : "Restore selected"
            }
            onCancel={() => {
              setRestoreTarget(null);
              setRestoreSelected([]);
            }}
            onConfirm={() => {
              if (restoreSelected.length === 0) {
                setError("Select at least one room to restore.");
                return;
              }
              const id = restoreTarget.id;
              const body =
                restoreSelected.length >= exSubs.length
                  ? { excluded: false }
                  : { restore_sub_rooms: restoreSelected };
              setRestoreTarget(null);
              setRestoreSelected([]);
              updateRoster.mutate({ id, body });
            }}
          >
            <div className="stack" style={{ gap: "0.5rem" }}>
              <div className="row-between">
                <strong className="small">Excluded rooms ({restoreSelected.length}/{exSubs.length} selected)</strong>
                <div className="row" style={{ gap: "0.4rem" }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setRestoreSelected(exSubs.map((e) => e.sub_room))}
                  >
                    Select all
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setRestoreSelected([])}
                  >
                    Clear
                  </button>
                </div>
              </div>
              <div className="stack" style={{ gap: "0.35rem" }}>
                {exSubs.map((entry) => {
                  const checked = restoreSelected.includes(entry.sub_room);
                  return (
                    <label key={entry.sub_room} className="row small" style={{ cursor: "pointer", flexWrap: "nowrap", alignItems: "center", gap: "0.45rem" }}>
                      <input
                        type="checkbox"
                        style={{ flexShrink: 0 }}
                        checked={checked}
                        onChange={() =>
                          setRestoreSelected((curr) =>
                            curr.includes(entry.sub_room)
                              ? curr.filter((s) => s !== entry.sub_room)
                              : [...curr, entry.sub_room],
                          )
                        }
                      />
                      <span>
                        <strong>{entry.sub_room}</strong>
                        {entry.reason ? <span className="muted"> · {entry.reason}</span> : null}
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>
          </ConfirmModal>
        );
      })()}
    </div>
  );
}

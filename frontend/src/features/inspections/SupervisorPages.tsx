import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, ChevronUp, Eye, FileDown } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { apiDownload, apiFetch, apiJson, ApiError } from "../../lib/api";
import { ConfirmModal, ErrorBanner, fmtDate, LoadingState, StatusBadge, todayIsoDate } from "../../components/Ui";

interface Property {
  id: string;
  code: string;
  name: string;
  address: string;
  timezone: string;
  local_date: string;
}

interface RosterItem {
  id: string;
  room_id: string;
  room_number: string;
  wing: string | null;
  floor: string;
  room_type_code: string;
  room_type_label: string;
  features?: { bedrooms?: number; bathrooms?: number; sub_rooms?: string[] };
  status: string;
  excluded: boolean;
  exclusion_reason: string | null;
  excluded_sub_rooms?: { sub_room: string; reason: string }[];
  access_note: string | null;
  latest_inspection: { id: string; outcome: string; supervisor_name: string } | null;
  active_draft: { id: string; supervisor_name: string; is_mine: boolean } | null;
  open_issue: { id: string; latest_failed_visit: string } | null;
}

interface OpenDraftSummary {
  id: string;
  property_id: string;
  property_name: string;
  property_code: string;
  room_number: string;
}

interface PropertiesResponse {
  items: Property[];
  open_draft: OpenDraftSummary | null;
}

export function SupervisorPropertiesPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [discardOpen, setDiscardOpen] = useState(false);
  const [discardError, setDiscardError] = useState<string | null>(null);
  const { data, isLoading, error } = useQuery({
    queryKey: ["my-properties"],
    queryFn: () => apiFetch<PropertiesResponse>("/properties"),
  });

  const discardMut = useMutation({
    mutationFn: (draftId: string) =>
      apiJson(`/inspections/${draftId}/discard`, "POST", { reason: "Discarded by supervisor" }),
    onSuccess: () => {
      setDiscardOpen(false);
      setDiscardError(null);
      qc.invalidateQueries({ queryKey: ["my-properties"] });
      qc.invalidateQueries({ queryKey: ["roster"] });
    },
    onError: (err) => {
      setDiscardOpen(false);
      setDiscardError(err instanceof ApiError ? err.message : "Could not discard draft.");
    },
  });

  useEffect(() => {
    // Auto-select only if there is exactly one assigned property
    if (data && data.items.length === 1) {
      navigate(`/app/properties/${data.items[0].id}`, { replace: true });
    }
  }, [data, navigate]);

  if (isLoading) return <LoadingState label="Loading assigned properties..." />;
  if (error) return <ErrorBanner message={(error as Error).message} />;

  const items = data?.items || [];
  const openDraft = data?.open_draft || null;
  return (
    <div className="stack">
      <div className="row-between">
        <h1 style={{ margin: 0, fontSize: "1.3rem" }}>My properties</h1>
        {items.length > 1 && <span className="badge badge-accent">{items.length} assigned</span>}
      </div>
      <ErrorBanner message={discardError} />
      {openDraft && (
        <div className="banner banner-info row-between" style={{ gap: "0.5rem" }}>
          <span className="small">
            Open draft: <strong>Room {openDraft.room_number}</strong> at <strong>{openDraft.property_name}</strong>
          </span>
          <div className="row" style={{ gap: "0.4rem" }}>
            <Link to={`/app/inspections/${openDraft.id}`} className="btn btn-primary btn-sm">
              Resume draft
            </Link>
            <button type="button" className="btn btn-danger btn-sm" onClick={() => setDiscardOpen(true)}>
              Discard
            </button>
          </div>
        </div>
      )}
      {discardOpen && openDraft && (
        <ConfirmModal
          title={`Discard draft for Room ${openDraft.room_number}?`}
          body={`Draft changes for Room ${openDraft.room_number} at ${openDraft.property_name} will be discarded. Submitted inspections are unaffected.`}
          confirmLabel="Discard draft"
          danger
          onCancel={() => setDiscardOpen(false)}
          onConfirm={() => discardMut.mutate(openDraft.id)}
        />
      )}
      {items.length === 0 ? (
        <div className="card muted">No properties are currently assigned to your account. Ask your Admin for access.</div>
      ) : (
        items.map((p) => (
          <Link key={p.id} to={`/app/properties/${p.id}`} className="room-card">
            <div>
              <div className="row">
                <span className="room-num">{p.name}</span>
                {openDraft?.property_id === p.id && <span className="badge badge-accent">Draft: {openDraft.room_number}</span>}
              </div>
              <div className="muted small">{p.address || p.timezone}</div>
            </div>
            <span className="btn btn-primary btn-sm">Open</span>
          </Link>
        ))
      )}
    </div>
  );
}

function getAvailableExcludeSubs(item: RosterItem): string[] {
  const beds = item.features?.bedrooms || 1;
  const configuredSubs = (item.features?.sub_rooms || []).filter(Boolean);
  const allSubs = configuredSubs.length > 0
    ? configuredSubs
    : beds > 1
      ? Array.from({ length: beds }, (_, i) => `Room ${i + 1}`)
      : [];
  const alreadyExcluded = new Set(
    (item.excluded_sub_rooms || []).map((e) => e.sub_room.toUpperCase()),
  );
  return allSubs.filter((s) => !alreadyExcluded.has(s.toUpperCase()));
}

export function SupervisorTodayPage() {
  const { propertyId = "" } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<"ALL" | "PENDING" | "CORRECTION" | "APPROVED" | "EXCLUDED">("ALL");
  const [roomTypeFilter, setRoomTypeFilter] = useState("");
  // Collapsible wings & floors: ALL start collapsed by default
  const [expandedWings, setExpandedWings] = useState<Set<string>>(() => new Set());
  const [expandedFloors, setExpandedFloors] = useState<Set<string>>(() => new Set());
  const [showAll, setShowAll] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recheckTarget, setRecheckTarget] = useState<RosterItem | null>(null);
  const [discardTarget, setDiscardTarget] = useState<{ id: string; label: string } | null>(null);
  const [excludeTarget, setExcludeTarget] = useState<RosterItem | null>(null);
  const [excludeSelectedSubs, setExcludeSelectedSubs] = useState<string[]>([]);
  const [excludeReason, setExcludeReason] = useState("");
  const [excludeModalError, setExcludeModalError] = useState<string | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<RosterItem | null>(null);
  const [restoreSelected, setRestoreSelected] = useState<string[]>([]);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkSelected, setBulkSelected] = useState<string[]>([]);
  const [bulkSubSelected, setBulkSubSelected] = useState<Record<string, string[]>>({});
  const [bulkExpanded, setBulkExpanded] = useState<Record<string, boolean>>({});
  const [bulkReason, setBulkReason] = useState("");
  const [bulkModalError, setBulkModalError] = useState<string | null>(null);
  const [selectedDate, setSelectedDate] = useState("");
  const [todayWorkDate, setTodayWorkDate] = useState("");
  const [downloadingPdf, setDownloadingPdf] = useState(false);

  const { data: myPropsData } = useQuery({
    queryKey: ["my-properties"],
    queryFn: () => apiFetch<PropertiesResponse>("/properties"),
  });
  const { data: propData } = useQuery({
    queryKey: ["property", propertyId],
    queryFn: () => apiFetch<{ property: Property }>(`/properties/${propertyId}`),
  });
  const { data: rosterData, isLoading } = useQuery({
    queryKey: ["roster", propertyId, selectedDate || "today"],
    queryFn: () =>
      apiFetch<{ work_date: string; totals: Record<string, number>; items: RosterItem[] }>(
        selectedDate
          ? `/properties/${propertyId}/roster?date=${encodeURIComponent(selectedDate)}`
          : `/properties/${propertyId}/roster`,
      ),
  });

  const myProps = myPropsData?.items || [];

  useEffect(() => {
    setSelectedDate("");
    setTodayWorkDate("");
  }, [propertyId]);

  useEffect(() => {
    if (!selectedDate && rosterData?.work_date) {
      setTodayWorkDate(rosterData.work_date);
    }
  }, [selectedDate, rosterData?.work_date]);

  useEffect(() => {
    if (myPropsData && propertyId && !myPropsData.items.some((p) => p.id === propertyId)) {
      navigate("/app", { replace: true });
    }
  }, [myPropsData, propertyId, navigate]);

  const currentProp = myProps.find((p) => p.id === propertyId) || propData?.property;
  const maxPdfDate = todayWorkDate || currentProp?.local_date || todayIsoDate(currentProp?.timezone);
  const effectivePdfDate = selectedDate || rosterData?.work_date || maxPdfDate;
  const isPastDate = Boolean(effectivePdfDate && maxPdfDate && effectivePdfDate < maxPdfDate);

  const navigateToInspect = (item: RosterItem) => {
    qc.removeQueries({ queryKey: ["inspection-preview", propertyId, item.id] });
    navigate(`/app/properties/${propertyId}/inspect/${item.id}`);
  };

  const startOrResume = (item: RosterItem) => {
    if (isPastDate) return;
    setError(null);
    if (item.active_draft?.is_mine) {
      navigate(`/app/inspections/${item.active_draft.id}`);
      return;
    }
    if (item.active_draft && !item.active_draft.is_mine) {
      setError(`Inspection in progress by ${item.active_draft.supervisor_name}.`);
      return;
    }
    if (!item.open_issue && item.status === "APPROVED") {
      setRecheckTarget(item);
      return;
    }
    navigateToInspect(item);
  };

  const excludeMut = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      apiJson(`/properties/${propertyId}/roster/${excludeTarget!.id}`, "PATCH", body),
    onSuccess: () => {
      setExcludeTarget(null);
      setExcludeSelectedSubs([]);
      setExcludeReason("");
      setError(null);
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
      qc.invalidateQueries({ queryKey: ["my-properties"] });
    },
    onError: (err) => {
      setExcludeTarget(null);
      setExcludeSelectedSubs([]);
      setError(err instanceof ApiError ? err.message : "Could not exclude room.");
    },
  });

  const bulkExcludeMut = useMutation({
    mutationFn: () => {
      const targetMap = new Map<string, string[]>();
      for (const id of bulkSelected) {
        targetMap.set(id, []);
      }
      for (const [id, subs] of Object.entries(bulkSubSelected)) {
        if (!targetMap.has(id) && subs.length > 0) {
          targetMap.set(id, subs);
        }
      }
      const targets = Array.from(targetMap.entries()).map(([roster_id, sub_rooms]) => ({
        roster_id,
        sub_rooms,
      }));
      return apiJson<{ excluded_count: number; skipped_count: number }>(
        `/properties/${propertyId}/roster/bulk-exclude`,
        "POST",
        {
          targets,
          exclusion_reason: bulkReason.trim(),
        },
      );
    },
    onSuccess: () => {
      setBulkOpen(false);
      setBulkSelected([]);
      setBulkSubSelected({});
      setBulkExpanded({});
      setBulkReason("");
      setError(null);
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
      qc.invalidateQueries({ queryKey: ["my-properties"] });
    },
    onError: (err) => {
      setBulkOpen(false);
      setError(err instanceof ApiError ? err.message : "Could not bulk exclude rooms.");
    },
  });

  const restoreMut = useMutation({
    mutationFn: ({ rosterId, body }: { rosterId: string; body: Record<string, unknown> }) =>
      apiJson(`/properties/${propertyId}/roster/${rosterId}`, "PATCH", body),
    onSuccess: () => {
      setRestoreTarget(null);
      setRestoreSelected([]);
      setError(null);
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
      qc.invalidateQueries({ queryKey: ["my-properties"] });
    },
    onError: (err) => {
      setRestoreTarget(null);
      setError(err instanceof ApiError ? err.message : "Could not restore room.");
    },
  });

  const discardDraftMut = useMutation({
    mutationFn: (draftId: string) =>
      apiJson(`/inspections/${draftId}/discard`, "POST", { reason: "Discarded by supervisor" }),
    onSuccess: () => {
      setDiscardTarget(null);
      setError(null);
      qc.invalidateQueries({ queryKey: ["my-properties"] });
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
    },
    onError: (err) => {
      setDiscardTarget(null);
      setError(err instanceof ApiError ? err.message : "Could not discard draft.");
    },
  });

  if (isLoading) return <LoadingState label="Loading today's worklist..." />;

  const items = rosterData?.items || [];
  const totals = rosterData?.totals || {};
  const openDraft = myPropsData?.open_draft || null;
  const openCorrectionItemsCount = items.filter((i) =>
    isPastDate ? i.status === "REQUIRES_CORRECTION" : (i.status === "REQUIRES_CORRECTION" || Boolean(i.open_issue)),
  ).length;
  const fixKpiCount = isPastDate
    ? (totals.requires_correction ?? 0)
    : Math.max(totals.requires_correction ?? 0, openCorrectionItemsCount);

  const roomTypeOptions = Array.from(
    new Map(
      items.map((i) => [i.room_type_code, i.room_type_label] as const),
    ).entries(),
  ).sort((a, b) => a[1].localeCompare(b[1]));

  const filtered = items.filter((item) => {
    const hasPartial = (item.excluded_sub_rooms?.length ?? 0) > 0;
    if (filter === "EXCLUDED") {
      if (!item.excluded && !hasPartial) return false;
    } else if (filter !== "ALL" && item.excluded) {
      return false;
    }
    if (roomTypeFilter && item.room_type_code !== roomTypeFilter) return false;
    if (search) {
      const q = search.toLowerCase();
      const subs = (item.features?.sub_rooms || []).join(" ");
      const hay = `${item.room_number} floor ${item.floor} ${item.wing || ""} ${subs}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (filter === "PENDING") return item.status === "PENDING";
    if (filter === "CORRECTION") {
      return isPastDate ? item.status === "REQUIRES_CORRECTION" : (item.status === "REQUIRES_CORRECTION" || Boolean(item.open_issue));
    }
    if (filter === "APPROVED") return item.status === "APPROVED";
    return true;
  });

  // Group rooms by Wing + Floor in natural order
  const hasWings = items.some((i) => Boolean((i.wing || "").trim()));
  const floorMap = new Map<string, { label: string; floorLabel: string; wing: string; floor: string; rooms: RosterItem[] }>();
  for (const item of filtered) {
    const wing = (item.wing || "").trim();
    const floorLabel = `Floor ${item.floor}`;
    const label = wing ? `${wing} · ${floorLabel}` : floorLabel;
    const existing = floorMap.get(label);
    if (existing) {
      existing.rooms.push(item);
    } else {
      floorMap.set(label, { label, floorLabel, wing, floor: item.floor, rooms: [item] });
    }
  }
  const floorGroups = Array.from(floorMap.values()).sort((a, b) => {
    const wingCmp = a.wing.localeCompare(b.wing, undefined, { numeric: true });
    if (wingCmp !== 0) return wingCmp;
    const na = Number(a.floor);
    const nb = Number(b.floor);
    if (!Number.isNaN(na) && !Number.isNaN(nb)) return na - nb;
    return a.floor.localeCompare(b.floor, undefined, { numeric: true });
  });

  const wingMap = new Map<string, { wing: string; floors: typeof floorGroups; rooms: RosterItem[] }>();
  for (const fg of floorGroups) {
    const wName = fg.wing || "Other";
    const ex = wingMap.get(wName);
    if (ex) {
      ex.floors.push(fg);
      ex.rooms.push(...fg.rooms);
    } else {
      wingMap.set(wName, { wing: wName, floors: [fg], rooms: [...fg.rooms] });
    }
  }
  const wingGroups = Array.from(wingMap.values()).sort((a, b) =>
    a.wing.localeCompare(b.wing, undefined, { numeric: true }),
  );

  const autoExpand = showAll || search.trim().length > 0 || filter !== "ALL" || roomTypeFilter !== "";
  const bulkCandidates = items.filter(
    (item) =>
      !item.excluded &&
      item.status === "PENDING" &&
      !item.active_draft &&
      (!roomTypeFilter || item.room_type_code === roomTypeFilter),
  );
  const toggleWing = (wingName: string) => {
    if (showAll) {
      const next = new Set(wingGroups.map((w) => w.wing).filter((w) => w !== wingName));
      setShowAll(false);
      setExpandedWings(next);
      return;
    }
    setExpandedWings((prev) => {
      const next = new Set(prev);
      if (next.has(wingName)) next.delete(wingName);
      else next.add(wingName);
      return next;
    });
  };
  const toggleFloor = (label: string) => {
    if (showAll) {
      const next = new Set(floorGroups.map((g) => g.label).filter((name) => name !== label));
      setShowAll(false);
      setExpandedFloors(next);
      return;
    }
    setExpandedFloors((prev) => {
      const next = new Set(prev);
      if (next.has(label)) next.delete(label);
      else next.add(label);
      return next;
    });
  };
  const toggleShowAll = () => {
    if (showAll) {
      setShowAll(false);
      setExpandedWings(new Set());
      setExpandedFloors(new Set());
    } else {
      setShowAll(true);
      setExpandedWings(new Set(wingGroups.map((w) => w.wing)));
      setExpandedFloors(new Set(floorGroups.map((g) => g.label)));
    }
  };

  const minPdfDate = (() => {
    if (!maxPdfDate) return "";
    const dt = new Date(`${maxPdfDate}T00:00:00Z`);
    if (Number.isNaN(dt.getTime())) return "";
    dt.setUTCDate(dt.getUTCDate() - 60);
    return dt.toISOString().slice(0, 10);
  })();

  const handleDownloadPdf = async () => {
    if (!propertyId || !effectivePdfDate || downloadingPdf) return;
    setError(null);
    setDownloadingPdf(true);
    try {
      const { blob, filename } = await apiDownload(
        `/properties/${propertyId}/daily-pdf?work_date=${encodeURIComponent(effectivePdfDate)}`,
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename || `report_${effectivePdfDate}.pdf`;
      document.body.appendChild(a);
      try {
        a.click();
      } finally {
        a.remove();
        window.setTimeout(() => {
          try {
            URL.revokeObjectURL(url);
          } catch {
            // Ignore cleanup errors if object URL already invalidated.
          }
        }, 60_000);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not download PDF report.");
    } finally {
      setDownloadingPdf(false);
    }
  };

  return (
    <div className="stack">
      <div className="row-between" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
        <div>
          <h1 style={{ margin: 0, fontSize: "1.25rem" }}>{propData?.property.name || "Today"}</h1>
          <div className="small muted">{fmtDate(rosterData?.work_date)} · {totals.inspected ?? 0} of {totals.due ?? 0} inspected</div>
        </div>
        {myProps.length > 1 && (
          <select
            className="select"
            aria-label="Switch property"
            value={propertyId}
            onChange={(e) => navigate(`/app/properties/${e.target.value}`)}
            style={{ width: "auto", minHeight: 34, padding: "0.2rem 0.5rem", fontSize: "0.85rem" }}
          >
            {myProps.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        )}
      </div>

      <div className="card pdf-report-bar">
        <span className="pdf-report-title">Date &amp; Daily PDF</span>
        <div className="pdf-report-controls">
          <input
            type="date"
            className="input pdf-report-date"
            aria-label="PDF report date"
            min={minPdfDate}
            max={maxPdfDate}
            value={effectivePdfDate}
            onChange={(e) => {
              const next = e.target.value;
              if (!next || next === maxPdfDate) {
                setSelectedDate("");
                return;
              }
              if (maxPdfDate && next > maxPdfDate) return;
              setSelectedDate(next);
            }}
          />
          <button
            type="button"
            className="btn btn-sm pdf-report-btn"
            disabled={!effectivePdfDate || downloadingPdf}
            onClick={() => void handleDownloadPdf()}
          >
            <FileDown size={15} />
            <span>{downloadingPdf ? "Preparing..." : "Download PDF"}</span>
          </button>
        </div>
      </div>

      {isPastDate && (
        <div className="banner banner-info row-between" style={{ gap: "0.5rem" }}>
          <span className="small">
            Viewing past date (<strong>{fmtDate(effectivePdfDate)}</strong>) — read-only.
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setSelectedDate("")}
          >
            Back to today
          </button>
        </div>
      )}

      <ErrorBanner message={error} />

      {!isPastDate && openDraft && (
        <div className="banner banner-info row-between" style={{ gap: "0.5rem" }}>
          <span className="small">
            Open draft: <strong>Room {openDraft.room_number}</strong>
            {openDraft.property_id !== propertyId ? (
              <> at <strong>{openDraft.property_name}</strong></>
            ) : (
              " (this property)"
            )}
          </span>
          <div className="row" style={{ gap: "0.4rem" }}>
            <Link to={`/app/inspections/${openDraft.id}`} className="btn btn-primary btn-sm">
              Resume draft
            </Link>
            <button
              type="button"
              className="btn btn-danger btn-sm"
              onClick={() =>
                setDiscardTarget({
                  id: openDraft.id,
                  label: `Room ${openDraft.room_number} at ${openDraft.property_name}`,
                })
              }
            >
              Discard
            </button>
          </div>
        </div>
      )}

      <div className="kpi-grid">
        <div
          className="kpi-tile warn"
          style={{ padding: "0.55rem", borderColor: filter === "PENDING" ? "var(--warn)" : undefined }}
          onClick={() => setFilter((f) => (f === "PENDING" ? "ALL" : "PENDING"))}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.pending ?? 0}</span>
          <span className="kpi-label">Pending</span>
        </div>
        <div
          className="kpi-tile danger"
          style={{ padding: "0.55rem", borderColor: filter === "CORRECTION" ? "var(--danger)" : undefined }}
          onClick={() => setFilter((f) => (f === "CORRECTION" ? "ALL" : "CORRECTION"))}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{fixKpiCount}</span>
          <span className="kpi-label">Fix</span>
        </div>
        <div
          className="kpi-tile ok"
          style={{ padding: "0.55rem", borderColor: filter === "APPROVED" ? "var(--ok)" : undefined }}
          onClick={() => setFilter((f) => (f === "APPROVED" ? "ALL" : "APPROVED"))}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.approved ?? 0}</span>
          <span className="kpi-label">Done</span>
        </div>
        <div
          className="kpi-tile"
          style={{ padding: "0.55rem", borderColor: filter === "EXCLUDED" ? "var(--primary)" : undefined }}
          onClick={() => setFilter((f) => (f === "EXCLUDED" ? "ALL" : "EXCLUDED"))}
        >
          <span className="kpi-num" style={{ fontSize: "1.25rem" }}>{totals.excluded ?? 0}</span>
          <span className="kpi-label">Excluded</span>
        </div>
      </div>

      <div className="row" style={{ flexWrap: "wrap", gap: "0.55rem" }}>
        <input
          className="input"
          placeholder="Search room..."
          aria-label="Search room"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ flex: "1 1 160px", minWidth: 140 }}
        />
        <select
          className="select"
          aria-label="Filter by room type"
          value={roomTypeFilter}
          onChange={(e) => setRoomTypeFilter(e.target.value)}
          style={{ flex: "1 1 150px", width: "auto", minWidth: 140 }}
        >
          <option value="">All room types</option>
          {roomTypeOptions.map(([code, label]) => (
            <option key={code} value={code}>{label}</option>
          ))}
        </select>
        <button
          type="button"
          className={`btn btn-sm ${showAll ? "btn-primary" : ""}`}
          style={{ minHeight: 40, whiteSpace: "nowrap" }}
          onClick={toggleShowAll}
        >
          {showAll ? "Hide all" : "Show all"}
        </button>
        {bulkCandidates.length > 0 && (
          <button
            type="button"
            className="btn btn-sm"
            disabled={isPastDate}
            style={{ minHeight: 40, whiteSpace: "nowrap" }}
            onClick={() => {
              if (isPastDate) return;
              setBulkSelected([]);
              setBulkSubSelected({});
              setBulkExpanded({});
              setBulkReason("");
              setBulkModalError(null);
              setBulkOpen(true);
            }}
          >
            Bulk exclude
          </button>
        )}
      </div>

      <div className="stack" style={{ gap: "0.55rem" }}>
        {floorGroups.length === 0 ? (
          <div className="card muted small">No rooms match this filter.</div>
        ) : (() => {
          const summarize = (list: RosterItem[]) => {
            const draftRooms = list.filter((r) => Boolean(r.active_draft));
            return {
              hasDraft: draftRooms.length > 0,
              draftNames: Array.from(new Set(draftRooms.map((r) => r.active_draft!.supervisor_name))),
              fixCount: list.filter((r) =>
                isPastDate ? r.status === "REQUIRES_CORRECTION" : (r.status === "REQUIRES_CORRECTION" || Boolean(r.open_issue)),
              ).length,
              pendingCount: list.filter((r) => r.status === "PENDING").length,
              doneCount: list.filter((r) => r.status === "APPROVED").length,
            };
          };

          const renderFloor = (group: (typeof floorGroups)[number], showShortLabel: boolean) => {
            const floorKey = group.label;
            const floorTitle = showShortLabel ? group.floorLabel : group.label;
            const floorRooms = group.rooms;
            const isOpen = autoExpand || expandedFloors.has(floorKey);
            const { hasDraft, draftNames, fixCount, pendingCount, doneCount } = summarize(floorRooms);

            return (
              <div key={floorKey} className="stack" style={{ gap: "0.45rem" }}>
                <button
                  type="button"
                  onClick={() => toggleFloor(floorKey)}
                  aria-expanded={isOpen}
                  className="card"
                  style={{
                    width: "100%",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "0.5rem",
                    padding: "0.7rem 0.85rem",
                    cursor: "pointer",
                    textAlign: "left",
                    background: isOpen ? "#e2e8f0" : "#f1f5f9",
                    borderColor: hasDraft ? "var(--accent)" : "#cbd5e1",
                  }}
                >
                  <div className="row" style={{ gap: "0.45rem" }}>
                    {isOpen ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
                    <strong style={{ fontSize: "1rem" }}>{floorTitle}</strong>
                    <span className="small muted">({floorRooms.length} room{floorRooms.length === 1 ? "" : "s"})</span>
                  </div>
                  <div className="row" style={{ gap: "0.3rem" }}>
                    {hasDraft && (
                      <span className="badge badge-accent">
                        Draft · {draftNames.join(", ")}
                      </span>
                    )}
                    {fixCount > 0 && <span className="badge badge-danger">{fixCount} fix</span>}
                    {pendingCount > 0 && <span className="badge badge-warn">{pendingCount} pending</span>}
                    {doneCount > 0 && <span className="badge badge-ok">{doneCount} done</span>}
                  </div>
                </button>

                {isOpen && (
                  <div className="stack" style={{ gap: "0.65rem" }}>
                    {floorRooms.map((item) => (
                      <div
                        key={item.id}
                        className="room-card"
                        style={{
                          flexDirection: "column",
                          alignItems: "stretch",
                          gap: "0.65rem",
                          padding: "0.95rem 1rem",
                          borderColor: item.active_draft ? "var(--accent)" : undefined,
                          background: item.active_draft?.is_mine ? "#f0f9ff" : undefined,
                        }}
                      >
                        <div className="stack" style={{ gap: "0.35rem" }}>
                          <div className="row" style={{ flexWrap: "wrap", gap: "0.4rem" }}>
                            <span className="room-num">{item.room_number}</span>
                            {item.active_draft ? (
                              <span className="badge badge-accent">
                                {item.active_draft.is_mine
                                  ? `Draft · ${item.active_draft.supervisor_name} (yours)`
                                  : `Draft · ${item.active_draft.supervisor_name}`}
                              </span>
                            ) : (
                              <StatusBadge status={item.status} />
                            )}
                            {!isPastDate && item.open_issue && item.status === "PENDING" && (
                              <span className="badge badge-danger">Open issue</span>
                            )}
                            {(item.excluded_sub_rooms || []).length > 0 && (
                              <span className="badge badge-warn">
                                Occupied: {item.excluded_sub_rooms!.map((s) => s.sub_room).join(", ")}
                              </span>
                            )}
                          </div>
                          <div className="small muted" style={{ lineHeight: 1.45 }}>
                            {item.wing ? `${item.wing} · ` : ""}Floor {item.floor} · {item.room_type_label}
                            {(item.features?.sub_rooms || []).length > 0 && (
                              <> · Rooms: {item.features!.sub_rooms!.join(", ")}</>
                            )}
                          </div>
                          {item.active_draft && !item.active_draft.is_mine && (
                            <div className="small" style={{ color: "var(--warn)" }}>
                              Inspection in progress by {item.active_draft.supervisor_name}
                            </div>
                          )}
                          {item.exclusion_reason && (
                            <div className="small muted" style={{ lineHeight: 1.4 }}>
                              Exclusion reason: {item.exclusion_reason}
                            </div>
                          )}
                          {item.access_note && (
                            <div className="small muted" style={{ lineHeight: 1.4 }}>
                              Exclusion note: {item.access_note}
                            </div>
                          )}
                        </div>
                        <div
                          className="row room-card-actions"
                          style={{
                            flexWrap: "wrap",
                            gap: "0.5rem",
                            paddingTop: "0.55rem",
                            borderTop: "1px solid var(--border)",
                          }}
                        >
                          {!item.excluded && (
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              style={{ whiteSpace: "nowrap" }}
                              disabled={isPastDate || Boolean(item.active_draft && !item.active_draft.is_mine)}
                              onClick={() => startOrResume(item)}
                            >
                              {item.active_draft?.is_mine
                                ? "Resume draft"
                                : (isPastDate ? item.status === "REQUIRES_CORRECTION" : (item.open_issue || item.status === "REQUIRES_CORRECTION"))
                                  ? "Reinspect"
                                  : item.status === "APPROVED"
                                    ? "Re-check"
                                    : "Inspect"}
                            </button>
                          )}
                          {item.latest_inspection && (
                            <Link
                              to={`/app/inspections/${item.latest_inspection.id}`}
                              className="btn btn-sm"
                              style={{ whiteSpace: "nowrap" }}
                            >
                              <Eye size={14} /> View inspection
                            </Link>
                          )}
                          {item.active_draft?.is_mine && (
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              style={{ whiteSpace: "nowrap" }}
                              disabled={isPastDate}
                              onClick={() => {
                                if (isPastDate) return;
                                setDiscardTarget({
                                  id: item.active_draft!.id,
                                  label: `Room ${item.room_number}`,
                                });
                              }}
                            >
                              Discard
                            </button>
                          )}
                          {(item.excluded || ((item.excluded_sub_rooms?.length ?? 0) > 0 && !item.active_draft)) && (
                            <button
                              type="button"
                              className="btn btn-sm"
                              style={{ whiteSpace: "nowrap" }}
                              disabled={isPastDate || restoreMut.isPending}
                              onClick={() => {
                                if (isPastDate) return;
                                const exSubs = item.excluded_sub_rooms || [];
                                setRestoreTarget(item);
                                setRestoreSelected(exSubs.map((e) => e.sub_room));
                              }}
                            >
                              Include to inspect
                            </button>
                          )}
                          {item.status === "PENDING" && !item.excluded && !item.active_draft && (
                            <button
                              type="button"
                              className="btn btn-sm"
                              style={{ whiteSpace: "nowrap" }}
                              disabled={isPastDate}
                              onClick={() => {
                                if (isPastDate) return;
                                setExcludeTarget(item);
                                setExcludeSelectedSubs([]);
                                setExcludeReason("");
                                setExcludeModalError(null);
                              }}
                            >
                              Exclude
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          };

          if (!hasWings) {
            return floorGroups.map((group) => renderFloor(group, false));
          }

          return wingGroups.map((wg) => {
            const isWingOpen = autoExpand || expandedWings.has(wg.wing);
            const { hasDraft, draftNames, fixCount, pendingCount, doneCount } = summarize(wg.rooms);
            return (
              <div key={wg.wing} className="stack" style={{ gap: "0.45rem" }}>
                <button
                  type="button"
                  onClick={() => toggleWing(wg.wing)}
                  aria-expanded={isWingOpen}
                  className="card"
                  style={{
                    width: "100%",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "0.5rem",
                    padding: "0.8rem 0.9rem",
                    cursor: "pointer",
                    textAlign: "left",
                    background: "#ffffff",
                    borderColor: hasDraft ? "var(--accent)" : "#94a3b8",
                    borderLeft: "4px solid var(--primary)",
                    boxShadow: "0 2px 6px rgba(15, 23, 42, 0.08)",
                  }}
                >
                  <div className="row" style={{ gap: "0.45rem" }}>
                    {isWingOpen ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
                    <strong style={{ fontSize: "1.05rem" }}>{wg.wing}</strong>
                    <span className="small muted">({wg.rooms.length} room{wg.rooms.length === 1 ? "" : "s"})</span>
                  </div>
                  <div className="row" style={{ gap: "0.3rem", flexWrap: "wrap", justifyContent: "flex-end" }}>
                    {hasDraft && (
                      <span className="badge badge-accent">
                        Draft · {draftNames.join(", ")}
                      </span>
                    )}
                    {fixCount > 0 && <span className="badge badge-danger">{fixCount} fix</span>}
                    {pendingCount > 0 && <span className="badge badge-warn">{pendingCount} pending</span>}
                    {doneCount > 0 && <span className="badge badge-ok">{doneCount} done</span>}
                  </div>
                </button>
                {isWingOpen && (
                  <div className="stack" style={{ gap: "0.45rem", paddingLeft: "0.65rem" }}>
                    {wg.floors.map((fg) => renderFloor(fg, true))}
                  </div>
                )}
              </div>
            );
          });
        })()}
      </div>

      {bulkOpen && (() => {
        const partialIds = Object.entries(bulkSubSelected)
          .filter(([id, subs]) => !bulkSelected.includes(id) && subs.length > 0)
          .map(([id]) => id);
        const totalSelectedCount = bulkSelected.length + partialIds.length;
        return (
        <ConfirmModal
          title="Bulk exclude pending rooms"
          body="Select the rooms to exclude today (for example, already checked-in or occupied rooms) and enter one reason."
          confirmLabel={totalSelectedCount > 0 ? `Exclude ${totalSelectedCount} unit(s)` : "Exclude selected"}
          danger
          onCancel={() => {
            setBulkOpen(false);
            setBulkSelected([]);
            setBulkSubSelected({});
            setBulkExpanded({});
            setBulkReason("");
            setBulkModalError(null);
          }}
          onConfirm={() => {
            if (totalSelectedCount === 0) {
              setBulkModalError("Select at least one room to exclude.");
              return;
            }
            if (!bulkReason.trim()) {
              setBulkModalError("Please provide a reason before excluding rooms.");
              return;
            }
            setBulkModalError(null);
            bulkExcludeMut.mutate();
          }}
        >
          <div className="stack" style={{ gap: "0.65rem" }}>
            <ErrorBanner message={bulkModalError} />
            <div className="subroom-picker-box">
              <div className="subroom-picker-head">
                <strong className="small">Pending rooms ({totalSelectedCount}/{bulkCandidates.length} selected)</strong>
                <div className="row" style={{ gap: "0.35rem" }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setBulkSelected(bulkCandidates.map((r) => r.id));
                      setBulkSubSelected({});
                      setBulkModalError(null);
                    }}
                  >
                    Select all
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={totalSelectedCount === 0}
                    onClick={() => {
                      setBulkSelected([]);
                      setBulkSubSelected({});
                    }}
                  >
                    Clear
                  </button>
                </div>
              </div>
              <div className="bulk-room-list">
                {bulkCandidates.map((r) => {
                  const wholeChecked = bulkSelected.includes(r.id);
                  const availableSubs = getAvailableExcludeSubs(r);
                  const rowSubs = bulkSubSelected[r.id] || [];
                  const isExpanded = Boolean(bulkExpanded[r.id]);
                  const hasSelection = wholeChecked || rowSubs.length > 0;

                  return (
                    <div key={r.id} className={`bulk-room-row${hasSelection ? " selected" : ""}`}>
                      <div className="row-between" style={{ gap: "0.5rem", alignItems: "center" }}>
                        <label
                          className="row small"
                          style={{
                            cursor: "pointer",
                            flex: 1,
                            minWidth: 0,
                            flexWrap: "nowrap",
                            alignItems: "flex-start",
                            gap: "0.5rem",
                          }}
                        >
                          <input
                            type="checkbox"
                            style={{ flexShrink: 0, marginTop: "0.18rem", width: 16, height: 16 }}
                            checked={wholeChecked}
                            onChange={() => {
                              setBulkModalError(null);
                              if (wholeChecked) {
                                setBulkSelected((curr) => curr.filter((x) => x !== r.id));
                              } else {
                                setBulkSelected((curr) => [...curr, r.id]);
                                setBulkSubSelected((curr) => {
                                  const next = { ...curr };
                                  delete next[r.id];
                                  return next;
                                });
                              }
                            }}
                          />
                          <span style={{ flex: 1, minWidth: 0, lineHeight: 1.35 }}>
                            <strong>{r.room_number}</strong> · Floor {r.floor} · {r.room_type_label}
                            {!wholeChecked && rowSubs.length > 0 && (
                              <span className="muted"> ({rowSubs.join(", ")})</span>
                            )}
                          </span>
                        </label>
                        {availableSubs.length > 0 && (
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            aria-label={`Show individual rooms for ${r.room_number}`}
                            aria-expanded={isExpanded}
                            style={{ minHeight: 32, padding: "0.15rem 0.45rem" }}
                            onClick={() =>
                              setBulkExpanded((curr) => ({ ...curr, [r.id]: !curr[r.id] }))
                            }
                          >
                            {isExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                          </button>
                        )}
                      </div>
                      {isExpanded && availableSubs.length > 0 && (
                        <div className="subroom-picker-grid">
                          {availableSubs.map((sub) => {
                            const subChecked = wholeChecked || rowSubs.includes(sub);
                            return (
                              <label key={sub} className={`subroom-chip${subChecked ? " selected" : ""}`}>
                                <input
                                  type="checkbox"
                                  checked={subChecked}
                                  onChange={() => {
                                    setBulkModalError(null);
                                    if (wholeChecked) {
                                      // Switching from whole-flat to individual: keep all except this toggled sub-room
                                      const remaining = availableSubs.filter((s) => s !== sub);
                                      setBulkSelected((curr) => curr.filter((x) => x !== r.id));
                                      setBulkSubSelected((curr) => ({ ...curr, [r.id]: remaining }));
                                      return;
                                    }
                                    const nextSubs = rowSubs.includes(sub)
                                      ? rowSubs.filter((s) => s !== sub)
                                      : [...rowSubs, sub];
                                    if (nextSubs.length === availableSubs.length) {
                                      setBulkSelected((curr) => (curr.includes(r.id) ? curr : [...curr, r.id]));
                                      setBulkSubSelected((curr) => {
                                        const next = { ...curr };
                                        delete next[r.id];
                                        return next;
                                      });
                                    } else {
                                      setBulkSubSelected((curr) => ({ ...curr, [r.id]: nextSubs }));
                                    }
                                  }}
                                />
                                <span>{sub}</span>
                              </label>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="stack" style={{ gap: "0.35rem" }}>
              <label htmlFor="bulk-exclude-reason" className="small" style={{ fontWeight: 600 }}>
                Exclusion reason (required)
              </label>
              <div className="row" style={{ flexWrap: "wrap", gap: "0.35rem" }}>
                {["Stayover", "Maintenance", "Checked-in"].map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setBulkReason(preset);
                      setBulkModalError(null);
                    }}
                  >
                    {preset}
                  </button>
                ))}
              </div>
              <textarea
                id="bulk-exclude-reason"
                className="textarea"
                placeholder="e.g. Stayover"
                value={bulkReason}
                onChange={(e) => {
                  setBulkReason(e.target.value);
                  if (bulkModalError) setBulkModalError(null);
                }}
              />
            </div>
          </div>
        </ConfirmModal>
        );
      })()}

      {restoreTarget && (() => {
        const exSubs = restoreTarget.excluded_sub_rooms || [];
        if (exSubs.length === 0) {
          return (
            <ConfirmModal
              title={`Include Room ${restoreTarget.room_number}?`}
              body="Include this room back into today's inspection list?"
              confirmLabel="Include to inspect"
              onCancel={() => {
                setRestoreTarget(null);
                setRestoreSelected([]);
              }}
              onConfirm={() => {
                restoreMut.mutate({ rosterId: restoreTarget.id, body: { excluded: false } });
              }}
            />
          );
        }
        return (
          <ConfirmModal
            title={`Include rooms in ${restoreTarget.room_number}`}
            body="Select the room(s) you want to include back for inspection today."
            confirmLabel={
              restoreSelected.length > 0
                ? `Include ${restoreSelected.length} room(s)`
                : "Include selected"
            }
            onCancel={() => {
              setRestoreTarget(null);
              setRestoreSelected([]);
            }}
            onConfirm={() => {
              if (restoreSelected.length === 0) {
                setError("Select at least one room to include.");
                return;
              }
              const body =
                restoreSelected.length >= exSubs.length
                  ? { excluded: false }
                  : { restore_sub_rooms: restoreSelected };
              restoreMut.mutate({ rosterId: restoreTarget.id, body });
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
                    <label key={entry.sub_room} className="row small" style={{ cursor: "pointer" }}>
                      <input
                        type="checkbox"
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

      {excludeTarget && (() => {
        const availableSubs = getAvailableExcludeSubs(excludeTarget);
        const alreadyCount = (excludeTarget.excluded_sub_rooms || []).length;
        const isWholeFlat =
          availableSubs.length === 0 ||
          (alreadyCount === 0 && excludeSelectedSubs.length >= availableSubs.length);

        return (
          <ConfirmModal
            title={`Exclude Room ${excludeTarget.room_number}`}
            body={
              availableSubs.length > 0
                ? "Select one or more rooms to exclude today, or tap Select all to exclude the whole flat."
                : "Provide a clear reason for excluding this room today. It will be recorded in the daily report."
            }
            confirmLabel={
              isWholeFlat
                ? "Exclude room"
                : excludeSelectedSubs.length > 0
                  ? `Exclude ${excludeSelectedSubs.length} room(s)`
                  : "Exclude selected"
            }
            danger
            onCancel={() => {
              setExcludeTarget(null);
              setExcludeSelectedSubs([]);
              setExcludeReason("");
              setExcludeModalError(null);
            }}
            onConfirm={() => {
              if (availableSubs.length > 0 && excludeSelectedSubs.length === 0) {
                setExcludeModalError("Select at least one room to exclude.");
                return;
              }
              if (!excludeReason.trim()) {
                setExcludeModalError("Please provide a reason before excluding a room.");
                return;
              }
              setExcludeModalError(null);
              const reason = excludeReason.trim();
              if (isWholeFlat) {
                excludeMut.mutate({ excluded: true, exclusion_reason: reason });
              } else {
                excludeMut.mutate({ exclude_sub_rooms: excludeSelectedSubs, exclusion_reason: reason });
              }
            }}
          >
            <div className="stack" style={{ gap: "0.65rem" }}>
              <ErrorBanner message={excludeModalError} />
              {availableSubs.length > 0 && (
                <div className="subroom-picker-box">
                  <div className="subroom-picker-head">
                    <strong className="small">
                      Which part to exclude? ({excludeSelectedSubs.length}/{availableSubs.length} selected)
                    </strong>
                    <div className="row" style={{ gap: "0.35rem" }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setExcludeSelectedSubs(availableSubs);
                          setExcludeModalError(null);
                        }}
                      >
                        Select all
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={excludeSelectedSubs.length === 0}
                        onClick={() => setExcludeSelectedSubs([])}
                      >
                        Clear
                      </button>
                    </div>
                  </div>
                  <div className="subroom-picker-grid">
                    {availableSubs.map((sub) => {
                      const checked = excludeSelectedSubs.includes(sub);
                      return (
                        <label
                          key={sub}
                          className={`subroom-chip${checked ? " selected" : ""}`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => {
                              setExcludeModalError(null);
                              setExcludeSelectedSubs((curr) =>
                                checked ? curr.filter((s) => s !== sub) : [...curr, sub],
                              );
                            }}
                          />
                          <span>{sub}</span>
                        </label>
                      );
                    })}
                  </div>
                </div>
              )}
              <div className="field">
                <label htmlFor="sup-exclude-reason">Exclusion reason (required)</label>
                <div className="row" style={{ flexWrap: "wrap", gap: "0.35rem", marginBottom: "0.25rem" }}>
                  {["Stayover", "Maintenance", "Checked-in"].map((preset) => (
                    <button
                      key={preset}
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setExcludeReason(preset);
                        setExcludeModalError(null);
                      }}
                    >
                      {preset}
                    </button>
                  ))}
                </div>
                <textarea
                  id="sup-exclude-reason"
                  className="textarea"
                  placeholder="e.g. Stayover"
                  value={excludeReason}
                  onChange={(e) => {
                    setExcludeReason(e.target.value);
                    if (excludeModalError) setExcludeModalError(null);
                  }}
                />
              </div>
            </div>
          </ConfirmModal>
        );
      })()}

      {recheckTarget && (
        <ConfirmModal
          title={`Re-check Room ${recheckTarget.room_number}?`}
          body="This room is already inspected and Check-in ready. Are you sure you want to start another full inspection?"
          confirmLabel="Start re-check"
          onCancel={() => setRecheckTarget(null)}
          onConfirm={() => {
            const target = recheckTarget;
            setRecheckTarget(null);
            navigateToInspect(target);
          }}
        />
      )}

      {discardTarget && (
        <ConfirmModal
          title={`Discard draft for ${discardTarget.label}?`}
          body="Unsaved and draft answers/photos will be discarded. Submitted inspections are unaffected."
          confirmLabel="Discard draft"
          danger
          onCancel={() => setDiscardTarget(null)}
          onConfirm={() => discardDraftMut.mutate(discardTarget.id)}
        />
      )}
    </div>
  );
}

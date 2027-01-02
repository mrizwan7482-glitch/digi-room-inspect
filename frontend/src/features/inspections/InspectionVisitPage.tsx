import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, Camera, CheckCircle2, ChevronLeft, ChevronRight, Home, RotateCcw, Trash2, X } from "lucide-react";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import { imageFileToJpegBlob } from "../../lib/camera";
import { ConfirmModal, ErrorBanner, fmtDate, fmtLocalTime, fmtTimeOnly, LoadingState, StatusBadge } from "../../components/Ui";

interface ChecklistItem {
  item_key: string;
  group: string;
  area_index: number;
  label: string;
  optional: boolean;
  order: number;
}

interface PhotoItem {
  id: string;
  capture_id: string;
  view_code: string;
  area_label?: string | null;
  area_type?: string | null;
  display_label?: string | null;
  outcome_status?: "PASS" | "FAIL" | null;
  defect_note?: string | null;
  width: number;
  height: number;
  state: string;
  received_at: string;
  url: string | null;
  thumb_url: string | null;
}

interface RoomSnapshotInfo {
  number: string;
  floor: string;
  room_type_label: string;
  room_type_code: string;
  features: Record<string, unknown>;
}

interface InspectionDetail {
  id: string;
  reference: string;
  parent_id?: string | null;
  roster_id?: string;
  property_id: string;
  property_code: string;
  property_name: string;
  room_number: string;
  work_date: string;
  state: "DRAFT" | "SUBMITTED" | "DISCARDED";
  outcome: string | null;
  remarks: string | null;
  supervisor_name: string;
  started_at: string;
  submitted_at: string | null;
  version: number;
  room_snapshot: RoomSnapshotInfo;
  checklist_snapshot: {
    template_version: number;
    photo_policy: {
      min_photos: number;
      max_photos: number;
      requirements: { slot: string; label: string; accepted_views: string[] }[];
    };
    items: ChecklistItem[];
  };
  answers: { item_key: string; result: "PASS" | "FAIL" | "NA"; note: string | null }[];
  photos: PhotoItem[];
  annotations: { id: string; author_name: string; body: string; created_at: string }[];
  previous_findings: { item_key: string; group: string; label: string; note: string | null }[];
}

const VIEW_LABELS: Record<string, string> = {
  BEDROOM: "Room",
  BATHROOM: "Bathroom",
  LIVING: "Common hall",
  KITCHEN: "Kitchen",
  BALCONY: "Balcony",
  DEFECT: "Defect / issue",
  OVERVIEW: "General / overall",
};

function getSnapshotSubRooms(roomSnapshot: RoomSnapshotInfo | undefined): string[] {
  const features = roomSnapshot?.features || {};
  const rawSubs = features.sub_rooms;
  if (Array.isArray(rawSubs)) {
    const cleaned = rawSubs.map((s) => String(s || "").trim()).filter(Boolean);
    if (cleaned.length > 0) return cleaned;
  }
  const bedrooms = Number(features.bedrooms || 1);
  if (Number.isFinite(bedrooms) && bedrooms > 1) {
    return Array.from({ length: bedrooms }, (_, i) => `Room ${i + 1}`);
  }
  return [];
}

function formatPhotoCardLabel(
  roomSnapshot: RoomSnapshotInfo | undefined,
  photo: PhotoItem,
  fallbackGroup?: string,
): string {
  if (photo.display_label && !fallbackGroup) return photo.display_label;
  const roomNum = String(roomSnapshot?.number || "").trim();
  const areaText = (fallbackGroup || photo.area_label || VIEW_LABELS[photo.view_code] || photo.view_code).trim();
  if (roomNum && !areaText.toUpperCase().startsWith(roomNum.toUpperCase())) {
    return `${roomNum} · ${areaText}`;
  }
  return areaText;
}

function assignPhotoSequenceLabels(baseLabels: string[]): string[] {
  const counts = new Map<string, number>();
  for (const lbl of baseLabels) {
    const key = normalizeGroupName(lbl);
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const seen = new Map<string, number>();
  return baseLabels.map((lbl) => {
    const key = normalizeGroupName(lbl);
    if ((counts.get(key) || 0) <= 1) return lbl;
    const idx = seen.get(key) || 0;
    seen.set(key, idx + 1);
    const suffix = idx < 26 ? String.fromCharCode(97 + idx) : String(idx + 1);
    return `${lbl}-${suffix}`;
  });
}

function normalizeGroupName(name?: string | null): string {
  return String(name || "")
    .trim()
    .replace(/\s+/g, " ")
    .toLowerCase();
}

function resolveClientPhotoOutcome(
  inspection: InspectionDetail,
  photo: PhotoItem,
): { status: "PASS" | "FAIL" | null; defectNote: string | null } {
  if (photo.outcome_status === "PASS" || photo.outcome_status === "FAIL") {
    return { status: photo.outcome_status, defectNote: photo.defect_note || null };
  }
  const ansMap = new Map(inspection.answers.map((a) => [a.item_key, a]));
  const items = inspection.checklist_snapshot.items || [];
  const cleanArea = normalizeGroupName(photo.area_label);
  let matching = cleanArea
    ? items.filter((it) => normalizeGroupName(it.group) === cleanArea)
    : [];
  if (matching.length === 0) {
    matching = items.filter(
      (it) =>
        getAreaView(it.group) === photo.view_code ||
        (photo.view_code === "BALCONY" && it.group.trim().toLowerCase() === "balcony"),
    );
  }
  for (const it of matching) {
    const a = ansMap.get(it.item_key);
    if (a?.result === "FAIL") {
      return { status: "FAIL", defectNote: a.note || null };
    }
  }
  if (photo.view_code === "DEFECT") return { status: "FAIL", defectNote: null };
  if (matching.some((it) => ansMap.get(it.item_key)?.result === "PASS")) {
    return { status: "PASS", defectNote: null };
  }
  return { status: null, defectNote: null };
}

interface LightboxSlide {
  id: string;
  url: string;
  label: string;
  status: "PASS" | "FAIL" | null;
  defectNote?: string | null;
  receivedAt: string;
}

function PhotoLightbox({
  photos,
  index,
  onChangeIndex,
  onClose,
}: {
  photos: LightboxSlide[];
  index: number;
  onChangeIndex: (next: number) => void;
  onClose: () => void;
}) {
  const total = photos.length;
  const safeIndex = ((index % total) + total) % total;
  const active = photos[safeIndex];
  const touchStartRef = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prevOverflow;
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      } else if (e.key === "ArrowLeft" && total > 1) {
        onChangeIndex((safeIndex - 1 + total) % total);
      } else if (e.key === "ArrowRight" && total > 1) {
        onChangeIndex((safeIndex + 1) % total);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [safeIndex, total, onChangeIndex, onClose]);

  if (!active) return null;

  return (
    <div
      className="lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Evidence photo viewer"
      onClick={onClose}
    >
      <div className="lightbox-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="lightbox-header">
          <div className="lightbox-meta">
            <div className="row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
              <span className="photo-type-badge">{active.label}</span>
              {active.status && <StatusBadge status={active.status} />}
            </div>
            <div className="lightbox-title-block">
              <span className="small muted">{fmtLocalTime(active.receivedAt)}</span>
            </div>
            {active.status === "FAIL" && active.defectNote && (
              <div className="lightbox-defect-note">
                Note: {active.defectNote}
              </div>
            )}
          </div>
          <button
            type="button"
            className="btn btn-sm lightbox-close-btn"
            aria-label="Close photo viewer"
            onClick={onClose}
          >
            <X size={16} /> Close
          </button>
        </div>
        <div
          className="lightbox-stage"
          onTouchStart={(e) => {
            const t = e.touches[0];
            if (t) touchStartRef.current = { x: t.clientX, y: t.clientY };
          }}
          onTouchEnd={(e) => {
            const start = touchStartRef.current;
            touchStartRef.current = null;
            const t = e.changedTouches[0];
            if (!start || !t || total <= 1) return;
            const dx = t.clientX - start.x;
            const dy = t.clientY - start.y;
            if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy)) {
              onChangeIndex(dx < 0 ? (safeIndex + 1) % total : (safeIndex - 1 + total) % total);
            }
          }}
        >
          <img src={active.url} alt={active.label} />
        </div>
        <div className="lightbox-footer">
          <button
            type="button"
            className="btn lightbox-nav-btn"
            disabled={total <= 1}
            aria-label="Previous photo"
            onClick={() => onChangeIndex((safeIndex - 1 + total) % total)}
          >
            <ChevronLeft size={18} /> Previous
          </button>
          <span className="small muted lightbox-counter">
            {safeIndex + 1} / {total}
          </span>
          <button
            type="button"
            className="btn lightbox-nav-btn"
            disabled={total <= 1}
            aria-label="Next photo"
            onClick={() => onChangeIndex((safeIndex + 1) % total)}
          >
            Next <ChevronRight size={18} />
          </button>
        </div>
      </div>
    </div>
  );
}

function getAreaView(groupName: string): string | null {
  if (groupName.startsWith("Room")) return "BEDROOM";
  if (groupName.startsWith("Bathroom")) return "BATHROOM";
  if (groupName === "Common hall") return "LIVING";
  if (groupName === "Kitchen") return "KITCHEN";
  return null;
}

function getItemInlinePhotos(
  photos: PhotoItem[],
  itemPhotoMap: Record<string, string[]>,
  allMappedIds: Set<string>,
  knownGroupNames: Set<string>,
  groupName: string,
  itemKey: string,
  idx: number,
  isFirstLegacyGroupForView: boolean,
  areaView: string | null,
): PhotoItem[] {
  const mappedIds = itemPhotoMap[itemKey] || [];
  const normGroup = normalizeGroupName(groupName);
  return photos.filter((p) => {
    const normArea = normalizeGroupName(p.area_label);
    const hasKnownArea = Boolean(normArea) && knownGroupNames.has(normArea);
    if (mappedIds.includes(p.id)) {
      // Never render a photo belonging to another named checklist group here, even if storage state was stale.
      return !hasKnownArea || normArea === normGroup;
    }
    if (allMappedIds.has(p.id)) {
      return false;
    }
    if (idx !== 0) {
      return false;
    }
    if (normArea) {
      return normArea === normGroup;
    }
    return Boolean(isFirstLegacyGroupForView && areaView && p.view_code === areaView);
  });
}

function resolveDraftPhotoLink(
  photo: PhotoItem,
  items: ChecklistItem[],
  groups: [string, ChecklistItem[]][],
  itemPhotoMap: Record<string, string[]>,
  answers: Record<string, { result: "PASS" | "FAIL" | "NA"; note: string }>,
  firstGroupByView: Record<string, string>,
): ChecklistItem | undefined {
  const normArea = normalizeGroupName(photo.area_label);
  const matchingGroup = normArea
    ? groups.find(([g]) => normalizeGroupName(g) === normArea)
    : undefined;
  const linkedEntry = Object.entries(itemPhotoMap).find(([, ids]) => ids.includes(photo.id));
  if (linkedEntry) {
    const exact = items.find((it) => it.item_key === linkedEntry[0]);
    if (exact && (!matchingGroup || normalizeGroupName(exact.group) === normArea)) {
      return exact;
    }
  }
  if (matchingGroup) {
    const groupItems = matchingGroup[1];
    return groupItems.find((it) => answers[it.item_key]?.result === "FAIL") || groupItems[0];
  }
  if (normArea) {
    return undefined;
  }
  const legacyGroupName = firstGroupByView[photo.view_code];
  const legacyGroup = legacyGroupName ? groups.find(([g]) => g === legacyGroupName) : undefined;
  if (!legacyGroup) return undefined;
  return legacyGroup[1].find((it) => answers[it.item_key]?.result === "FAIL") || legacyGroup[1][0];
}

export function InspectionVisitPage() {
  const { inspectionId = "", propertyId = "", rosterId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const isPreview = !inspectionId && Boolean(propertyId && rosterId);
  const [justSubmittedId, setJustSubmittedId] = useState<string | null>(null);

  const { data, isLoading, error: loadErr } = useQuery({
    queryKey: isPreview ? ["inspection-preview", propertyId, rosterId] : ["inspection", inspectionId],
    enabled: Boolean(inspectionId || isPreview),
    gcTime: isPreview ? 0 : 5 * 60 * 1000,
    refetchOnMount: "always",
    queryFn: () =>
      isPreview
        ? apiFetch<{ inspection: InspectionDetail }>(`/properties/${propertyId}/roster/${rosterId}/preview`)
        : apiFetch<{ inspection: InspectionDetail }>(`/inspections/${inspectionId}`),
  });

  if (isLoading) return <LoadingState label="Loading inspection..." />;
  if (loadErr) return <ErrorBanner message={(loadErr as Error).message} />;
  if (!data) return null;

  if (data.inspection.state !== "DRAFT") {
    const navState = location.state as { justSubmitted?: boolean } | null;
    const justSubmitted = Boolean(navState?.justSubmitted || justSubmittedId === data.inspection.id);
    return <InspectionDetailView inspection={data.inspection} adminView={false} justSubmitted={justSubmitted} />;
  }

  return (
    <DraftEditor
      key={`${data.inspection.id}:${data.inspection.parent_id || "root"}`}
      initial={data.inspection}
      onSubmitted={(submittedId) => {
        setJustSubmittedId(submittedId);
        window.scrollTo({ top: 0, behavior: "smooth" });
        qc.invalidateQueries({ queryKey: ["roster", data.inspection.property_id] });
        qc.invalidateQueries({ queryKey: ["my-properties"] });
        qc.invalidateQueries({ queryKey: ["inspection", submittedId] });
        qc.removeQueries({ queryKey: ["inspection-preview"] });
        if (isPreview) {
          navigate(`/app/inspections/${submittedId}`, { replace: true, state: { justSubmitted: true } });
        }
      }}
      onDiscarded={() => {
        qc.invalidateQueries({ queryKey: ["roster", data.inspection.property_id] });
        qc.invalidateQueries({ queryKey: ["my-properties"] });
        qc.removeQueries({ queryKey: ["inspection-preview"] });
        navigate(`/app/properties/${data.inspection.property_id}`);
      }}
    />
  );
}

export function InspectionDetailPage({ adminView = false }: { adminView?: boolean }) {
  const { inspectionId = "" } = useParams();
  const { data, isLoading, error } = useQuery({
    queryKey: ["inspection", inspectionId],
    queryFn: () => apiFetch<{ inspection: InspectionDetail }>(`/inspections/${inspectionId}`),
  });
  if (isLoading) return <LoadingState label="Loading visit..." />;
  if (error) return <ErrorBanner message={(error as Error).message} />;
  if (!data) return null;
  return <InspectionDetailView inspection={data.inspection} adminView={adminView} />;
}

function InspectionDetailView({
  inspection,
  adminView,
  justSubmitted = false,
}: {
  inspection: InspectionDetail;
  adminView: boolean;
  justSubmitted?: boolean;
}) {
  const ansMap = new Map(inspection.answers.map((a) => [a.item_key, a]));
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const { data: myProps } = useQuery({
    queryKey: ["my-properties"],
    enabled: !adminView,
    queryFn: () => apiFetch<{ items: { id: string }[] }>("/properties"),
  });
  const hasMultipleProperties = (myProps?.items?.length ?? 0) > 1;
  const subRooms = getSnapshotSubRooms(inspection.room_snapshot);
  const photoBadgeLabels = assignPhotoSequenceLabels(
    inspection.photos.map((p) => formatPhotoCardLabel(inspection.room_snapshot, p)),
  );
  const labelByPhotoId = new Map(inspection.photos.map((p, i) => [p.id, photoBadgeLabels[i]]));
  const viewablePhotos: LightboxSlide[] = inspection.photos
    .filter((p) => p.state !== "EXPIRED" && Boolean(p.thumb_url) && Boolean(p.url))
    .map((p) => {
      const { status, defectNote } = resolveClientPhotoOutcome(inspection, p);
      return {
        id: p.id,
        url: p.url!,
        label: labelByPhotoId.get(p.id) || formatPhotoCardLabel(inspection.room_snapshot, p),
        status,
        defectNote,
        receivedAt: p.received_at,
      };
    });

  useEffect(() => {
    if (justSubmitted) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }, [justSubmitted]);

  return (
    <div className="stack" style={!adminView ? { paddingBottom: "4.75rem" } : undefined}>
      <div className="row-between" style={{ alignItems: "flex-start" }}>
        <div style={{ minWidth: 0, flex: "1 1 200px", overflowWrap: "anywhere" }}>
          <h1 style={{ margin: 0, fontSize: "1.3rem" }}>
            {inspection.property_name} · Room {inspection.room_snapshot.number}
            {subRooms.length > 0 ? ` (Rooms: ${subRooms.join(", ")})` : ""}
          </h1>
          <div className="small muted">
            Ref {inspection.reference} · {inspection.room_snapshot.room_type_label} · {inspection.supervisor_name} · {fmtLocalTime(inspection.submitted_at)}
          </div>
        </div>
        <StatusBadge status={inspection.outcome || inspection.state} />
      </div>

      {inspection.state === "SUBMITTED" && (
        <div className="banner banner-ok row" role="status">
          <CheckCircle2 size={18} />
          <span>
            {justSubmitted
              ? `Inspection submitted successfully! Saved as read-only record for Room ${inspection.room_snapshot.number} (${fmtDate(inspection.work_date)}).`
              : `Submitted record (read-only). Work date: ${fmtDate(inspection.work_date)}.`}
          </span>
        </div>
      )}

      {adminView && (
        <div className="row detail-nav-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
          <Link
            to={`/admin/roster?property_id=${inspection.property_id}&date=${inspection.work_date}`}
            className="btn btn-primary btn-sm"
          >
            <ArrowLeft size={15} /> Back to inspections
          </Link>
          <Link to="/admin" className="btn btn-sm">
            <Home size={15} /> Home
          </Link>
        </div>
      )}

      {inspection.remarks && (
        <div className="card">
          <strong>Remarks</strong>
          <p style={{ margin: "0.3rem 0 0", whiteSpace: "pre-wrap" }}>{inspection.remarks}</p>
        </div>
      )}

      <div className="card stack">
        <strong>Evidence photos ({inspection.photos.length})</strong>
        <div className="photo-grid">
          {inspection.photos.map((p) => {
            const label = labelByPhotoId.get(p.id) || formatPhotoCardLabel(inspection.room_snapshot, p);
            const { status: photoStatus, defectNote } = resolveClientPhotoOutcome(inspection, p);
            const statusClass =
              photoStatus === "PASS" ? " photo-pass" : photoStatus === "FAIL" ? " photo-fail" : "";
            const viewIdx = viewablePhotos.findIndex((vp) => vp.id === p.id);
            return (
              <div key={p.id} className={`photo-card${statusClass}`}>
                <div className="photo-card-top">
                  <span className="photo-type-badge">{label}</span>
                  {photoStatus && <StatusBadge status={photoStatus} />}
                </div>
                {p.state === "EXPIRED" || !p.thumb_url || !p.url || viewIdx < 0 ? (
                  <div
                    className="muted small"
                    style={{
                      height: 120,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      textAlign: "center",
                      padding: "0.5rem",
                      background: "var(--surface-muted)",
                    }}
                  >
                    Archived in PDF
                    <br />
                    (raw photo expired)
                  </div>
                ) : (
                  <button
                    type="button"
                    className="photo-thumb-btn"
                    aria-label={`View ${label}`}
                    onClick={() => setLightboxIndex(viewIdx)}
                  >
                    <img src={p.thumb_url} alt={label} />
                  </button>
                )}
                <div className="photo-card-body">
                  <span className="muted">{fmtLocalTime(p.received_at)}</span>
                  {photoStatus === "FAIL" && defectNote && (
                    <span className="photo-defect-note">Note: {defectNote}</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {lightboxIndex !== null && viewablePhotos.length > 0 && (
        <PhotoLightbox
          photos={viewablePhotos}
          index={lightboxIndex}
          onChangeIndex={setLightboxIndex}
          onClose={() => setLightboxIndex(null)}
        />
      )}

      <div className="card stack">
        <strong>Checklist results</strong>
        {inspection.checklist_snapshot.items.map((it) => {
          const a = ansMap.get(it.item_key);
          return (
            <div key={it.item_key} className={`check-item ${(a?.result || "").toLowerCase()}`}>
              <div className="row-between">
                <div>
                  <div className="small muted">{it.group}</div>
                  <div>{it.label}</div>
                </div>
                <StatusBadge status={a?.result || "—"} />
              </div>
              {a?.note && <div className="small"><strong>Note:</strong> {a.note}</div>}
            </div>
          );
        })}
      </div>

      {!adminView && (
        <div className="bottom-bar">
          <div className="bottom-bar-inner" style={{ alignItems: "center" }}>
            {hasMultipleProperties && (
              <Link to="/app" className="btn" style={{ minHeight: 48 }}>
                <Home size={17} /> Home
              </Link>
            )}
            <Link
              to={`/app/properties/${inspection.property_id}`}
              className="btn btn-primary btn-lg"
              style={{ flex: 1 }}
            >
              {justSubmitted ? (
                <>Inspect next room <ArrowRight size={17} /></>
              ) : (
                <><ArrowLeft size={17} /> Back to rooms</>
              )}
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}

function DraftEditor({
  initial,
  onSubmitted,
  onDiscarded,
}: {
  initial: InspectionDetail;
  onSubmitted: (submittedId: string) => void;
  onDiscarded: () => void;
}) {
  const qc = useQueryClient();
  const draftIdRef = useRef<string | null>(initial.id === "new" ? null : initial.id);
  const createDraftPromiseRef = useRef<Promise<string> | null>(null);
  const versionRef = useRef(initial.version);
  const [answers, setAnswers] = useState<Record<string, { result: "PASS" | "FAIL" | "NA"; note: string }>>(() => {
    const map: Record<string, { result: "PASS" | "FAIL" | "NA"; note: string }> = {};
    for (const a of initial.answers) {
      map[a.item_key] = { result: a.result, note: a.note || "" };
    }
    return map;
  });
  const [remarks, setRemarks] = useState(initial.remarks || "");
  const lastSavedRemarksRef = useRef((initial.remarks || "").trim());
  const lastSavedNotesRef = useRef<Record<string, string>>(
    Object.fromEntries(initial.answers.map((a) => [a.item_key, (a.note || "").trim()])),
  );
  const [photos, setPhotos] = useState<PhotoItem[]>(initial.photos);
  const [saveStatus, setSaveStatus] = useState<string>("Not yet saved");
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [confirmSubmit, setConfirmSubmit] = useState(false);
  const [removePhotoTarget, setRemovePhotoTarget] = useState<PhotoItem | null>(null);
  const [resetTarget, setResetTarget] = useState<
    null | { scope: "ALL" } | { scope: "ITEM"; itemKey: string; label: string }
  >(null);
  const [submitting, setSubmitting] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const submitKeyRef = useRef<string | null>(null);

  // Native camera capture state (auto-uploads with checklist area label)
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const pendingViewRef = useRef("OVERVIEW");
  const pendingItemKeyRef = useRef<string | null>(null);
  const pendingAreaLabelRef = useRef<string | null>(null);
  const replacePhotoIdRef = useRef<string | null>(null);
  const [draftLightboxIndex, setDraftLightboxIndex] = useState<number | null>(null);
  const [activeDraftId, setActiveDraftId] = useState<string | null>(initial.id === "new" ? null : initial.id);
  const storageKey = activeDraftId ? `dri:item-photos:${activeDraftId}` : null;
  const [itemPhotoMap, setItemPhotoMap] = useState<Record<string, string[]>>(() => {
    if (initial.id === "new") {
      try {
        localStorage.removeItem("dri:item-photos:new");
      } catch {
        // ignore storage errors
      }
      return {};
    }
    try {
      const raw = localStorage.getItem(`dri:item-photos:${initial.id}`);
      if (!raw) return {};
      const parsed = JSON.parse(raw) as Record<string, string[]>;
      const validIds = new Set(initial.photos.map((p) => p.id));
      const cleaned: Record<string, string[]> = {};
      for (const [k, ids] of Object.entries(parsed)) {
        if (!Array.isArray(ids)) continue;
        const kept = ids.filter((id) => validIds.has(id));
        if (kept.length > 0) cleaned[k] = kept;
      }
      return cleaned;
    } catch {
      return {};
    }
  });
  useEffect(() => {
    if (!storageKey) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify(itemPhotoMap));
    } catch {
      // ignore storage quota errors
    }
  }, [storageKey, itemPhotoMap]);
  const [uploading, setUploading] = useState(false);

  const items = initial.checklist_snapshot.items;
  const groups = useMemo(() => {
    const map = new Map<string, ChecklistItem[]>();
    for (const it of items) {
      const list = map.get(it.group) || [];
      list.push(it);
      map.set(it.group, list);
    }
    return Array.from(map.entries());
  }, [items]);

  const knownGroupNames = useMemo(
    () => new Set(groups.map(([g]) => normalizeGroupName(g))),
    [groups],
  );

  const allMappedPhotoIds = useMemo(() => {
    const set = new Set<string>();
    for (const ids of Object.values(itemPhotoMap)) {
      for (const id of ids) set.add(id);
    }
    return set;
  }, [itemPhotoMap]);

  const firstGroupByView = useMemo(() => {
    const map: Record<string, string> = {};
    for (const [groupName] of groups) {
      const areaView = getAreaView(groupName);
      if (areaView && !map[areaView]) {
        map[areaView] = groupName;
      }
    }
    return map;
  }, [groups]);

  const activePhotoRequirements = useMemo(() => {
    const reqs = initial.checklist_snapshot.photo_policy.requirements;
    const views = new Set<string>();
    for (const [groupName] of groups) {
      const areaView = getAreaView(groupName);
      if (areaView) views.add(areaView);
    }
    return reqs.filter((req) => req.accepted_views.some((v) => views.has(v)));
  }, [initial.checklist_snapshot.photo_policy.requirements, groups]);

  const ensureDraftId = useCallback(async (): Promise<string> => {
    if (draftIdRef.current) return draftIdRef.current;
    if (createDraftPromiseRef.current) return createDraftPromiseRef.current;
    createDraftPromiseRef.current = (async () => {
      const res = await apiJson<{ inspection: { id: string; version: number } }>(
        `/properties/${initial.property_id}/inspections`,
        "POST",
        {
          roster_id: initial.roster_id,
          parent_id: initial.parent_id || null,
        },
      );
      draftIdRef.current = res.inspection.id;
      versionRef.current = res.inspection.version;
      setActiveDraftId(res.inspection.id);
      qc.invalidateQueries({ queryKey: ["roster", initial.property_id] });
      qc.invalidateQueries({ queryKey: ["my-properties"] });
      window.history.replaceState(null, "", `/app/inspections/${res.inspection.id}`);
      return res.inspection.id;
    })();
    try {
      return await createDraftPromiseRef.current;
    } finally {
      createDraftPromiseRef.current = null;
    }
  }, [initial.parent_id, initial.property_id, initial.roster_id, qc]);

  // Serialized save queue
  const saveQueueRef = useRef(Promise.resolve());
  const discardIfEmptyInQueue = useCallback(() => {
    setSaveStatus("Saving...");
    saveQueueRef.current = saveQueueRef.current.then(async () => {
      const activeId = draftIdRef.current;
      if (!activeId) {
        setSaveStatus("Not yet saved");
        return;
      }
      try {
        await apiJson(`/inspections/${activeId}/discard`, "POST", { reason: "Cleared empty draft" });
        draftIdRef.current = null;
        versionRef.current = 0;
        setActiveDraftId(null);
        lastSavedRemarksRef.current = "";
        lastSavedNotesRef.current = {};
        setSaveStatus("Not yet saved");
        setError(null);
        try { localStorage.removeItem(`dri:item-photos:${activeId}`); } catch { /* ignore */ }
        qc.invalidateQueries({ queryKey: ["roster", initial.property_id] });
        qc.invalidateQueries({ queryKey: ["my-properties"] });
        if (initial.roster_id) {
          window.history.replaceState(null, "", `/app/properties/${initial.property_id}/inspect/${initial.roster_id}`);
        }
      } catch (err) {
        setSaveStatus("Save failed — retry");
        setError(err instanceof ApiError ? err.message : "Could not clear empty draft.");
      }
    });
  }, [initial.property_id, initial.roster_id, qc]);

  const enqueueSave = useCallback(
    (changedAnswers: { item_key: string; result: "PASS" | "FAIL" | "NA" | null; note: string | null }[], nextRemarks?: string) => {
      const hasMeaningfulPayload =
        changedAnswers.some((a) => a.result !== null) ||
        Boolean((nextRemarks || "").trim());
      if (!draftIdRef.current && !hasMeaningfulPayload) {
        return;
      }
      setSaveStatus("Saving...");
      saveQueueRef.current = saveQueueRef.current.then(async () => {
        try {
          const activeId = await ensureDraftId();
          const res = await apiJson<{ version: number; saved_at: string }>(
            `/inspections/${activeId}`,
            "PATCH",
            {
              version: versionRef.current,
              answers: changedAnswers,
              remarks: nextRemarks,
            },
          );
          versionRef.current = res.version;
          const t = fmtTimeOnly(res.saved_at);
          setSaveStatus(`Saved at ${t}`);
          setError(null);
        } catch (err) {
          setSaveStatus("Save failed — retry");
          setError(err instanceof ApiError ? err.message : "Could not save draft.");
        }
      });
    },
    [ensureDraftId],
  );

  const noteTimerRef = useRef<Record<string, number>>({});

  const setItemResult = (key: string, result: "PASS" | "FAIL") => {
    window.clearTimeout(noteTimerRef.current[key]);
    const prev = answers[key];
    if (prev?.result === result) {
      const nextAnswers = { ...answers };
      delete nextAnswers[key];
      delete lastSavedNotesRef.current[key];
      setAnswers(nextAnswers);
      setFieldErrors((curr) => {
        const next = { ...curr };
        delete next[key];
        return next;
      });
      const hasContent =
        Object.keys(nextAnswers).length > 0 || photos.length > 0 || remarks.trim().length > 0;
      if (!hasContent) {
        discardIfEmptyInQueue();
      } else {
        enqueueSave([{ item_key: key, result: null, note: null }]);
      }
      return;
    }
    const nextNote = result === "PASS" ? "" : (prev?.note || "");
    const trimmedNote = nextNote.trim();
    lastSavedNotesRef.current[key] = trimmedNote;
    setAnswers((curr) => ({ ...curr, [key]: { result, note: nextNote } }));
    setFieldErrors((curr) => {
      if (!curr[key]) return curr;
      const next = { ...curr };
      delete next[key];
      return next;
    });
    enqueueSave([{ item_key: key, result, note: trimmedNote || null }]);
  };

  const setItemNote = (key: string, note: string) => {
    const curr = answers[key];
    if (!curr) return;
    setAnswers((prev) => ({ ...prev, [key]: { ...curr, note } }));
    if (note.trim()) {
      setFieldErrors((prev) => {
        if (!prev[key]) return prev;
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
    window.clearTimeout(noteTimerRef.current[key]);
    noteTimerRef.current[key] = window.setTimeout(() => {
      const trimmed = note.trim();
      if (trimmed === (lastSavedNotesRef.current[key] || "")) return;
      lastSavedNotesRef.current[key] = trimmed;
      enqueueSave([{ item_key: key, result: curr.result, note: trimmed || null }]);
    }, 450);
  };

  const openCamera = (
    preferredView = "OVERVIEW",
    photoIdToReplace: string | null = null,
    itemKey: string | null = null,
    areaLabel: string | null = null,
  ) => {
    setCameraError(null);
    pendingViewRef.current = preferredView;
    pendingItemKeyRef.current = itemKey;
    pendingAreaLabelRef.current =
      areaLabel ||
      items.find((it) => it.item_key === itemKey)?.group ||
      VIEW_LABELS[preferredView] ||
      preferredView;
    replacePhotoIdRef.current = photoIdToReplace;
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
      fileInputRef.current.click();
    }
  };

  const removePhotoFromMap = useCallback((photoId: string) => {
    setItemPhotoMap((curr) => {
      let changed = false;
      const next: Record<string, string[]> = {};
      for (const [k, ids] of Object.entries(curr)) {
        const filtered = ids.filter((id) => id !== photoId);
        if (filtered.length !== ids.length) changed = true;
        if (filtered.length > 0) next[k] = filtered;
      }
      return changed ? next : curr;
    });
  }, []);

  const onPhotoSelected = async (file: File | null) => {
    if (!file) {
      replacePhotoIdRef.current = null;
      pendingItemKeyRef.current = null;
      pendingAreaLabelRef.current = null;
      return;
    }
    setCameraError(null);
    setUploading(true);
    setError(null);
    setSaveStatus("Uploading photo...");
    try {
      const { blob } = await imageFileToJpegBlob(file, 1600, 0.82);
      const captureId = crypto.randomUUID();
      const chosenView = pendingViewRef.current || "OVERVIEW";
      const chosenItemKey = pendingItemKeyRef.current;
      const chosenAreaLabel = pendingAreaLabelRef.current;
      const toReplace = replacePhotoIdRef.current;

      await saveQueueRef.current;
      const activeId = await ensureDraftId();
      if (toReplace) {
        const delRes = await apiFetch<{ version: number }>(
          `/inspections/${activeId}/photos/${toReplace}?version=${versionRef.current}`,
          { method: "DELETE" },
        );
        versionRef.current = delRes.version;
        setPhotos((curr) => curr.filter((p) => p.id !== toReplace));
        removePhotoFromMap(toReplace);
      }
      const fd = new FormData();
      fd.append("file", blob, "capture.jpg");
      fd.append("capture_id", captureId);
      fd.append("view_code", chosenView);
      if (chosenAreaLabel) fd.append("area_label", chosenAreaLabel);
      fd.append("version", String(versionRef.current));
      const res = await apiFetch<{ version: number; photo: PhotoItem }>(
        `/inspections/${activeId}/photos`,
        { method: "POST", body: fd },
      );
      versionRef.current = res.version;
      setPhotos((curr) => [...curr, res.photo]);
      if (chosenItemKey) {
        setItemPhotoMap((curr) => ({
          ...curr,
          [chosenItemKey]: [...(curr[chosenItemKey] || []), res.photo.id],
        }));
        setFieldErrors((curr) => {
          if (!curr[chosenItemKey]) return curr;
          const next = { ...curr };
          delete next[chosenItemKey];
          return next;
        });
      } else {
        setFieldErrors((curr) => {
          const next = { ...curr };
          let changed = false;
          for (const it of items) {
            if (getAreaView(it.group) === chosenView && next[it.item_key]) {
              delete next[it.item_key];
              changed = true;
            }
          }
          return changed ? next : curr;
        });
      }
      replacePhotoIdRef.current = null;
      pendingItemKeyRef.current = null;
      pendingAreaLabelRef.current = null;
      setSaveStatus(`Photo saved (${photos.length + (toReplace ? 0 : 1)})`);
    } catch (err) {
      replacePhotoIdRef.current = null;
      pendingItemKeyRef.current = null;
      pendingAreaLabelRef.current = null;
      setSaveStatus("Photo upload failed");
      setCameraError(err instanceof ApiError ? err.message : (err as Error).message || "Photo upload failed. Retry without losing checks.");
    } finally {
      setUploading(false);
    }
  };

  const deletePhoto = async (photoId: string) => {
    await saveQueueRef.current;
    const activeId = draftIdRef.current;
    if (!activeId) return;
    try {
      const res = await apiFetch<{ version: number }>(
        `/inspections/${activeId}/photos/${photoId}?version=${versionRef.current}`,
        { method: "DELETE" },
      );
      versionRef.current = res.version;
      const remainingPhotos = photos.filter((p) => p.id !== photoId);
      setPhotos(remainingPhotos);
      removePhotoFromMap(photoId);
      if (Object.keys(answers).length === 0 && remainingPhotos.length === 0 && !remarks.trim()) {
        discardIfEmptyInQueue();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not remove photo.");
    }
  };

  const answeredCount = items.filter((it) => answers[it.item_key]).length;
  const failedItems = items.filter((it) => answers[it.item_key]?.result === "FAIL");
  const computedOutcome: "APPROVED" | "REQUIRES_CORRECTION" =
    failedItems.length > 0 ? "REQUIRES_CORRECTION" : "APPROVED";

  const handleSubmit = async () => {
    setError(null);
    setFieldErrors({});

    const localErrors: Record<string, string> = {};
    let unansweredCount = 0;
    let missingNoteCount = 0;
    let missingPhotoCount = 0;
    let firstInvalidKey: string | null = null;
    for (const it of items) {
      const a = answers[it.item_key];
      if (!a) {
        localErrors[it.item_key] = "Please select Pass or Fail";
        unansweredCount += 1;
        if (!firstInvalidKey) firstInvalidKey = it.item_key;
      } else if (a.result === "FAIL" && !a.note.trim()) {
        localErrors[it.item_key] = "Add an actionable failure note";
        missingNoteCount += 1;
        if (!firstInvalidKey) firstInvalidKey = it.item_key;
      }
    }

    for (const [groupName, groupItems] of groups) {
      const areaView = getAreaView(groupName);
      const isFirstGroupForView = areaView ? firstGroupByView[areaView] === groupName : false;
      const firstItem = groupItems[0];
      if (!firstItem || !areaView) continue;
      const inlinePhotos = getItemInlinePhotos(
        photos,
        itemPhotoMap,
        allMappedPhotoIds,
        knownGroupNames,
        groupName,
        firstItem.item_key,
        0,
        isFirstGroupForView,
        areaView,
      );
      if (inlinePhotos.length === 0) {
        missingPhotoCount += 1;
        if (!localErrors[firstItem.item_key]) {
          localErrors[firstItem.item_key] = "Upload required photo for this area";
        }
        if (!firstInvalidKey) firstInvalidKey = firstItem.item_key;
      }
    }

    const missingPolicyReqs = activePhotoRequirements.filter(
      (req) => !photos.some((p) => req.accepted_views.includes(p.view_code)),
    );
    if (missingPolicyReqs.length > 0 && missingPhotoCount === 0) {
      localErrors.photos = missingPolicyReqs.map((req) => `${req.label} photo required`).join("; ");
      missingPhotoCount += missingPolicyReqs.length;
    }

    if (Object.keys(localErrors).length > 0) {
      setFieldErrors(localErrors);
      setError(
        unansweredCount > 0
          ? `Please select Pass or Fail for all ${unansweredCount} remaining check(s) before submitting.`
          : missingNoteCount > 0
            ? "Please add a failure note for every failed check before submitting."
            : `Please upload the required area photo(s) (${missingPhotoCount} remaining) before submitting.`,
      );
      if (firstInvalidKey) {
        document
          .getElementById(`check-item-${firstInvalidKey}`)
          ?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      return;
    }

    setConfirmSubmit(true);
  };

  const executeSubmit = async () => {
    setConfirmSubmit(false);
    setSubmitting(true);
    await saveQueueRef.current;
    if (!submitKeyRef.current) {
      submitKeyRef.current = crypto.randomUUID();
    }
    try {
      const activeId = await ensureDraftId();
      await apiJson(
        `/inspections/${activeId}/submit`,
        "POST",
        { version: versionRef.current, outcome: computedOutcome },
        { "Idempotency-Key": submitKeyRef.current },
      );
      if (storageKey) {
        try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
      }
      onSubmitted(activeId);
    } catch (err) {
      submitKeyRef.current = null;
      if (err instanceof ApiError) {
        setError(err.message);
        const errs = err.fields || {};
        setFieldErrors(errs);
        const firstKey = Object.keys(errs).find((k) => k !== "photos");
        if (firstKey) {
          document
            .getElementById(`check-item-${firstKey}`)
            ?.scrollIntoView({ behavior: "smooth", block: "center" });
        } else {
          window.scrollTo({ top: 0, behavior: "smooth" });
        }
      } else {
        setError("Submission failed. Check your connection and retry.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleDiscard = async () => {
    if (discarding) return;
    setConfirmDiscard(false);
    setDiscarding(true);
    setError(null);
    Object.values(noteTimerRef.current).forEach((t) => window.clearTimeout(t));
    await saveQueueRef.current;
    const activeId = draftIdRef.current;
    if (!activeId) {
      if (storageKey) {
        try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
      }
      setDiscarding(false);
      onDiscarded();
      return;
    }
    try {
      await apiJson(`/inspections/${activeId}/discard`, "POST", { reason: "Discarded by supervisor" });
      draftIdRef.current = null;
      qc.removeQueries({ queryKey: ["inspection", activeId] });
      try { localStorage.removeItem(`dri:item-photos:${activeId}`); } catch { /* ignore */ }
      onDiscarded();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not discard draft.");
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally {
      setDiscarding(false);
    }
  };

  const handleConfirmReset = () => {
    if (!resetTarget) return;
    if (resetTarget.scope === "ALL") {
      Object.values(noteTimerRef.current).forEach((t) => window.clearTimeout(t));
      const toClear = items
        .filter((it) => answers[it.item_key])
        .map((it) => ({ item_key: it.item_key, result: null, note: null }));
      setAnswers({});
      setRemarks("");
      setFieldErrors({});
      lastSavedRemarksRef.current = "";
      lastSavedNotesRef.current = {};
      if (photos.length === 0) {
        discardIfEmptyInQueue();
      } else {
        enqueueSave(toClear, "");
      }
    } else {
      const { itemKey } = resetTarget;
      window.clearTimeout(noteTimerRef.current[itemKey]);
      const nextAnswers = { ...answers };
      delete nextAnswers[itemKey];
      delete lastSavedNotesRef.current[itemKey];
      setAnswers(nextAnswers);
      setFieldErrors((curr) => {
        const next = { ...curr };
        delete next[itemKey];
        return next;
      });
      if (Object.keys(nextAnswers).length === 0 && photos.length === 0 && !remarks.trim()) {
        discardIfEmptyInQueue();
      } else {
        enqueueSave([{ item_key: itemKey, result: null, note: null }]);
      }
    }
    setResetTarget(null);
  };

  return (
    <div className="stack" style={{ paddingBottom: "4.5rem" }}>
      <div className="sticky-room-bar">
        <div className="sticky-room-info">
          <strong style={{ fontSize: "1.05rem" }}>
            {initial.property_name || initial.property_code} · Room {initial.room_snapshot.number}
            {initial.room_snapshot.room_type_label ? ` (${initial.room_snapshot.room_type_label})` : ""}
          </strong>
          <div className="small muted">
            {answeredCount}/{items.length} checks · {photos.length} photo{photos.length === 1 ? "" : "s"}
          </div>
        </div>
        <div className="sticky-room-actions">
          <span className="small muted" role="status">{saveStatus}</span>
          <div className="sticky-room-btns">
            {(answeredCount > 0 || remarks.trim().length > 0) && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setResetTarget({ scope: "ALL" })}
              >
                <RotateCcw size={14} /> Reset
              </button>
            )}
            <button
              type="button"
              className="btn btn-danger btn-sm"
              disabled={discarding || submitting || uploading}
              onClick={() => setConfirmDiscard(true)}
            >
              {discarding ? "Discarding..." : "Discard"}
            </button>
          </div>
        </div>
      </div>

      {initial.previous_findings.length > 0 && (
        <div className="banner banner-warn stack" style={{ gap: "0.25rem" }}>
          <strong>Reinspection — only previous correction item(s) shown. Capture required area photo(s):</strong>
          {initial.previous_findings.map((pf) => (
            <div key={pf.item_key} className="small">• {pf.group}: {pf.note || pf.label}</div>
          ))}
        </div>
      )}

      <ErrorBanner message={error} />
      {fieldErrors.photos && <ErrorBanner message={fieldErrors.photos} />}
      {cameraError && <ErrorBanner message={cameraError} />}

      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        hidden
        onChange={(e) => onPhotoSelected(e.target.files?.[0] || null)}
      />

      <div className="stack">
        {groups.map(([groupName, groupItems]) => {
          const areaView = getAreaView(groupName);
          const isFirstGroupForView = areaView ? firstGroupByView[areaView] === groupName : false;
          return (
          <section key={groupName} className="stack">
            <h2 style={{ margin: "0.4rem 0 0", fontSize: "1rem", color: "var(--text-muted)" }}>
              {groupName}
            </h2>
            {groupItems.map((it, idx) => {
              const ans = answers[it.item_key];
              const stateClass = ans ? ans.result.toLowerCase() : "";
              const inlinePhotos = getItemInlinePhotos(
                photos,
                itemPhotoMap,
                allMappedPhotoIds,
                knownGroupNames,
                groupName,
                it.item_key,
                idx,
                isFirstGroupForView,
                areaView,
              );
              const itemPhotoCount = inlinePhotos.length;
              return (
                <div
                  key={it.item_key}
                  id={`check-item-${it.item_key}`}
                  className={`check-item ${stateClass}`}
                  style={fieldErrors[it.item_key] ? { borderColor: "var(--danger)" } : undefined}
                >
                  <div>
                    <div>{it.label}</div>
                  </div>
                  <div className="choice-row">
                    <button
                      type="button"
                      className={`choice-btn ${ans?.result === "PASS" ? "active-pass" : ""}`}
                      onClick={() => setItemResult(it.item_key, "PASS")}
                    >
                      ✓ Pass
                    </button>
                    <button
                      type="button"
                      className={`choice-btn ${ans?.result === "FAIL" ? "active-fail" : ""}`}
                      onClick={() => setItemResult(it.item_key, "FAIL")}
                    >
                      ✕ Fail
                    </button>
                  </div>
                    {idx === 0 && areaView && ans?.result === "PASS" && (
                      <div className="row-between" style={{ gap: "0.5rem", flexWrap: "wrap", paddingTop: "0.25rem" }}>
                        <span className="small" style={{ color: itemPhotoCount > 0 ? "var(--ok)" : "var(--text-muted)" }}>
                          {itemPhotoCount >= 2
                            ? "✓ 2/2 photos captured (max)"
                            : itemPhotoCount > 0
                              ? `✓ ${itemPhotoCount} photo${itemPhotoCount === 1 ? "" : "s"} captured`
                              : "Photo required for this area"}
                        </span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={itemPhotoCount >= 2 || photos.length >= 25 || uploading}
                          onClick={() => openCamera(areaView, null, it.item_key, groupName)}
                          style={{
                            whiteSpace: "nowrap",
                            borderColor: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                            color: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                          }}
                        >
                          <Camera size={14} />{" "}
                          {uploading
                            ? "Uploading..."
                            : itemPhotoCount >= 2
                              ? "Max 2 reached"
                              : itemPhotoCount > 0
                                ? "Add photo"
                                : "Capture photo"}
                        </button>
                      </div>
                    )}
                    {inlinePhotos.length > 0 && (
                      <div className="row" style={{ flexWrap: "wrap", gap: "0.5rem", paddingTop: "0.25rem" }}>
                        {inlinePhotos.map((p) => (
                          <div
                            key={p.id}
                            style={{
                              position: "relative",
                              width: 78,
                              height: 78,
                              borderRadius: "var(--radius)",
                              overflow: "hidden",
                              border: "1px solid var(--border)",
                              background: "var(--surface-muted)",
                              flexShrink: 0,
                            }}
                          >
                            {p.thumb_url ? (
                              <img
                                src={p.thumb_url}
                                alt={VIEW_LABELS[p.view_code] || p.view_code}
                                style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                              />
                            ) : null}
                            <button
                              type="button"
                              aria-label="Remove photo"
                              title="Remove photo"
                              onClick={() => setRemovePhotoTarget(p)}
                              style={{
                                position: "absolute",
                                top: 3,
                                right: 3,
                                width: 22,
                                height: 22,
                                borderRadius: "999px",
                                border: "none",
                                background: "rgba(15, 23, 42, 0.78)",
                                color: "#fff",
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "center",
                                cursor: "pointer",
                                padding: 0,
                              }}
                            >
                              <X size={13} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  {ans?.result === "FAIL" && (
                    <div className="field">
                      <div className="row-between">
                        <label htmlFor={`note-${it.item_key}`}>
                          Failure note (required)
                        </label>
                        <span
                          className="small muted"
                          style={{
                            color: ans.note.length >= 150 ? "var(--danger)" : ans.note.length >= 125 ? "var(--warn)" : undefined,
                          }}
                        >
                          {ans.note.length}/150
                        </span>
                      </div>
                      <div className="row" style={{ gap: "0.4rem", alignItems: "flex-end" }}>
                        <input
                          id={`note-${it.item_key}`}
                          className="input"
                          style={{ flex: 1 }}
                          maxLength={150}
                          placeholder="e.g. Stained hand towel on rail"
                          value={ans.note}
                          onChange={(e) => setItemNote(it.item_key, e.target.value)}
                        />
                        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "0.15rem" }}>
                          {idx === 0 && areaView ? (
                            <span
                              className="small"
                              style={{
                                fontSize: "0.72rem",
                                lineHeight: 1,
                                fontWeight: 600,
                                color: itemPhotoCount > 0 ? "var(--ok)" : "var(--danger)",
                              }}
                            >
                              {itemPhotoCount > 0 ? "✓ Captured" : "Photo required"}
                            </span>
                          ) : (
                            <span
                              className="small muted"
                              style={{ fontSize: "0.72rem", lineHeight: 1, fontWeight: 600 }}
                            >
                              Optional
                            </span>
                          )}
                          <button
                            type="button"
                            className="btn btn-sm"
                            title="Capture issue photo"
                            aria-label="Capture issue photo"
                            disabled={itemPhotoCount >= 2 || photos.length >= 25 || uploading}
                            onClick={() => openCamera(areaView || "OVERVIEW", null, it.item_key, groupName)}
                            style={{
                              whiteSpace: "nowrap",
                              borderColor: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                              color: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                            }}
                          >
                            <Camera size={16} />{" "}
                            {uploading
                              ? "Uploading..."
                              : itemPhotoCount >= 2
                                ? "Max 2 reached"
                                : itemPhotoCount > 0
                                  ? "Add photo"
                                  : "Photo"}
                          </button>
                        </div>
                      </div>
                      {itemPhotoCount > 0 && (
                        <span className="small" style={{ color: "var(--ok)" }}>
                          {itemPhotoCount >= 2
                            ? "✓ 2/2 photos captured (max)"
                            : `✓ ${itemPhotoCount} photo${itemPhotoCount === 1 ? "" : "s"} captured`}
                        </span>
                      )}
                    </div>
                  )}
                  {fieldErrors[it.item_key] && <span className="field-error">{fieldErrors[it.item_key]}</span>}
                </div>
              );
            })}
          </section>
          );
        })}

        <div className="card stack" style={{ gap: "0.75rem" }}>
          <label htmlFor="overall-remarks" style={{ fontWeight: 600, margin: 0 }}>
            Overall remarks (optional)
          </label>
          <textarea
            id="overall-remarks"
            className="textarea"
            maxLength={2000}
            placeholder="Add any overall remarks or notes..."
            value={remarks}
            onChange={(e) => setRemarks(e.target.value)}
            onBlur={() => {
              const trimmed = remarks.trim();
              if (trimmed === lastSavedRemarksRef.current) return;
              lastSavedRemarksRef.current = trimmed;
              if (Object.keys(answers).length === 0 && photos.length === 0 && !trimmed) {
                discardIfEmptyInQueue();
              } else {
                enqueueSave([], trimmed);
              }
            }}
          />
          {activePhotoRequirements.length > 0 && (
            <div className="stack" style={{ gap: "0.35rem" }}>
              <div className="small" style={{ fontWeight: 600 }}>
                Required area photos (tap to capture):
              </div>
              <div className="row" style={{ flexWrap: "wrap", gap: "0.4rem" }}>
                {activePhotoRequirements.flatMap((req) => {
                  const matchingGroups = groups.filter(([groupName]) => {
                    const av = getAreaView(groupName);
                    return av !== null && req.accepted_views.includes(av);
                  });
                  if (matchingGroups.length > 1) {
                    return matchingGroups.map(([groupName, groupItems]) => {
                      const areaView = getAreaView(groupName)!;
                      const firstItem = groupItems[0];
                      const isFirst = firstGroupByView[areaView] === groupName;
                      const count = firstItem
                        ? getItemInlinePhotos(
                            photos,
                            itemPhotoMap,
                            allMappedPhotoIds,
                            knownGroupNames,
                            groupName,
                            firstItem.item_key,
                            0,
                            isFirst,
                            areaView,
                          ).length
                        : 0;
                      const maxAllowed = 2;
                      const satisfied = count > 0;
                      return (
                        <button
                          key={`${req.slot}:${groupName}`}
                          type="button"
                          className={`btn btn-sm ${satisfied ? "" : "btn-primary"}`}
                          style={{
                            borderColor: satisfied ? "var(--ok)" : undefined,
                            color: satisfied ? "var(--ok)" : undefined,
                          }}
                          disabled={count >= maxAllowed || photos.length >= 25 || uploading}
                          onClick={() => openCamera(areaView, null, firstItem?.item_key || null, groupName)}
                        >
                          <Camera size={14} /> {satisfied ? "✓" : "○"} {groupName}
                        </button>
                      );
                    });
                  }
                  const groupStates = matchingGroups.map(([groupName, groupItems]) => {
                    const areaView = getAreaView(groupName)!;
                    const firstItem = groupItems[0];
                    const isFirst = firstGroupByView[areaView] === groupName;
                    const count = firstItem
                      ? getItemInlinePhotos(
                          photos,
                          itemPhotoMap,
                          allMappedPhotoIds,
                          knownGroupNames,
                          groupName,
                          firstItem.item_key,
                          0,
                          isFirst,
                          areaView,
                        ).length
                      : 0;
                    const maxAllowed = 2;
                    return { groupName, itemKey: firstItem?.item_key || null, count, maxAllowed };
                  });
                  const satisfied =
                    groupStates.length > 0
                      ? groupStates.every((g) => g.count > 0)
                      : photos.some((p) => req.accepted_views.includes(p.view_code));
                  const allAtMax = groupStates.length > 0 && groupStates.every((g) => g.count >= g.maxAllowed);
                  const targetItem =
                    groupStates.find((g) => g.count === 0) ||
                    groupStates.find((g) => g.count < g.maxAllowed) ||
                    groupStates[0];
                  const defaultChipLabel = req.slot === "LIVING" || req.accepted_views.includes("LIVING")
                    ? "Common hall"
                    : req.slot === "BATHROOM" || req.accepted_views.includes("BATHROOM")
                      ? "Bathroom"
                      : req.label;
                  const chipLabel = targetItem?.groupName || defaultChipLabel;
                  return [(
                    <button
                      key={req.slot}
                      type="button"
                      className={`btn btn-sm ${satisfied ? "" : "btn-primary"}`}
                      style={{
                        borderColor: satisfied ? "var(--ok)" : undefined,
                        color: satisfied ? "var(--ok)" : undefined,
                      }}
                      disabled={allAtMax || photos.length >= 25 || uploading}
                      onClick={() => openCamera(req.accepted_views[0] || "OVERVIEW", null, targetItem?.itemKey || null, chipLabel)}
                    >
                      <Camera size={14} /> {satisfied ? "✓" : "○"} {chipLabel}
                    </button>
                  )];
                })}
              </div>
            </div>
          )}

          {photos.length > 0 && (() => {
            const draftEntries = photos.map((p) => {
              const linkedItem = resolveDraftPhotoLink(
                p,
                items,
                groups,
                itemPhotoMap,
                answers,
                firstGroupByView,
              );
              const linkedAns = linkedItem ? answers[linkedItem.item_key] : undefined;
              const isFailPhoto = linkedAns?.result === "FAIL" || p.view_code === "DEFECT";
              const baseLabel = formatPhotoCardLabel(
                initial.room_snapshot,
                { ...p, display_label: null },
                p.area_label ? undefined : linkedItem?.group,
              );
              return { p, linkedItem, linkedAns, isFailPhoto, baseLabel };
            });
            const draftBadgeLabels = assignPhotoSequenceLabels(draftEntries.map((e) => e.baseLabel));
            const draftSlides: LightboxSlide[] = draftEntries
              .filter(({ p }) => Boolean(p.url || p.thumb_url))
              .map(({ p, linkedAns, isFailPhoto }) => {
                const idx = draftEntries.findIndex((e) => e.p.id === p.id);
                return {
                  id: p.id,
                  url: (p.url || p.thumb_url)!,
                  label: draftBadgeLabels[idx] || "",
                  status: isFailPhoto ? "FAIL" : linkedAns?.result === "PASS" ? "PASS" : null,
                  defectNote: isFailPhoto && linkedAns?.note?.trim() ? linkedAns.note.trim() : null,
                  receivedAt: p.received_at,
                };
              });
            return (
            <div className="photo-grid">
              {draftEntries.map(({ p, linkedItem, linkedAns, isFailPhoto }, idx) => {
                const cardLabel = draftBadgeLabels[idx] || "";
                const slideIdx = draftSlides.findIndex((s) => s.id === p.id);
                return (
                <div key={p.id} className={`photo-card ${isFailPhoto ? "photo-fail" : "photo-pass"}`}>
                  <div className="photo-card-top">
                    <span className="photo-type-badge">{cardLabel}</span>
                    <StatusBadge status={isFailPhoto ? "FAIL" : "PASS"} />
                  </div>
                  {p.thumb_url ? (
                    <button
                      type="button"
                      className="photo-thumb-btn"
                      aria-label={`View ${cardLabel}`}
                      onClick={() => slideIdx >= 0 && setDraftLightboxIndex(slideIdx)}
                    >
                      <img src={p.thumb_url} alt={cardLabel} />
                    </button>
                  ) : (
                    <div style={{ height: 120, background: "var(--surface-muted)" }} />
                  )}
                  <div className="photo-card-body">
                    {isFailPhoto && linkedAns?.note && (
                      <div className="small photo-defect-note">
                        {linkedAns.note}
                      </div>
                    )}
                    <div className="photo-card-actions">
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => openCamera(p.view_code, p.id, linkedItem?.item_key || null, p.area_label || linkedItem?.group || null)}
                      >
                        Retake
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={() => setRemovePhotoTarget(p)}
                      >
                        <Trash2 size={14} /> Remove
                      </button>
                    </div>
                  </div>
                </div>
                );
              })}
              {draftLightboxIndex !== null && draftSlides.length > 0 && (
                <PhotoLightbox
                  photos={draftSlides}
                  index={draftLightboxIndex}
                  onChangeIndex={setDraftLightboxIndex}
                  onClose={() => setDraftLightboxIndex(null)}
                />
              )}
            </div>
            );
          })()}
        </div>
      </div>

      <div className="bottom-bar">
        <div className="bottom-bar-inner" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "0.75rem" }}>
          <StatusBadge status={computedOutcome} />
          <button
            type="button"
            className="btn btn-primary btn-lg"
            style={{ flex: 1 }}
            disabled={submitting || uploading}
            onClick={handleSubmit}
          >
            {submitting
              ? "Submitting..."
              : `Submit (${computedOutcome === "APPROVED" ? "Check-in ready" : "With corrections"})`}
          </button>
        </div>
      </div>

      {removePhotoTarget && (
        <ConfirmModal
          title="Remove this photo?"
          body={`Delete this ${formatPhotoCardLabel(initial.room_snapshot, removePhotoTarget)} photo from the draft?`}
          confirmLabel="Remove photo"
          danger
          onCancel={() => setRemovePhotoTarget(null)}
          onConfirm={() => {
            const id = removePhotoTarget.id;
            setRemovePhotoTarget(null);
            deletePhoto(id);
          }}
        />
      )}

      {resetTarget && (
        <ConfirmModal
          title={resetTarget.scope === "ALL" ? "Reset all checks?" : "Reset this check?"}
          body={
            resetTarget.scope === "ALL"
              ? "This will clear all checklist answers and overall remarks on this page so you can re-enter them."
              : `Clear the selected answer and note for "${resetTarget.label}"?`
          }
          confirmLabel="Reset"
          danger
          onCancel={() => setResetTarget(null)}
          onConfirm={handleConfirmReset}
        />
      )}

      {confirmSubmit && (
        <ConfirmModal
          title="Submit inspection?"
          body={`Submit Room ${initial.room_snapshot.number} as "${computedOutcome === "APPROVED" ? "Check-in ready" : "With corrections"}" (${answeredCount}/${items.length} checks, ${photos.length} photo${photos.length === 1 ? "" : "s"})? Once submitted, it cannot be edited.`}
          confirmLabel={computedOutcome === "APPROVED" ? "Submit (Check-in ready)" : "Submit (With corrections)"}
          onCancel={() => setConfirmSubmit(false)}
          onConfirm={executeSubmit}
        />
      )}

      {confirmDiscard && (
        <ConfirmModal
          title="Discard this draft?"
          body="Unsaved and draft entries will not affect daily submitted totals."
          confirmLabel="Discard draft"
          danger
          onCancel={() => setConfirmDiscard(false)}
          onConfirm={handleDiscard}
        />
      )}
    </div>
  );
}

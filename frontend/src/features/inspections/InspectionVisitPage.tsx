import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { ArrowRight, Camera, CheckCircle2, Home, RotateCcw, Trash2, X } from "lucide-react";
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
  width: number;
  height: number;
  state: string;
  received_at: string;
  url: string | null;
  thumb_url: string | null;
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
  room_snapshot: { number: string; floor: string; room_type_label: string; room_type_code: string; features: Record<string, unknown> };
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
  itemKey: string,
  idx: number,
  isFirstGroupForView: boolean,
  areaView: string | null,
): PhotoItem[] {
  const mappedIds = itemPhotoMap[itemKey] || [];
  return photos.filter(
    (p) =>
      mappedIds.includes(p.id) ||
      (idx === 0 &&
        isFirstGroupForView &&
        areaView &&
        p.view_code === areaView &&
        Object.values(itemPhotoMap).every((ids) => !ids.includes(p.id))),
  );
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
  const { data: myProps } = useQuery({
    queryKey: ["my-properties"],
    enabled: !adminView,
    queryFn: () => apiFetch<{ items: { id: string }[] }>("/properties"),
  });
  const hasMultipleProperties = (myProps?.items?.length ?? 0) > 1;

  useEffect(() => {
    if (justSubmitted) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }, [justSubmitted]);

  return (
    <div className="stack" style={!adminView ? { paddingBottom: "4.75rem" } : undefined}>
      <div className="row-between">
        <div>
          <h1 style={{ margin: 0, fontSize: "1.3rem" }}>
            {inspection.property_name} · Room {inspection.room_snapshot.number}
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
        <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
          <Link to="/admin/roster" className="btn btn-primary btn-sm">
            Back to roster <ArrowRight size={15} />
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
          {inspection.photos.map((p) => (
            <div key={p.id} className="photo-card">
              {p.state === "EXPIRED" || !p.thumb_url || !p.url ? (
                <div
                  className="muted small"
                  style={{
                    height: 110,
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
                <a href={p.url} target="_blank" rel="noreferrer">
                  <img src={p.thumb_url} alt={p.view_code} />
                </a>
              )}
              <div className="photo-card-body">
                <strong>{p.view_code}</strong>
                <span className="muted">{fmtLocalTime(p.received_at)}</span>
              </div>
            </div>
          ))}
        </div>
      </div>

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
              Inspect next room <ArrowRight size={17} />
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
  const replacePhotoIdRef = useRef<string | null>(null);
  const storageKey = `dri:item-photos:${initial.id}`;
  const [itemPhotoMap, setItemPhotoMap] = useState<Record<string, string[]>>(() => {
    try {
      const raw = localStorage.getItem(storageKey);
      return raw ? (JSON.parse(raw) as Record<string, string[]>) : {};
    } catch {
      return {};
    }
  });
  useEffect(() => {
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

  const unmappedTargetGroupByView = useMemo(() => {
    const map: Record<string, string> = {};
    for (const [groupName, groupItems] of groups) {
      const areaView = getAreaView(groupName);
      if (!areaView) continue;
      if (!map[areaView]) {
        map[areaView] = groupName;
        continue;
      }
      const prevFirstKey = groups.find(([g]) => g === map[areaView])?.[1]?.[0]?.item_key;
      const currFirstKey = groupItems[0]?.item_key;
      const prevHasMapped = prevFirstKey ? (itemPhotoMap[prevFirstKey]?.length || 0) > 0 : false;
      const currHasMapped = currFirstKey ? (itemPhotoMap[currFirstKey]?.length || 0) > 0 : false;
      if (prevHasMapped && !currHasMapped) {
        map[areaView] = groupName;
      }
    }
    return map;
  }, [groups, itemPhotoMap]);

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
        lastSavedRemarksRef.current = "";
        lastSavedNotesRef.current = {};
        setSaveStatus("Not yet saved");
        setError(null);
        try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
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
  }, [initial.property_id, initial.roster_id, qc, storageKey]);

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
  ) => {
    setCameraError(null);
    pendingViewRef.current = preferredView;
    pendingItemKeyRef.current = itemKey;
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
      setSaveStatus(`Photo saved (${photos.length + (toReplace ? 0 : 1)})`);
    } catch (err) {
      replacePhotoIdRef.current = null;
      pendingItemKeyRef.current = null;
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
      const isFirstGroupForView = areaView ? unmappedTargetGroupByView[areaView] === groupName : false;
      const firstItem = groupItems[0];
      if (!firstItem || !areaView) continue;
      const inlinePhotos = getItemInlinePhotos(
        photos,
        itemPhotoMap,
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
      try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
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
      try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
      setDiscarding(false);
      onDiscarded();
      return;
    }
    try {
      await apiJson(`/inspections/${activeId}/discard`, "POST", { reason: "Discarded by supervisor" });
      draftIdRef.current = null;
      qc.removeQueries({ queryKey: ["inspection", activeId] });
      try { localStorage.removeItem(storageKey); } catch { /* ignore */ }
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
          const isFirstGroupForView = areaView ? unmappedTargetGroupByView[areaView] === groupName : false;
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
                          {itemPhotoCount >= 1
                            ? "✓ 1/1 photo captured (max)"
                            : "Photo required for this area"}
                        </span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={itemPhotoCount >= 1 || photos.length >= 25 || uploading}
                          onClick={() => openCamera(areaView, null, it.item_key)}
                          style={{
                            whiteSpace: "nowrap",
                            borderColor: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                            color: itemPhotoCount > 0 ? "var(--ok)" : undefined,
                          }}
                        >
                          <Camera size={14} /> {uploading ? "Uploading..." : itemPhotoCount >= 1 ? "Max 1 reached" : "Capture photo"}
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
                            onClick={() => openCamera(areaView || "OVERVIEW", null, it.item_key)}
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
                {activePhotoRequirements.map((req) => {
                  const matchingGroups = groups.filter(([groupName]) => {
                    const av = getAreaView(groupName);
                    return av !== null && req.accepted_views.includes(av);
                  });
                  const groupStates = matchingGroups.map(([groupName, groupItems]) => {
                    const areaView = getAreaView(groupName)!;
                    const firstItem = groupItems[0];
                    const isFirst = unmappedTargetGroupByView[areaView] === groupName;
                    const count = firstItem
                      ? getItemInlinePhotos(photos, itemPhotoMap, firstItem.item_key, 0, isFirst, areaView).length
                      : 0;
                    const isFail = firstItem ? answers[firstItem.item_key]?.result === "FAIL" : false;
                    const maxAllowed = isFail ? 2 : 1;
                    return { itemKey: firstItem?.item_key || null, count, maxAllowed };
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
                  const chipLabel = req.slot === "LIVING" || req.accepted_views.includes("LIVING")
                    ? "Common hall"
                    : req.slot === "BATHROOM" || req.accepted_views.includes("BATHROOM")
                      ? "Bathroom"
                      : req.label;
                  return (
                    <button
                      key={req.slot}
                      type="button"
                      className={`btn btn-sm ${satisfied ? "" : "btn-primary"}`}
                      style={{
                        borderColor: satisfied ? "var(--ok)" : undefined,
                        color: satisfied ? "var(--ok)" : undefined,
                      }}
                      disabled={allAtMax || photos.length >= 25 || uploading}
                      onClick={() => openCamera(req.accepted_views[0] || "OVERVIEW", null, targetItem?.itemKey || null)}
                    >
                      <Camera size={14} /> {satisfied ? "✓" : "○"} {chipLabel}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {photos.length > 0 && (
            <div className="photo-grid">
              {photos.map((p) => {
                const isUnmapped = Object.values(itemPhotoMap).every((ids) => !ids.includes(p.id));
                const linkedEntry = Object.entries(itemPhotoMap).find(([, ids]) => ids.includes(p.id));
                const targetGroupName = isUnmapped ? unmappedTargetGroupByView[p.view_code] : undefined;
                const fallbackItem = targetGroupName
                  ? groups.find(([g]) => g === targetGroupName)?.[1]?.[0]
                  : undefined;
                const linkedItem = linkedEntry
                  ? items.find((it) => it.item_key === linkedEntry[0])
                  : fallbackItem;
                const linkedAns = linkedItem ? answers[linkedItem.item_key] : undefined;
                const isFailPhoto = linkedAns?.result === "FAIL" || p.view_code === "DEFECT";
                const cardLabel = linkedItem?.group || VIEW_LABELS[p.view_code] || p.view_code;
                const cardStyle = isFailPhoto
                  ? { background: "#fef2f2", borderColor: "#fecaca" }
                  : { background: "#f0fdf4", borderColor: "#bbf7d0" };
                return (
                <div key={p.id} className="photo-card" style={cardStyle}>
                  {p.thumb_url ? <img src={p.thumb_url} alt={cardLabel} /> : null}
                  <div className="photo-card-body">
                    <strong>{cardLabel}</strong>
                    {isFailPhoto && linkedAns?.note && (
                      <div className="small" style={{ color: "var(--danger)", lineHeight: 1.3 }}>
                        {linkedAns.note}
                      </div>
                    )}
                    <div className="row" style={{ gap: "0.35rem", flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => openCamera(p.view_code, p.id, linkedItem?.item_key || null)}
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
            </div>
          )}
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
          body={`Delete this ${VIEW_LABELS[removePhotoTarget.view_code] || removePhotoTarget.view_code} photo from the draft?`}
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

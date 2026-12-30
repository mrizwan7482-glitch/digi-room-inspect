import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import { ErrorBanner, LoadingState } from "../../components/Ui";

interface RoomType {
  id: string;
  code: string;
  label: string;
  feature_defaults: {
    bedrooms: number;
    bathrooms: number;
    living_area: boolean;
    kitchen: boolean;
    balcony: boolean;
    sub_rooms?: string[];
  };
}

interface Room {
  id: string;
  number: string;
  wing: string | null;
  floor: string;
  room_type_id: string;
  room_type_code: string;
  room_type_label: string;
  features: RoomType["feature_defaults"];
  active: boolean;
}

export function RoomsPage() {
  const { propertyId = "" } = useParams();
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [roomTypeFilter, setRoomTypeFilter] = useState("");
  const [page, setPage] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editingRoom, setEditingRoom] = useState<Room | null>(null);

  const [form, setForm] = useState({
    number: "",
    wing: "",
    floor: "1",
    room_type_id: "",
    include_today: true,
    bedrooms: 1,
    bathrooms: 1,
    living_area: false,
    kitchen: false,
    balcony: false,
    sub_rooms_text: "",
  });

  const { data: propData } = useQuery({
    queryKey: ["property", propertyId],
    queryFn: () => apiFetch<{ property: { name: string; code: string } }>(`/properties/${propertyId}`),
  });
  const { data: rtData } = useQuery({
    queryKey: ["room-types"],
    queryFn: () => apiFetch<{ items: RoomType[] }>("/room-types"),
  });
  const { data: roomsData, isLoading } = useQuery({
    queryKey: ["rooms", propertyId, search],
    queryFn: () =>
      apiFetch<{ items: Room[] }>(
        `/properties/${propertyId}/rooms?include_archived=true${search ? `&search=${encodeURIComponent(search)}` : ""}`,
      ),
  });

  const roomTypes = rtData?.items || [];
  const allWings = Array.from(
    new Set((roomsData?.items || []).map((r) => r.wing).filter((w): w is string => Boolean(w))),
  ).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));

  const selectType = (id: string) => {
    const rt = roomTypes.find((t) => t.id === id);
    if (rt) {
      setForm({ ...form, room_type_id: id, ...rt.feature_defaults, sub_rooms_text: "" });
    } else {
      setForm({ ...form, room_type_id: id });
    }
  };

  const createMut = useMutation({
    mutationFn: () =>
      apiJson(`/properties/${propertyId}/rooms`, "POST", {
        number: form.number,
        wing: form.wing.trim() || null,
        floor: form.floor,
        room_type_id: form.room_type_id,
        include_today: form.include_today,
        features: {
          bedrooms: Number(form.bedrooms),
          bathrooms: Number(form.bathrooms),
          living_area: form.living_area,
          kitchen: form.kitchen,
          balcony: form.balcony,
          sub_rooms: form.sub_rooms_text
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        },
      }),
    onSuccess: () => {
      setForm({ ...form, number: "", sub_rooms_text: "" });
      setNotice("Room added.");
      setError(null);
      qc.invalidateQueries({ queryKey: ["rooms", propertyId] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not add room."),
  });

  const archiveMut = useMutation({
    mutationFn: ({ id, active }: { id: string; active: boolean }) =>
      apiJson(`/properties/${propertyId}/rooms/${id}`, "PATCH", { active }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["rooms", propertyId] });
      qc.invalidateQueries({ queryKey: ["roster", propertyId] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not update room."),
  });

  const onCreate = (e: FormEvent) => {
    e.preventDefault();
    createMut.mutate();
  };

  if (isLoading) return <LoadingState label="Loading rooms..." />;

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <Link to="/admin/properties" className="small">← Back to properties</Link>
          <h1>{propData?.property.name || "Property"} — Rooms</h1>
          <p>Room numbers preserve leading zeros (e.g. 001, A-101, PH2).</p>
        </div>
        <div className="admin-header-controls">
          <select
            className="select"
            aria-label="Filter by room type"
            value={roomTypeFilter}
            onChange={(e) => {
              setRoomTypeFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="">All room types</option>
            {roomTypes.map((rt) => (
              <option key={rt.id} value={rt.id}>{rt.label}</option>
            ))}
          </select>
          <input
            className="input"
            placeholder="Search rooms..."
            aria-label="Search rooms"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
          />
        </div>
      </div>

      <ErrorBanner message={error} />
      {notice && <div className="banner banner-ok">{notice}</div>}

      <form className="card stack" onSubmit={onCreate}>
        <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Add room / flat</h2>
        <div className="form-grid">
          <div className="field">
            <label htmlFor="r-num">Room number</label>
            <input id="r-num" className="input" required placeholder="101" value={form.number} onChange={(e) => setForm({ ...form, number: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="r-wing">Wing / Block (optional)</label>
            <input id="r-wing" className="input" list="wing-suggestions" placeholder="e.g. A Wing" value={form.wing} onChange={(e) => setForm({ ...form, wing: e.target.value })} />
            <datalist id="wing-suggestions">
              {allWings.map((w) => <option key={w} value={w} />)}
            </datalist>
          </div>
          <div className="field">
            <label htmlFor="r-floor">Floor</label>
            <input id="r-floor" className="input" required value={form.floor} onChange={(e) => setForm({ ...form, floor: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="r-type">Unit type</label>
            <select id="r-type" className="select" required value={form.room_type_id} onChange={(e) => selectType(e.target.value)}>
              <option value="">Select type...</option>
              {roomTypes.map((rt) => (
                <option key={rt.id} value={rt.id}>{rt.label}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="r-bed">Rooms</label>
            <input id="r-bed" className="input" type="number" min={1} max={10} value={form.bedrooms} onChange={(e) => setForm({ ...form, bedrooms: Number(e.target.value) })} />
          </div>
          <div className="field">
            <label htmlFor="r-bath">Bathrooms</label>
            <input id="r-bath" className="input" type="number" min={1} max={10} value={form.bathrooms} onChange={(e) => setForm({ ...form, bathrooms: Number(e.target.value) })} />
          </div>
          {Number(form.bedrooms) > 1 && (
            <div className="field">
              <label htmlFor="r-subs">Sub-rooms (comma-separated, optional)</label>
              <input
                id="r-subs"
                className="input"
                placeholder="e.g. 103, 104"
                value={form.sub_rooms_text}
                onChange={(e) => setForm({ ...form, sub_rooms_text: e.target.value })}
              />
            </div>
          )}
        </div>
        <div className="checkbox-chip-row">
          <label className="row small"><input type="checkbox" checked={form.living_area} onChange={(e) => setForm({ ...form, living_area: e.target.checked })} /> Living area</label>
          <label className="row small"><input type="checkbox" checked={form.kitchen} onChange={(e) => setForm({ ...form, kitchen: e.target.checked })} /> Kitchen</label>
          <label className="row small"><input type="checkbox" checked={form.balcony} onChange={(e) => setForm({ ...form, balcony: e.target.checked })} /> Balcony</label>
          <label className="row small"><input type="checkbox" checked={form.include_today} onChange={(e) => setForm({ ...form, include_today: e.target.checked })} /> Include on today's roster</label>
        </div>
        <div className="form-submit-row">
          <button type="submit" className="btn btn-primary" disabled={createMut.isPending}>
            Add room
          </button>
        </div>
      </form>

      {(() => {
        const PAGE_SIZE = 10;
        const allRooms = (roomsData?.items || []).filter(
          (r) => !roomTypeFilter || r.room_type_id === roomTypeFilter,
        );
        const totalPages = Math.max(1, Math.ceil(allRooms.length / PAGE_SIZE));
        const safePage = Math.min(page, totalPages);
        const start = (safePage - 1) * PAGE_SIZE;
        const pagedRooms = allRooms.slice(start, start + PAGE_SIZE);
        return (
          <>
            <div className="table-wrap responsive-table-wrap">
              <table className="responsive-table">
                <thead>
                  <tr><th>Room</th><th>Wing</th><th>Floor</th><th>Type</th><th>Features</th><th>Status</th><th></th></tr>
                </thead>
                <tbody>
                  {pagedRooms.length === 0 ? (
                    <tr><td colSpan={7} className="muted">No rooms found.</td></tr>
                  ) : pagedRooms.map((r) => (
                    <tr key={r.id}>
                      <td data-label="Room" className="responsive-cell-primary"><strong>{r.number}</strong></td>
                      <td data-label="Wing">{r.wing || "—"}</td>
                      <td data-label="Floor">{r.floor}</td>
                      <td data-label="Type">{r.room_type_label}</td>
                      <td data-label="Features" className="small muted">
                        <span>
                          {r.features.bedrooms} bed · {r.features.bathrooms} bath
                          {r.features.living_area ? " · living" : ""}
                          {r.features.kitchen ? " · kitchen" : ""}
                          {r.features.balcony ? " · balcony" : ""}
                          {(r.features.sub_rooms || []).length > 0 ? ` · sub: ${r.features.sub_rooms!.join(", ")}` : ""}
                        </span>
                      </td>
                      <td data-label="Status"><span className={`badge ${r.active ? "badge-ok" : "badge-muted"}`}>{r.active ? "Active" : "Archived"}</span></td>
                      <td data-label="Actions" className="responsive-cell-actions">
                        <div className="responsive-actions">
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              setError(null);
                              setNotice(null);
                              setEditingRoom(r);
                            }}
                          >
                            Edit
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => archiveMut.mutate({ id: r.id, active: !r.active })}
                          >
                            {r.active ? "Archive" : "Restore"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {allRooms.length > PAGE_SIZE && (
              <div className="row-between small muted">
                <span>
                  Showing {start + 1}–{Math.min(start + PAGE_SIZE, allRooms.length)} of {allRooms.length} rooms
                </span>
                <div className="row" style={{ gap: "0.4rem" }}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={safePage <= 1}
                    onClick={() => setPage(safePage - 1)}
                  >
                    Previous
                  </button>
                  <span>Page {safePage} of {totalPages}</span>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={safePage >= totalPages}
                    onClick={() => setPage(safePage + 1)}
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </>
        );
      })()}

      {editingRoom && (
        <EditRoomModal
          propertyId={propertyId}
          room={editingRoom}
          roomTypes={roomTypes}
          wingSuggestions={allWings}
          onClose={() => setEditingRoom(null)}
          onSaved={(msg) => {
            setEditingRoom(null);
            setError(null);
            setNotice(msg);
            qc.invalidateQueries({ queryKey: ["rooms", propertyId] });
            qc.invalidateQueries({ queryKey: ["roster", propertyId] });
            qc.invalidateQueries({ queryKey: ["portfolio-dashboard"] });
          }}
        />
      )}
    </div>
  );
}

function EditRoomModal({
  propertyId,
  room,
  roomTypes,
  wingSuggestions,
  onClose,
  onSaved,
}: {
  propertyId: string;
  room: Room;
  roomTypes: RoomType[];
  wingSuggestions: string[];
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const [number, setNumber] = useState(room.number);
  const [wing, setWing] = useState(room.wing || "");
  const [floor, setFloor] = useState(room.floor);
  const [roomTypeId, setRoomTypeId] = useState(room.room_type_id);
  const [bedrooms, setBedrooms] = useState(room.features.bedrooms);
  const [bathrooms, setBathrooms] = useState(room.features.bathrooms);
  const [livingArea, setLivingArea] = useState(room.features.living_area);
  const [kitchen, setKitchen] = useState(room.features.kitchen);
  const [balcony, setBalcony] = useState(room.features.balcony);
  const [subRoomsText, setSubRoomsText] = useState((room.features.sub_rooms || []).join(", "));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const applyTypeDefaults = (id: string) => {
    setRoomTypeId(id);
    const rt = roomTypes.find((t) => t.id === id);
    if (rt) {
      setBedrooms(rt.feature_defaults.bedrooms);
      setBathrooms(rt.feature_defaults.bathrooms);
      setLivingArea(rt.feature_defaults.living_area);
      setKitchen(rt.feature_defaults.kitchen);
      setBalcony(rt.feature_defaults.balcony);
    }
  };

  const onSave = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!number.trim() || !floor.trim()) {
      setError("Room number and floor are required.");
      return;
    }
    setSaving(true);
    try {
      await apiJson(`/properties/${propertyId}/rooms/${room.id}`, "PATCH", {
        number: number.trim(),
        wing: wing.trim(),
        floor: floor.trim(),
        room_type_id: roomTypeId,
        features: {
          bedrooms: Number(bedrooms),
          bathrooms: Number(bathrooms),
          living_area: livingArea,
          kitchen,
          balcony,
          sub_rooms: subRoomsText
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
        },
      });
      onSaved(`Updated room ${number.trim()}. Past visits keep their original room snapshot.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save room changes.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={`Edit room ${room.number}`}>
      <form className="modal-card stack" onSubmit={onSave}>
        <h2 style={{ margin: 0, fontSize: "1.15rem" }}>Edit room {room.number}</h2>
        <p className="muted small" style={{ margin: 0 }}>
          Changes apply going forward. Historical visits and PDF reports preserve the previous room label and checklist snapshot.
        </p>
        <ErrorBanner message={error} />
        <div className="form-grid">
          <div className="field">
            <label htmlFor="edit-r-num">Room number</label>
            <input id="edit-r-num" className="input" required value={number} onChange={(e) => setNumber(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="edit-r-wing">Wing / Block (optional)</label>
            <input id="edit-r-wing" className="input" list="edit-wing-suggestions" placeholder="e.g. A Wing" value={wing} onChange={(e) => setWing(e.target.value)} />
            <datalist id="edit-wing-suggestions">
              {wingSuggestions.map((w) => <option key={w} value={w} />)}
            </datalist>
          </div>
          <div className="field">
            <label htmlFor="edit-r-floor">Floor</label>
            <input id="edit-r-floor" className="input" required value={floor} onChange={(e) => setFloor(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="edit-r-type">Unit type</label>
            <select id="edit-r-type" className="select" required value={roomTypeId} onChange={(e) => applyTypeDefaults(e.target.value)}>
              {roomTypes.map((rt) => (
                <option key={rt.id} value={rt.id}>{rt.label}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="edit-r-bed">Rooms</label>
            <input id="edit-r-bed" className="input" type="number" min={1} max={10} value={bedrooms} onChange={(e) => setBedrooms(Number(e.target.value))} />
          </div>
          <div className="field">
            <label htmlFor="edit-r-bath">Bathrooms</label>
            <input id="edit-r-bath" className="input" type="number" min={1} max={10} value={bathrooms} onChange={(e) => setBathrooms(Number(e.target.value))} />
          </div>
          {Number(bedrooms) > 1 && (
            <div className="field">
              <label htmlFor="edit-r-subs">Sub-rooms (comma-separated, optional)</label>
              <input
                id="edit-r-subs"
                className="input"
                placeholder="e.g. 103, 104"
                value={subRoomsText}
                onChange={(e) => setSubRoomsText(e.target.value)}
              />
            </div>
          )}
        </div>
        <div className="row">
          <label className="row small"><input type="checkbox" checked={livingArea} onChange={(e) => setLivingArea(e.target.checked)} /> Living area</label>
          <label className="row small"><input type="checkbox" checked={kitchen} onChange={(e) => setKitchen(e.target.checked)} /> Kitchen</label>
          <label className="row small"><input type="checkbox" checked={balcony} onChange={(e) => setBalcony(e.target.checked)} /> Balcony</label>
        </div>
        <div className="row" style={{ justifyContent: "flex-end", marginTop: "0.5rem" }}>
          <button type="button" className="btn" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving..." : "Save changes"}
          </button>
        </div>
      </form>
    </div>
  );
}

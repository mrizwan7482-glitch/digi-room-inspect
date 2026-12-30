import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import { ErrorBanner, fmtTimeOnly, LoadingState, Time12Input } from "../../components/Ui";

interface Property {
  id: string;
  code: string;
  name: string;
  kind: "HOTEL" | "SERVICED_APARTMENT" | "MIXED";
  address: string;
  timezone: string;
  send_at_local: string;
  reports_enabled: boolean;
  active: boolean;
  version: number;
  local_date: string;
}

interface UserRow {
  id: string;
  name: string;
  email: string;
  role: "ADMIN" | "SUPERVISOR";
  active: boolean;
  verified: boolean;
}

export function PropertiesPage() {
  const qc = useQueryClient();
  const [showCreate, setShowCreate] = useState(false);
  const [selectedProp, setSelectedProp] = useState<Property | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [form, setForm] = useState({
    name: "",
    kind: "HOTEL",
    address: "",
    timezone: "Asia/Kolkata",
    send_at_local: "00:05",
  });

  const { data: propsData, isLoading } = useQuery({
    queryKey: ["properties"],
    queryFn: () => apiFetch<{ items: Property[] }>("/properties"),
  });

  const { data: usersData } = useQuery({
    queryKey: ["users", "recipients"],
    queryFn: () => apiFetch<{ items: UserRow[] }>("/users"),
  });

  const createMut = useMutation({
    mutationFn: () => {
      const base = form.name.trim().toUpperCase().replace(/[^A-Z0-9]+/g, "").slice(0, 10) || "PROP";
      const existing = new Set((propsData?.items || []).map((p) => p.code.toUpperCase()));
      let autoCode = base.length >= 2 ? base : `${base}1`;
      let n = 2;
      while (existing.has(autoCode)) {
        autoCode = `${base.slice(0, 8)}${n}`;
        n += 1;
      }
      return apiJson("/properties", "POST", { ...form, code: autoCode });
    },
    onSuccess: () => {
      setShowCreate(false);
      setForm({ name: "", kind: "HOTEL", address: "", timezone: "Asia/Kolkata", send_at_local: "00:05" });
      setNotice("Property created.");
      setError(null);
      qc.invalidateQueries({ queryKey: ["properties"] });
      qc.invalidateQueries({ queryKey: ["portfolio-dashboard"] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Failed to create property."),
  });

  const onCreate = (e: FormEvent) => {
    e.preventDefault();
    createMut.mutate();
  };

  if (isLoading) return <LoadingState label="Loading properties..." />;

  const properties = propsData?.items || [];
  const admins = (usersData?.items || []).filter((u) => u.role === "ADMIN" && u.active);
  const supervisors = (usersData?.items || []).filter((u) => u.role === "SUPERVISOR" && u.active);

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Properties</h1>
          <p>Manage hotels, serviced apartments, verified recipients, and supervisor access.</p>
        </div>
        <div className="admin-header-controls">
          <button type="button" className="btn btn-primary" onClick={() => setShowCreate((s) => !s)}>
            {showCreate ? "Close form" : "Add property"}
          </button>
        </div>
      </div>

      <ErrorBanner message={error} />
      {notice && <div className="banner banner-ok">{notice}</div>}

      {showCreate && (
        <form className="card stack" onSubmit={onCreate}>
          <h2 style={{ margin: 0, fontSize: "1.05rem" }}>New property</h2>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="p-name">Property name</label>
              <input id="p-name" className="input" required placeholder="Home2 Residency" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="p-kind">Type</label>
              <select id="p-kind" className="select" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
                <option value="HOTEL">Hotel</option>
                <option value="SERVICED_APARTMENT">Service Apartment</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="p-tz">Time zone (IANA)</label>
              <input id="p-tz" className="input" required value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="p-addr">Address</label>
              <input id="p-addr" className="input" value={form.address} onChange={(e) => setForm({ ...form, address: e.target.value })} />
            </div>
          </div>
          <div className="field" style={{ maxWidth: 300 }}>
            <label htmlFor="p-send">Daily dispatch time</label>
            <Time12Input
              id="p-send"
              value={form.send_at_local}
              onChange={(next24h) => setForm({ ...form, send_at_local: next24h })}
              labelPrefix="Daily dispatch time"
            />
            <span className="small muted">Next morning ({form.timezone || "local time"}) · {fmtTimeOnly(form.send_at_local)}</span>
          </div>
          <div className="form-submit-row">
            <button type="submit" className="btn btn-primary" disabled={createMut.isPending}>
              {createMut.isPending ? "Creating..." : "Create property"}
            </button>
          </div>
        </form>
      )}

      <div className="table-wrap responsive-table-wrap">
        <table className="responsive-table">
          <thead>
            <tr>
              <th>Property</th>
              <th>Type</th>
              <th>Time zone</th>
              <th>Dispatch</th>
              <th>Auto mail</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {properties.length === 0 ? (
              <tr>
                <td colSpan={6} className="muted">No properties created yet.</td>
              </tr>
            ) : properties.map((p) => (
              <tr key={p.id}>
                <td data-label="Property" className="responsive-cell-primary">
                  <strong>{p.name}</strong>
                  <div className="small muted">{p.address || "No address"}</div>
                </td>
                <td data-label="Type">{p.kind === "HOTEL" ? "Hotel" : "Service Apartment"}</td>
                <td data-label="Time zone">{p.timezone}</td>
                <td data-label="Dispatch">{fmtTimeOnly(p.send_at_local)}</td>
                <td data-label="Auto mail">
                  <span className={`badge ${p.reports_enabled ? "badge-ok" : "badge-muted"}`}>
                    {p.reports_enabled ? "Enabled" : "Off"}
                  </span>
                </td>
                <td data-label="Actions" className="responsive-cell-actions">
                  <div className="responsive-actions">
                    <Link className="btn btn-sm" to={`/admin/properties/${p.id}/rooms`}>Rooms</Link>
                    <button type="button" className="btn btn-sm" onClick={() => setSelectedProp(p)}>
                      Edit / Configure
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {selectedProp && (
        <PropertyConfigPanel
          key={selectedProp.id}
          property={selectedProp}
          admins={admins}
          supervisors={supervisors}
          onClose={() => setSelectedProp(null)}
          onSaved={(msg) => {
            setNotice(msg);
            qc.invalidateQueries({ queryKey: ["properties"] });
            qc.invalidateQueries({ queryKey: ["portfolio-dashboard"] });
          }}
        />
      )}
    </div>
  );
}

function PropertyConfigPanel({
  property,
  admins,
  supervisors,
  onClose,
  onSaved,
}: {
  property: Property;
  admins: UserRow[];
  supervisors: UserRow[];
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [testRecipient, setTestRecipient] = useState("");
  const [name, setName] = useState(property.name);
  const [kind, setKind] = useState<Property["kind"]>(property.kind);
  const [address, setAddress] = useState(property.address);
  const [timezone, setTimezone] = useState(property.timezone);
  const [active, setActive] = useState(property.active);
  const [sendAt, setSendAt] = useState(property.send_at_local);
  const [reportsEnabled, setReportsEnabled] = useState(property.reports_enabled);

  const { data: recData } = useQuery({
    queryKey: ["property-recipients", property.id],
    queryFn: () => apiFetch<{ items: { admin_user_id: string }[] }>(`/properties/${property.id}/recipients`),
  });
  const { data: assignData } = useQuery({
    queryKey: ["property-assignments", property.id],
    queryFn: () => apiFetch<{ version: number; supervisor_ids: string[] }>(`/properties/${property.id}/assignments`),
  });

  const [selectedAdmins, setSelectedAdmins] = useState<string[] | null>(null);
  const [selectedSups, setSelectedSups] = useState<string[] | null>(null);

  const currentAdmins = selectedAdmins ?? (recData?.items.map((r) => r.admin_user_id) || []);
  const currentSups = selectedSups ?? (assignData?.supervisor_ids || []);

  const toggle = (list: string[], id: string) =>
    list.includes(id) ? list.filter((x) => x !== id) : [...list, id];

  const saveAll = async () => {
    setError(null);
    setSuccess(null);
    if (!name.trim()) {
      setError("Property name is required.");
      return;
    }
    try {
      await apiJson(`/properties/${property.id}/recipients`, "PUT", { admin_user_ids: currentAdmins });
      if (assignData) {
        await apiJson(`/properties/${property.id}/assignments`, "PUT", {
          version: assignData.version,
          supervisor_ids: currentSups,
        });
      }
      await apiJson(`/properties/${property.id}`, "PATCH", {
        name: name.trim(),
        kind,
        address: address.trim(),
        timezone: timezone.trim(),
        active,
        send_at_local: sendAt,
        reports_enabled: reportsEnabled,
      });
      qc.invalidateQueries({ queryKey: ["property-recipients", property.id] });
      qc.invalidateQueries({ queryKey: ["property-assignments", property.id] });
      const msg = `Saved changes for ${name.trim()}.`;
      setSuccess(msg);
      onSaved(msg);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save configuration.");
    }
  };

  const sendTest = async () => {
    setError(null);
    if (!testRecipient) {
      setError("Select a verified recipient first.");
      return;
    }
    try {
      await apiJson(`/properties/${property.id}/test-email`, "POST", { recipient_user_id: testRecipient });
      onSaved(`Sample test email sent for ${property.name}.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Test email failed.");
    }
  };

  return (
    <div className="card stack">
      <div className="row-between">
        <h2 style={{ margin: 0, fontSize: "1.1rem" }}>Edit & configure {property.name}</h2>
        <button type="button" className="btn btn-sm" onClick={onClose}>Close</button>
      </div>
      {success && <div className="banner banner-ok" role="status">{success}</div>}
      <ErrorBanner message={error} />

      <div className="form-grid">
        <div className="field">
          <label htmlFor="cfg-name">Property name</label>
          <input id="cfg-name" className="input" required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="cfg-kind">Type</label>
          <select
            id="cfg-kind"
            className="select"
            value={kind === "MIXED" ? "SERVICED_APARTMENT" : kind}
            onChange={(e) => setKind(e.target.value as Property["kind"])}
          >
            <option value="HOTEL">Hotel</option>
            <option value="SERVICED_APARTMENT">Service Apartment</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="cfg-tz">Time zone (IANA)</label>
          <input id="cfg-tz" className="input" required value={timezone} onChange={(e) => setTimezone(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="cfg-addr">Address</label>
          <input id="cfg-addr" className="input" value={address} onChange={(e) => setAddress(e.target.value)} />
        </div>
      </div>
      <div className="field" style={{ maxWidth: 300 }}>
        <label htmlFor="cfg-send">Daily dispatch time</label>
        <Time12Input
          id="cfg-send"
          value={sendAt}
          onChange={setSendAt}
          labelPrefix="Edit daily dispatch time"
        />
        <span className="small muted">Next morning ({timezone}) · {fmtTimeOnly(sendAt)}</span>
      </div>
      <div className="row">
        <label className="row small" style={{ cursor: "pointer" }}>
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
          <span>Property active</span>
        </label>
        <label className="row small" style={{ cursor: "pointer" }}>
          <input type="checkbox" checked={reportsEnabled} onChange={(e) => setReportsEnabled(e.target.checked)} />
          <span>Enable automatic daily email reports</span>
        </label>
      </div>

      <div className="stack">
        <strong>Report recipients (optional · verified Admins only)</strong>
        {admins.map((a) => {
          const isChecked = currentAdmins.includes(a.id);
          const disabled = !a.verified && !isChecked;
          return (
            <label
              key={a.id}
              className="row small"
              style={{ cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.65 : 1 }}
            >
              <input
                type="checkbox"
                checked={isChecked}
                disabled={disabled}
                onChange={() => setSelectedAdmins(toggle(currentAdmins, a.id))}
              />
              <span>
                {a.name} ({a.email})
                {!a.verified && (
                  <>
                    {" "}· <span style={{ color: "var(--warn)" }}>Verify email in </span>
                    <Link to="/admin/users">Users</Link>
                    <span style={{ color: "var(--warn)" }}> before assigning reports</span>
                  </>
                )}
              </span>
            </label>
          );
        })}
      </div>

      <div className="stack">
        <strong>Assigned supervisors</strong>
        {supervisors.length === 0 ? (
          <p className="muted small">No active supervisors yet. Add them in Users.</p>
        ) : (
          supervisors.map((s) => (
            <label key={s.id} className="row small" style={{ cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={currentSups.includes(s.id)}
                onChange={() => setSelectedSups(toggle(currentSups, s.id))}
              />
              <span>{s.name} ({s.email})</span>
            </label>
          ))
        )}
      </div>

      <div className="row">
        <button type="button" className="btn btn-primary" onClick={saveAll}>Save configuration</button>
      </div>

      <hr style={{ border: "none", borderTop: "1px solid var(--border)" }} />
      <div className="row">
        <select className="select" aria-label="Test email recipient" value={testRecipient} onChange={(e) => setTestRecipient(e.target.value)} style={{ maxWidth: 300 }}>
          <option value="">Select recipient for test email...</option>
          {admins.filter((a) => a.verified && currentAdmins.includes(a.id)).map((a) => (
            <option key={a.id} value={a.id}>{a.name} ({a.email})</option>
          ))}
        </select>
        <button type="button" className="btn" onClick={sendTest}>Send sample test email</button>
      </div>
    </div>
  );
}

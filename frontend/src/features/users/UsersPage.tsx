import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff } from "lucide-react";
import { apiFetch, apiJson, ApiError } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import {
  ConfirmModal,
  ErrorBanner,
  LoadingState,
  readSessionPref,
  resolvePropertyId,
  writeSessionPref,
} from "../../components/Ui";
import { AuditLogSection } from "../reports/AuditSettingsPage";

interface UserRow {
  id: string;
  name: string;
  email: string;
  role: "ADMIN" | "SUPERVISOR";
  is_super_admin?: boolean;
  active: boolean;
  verified: boolean;
  has_password: boolean;
  supervisor_password?: string | null;
  open_shift_id: string | null;
  open_drafts_count: number;
  assignments: { property_id: string; code: string; name: string }[];
}

export function UsersPage() {
  const qc = useQueryClient();
  const { user: currentUser } = useAuth();
  const isSuperAdmin = Boolean(currentUser?.is_super_admin);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [role, setRole] = useState<"SUPERVISOR" | "ADMIN">("SUPERVISOR");
  const [assignProps, setAssignProps] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editingUser, setEditingUser] = useState<UserRow | null>(null);
  const [resetTarget, setResetTarget] = useState<UserRow | null>(null);
  const [toggleTarget, setToggleTarget] = useState<UserRow | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<UserRow | null>(null);
  const [tab, setTab] = useState<"USERS" | "AUDIT">("USERS");
  const [search, setSearch] = useState("");
  const [roleFilter, setRoleFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [propFilter, setPropFilter] = useState(() => readSessionPref("users_property_id"));

  const { data, isLoading } = useQuery({
    queryKey: ["users"],
    queryFn: () => apiFetch<{ items: UserRow[] }>("/users"),
  });

  const { data: propsData } = useQuery({
    queryKey: ["properties"],
    queryFn: () => apiFetch<{ items: { id: string; name: string; code: string }[] }>("/properties"),
  });
  const activePropFilter = resolvePropertyId(propsData?.items || [], propFilter, "");

  const toggleAssignProp = (id: string) => {
    setAssignProps((curr) =>
      curr.includes(id) ? curr.filter((p) => p !== id) : [...curr, id],
    );
  };

  const createMut = useMutation({
    mutationFn: async () => {
      const created = await apiJson<{ user: { id: string } }>("/users", "POST", {
        name,
        email,
        role,
        ...(password.trim() ? { password: password.trim() } : {}),
      });
      if (role === "SUPERVISOR" && assignProps.length > 0) {
        await apiJson(`/users/${created.user.id}/assignments`, "PUT", {
          property_ids: assignProps,
        });
      }
      return created;
    },
    onSuccess: () => {
      setName("");
      setEmail("");
      setPassword("");
      setAssignProps([]);
      setNotice(
        role === "SUPERVISOR" || password.trim()
          ? "Account created with password."
          : "Admin account created and setup link sent to email.",
      );
      setError(null);
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["properties"] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Could not create user."),
  });

  const toggleActive = useMutation({
    mutationFn: ({ id, active }: { id: string; active: boolean }) =>
      apiJson(`/users/${id}`, "PATCH", { active }),
    onSuccess: () => {
      setToggleTarget(null);
      setNotice("Account updated.");
      qc.invalidateQueries({ queryKey: ["users"] });
    },
    onError: (err) => {
      setToggleTarget(null);
      setError(err instanceof ApiError ? err.message : "Could not update account.");
    },
  });

  const deleteMut = useMutation({
    mutationFn: (id: string) => apiJson(`/users/${id}`, "DELETE"),
    onSuccess: () => {
      setDeleteTarget(null);
      setError(null);
      setNotice("User deleted. Username / email is now available for reuse.");
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["properties"] });
    },
    onError: (err) => {
      setDeleteTarget(null);
      setError(err instanceof ApiError ? err.message : "Could not delete user.");
    },
  });

  const resendInvite = useMutation({
    mutationFn: (id: string) => apiJson(`/users/${id}/invite`, "POST"),
    onSuccess: () => {
      setResetTarget(null);
      setError(null);
      setNotice("Password reset link sent.");
    },
    onError: (err) => {
      setResetTarget(null);
      setError(err instanceof ApiError ? err.message : "Failed to send password reset link.");
    },
  });

  const sendVerify = useMutation({
    mutationFn: (id: string) =>
      apiJson<{ already_verified?: boolean }>(`/users/${id}/send-verification`, "POST"),
    onSuccess: (res) => {
      setError(null);
      setNotice(
        res.already_verified
          ? "This email address is already verified."
          : "Verification email sent. Check your inbox (or Spam) and click the link.",
      );
      qc.invalidateQueries({ queryKey: ["users"] });
    },
    onError: (err) => setError(err instanceof ApiError ? err.message : "Failed to send verification email."),
  });

  const onCreate = (e: FormEvent) => {
    e.preventDefault();
    const norm = email.trim().toLowerCase();
    if (!norm) {
      setError(role === "SUPERVISOR" ? "Username is required." : "Email is required.");
      return;
    }
    if (role === "SUPERVISOR" && /\s/.test(norm)) {
      setError("Username cannot contain spaces.");
      return;
    }
    if ((data?.items || []).some((u) => u.email.toLowerCase() === norm)) {
      setError("An account with this username or email already exists.");
      return;
    }
    if (role === "SUPERVISOR" && assignProps.length === 0) {
      setError("Select at least one property for the supervisor.");
      return;
    }
    setError(null);
    createMut.mutate();
  };

  if (isLoading) return <LoadingState label="Loading staff accounts..." />;

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Users & Login Audit</h1>
          <p>Manage supervisors and admins, property access, and sign-in audit history.</p>
        </div>
        <div className="admin-header-controls admin-header-tabs">
          <button
            type="button"
            className={`btn btn-sm ${tab === "USERS" ? "btn-primary" : ""}`}
            onClick={() => setTab("USERS")}
          >
            Users
          </button>
          <button
            type="button"
            className={`btn btn-sm ${tab === "AUDIT" ? "btn-primary" : ""}`}
            onClick={() => setTab("AUDIT")}
          >
            Login audit
          </button>
        </div>
      </div>

      {tab === "AUDIT" ? (
        <AuditLogSection />
      ) : (
        <>

      <ErrorBanner message={error} />
      {notice && <div className="banner banner-ok">{notice}</div>}

      <form className="card stack" onSubmit={onCreate}>
        <h2 style={{ margin: 0, fontSize: "1.05rem" }}>Create account</h2>
        <div className="form-grid">
          <div className="field">
            <label htmlFor="u-role">Role</label>
            <select id="u-role" className="select" value={role} onChange={(e) => setRole(e.target.value as "SUPERVISOR" | "ADMIN")}>
              <option value="SUPERVISOR">Supervisor</option>
              <option value="ADMIN">Admin</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="u-name">Full name</label>
            <input
              id="u-name"
              className="input"
              placeholder="e.g. Mohammed Rizwan"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="u-email">{role === "SUPERVISOR" ? "Username (or email)" : "Email"}</label>
            <input
              id="u-email"
              className="input"
              type={role === "ADMIN" ? "email" : "text"}
              placeholder={role === "SUPERVISOR" ? "e.g. rizwan" : "admin@example.com"}
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="u-pass">
              {role === "SUPERVISOR" ? "Password (min 8 chars)" : "Password (optional — blank sends link)"}
            </label>
            <div className="password-wrap">
              <input
                id="u-pass"
                className="input"
                type={showPassword ? "text" : "password"}
                minLength={8}
                required={role === "SUPERVISOR"}
                placeholder={role === "SUPERVISOR" ? "Set password" : "Leave blank to email setup link"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? "Hide password" : "Show password"}
              >
                {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
          </div>
        </div>
        {role === "SUPERVISOR" && (propsData?.items || []).length > 0 && (
          <div className="stack" style={{ gap: "0.35rem" }}>
            <strong className="small">Assign properties</strong>
            <div className="checkbox-chip-row">
              {(propsData?.items || []).map((p) => (
                <label key={p.id} className="row small" style={{ cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={assignProps.includes(p.id)}
                    onChange={() => toggleAssignProp(p.id)}
                  />
                  <span>{p.name}</span>
                </label>
              ))}
            </div>
          </div>
        )}
        <div className="form-submit-row">
          <button type="submit" className="btn btn-primary" disabled={createMut.isPending}>
            {role === "SUPERVISOR" || password.trim() ? "Create account" : "Create & send setup link"}
          </button>
        </div>
      </form>

      <div className="filter-bar">
        <input
          className="input filter-search"
          placeholder="Search name, username, or email..."
          aria-label="Search users"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <select
          className="select filter-select"
          aria-label="Filter by role"
          value={roleFilter}
          onChange={(e) => setRoleFilter(e.target.value)}
        >
          <option value="">All roles</option>
          <option value="SUPERVISOR">Supervisor</option>
          <option value="ADMIN">Admin</option>
        </select>
        <select
          className="select filter-select"
          aria-label="Filter by status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="">All statuses</option>
          <option value="ACTIVE">Active</option>
          <option value="INACTIVE">Inactive</option>
        </select>
        <select
          className="select filter-select filter-select-full"
          aria-label="Filter by property"
          value={activePropFilter}
          onChange={(e) => {
            const nextId = e.target.value;
            setPropFilter(nextId);
            writeSessionPref("users_property_id", nextId);
          }}
        >
          <option value="">All properties</option>
          {(propsData?.items || []).map((p) => (
            <option key={p.id} value={p.id}>{p.name}</option>
          ))}
        </select>
      </div>

      <div className="table-wrap responsive-table-wrap">
        <table className="responsive-table">
          <thead>
            <tr>
              <th>User</th>
              <th>Role</th>
              <th>Status</th>
              <th>Assigned properties</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {(() => {
              const filteredUsers = (data?.items || []).filter((u) => {
                if (!isSuperAdmin && u.is_super_admin) return false;
                if (roleFilter && u.role !== roleFilter) return false;
                if (statusFilter === "ACTIVE" && !u.active) return false;
                if (statusFilter === "INACTIVE" && u.active) return false;
                if (activePropFilter) {
                  if (u.role === "SUPERVISOR" && !u.assignments.some((a) => a.property_id === activePropFilter)) {
                    return false;
                  }
                }
                if (search.trim()) {
                  const q = search.trim().toLowerCase();
                  if (!`${u.name} ${u.email}`.toLowerCase().includes(q)) return false;
                }
                return true;
              });
              if (filteredUsers.length === 0) {
                return (
                  <tr>
                    <td colSpan={5} className="muted">No users match the selected filters.</td>
                  </tr>
                );
              }
              return filteredUsers.map((u) => (
              <tr key={u.id}>
                <td data-label="User" className="responsive-cell-primary">
                  <strong>{u.name}</strong>
                  <div className="small muted">{u.email}</div>
                </td>
                <td data-label="Role">
                  {u.is_super_admin ? (
                    <span className="badge" style={{ background: "var(--primary)", color: "#fff" }}>
                      SUPER ADMIN
                    </span>
                  ) : (
                    <span className="badge badge-accent">{u.role}</span>
                  )}
                </td>
                <td data-label="Status">
                  <div>
                    <span className={`badge ${u.active ? "badge-ok" : "badge-muted"}`}>{u.active ? "Active" : "Inactive"}</span>{" "}
                    {u.role === "ADMIN" && !u.verified && (
                      <span className="badge badge-warn" title="Required only before receiving daily report emails">
                        Email unverified
                      </span>
                    )}
                  </div>
                </td>
                <td data-label="Properties" className="small">
                  {u.role === "ADMIN"
                    ? "All properties"
                    : u.assignments.length > 0
                      ? u.assignments.map((a) => a.name).join(", ")
                      : "None"}
                </td>
                <td data-label="Actions" className="responsive-cell-actions">
                  <div className="responsive-actions">
                    {(!u.is_super_admin || isSuperAdmin) && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setError(null);
                          setNotice(null);
                          setEditingUser(u);
                        }}
                      >
                        Edit
                      </button>
                    )}
                    {u.active && u.role === "ADMIN" && !u.verified && (!u.is_super_admin || isSuperAdmin || u.id === currentUser?.id) && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={sendVerify.isPending}
                        onClick={() => sendVerify.mutate(u.id)}
                      >
                        Send verify link
                      </button>
                    )}
                    {u.active && u.role === "ADMIN" && (!u.is_super_admin || isSuperAdmin) && (
                      <button type="button" className="btn btn-sm" onClick={() => setResetTarget(u)}>
                        Send password reset link
                      </button>
                    )}
                    {u.id !== currentUser?.id && (!u.is_super_admin || isSuperAdmin) && (
                      <>
                        <button
                          type="button"
                          className={`btn btn-sm ${u.active ? "btn-danger" : "btn-primary"}`}
                          onClick={() => setToggleTarget(u)}
                        >
                          {u.active ? "Deactivate" : "Reactivate"}
                        </button>
                        {!u.is_super_admin && (
                          <button
                            type="button"
                            className="btn btn-danger btn-sm"
                            onClick={() => setDeleteTarget(u)}
                          >
                            Delete
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </td>
              </tr>
              ));
            })()}
          </tbody>
        </table>
      </div>

      {deleteTarget && (
        <ConfirmModal
          title={`Delete ${deleteTarget.name}?`}
          body={`Remove ${deleteTarget.email} from the user list and free this username/email so it can be reused. Past inspection history is preserved.`}
          confirmLabel="Delete user"
          danger
          onCancel={() => setDeleteTarget(null)}
          onConfirm={() => deleteMut.mutate(deleteTarget.id)}
        />
      )}

      {toggleTarget && (
        <ConfirmModal
          title={`${toggleTarget.active ? "Deactivate" : "Reactivate"} ${toggleTarget.name}?`}
          body={
            toggleTarget.active
              ? "This account will be signed out immediately and will not be able to log in until reactivated."
              : "This account will be allowed to sign in again."
          }
          confirmLabel={toggleTarget.active ? "Deactivate" : "Reactivate"}
          danger={toggleTarget.active}
          onCancel={() => setToggleTarget(null)}
          onConfirm={() => toggleActive.mutate({ id: toggleTarget.id, active: !toggleTarget.active })}
        />
      )}

      {resetTarget && (
        <ConfirmModal
          title={`Send password reset link to ${resetTarget.name}?`}
          body={`A single-use password reset link will be emailed to ${resetTarget.email}.`}
          confirmLabel="Send reset link"
          onCancel={() => setResetTarget(null)}
          onConfirm={() => resendInvite.mutate(resetTarget.id)}
        />
      )}

        {editingUser && (
        <EditUserModal
          user={editingUser}
          isSelf={editingUser.id === currentUser?.id}
          existingUsers={data?.items || []}
          properties={propsData?.items || []}
          onClose={() => setEditingUser(null)}
          onSaved={(msg) => {
            setEditingUser(null);
            setError(null);
            setNotice(msg);
            qc.invalidateQueries({ queryKey: ["users"] });
            qc.invalidateQueries({ queryKey: ["properties"] });
          }}
        />
      )}
        </>
      )}
    </div>
  );
}

function EditUserModal({
  user,
  isSelf,
  existingUsers,
  properties,
  onClose,
  onSaved,
}: {
  user: UserRow;
  isSelf: boolean;
  existingUsers: UserRow[];
  properties: { id: string; name: string; code: string }[];
  onClose: () => void;
  onSaved: (msg: string) => void;
}) {
  const [name, setName] = useState(user.name);
  const [email, setEmail] = useState(user.email);
  const [password, setPassword] = useState(
    user.role === "SUPERVISOR" ? (user.supervisor_password || "") : "",
  );
  const [showPassword, setShowPassword] = useState(false);
  const [active, setActive] = useState(user.active);
  const [selectedProps, setSelectedProps] = useState<string[]>(
    user.assignments.map((a) => a.property_id),
  );
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const emailChanged = email.trim().toLowerCase() !== user.email.toLowerCase();

  const toggleProp = (id: string) => {
    setSelectedProps((curr) =>
      curr.includes(id) ? curr.filter((p) => p !== id) : [...curr, id],
    );
  };

  const onSave = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError("Full name is required.");
      return;
    }
    const norm = email.trim().toLowerCase();
    if (!norm) {
      setError(user.role === "ADMIN" ? "Email is required." : "Username is required.");
      return;
    }
    if (user.role === "SUPERVISOR" && /\s/.test(norm)) {
      setError("Username cannot contain spaces.");
      return;
    }
    if (existingUsers.some((u) => u.id !== user.id && u.email.toLowerCase() === norm)) {
      setError("Another account already uses that username or email.");
      return;
    }
    setSaving(true);
    const passwordChanged =
      Boolean(password.trim()) &&
      (user.role !== "SUPERVISOR" || password !== (user.supervisor_password || ""));
    try {
      await apiJson(`/users/${user.id}`, "PATCH", {
        name: name.trim(),
        email: email.trim(),
        active,
        ...(passwordChanged ? { password: password.trim() } : {}),
      });
      if (user.role === "SUPERVISOR") {
        await apiJson(`/users/${user.id}/assignments`, "PUT", {
          property_ids: selectedProps,
        });
      }
      onSaved(
        emailChanged && user.role === "ADMIN"
          ? `Updated ${name.trim()}. Verify the new email before assigning daily report emails.`
          : `Updated ${name.trim()}.`,
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save account changes.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={`Edit ${user.name}`}>
      <form className="modal-card stack" onSubmit={onSave}>
        <h2 style={{ margin: 0, fontSize: "1.15rem" }}>Edit {user.role === "ADMIN" ? "admin" : "supervisor"}</h2>
        <ErrorBanner message={error} />
        <div className="field">
          <label htmlFor="edit-u-name">Full name</label>
          <input id="edit-u-name" className="input" required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="edit-u-email">{user.role === "ADMIN" ? "Email" : "Username (or email)"}</label>
          <input
            id="edit-u-email"
            className="input"
            type={user.role === "ADMIN" ? "email" : "text"}
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
          {emailChanged && (
            <span className="small" style={{ color: "var(--warn)" }}>
              {user.role === "ADMIN"
                ? "Changing the email signs this user out and requires re-verification before receiving report emails."
                : "Changing the username signs this user out."}
            </span>
          )}
        </div>
        <div className="field">
          <label htmlFor="edit-u-pass">
            {user.role === "SUPERVISOR" ? "Password" : "New password (optional)"}
          </label>
          <div className="password-wrap">
            <input
              id="edit-u-pass"
              className="input"
              type={showPassword ? "text" : "password"}
              minLength={8}
              placeholder={
                user.role === "SUPERVISOR" && !user.supervisor_password
                  ? "Set password (min 8 chars)"
                  : "Leave blank to keep current password"
              }
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button
              type="button"
              className="password-toggle"
              onClick={() => setShowPassword((v) => !v)}
              aria-label={showPassword ? "Hide password" : "Show password"}
            >
              {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
            </button>
          </div>
        </div>
        <label className="row small" style={{ cursor: isSelf ? "not-allowed" : "pointer", opacity: isSelf ? 0.65 : 1 }}>
          <input
            type="checkbox"
            checked={active}
            disabled={isSelf}
            onChange={(e) => setActive(e.target.checked)}
          />
          <span>Account active{isSelf ? " (cannot deactivate your own account)" : ""}</span>
        </label>
        {user.role === "SUPERVISOR" && (
          <div className="stack" style={{ gap: "0.35rem" }}>
            <strong className="small">Assigned properties</strong>
            {properties.length === 0 ? (
              <span className="small muted">No properties created yet.</span>
            ) : (
              properties.map((p) => (
                <label key={p.id} className="row small" style={{ cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={selectedProps.includes(p.id)}
                    onChange={() => toggleProp(p.id)}
                  />
                  <span>{p.name}</span>
                </label>
              ))
            )}
            <span className="small muted">
              Removing a property revokes access immediately and discards any open draft at that property.
            </span>
          </div>
        )}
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

import type { ReactNode } from "react";

export function BrandLogo({ size = 26 }: { size?: number }) {
  return (
    <img
      src="/favicon.svg"
      alt="Home2 logo"
      width={size}
      height={size}
      style={{ display: "block", flexShrink: 0, borderRadius: Math.round(size * 0.22) }}
    />
  );
}

export function StatusBadge({ status }: { status: string | null | undefined }) {
  const s = (status || "").toUpperCase();
  if (s === "APPROVED") {
    return <span className="badge badge-ok">CHECK-IN READY</span>;
  }
  if (s === "READY" || s === "ACCEPTED" || s === "PASS") {
    return <span className="badge badge-ok">{s.replace(/_/g, " ")}</span>;
  }
  if (s === "REQUIRES_CORRECTION") {
    return <span className="badge badge-warn">WITH CORRECTIONS</span>;
  }
  if (s === "FAILED" || s === "FAIL" || s === "UNKNOWN") {
    return <span className="badge badge-danger">{s.replace(/_/g, " ")}</span>;
  }
  if (s === "PENDING" || s === "QUEUED" || s === "GENERATING" || s === "SENDING" || s === "DRAFT") {
    return <span className="badge badge-warn">{s.replace(/_/g, " ")}</span>;
  }
  if (s === "EXCLUDED" || s === "NA" || s === "CANCELLED" || s === "DISCARDED") {
    return <span className="badge badge-muted">{s.replace(/_/g, " ")}</span>;
  }
  return <span className="badge badge-accent">{s || "—"}</span>;
}

export function LoadingState({ label = "Loading..." }: { label?: string }) {
  return (
    <div className="card muted" role="status" aria-live="polite">
      {label}
    </div>
  );
}

export function ErrorBanner({ message }: { message: string | null | undefined }) {
  if (!message) return null;
  return (
    <div className="banner banner-error" role="alert">
      {message}
    </div>
  );
}

export function ConfirmModal({
  title,
  body,
  confirmLabel = "Confirm",
  danger = false,
  onConfirm,
  onCancel,
  children,
}: {
  title: string;
  body?: string;
  confirmLabel?: string;
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  children?: ReactNode;
}) {
  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={title}>
      <div className="modal-card stack">
        <h2 style={{ margin: 0, fontSize: "1.15rem" }}>{title}</h2>
        {body && <p className="muted" style={{ margin: 0 }}>{body}</p>}
        {children}
        <div className="row" style={{ justifyContent: "flex-end", marginTop: "0.5rem" }}>
          <button type="button" className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className={`btn ${danger ? "btn-danger" : "btn-primary"}`}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export function fmtDate(val: string | null | undefined): string {
  if (!val) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(val.trim());
  if (m) return `${m[3]}/${m[2]}/${m[1]}`;
  try {
    const d = new Date(val);
    if (Number.isNaN(d.getTime())) return val;
    const dd = String(d.getDate()).padStart(2, "0");
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    return `${dd}/${mm}/${d.getFullYear()}`;
  } catch {
    return val;
  }
}

export function fmtTimeOnly(iso: string | Date | null | undefined): string {
  if (!iso) return "—";
  try {
    const d = iso instanceof Date ? iso : new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const rawH = d.getHours();
    const ampm = rawH >= 12 ? "PM" : "AM";
    const hh = String(rawH % 12 || 12).padStart(2, "0");
    const min = String(d.getMinutes()).padStart(2, "0");
    return `${hh}:${min} ${ampm}`;
  } catch {
    return String(iso);
  }
}

export function fmtLocalTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const dd = String(d.getDate()).padStart(2, "0");
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const yyyy = d.getFullYear();
    return `${dd}/${mm}/${yyyy} ${fmtTimeOnly(d)}`;
  } catch {
    return iso;
  }
}

export function fmtPct(val: number | null | undefined): string {
  return val === null || val === undefined ? "—" : `${val}%`;
}

/** Return today's YYYY-MM-DD calendar date in `timeZone` or the local timezone. */
export function todayIsoDate(timeZone?: string): string {
  const now = new Date();
  if (timeZone) {
    try {
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(now);
      const year = parts.find((p) => p.type === "year")?.value;
      const month = parts.find((p) => p.type === "month")?.value;
      const day = parts.find((p) => p.type === "day")?.value;
      if (year && month && day) {
        return `${year.padStart(4, "0")}-${month.padStart(2, "0")}-${day.padStart(2, "0")}`;
      }
    } catch {
      // Fall back to local calendar date below.
    }
  }
  const yyyy = String(now.getFullYear()).padStart(4, "0");
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const dd = String(now.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

const SESSION_PREF_PREFIX = "digi_inspect:";

export function readSessionPref(key: string): string {
  try {
    return window.sessionStorage.getItem(`${SESSION_PREF_PREFIX}${key}`) || "";
  } catch {
    return "";
  }
}

export function writeSessionPref(key: string, value: string): void {
  try {
    if (value) {
      window.sessionStorage.setItem(`${SESSION_PREF_PREFIX}${key}`, value);
    } else {
      window.sessionStorage.removeItem(`${SESSION_PREF_PREFIX}${key}`);
    }
  } catch {
    // Ignore storage access errors in restricted environments.
  }
}

/** Resolve a preferred property ID against available properties, falling back to `fallbackId`. */
export function resolvePropertyId(
  properties: { id: string }[],
  preferredId: string | null | undefined,
  fallbackId = "",
): string {
  if (preferredId && properties.some((p) => p.id === preferredId)) {
    return preferredId;
  }
  return fallbackId;
}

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

function format12HourClock(rawH: number, rawM: number): string {
  const ampm = rawH >= 12 ? "PM" : "AM";
  const hh = String(rawH % 12 || 12).padStart(2, "0");
  const min = String(rawM).padStart(2, "0");
  return `${hh}:${min} ${ampm}`;
}

export function fmtTimeOnly(iso: string | Date | null | undefined): string {
  if (!iso) return "—";
  if (typeof iso === "string") {
    const m = /^(\d{1,2}):(\d{2})(?::\d{2})?$/.exec(iso.trim());
    if (m) {
      const h = Number(m[1]);
      const min = Number(m[2]);
      if (h >= 0 && h <= 23 && min >= 0 && min <= 59) {
        return format12HourClock(h, min);
      }
    }
  }
  try {
    const d = iso instanceof Date ? iso : new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return format12HourClock(d.getHours(), d.getMinutes());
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

const HOUR_12_OPTIONS = [12, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];
const MINUTE_OPTIONS = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));

function parse24hTime(value: string): { hour12: number; minute: string; period: "AM" | "PM" } {
  const m = /^(\d{1,2}):(\d{2})/.exec((value || "").trim());
  if (!m) return { hour12: 12, minute: "05", period: "AM" };
  const h24 = Math.min(23, Math.max(0, Number(m[1])));
  const minNum = Math.min(59, Math.max(0, Number(m[2])));
  return {
    hour12: h24 % 12 || 12,
    minute: String(minNum).padStart(2, "0"),
    period: h24 >= 12 ? "PM" : "AM",
  };
}

function to24hTime(hour12: number, minute: string, period: "AM" | "PM"): string {
  const h24 = period === "AM" ? (hour12 === 12 ? 0 : hour12) : (hour12 === 12 ? 12 : hour12 + 12);
  return `${String(h24).padStart(2, "0")}:${minute}`;
}

/** 12-hour AM/PM time picker backed by a 24-hour "HH:MM" string value. */
export function Time12Input({
  id,
  value,
  onChange,
  labelPrefix = "Dispatch time",
}: {
  id: string;
  value: string;
  onChange: (next24h: string) => void;
  labelPrefix?: string;
}) {
  const { hour12, minute, period } = parse24hTime(value);
  return (
    <div className="time12-group">
      <select
        id={id}
        className="select"
        aria-label={`${labelPrefix} hour`}
        value={hour12}
        onChange={(e) => onChange(to24hTime(Number(e.target.value), minute, period))}
      >
        {HOUR_12_OPTIONS.map((h) => (
          <option key={h} value={h}>
            {String(h).padStart(2, "0")}
          </option>
        ))}
      </select>
      <span className="time12-sep" aria-hidden="true">:</span>
      <select
        className="select"
        aria-label={`${labelPrefix} minute`}
        value={minute}
        onChange={(e) => onChange(to24hTime(hour12, e.target.value, period))}
      >
        {MINUTE_OPTIONS.map((min) => (
          <option key={min} value={min}>
            {min}
          </option>
        ))}
      </select>
      <select
        className="select time12-period"
        aria-label={`${labelPrefix} AM or PM`}
        value={period}
        onChange={(e) => onChange(to24hTime(hour12, minute, e.target.value as "AM" | "PM"))}
      >
        <option value="AM">AM</option>
        <option value="PM">PM</option>
      </select>
    </div>
  );
}

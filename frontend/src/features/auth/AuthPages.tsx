import { useState, type FormEvent } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../lib/auth";
import { apiJson, ApiError } from "../../lib/api";
import { BrandLogo, ErrorBanner } from "../../components/Ui";

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showForgot, setShowForgot] = useState(false);
  const [busy, setBusy] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const user = await login(email, password);
      const rawNext = params.get("next");
      if (rawNext && rawNext.startsWith("/") && !rawNext.startsWith("//")) {
        navigate(rawNext, { replace: true });
      } else {
        navigate(user.role === "ADMIN" ? "/admin" : "/app", { replace: true });
      }
    } catch (err) {
      setShowForgot(true);
      setError(err instanceof ApiError ? err.message : "Could not sign in.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="row" style={{ gap: "0.75rem", marginBottom: "0.35rem" }}>
          <BrandLogo size={44} />
          <div>
            <div className="small" style={{ fontWeight: 700, color: "#ea580c", letterSpacing: "0.04em", textTransform: "uppercase" }}>
              Home2 Hospitality
            </div>
            <h1 style={{ margin: 0 }}>Digi Room Inspect</h1>
          </div>
        </div>
        <p className="auth-sub">Sign in with your account.</p>
        <form onSubmit={onSubmit} className="stack">
          <ErrorBanner message={error} />
          <div className="field">
            <label htmlFor="email">Username or email</label>
            <input
              id="email"
              className="input"
              type="text"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="password">Password</label>
            <div className="password-wrap">
              <input
                id="password"
                className="input"
                type={showPassword ? "text" : "password"}
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? "Hide password" : "Show password"}
                title={showPassword ? "Hide password" : "Show password"}
              >
                {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
              </button>
            </div>
          </div>
          <button type="submit" className="btn btn-primary btn-lg" disabled={busy}>
            {busy ? "Signing in..." : "Sign in"}
          </button>
          {showForgot && (
            <div className="row-between small">
              <Link to="/forgot-password">Forgot password?</Link>
            </div>
          )}
        </form>
      </div>
    </div>
  );
}

export function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await apiJson<{ message: string }>("/auth/forgot-password", "POST", { email });
      setMessage(res.message);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card stack">
        <h1>Reset password</h1>
        <p className="auth-sub">We will email a single-use reset link if an active account matches.</p>
        {message && <div className="banner banner-ok">{message}</div>}
        <ErrorBanner message={error} />
        <form onSubmit={onSubmit} className="stack">
          <div className="field">
            <label htmlFor="reset-email">Email</label>
            <input
              id="reset-email"
              className="input"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary btn-lg" disabled={busy}>
            {busy ? "Sending..." : "Send reset link"}
          </button>
          <Link to="/login" className="small">Back to sign in</Link>
        </form>
      </div>
    </div>
  );
}

export function SetPasswordPage() {
  const [params] = useSearchParams();
  const token = params.get("token") || "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      await apiJson("/auth/set-password", "POST", { token, password });
      setDone(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update password.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card stack">
        <h1>Set password</h1>
        {!token ? (
          <div className="banner banner-error">Missing setup token in link.</div>
        ) : done ? (
          <>
            <div className="banner banner-ok">Password saved and email confirmed.</div>
            <Link to="/login" className="btn btn-primary btn-lg">Continue to sign in</Link>
          </>
        ) : (
          <form onSubmit={onSubmit} className="stack">
            <ErrorBanner message={error} />
            <div className="field">
              <label htmlFor="new-pw">New password (min 8 characters)</label>
              <input id="new-pw" className="input" type="password" minLength={8} required value={password} onChange={(e) => setPassword(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="confirm-pw">Confirm password</label>
              <input id="confirm-pw" className="input" type="password" minLength={8} required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
            </div>
            <button type="submit" className="btn btn-primary btn-lg" disabled={busy}>
              {busy ? "Saving..." : "Save password"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}

export function VerifyEmailPage() {
  const [params] = useSearchParams();
  const token = params.get("token") || "";
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const onVerify = async () => {
    setError(null);
    setBusy(true);
    try {
      const res = await apiJson<{ email: string }>("/auth/verify-email", "POST", { token });
      setStatusMsg(`Email address ${res.email} has been verified.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Verification failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card stack">
        <h1>Verify email</h1>
        {!token ? (
          <div className="banner banner-error">Missing verification token in link.</div>
        ) : statusMsg ? (
          <>
            <div className="banner banner-ok">{statusMsg}</div>
            <Link to="/login" className="btn btn-primary btn-lg">Sign in</Link>
          </>
        ) : (
          <>
            <p className="muted">Confirm your email address to receive daily inspection reports.</p>
            <ErrorBanner message={error} />
            <button type="button" className="btn btn-primary btn-lg" onClick={onVerify} disabled={busy}>
              {busy ? "Verifying..." : "Verify email address"}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

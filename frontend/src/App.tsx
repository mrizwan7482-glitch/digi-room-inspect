import { type ReactNode, useEffect, useRef, useState } from "react";
import {
  Link,
  Navigate,
  NavLink,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import {
  ArrowLeft,
  Building2,
  CalendarCheck,
  FileText,
  LayoutDashboard,
  LogOut,
  Users,
} from "lucide-react";
import { ApiError } from "./lib/api";
import { useAuth } from "./lib/auth";
import { BrandLogo, ErrorBanner, LoadingState } from "./components/Ui";
import {
  ForgotPasswordPage,
  LoginPage,
  SetPasswordPage,
  VerifyEmailPage,
} from "./features/auth/AuthPages";
import { AdminOverview } from "./features/dashboard/AdminOverview";
import { PropertiesPage } from "./features/properties/PropertiesPage";
import { RoomsPage } from "./features/rooms/RoomsPage";
import { UsersPage } from "./features/users/UsersPage";
import { RosterPage } from "./features/roster/RosterPage";
import { ReportsPage } from "./features/reports/ReportsPage";
import { AuditSettingsPage } from "./features/reports/AuditSettingsPage";
import {
  SupervisorPropertiesPage,
  SupervisorTodayPage,
} from "./features/inspections/SupervisorPages";
import {
  InspectionDetailPage,
  InspectionVisitPage,
} from "./features/inspections/InspectionVisitPage";

function SessionCheckError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <div className="auth-page">
      <div className="auth-card stack">
        <ErrorBanner message={message} />
        <div className="row" style={{ justifyContent: "space-between" }}>
          <button type="button" className="btn btn-primary" onClick={onRetry}>
            Retry
          </button>
          <Link to="/login" className="small">
            Go to sign in
          </Link>
        </div>
      </div>
    </div>
  );
}

function RequireAuth({
  role,
  children,
}: {
  role?: "ADMIN" | "SUPERVISOR";
  children: ReactNode;
}) {
  const { user, loading, error, refresh } = useAuth();
  const location = useLocation();
  if (loading) return <div className="auth-page"><LoadingState label="Checking session..." /></div>;
  if (!user && error) {
    return <SessionCheckError message={error} onRetry={() => void refresh()} />;
  }
  if (!user) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  if (role && user.role !== role) {
    return <Navigate to={user.role === "ADMIN" ? "/admin" : "/app"} replace />;
  }
  return <>{children}</>;
}

function TopBar({ homeTo }: { homeTo: string }) {
  const { user, logout } = useAuth();
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const location = useLocation();
  const navigate = useNavigate();
  const isHome = location.pathname === homeTo;

  const handleBack = () => {
    if (window.history.length > 1) {
      navigate(-1);
    } else {
      navigate(homeTo);
    }
  };

  const handleLogout = async () => {
    if (signingOut) return;
    setSigningOut(true);
    setLogoutError(null);
    try {
      await logout();
    } catch (err) {
      setLogoutError(
        err instanceof ApiError
          ? err.message
          : "Could not sign out. Check your connection and try again.",
      );
    } finally {
      setSigningOut(false);
    }
  };

  return (
    <>
      <header className="topbar">
        <div className="topbar-left">
          {!isHome && (
            <button
              type="button"
              className="btn btn-ghost btn-sm topbar-nav-btn"
              onClick={handleBack}
              aria-label="Go back"
            >
              <ArrowLeft size={16} />
              <span>Back</span>
            </button>
          )}
          <Link to={homeTo} className="topbar-brand" title="Go to home">
            <BrandLogo size={26} />
            <span className="topbar-brand-text">
              Home2 <span style={{ fontWeight: 500, opacity: 0.8 }}>· Digi Room Inspect</span>
            </span>
          </Link>
        </div>
        {user && (
          <div className="topbar-meta">
            <span className="topbar-user-name">{user.name}</span>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => void handleLogout()}
              disabled={signingOut}
              aria-label="Sign out"
            >
              <LogOut size={16} />
              <span className="small">{signingOut ? "Signing out..." : "Sign out"}</span>
            </button>
          </div>
        )}
      </header>
      {logoutError && (
        <div
          className="banner banner-error row-between"
          role="alert"
          style={{ borderRadius: 0, borderLeft: "none", borderRight: "none" }}
        >
          <span>Sign-out failed: {logoutError}</span>
          <div className="row">
            <button
              type="button"
              className="btn btn-sm btn-danger"
              onClick={() => void handleLogout()}
              disabled={signingOut}
            >
              Retry sign out
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setLogoutError(null)}
            >
              Dismiss
            </button>
          </div>
        </div>
      )}
    </>
  );
}

function AdminShell() {
  const location = useLocation();
  const navRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const active = navRef.current?.querySelector<HTMLElement>("a.active");
    if (active) {
      active.scrollIntoView({ behavior: "auto", inline: "center", block: "nearest" });
    }
  }, [location.pathname]);

  return (
    <div className="app-shell">
      <TopBar homeTo="/admin" />
      <div className="admin-layout">
        <nav ref={navRef} className="sidebar" aria-label="Admin navigation">
          <NavLink to="/admin" end><LayoutDashboard size={17} />Overview</NavLink>
          <NavLink to="/admin/roster"><CalendarCheck size={17} />Inspections</NavLink>
          <NavLink to="/admin/reports"><FileText size={17} />Daily reports</NavLink>
          <NavLink to="/admin/properties"><Building2 size={17} />Properties</NavLink>
          <NavLink to="/admin/users"><Users size={17} />Users & Audit</NavLink>
        </nav>
        <main className="main-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

function SupervisorShell() {
  return (
    <div className="app-shell">
      <TopBar homeTo="/app" />
      <main className="mobile-content">
        <Outlet />
      </main>
    </div>
  );
}

function HomeRedirect() {
  const { user, loading, error, refresh } = useAuth();
  if (loading) return <div className="auth-page"><LoadingState label="Loading..." /></div>;
  if (!user && error) {
    return <SessionCheckError message={error} onRetry={() => void refresh()} />;
  }
  if (!user) return <Navigate to="/login" replace />;
  return <Navigate to={user.role === "ADMIN" ? "/admin" : "/app"} replace />;
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<HomeRedirect />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/forgot-password" element={<ForgotPasswordPage />} />
      <Route path="/set-password" element={<SetPasswordPage />} />
      <Route path="/verify-email" element={<VerifyEmailPage />} />

      <Route
        path="/admin"
        element={
          <RequireAuth role="ADMIN">
            <AdminShell />
          </RequireAuth>
        }
      >
        <Route index element={<AdminOverview />} />
        <Route path="properties" element={<PropertiesPage />} />
        <Route path="properties/:propertyId/rooms" element={<RoomsPage />} />
        <Route path="users" element={<UsersPage />} />
        <Route path="roster" element={<RosterPage />} />
        <Route path="inspections" element={<Navigate to="/admin/roster" replace />} />
        <Route path="inspections/:inspectionId" element={<InspectionDetailPage adminView />} />
        <Route path="reports" element={<ReportsPage />} />
        <Route path="reports/:reportId" element={<ReportsPage />} />
        <Route path="settings" element={<AuditSettingsPage />} />
      </Route>

      <Route
        path="/app"
        element={
          <RequireAuth role="SUPERVISOR">
            <SupervisorShell />
          </RequireAuth>
        }
      >
        <Route index element={<SupervisorPropertiesPage />} />
        <Route path="properties/:propertyId" element={<SupervisorTodayPage />} />
        <Route path="properties/:propertyId/inspect/:rosterId" element={<InspectionVisitPage />} />
        <Route path="properties/:propertyId/shift" element={<Navigate to=".." relative="path" replace />} />
        <Route path="inspections/:inspectionId" element={<InspectionVisitPage />} />
      </Route>

      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, apiFetch, apiJson, setCsrfToken } from "./api";

export interface UserInfo {
  id: string;
  name: string;
  email: string;
  role: "ADMIN" | "SUPERVISOR";
  is_super_admin?: boolean;
  active: boolean;
  verified: boolean;
  verified_at?: string | null;
  has_password?: boolean;
}

interface AuthContextValue {
  user: UserInfo | null;
  loading: boolean;
  error: string | null;
  login: (email: string, password: string) => Promise<UserInfo>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const queryClient = useQueryClient();

  const clearLocalSession = useCallback(() => {
    setCsrfToken(null);
    queryClient.clear();
    setError(null);
    setUser(null);
  }, [queryClient]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiFetch<{ user: UserInfo; csrf_token: string }>("/auth/me");
      setCsrfToken(data.csrf_token);
      setUser(data.user);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setCsrfToken(null);
        setUser(null);
        setError(null);
      } else {
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to verify session with the server. Check your connection and try again.",
        );
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const login = async (email: string, password: string) => {
    const data = await apiJson<{ user: UserInfo; csrf_token: string }>("/auth/login", "POST", {
      email,
      password,
    });
    setCsrfToken(data.csrf_token);
    queryClient.clear();
    setError(null);
    setUser(data.user);
    return data.user;
  };

  const logout = async () => {
    setError(null);
    try {
      await apiJson("/auth/logout", "POST");
      clearLocalSession();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearLocalSession();
        return;
      }
      const message =
        err instanceof ApiError
          ? err.message
          : "Unable to sign out right now. Check your connection and try again.";
      setError(message);
      throw err;
    }
  };

  return (
    <AuthContext.Provider value={{ user, loading, error, login, logout, refresh }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}

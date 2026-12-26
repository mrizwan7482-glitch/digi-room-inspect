import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { apiFetch, apiJson, setCsrfToken } from "./api";

export interface UserInfo {
  id: string;
  name: string;
  email: string;
  role: "ADMIN" | "SUPERVISOR";
  is_super_admin?: boolean;
  active: boolean;
  verified: boolean;
}

interface AuthContextValue {
  user: UserInfo | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<UserInfo>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const queryClient = useQueryClient();

  const refresh = async () => {
    try {
      const data = await apiFetch<{ user: UserInfo; csrf_token: string }>("/auth/me");
      setCsrfToken(data.csrf_token);
      setUser(data.user);
    } catch {
      setCsrfToken(null);
      setUser(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const login = async (email: string, password: string) => {
    const data = await apiJson<{ user: UserInfo; csrf_token: string }>("/auth/login", "POST", {
      email,
      password,
    });
    setCsrfToken(data.csrf_token);
    queryClient.clear();
    setUser(data.user);
    return data.user;
  };

  const logout = async () => {
    try {
      await apiJson("/auth/logout", "POST");
    } finally {
      setCsrfToken(null);
      queryClient.clear();
      setUser(null);
    }
  };

  return (
    <AuthContext.Provider value={{ user, loading, login, logout, refresh }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}

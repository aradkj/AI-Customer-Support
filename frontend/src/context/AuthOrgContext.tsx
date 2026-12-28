import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, setAccessToken, setUnauthorizedHandler } from "../api/client";
import type { Locale } from "../i18n/strings";
import type { Organization, OrgRole, UserProfile } from "../types/api";

interface AuthOrgValue {
  user: UserProfile | null;
  orgs: Organization[];
  activeOrg: Organization | null;
  activeRole: OrgRole | null;
  locale: Locale;
  setLocale: (loc: Locale) => void;
  setActiveOrgId: (id: string) => void;
  login: (email: string, password: string) => Promise<void>;
  register: (email: string, password: string, fullName: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshOrgs: () => Promise<void>;
  isOperator: boolean;
  isSupervisorPlus: boolean;
  isAdminPlus: boolean;
}

const AuthOrgContext = createContext<AuthOrgValue | null>(null);

export function AuthOrgProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [activeOrgId, setActiveOrgIdState] = useState<string | null>(null);
  const [activeRole, setActiveRole] = useState<OrgRole | null>(null);
  const [locale, setLocale] = useState<Locale>("en");

  const clearSession = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setOrgs([]);
    setActiveOrgIdState(null);
    setActiveRole(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(clearSession);
    return () => setUnauthorizedHandler(null);
  }, [clearSession]);

  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === "fa" ? "rtl" : "ltr";
  }, [locale]);

  const refreshOrgs = useCallback(async () => {
    const res = await api.listOrgs();
    const list = res.items ?? [];
    setOrgs(list);
    if (list.length > 0) {
      setActiveOrgIdState((prev) =>
        prev && list.some((o) => o.id === prev) ? prev : list[0].id,
      );
    }
  }, []);

  useEffect(() => {
    if (!user || !activeOrgId) {
      setActiveRole(null);
      return;
    }
    let cancelled = false;
    api
      .listMembers(activeOrgId)
      .then((res) => {
        if (cancelled) return;
        const me = res.items.find((m) => m.user_id === user.id);
        setActiveRole(me ? me.role : "viewer");
      })
      .catch(() => {
        if (!cancelled) setActiveRole("viewer");
      });
    return () => {
      cancelled = true;
    };
  }, [user, activeOrgId]);

  const login = useCallback(
    async (email: string, password: string) => {
      const res = await api.login(email, password);
      setAccessToken(res.access_token);
      setUser(res.user);
      await refreshOrgs();
    },
    [refreshOrgs],
  );

  const register = useCallback(
    async (email: string, password: string, fullName: string) => {
      await api.register(email, password, fullName);
      const res = await api.login(email, password);
      setAccessToken(res.access_token);
      setUser(res.user);
      await refreshOrgs();
    },
    [refreshOrgs],
  );

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } catch {
      // clear locally regardless
    }
    clearSession();
  }, [clearSession]);

  const activeOrg = orgs.find((o) => o.id === activeOrgId) ?? null;
  const isOperator =
    activeRole === "support_agent" ||
    activeRole === "supervisor" ||
    activeRole === "org_admin" ||
    activeRole === "owner";
  const isSupervisorPlus =
    activeRole === "supervisor" || activeRole === "org_admin" || activeRole === "owner";
  const isAdminPlus = activeRole === "org_admin" || activeRole === "owner";

  return (
    <AuthOrgContext.Provider
      value={{
        user,
        orgs,
        activeOrg,
        activeRole,
        locale,
        setLocale,
        setActiveOrgId: setActiveOrgIdState,
        login,
        register,
        logout,
        refreshOrgs,
        isOperator,
        isSupervisorPlus,
        isAdminPlus,
      }}
    >
      {children}
    </AuthOrgContext.Provider>
  );
}

export function useAuthOrg(): AuthOrgValue {
  const ctx = useContext(AuthOrgContext);
  if (!ctx) throw new Error("useAuthOrg must be used inside AuthOrgProvider");
  return ctx;
}

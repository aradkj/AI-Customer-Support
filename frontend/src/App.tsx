import { useState } from "react";
import { AuthOrgProvider, useAuthOrg } from "./context/AuthOrgContext";
import { STRINGS } from "./i18n/strings";
import { AIConfigPage } from "./pages/AIConfigPage";
import { AuthPage } from "./pages/AuthPage";
import { ChatPage } from "./pages/ChatPage";
import { CustomerTicketsPage } from "./pages/CustomerTicketsPage";
import { DashboardPage } from "./pages/DashboardPage";
import { IntegrationsPage } from "./pages/IntegrationsPage";
import { KnowledgeBasePage } from "./pages/KnowledgeBasePage";
import { OperatorInboxPage } from "./pages/OperatorInboxPage";
import { OrganizationsPage } from "./pages/OrganizationsPage";

type RouteKey =
  | "chat"
  | "my_tickets"
  | "inbox"
  | "dashboard"
  | "knowledge"
  | "ai"
  | "integrations"
  | "orgs";

function WorkspaceShell() {
  const {
    user,
    orgs,
    activeOrg,
    activeRole,
    locale,
    setLocale,
    setActiveOrgId,
    logout,
    isOperator,
    isSupervisorPlus,
    isAdminPlus,
  } = useAuthOrg();
  const [route, setRoute] = useState<RouteKey>("chat");
  const t = STRINGS[locale];

  if (!user) return <AuthPage />;

  const navItems: Array<{ key: RouteKey; label: string; visible: boolean }> = [
    { key: "chat", label: t.navChat, visible: true },
    { key: "my_tickets", label: t.navMyTickets, visible: true },
    { key: "inbox", label: t.navInbox, visible: isOperator },
    { key: "dashboard", label: t.navDashboard, visible: isSupervisorPlus },
    { key: "knowledge", label: t.navKnowledge, visible: isSupervisorPlus },
    { key: "ai", label: t.navAI, visible: isAdminPlus },
    { key: "integrations", label: t.navIntegrations, visible: isAdminPlus },
    { key: "orgs", label: t.navOrgs, visible: true },
  ];

  const activeOrgId = activeOrg?.id ?? "";
  // Remount tenant views whenever activeOrgId changes so ZERO cross-org state persists.
  const viewKey = `${activeOrgId}:${route}`;

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">{t.appName}</div>
        <div className="sidebar-section-label">{t.organization}</div>
        <select
          className="org-select"
          value={activeOrgId}
          onChange={(e) => setActiveOrgId(e.target.value)}
          aria-label={t.organization}
        >
          {orgs.map((o) => (
            <option key={o.id} value={o.id}>
              {o.name}
            </option>
          ))}
        </select>

        <nav className="nav-list" aria-label="Main navigation">
          {navItems
            .filter((n) => n.visible)
            .map((item) => (
              <button
                key={item.key}
                type="button"
                className={`nav-btn ${route === item.key ? "active" : ""}`}
                onClick={() => setRoute(item.key)}
              >
                {item.label}
              </button>
            ))}
        </nav>

        <div className="sidebar-footer">
          <div>
            <strong>{user.full_name}</strong>
            <div className="muted" style={{ color: "#94a3b8" }}>
              {activeRole ?? "—"}
            </div>
          </div>
          <button type="button" className="btn btn-sm" onClick={() => void logout()}>
            {t.logout}
          </button>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <h1 className="topbar-title">
            {navItems.find((n) => n.key === route)?.label ?? t.appName}
          </h1>
          <div className="topbar-actions">
            {activeOrg && <span className="badge badge-info">{activeOrg.name}</span>}
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setLocale(locale === "en" ? "fa" : "en")}
            >
              {locale === "en" ? "فارسی (RTL)" : "English (LTR)"}
            </button>
          </div>
        </header>

        <main className="content">
          {!activeOrgId ? (
            route === "orgs" ? (
              <OrganizationsPage orgId="" />
            ) : (
              <div className="card">
                <p style={{ marginTop: 0 }}>Create or join an organization to begin.</p>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => setRoute("orgs")}
                >
                  + {t.navOrgs}
                </button>
              </div>
            )
          ) : (
            <div key={viewKey}>
              {route === "chat" && (
                <ChatPage
                  orgId={activeOrgId}
                  onOpenTickets={() => setRoute(isOperator ? "inbox" : "my_tickets")}
                />
              )}
              {route === "my_tickets" && <CustomerTicketsPage orgId={activeOrgId} />}
              {route === "inbox" && <OperatorInboxPage orgId={activeOrgId} />}
              {route === "dashboard" && <DashboardPage orgId={activeOrgId} />}
              {route === "knowledge" && <KnowledgeBasePage orgId={activeOrgId} />}
              {route === "ai" && <AIConfigPage orgId={activeOrgId} />}
              {route === "integrations" && <IntegrationsPage orgId={activeOrgId} />}
              {route === "orgs" && <OrganizationsPage orgId={activeOrgId} />}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}

export function App() {
  return (
    <AuthOrgProvider>
      <WorkspaceShell />
    </AuthOrgProvider>
  );
}

export default App;

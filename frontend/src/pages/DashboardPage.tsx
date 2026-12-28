import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorBanner } from "../components/States";
import type { AnalyticsOverview } from "../types/api";

export function DashboardPage({ orgId }: { orgId: string }) {
  const [data, setData] = useState<AnalyticsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setData(await api.analyticsOverview(orgId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load analytics.");
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (error) return <ErrorBanner message={error} onRetry={load} />;
  if (!data) return <div className="card">Loading live analytics...</div>;

  return (
    <div>
      <div className="grid-4" style={{ marginBottom: "1rem" }}>
        <div className="card">
          <div className="muted">Total Tickets</div>
          <div className="kpi-value">{data.total_tickets}</div>
        </div>
        <div className="card">
          <div className="muted">Open / Unresolved</div>
          <div className="kpi-value">{data.open_unresolved_tickets}</div>
        </div>
        <div className="card">
          <div className="muted">Escalations</div>
          <div className="kpi-value">{data.total_escalations}</div>
        </div>
        <div className="card">
          <div className="muted">AI Requests (Tokens)</div>
          <div className="kpi-value">
            {data.ai_total_requests} <span className="muted">({data.ai_total_tokens})</span>
          </div>
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Tickets by Status</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Count</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.tickets_by_status).map(([k, v]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td>{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Documents & Knowledge Base</h3>
          <p className="muted">Collections: {data.total_collections}</p>
          <table className="table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Count</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.documents_by_status).map(([k, v]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td>{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

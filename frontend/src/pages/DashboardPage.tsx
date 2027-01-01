import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorBanner, StatusBadge } from "../components/States";
import type { AnalyticsOverview, ReadinessResponse } from "../types/api";

export function DashboardPage({ orgId }: { orgId: string }) {
  const [data, setData] = useState<AnalyticsOverview | null>(null);
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [overview, ready] = await Promise.all([
        api.analyticsOverview(orgId),
        api.readiness().catch(() => null),
      ]);
      setData(overview);
      setReadiness(ready);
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
          <div className="muted">Open / Unresolved</div>
          <div className="kpi-value">{data.open_unresolved_tickets}</div>
          <div className="muted" style={{ fontSize: "0.8rem" }}>
            Total: {data.total_tickets} · Unassigned: {data.unassigned_tickets}
          </div>
        </div>
        <div className="card">
          <div className="muted">Active Conversations</div>
          <div className="kpi-value">{data.active_conversations}</div>
          <div className="muted" style={{ fontSize: "0.8rem" }}>
            Handoff queue: {data.handoff_conversations}
          </div>
        </div>
        <div className="card">
          <div className="muted">Escalations</div>
          <div className="kpi-value">{data.total_escalations}</div>
          <div className="muted" style={{ fontSize: "0.8rem" }}>
            Failed docs: {data.failed_documents}
          </div>
        </div>
        <div className="card">
          <div className="muted">AI Requests</div>
          <div className="kpi-value">{data.ai_total_requests}</div>
          <div className="muted" style={{ fontSize: "0.8rem" }}>
            Tokens: {data.ai_total_tokens} · Failed: {data.ai_failed_requests}
            {data.ai_avg_latency_ms !== null ? ` · ${data.ai_avg_latency_ms}ms avg` : ""}
          </div>
        </div>
      </div>

      <div className="grid-2" style={{ marginBottom: "1rem" }}>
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
          <h3 style={{ marginTop: 0 }}>Tickets by Priority</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Priority</th>
                <th>Count</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.tickets_by_priority).map(([k, v]) => (
                <tr key={k}>
                  <td>
                    <StatusBadge value={k} />
                  </td>
                  <td>{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="grid-2" style={{ marginBottom: "1rem" }}>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Documents &amp; Knowledge Base</h3>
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

        <div className="card">
          <h3 style={{ marginTop: 0 }}>System Readiness</h3>
          {!readiness ? (
            <p className="muted">Readiness probe unavailable.</p>
          ) : (
            <>
              <div className="row" style={{ marginBottom: "0.5rem" }}>
                <strong>Overall:</strong>
                <StatusBadge value={readiness.status} />
                <span className="muted">v{readiness.version}</span>
              </div>
              <table className="table">
                <thead>
                  <tr>
                    <th>Dependency</th>
                    <th>Status</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(readiness.dependencies).map(([name, dep]) => (
                    <tr key={name}>
                      <td>{name}</td>
                      <td>
                        <StatusBadge value={dep.status} />
                      </td>
                      <td className="muted" style={{ fontSize: "0.82rem" }}>
                        {dep.detail}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      </div>

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Operator Workload</h3>
          {data.operator_workload.length === 0 ? (
            <p className="muted">No active tickets assigned.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Operator</th>
                  <th>Active Tickets</th>
                </tr>
              </thead>
              <tbody>
                {data.operator_workload.map((w) => (
                  <tr key={w.assignee_user_id ?? "unassigned"}>
                    <td>{w.assignee_user_id ?? "Unassigned"}</td>
                    <td>{w.ticket_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>Recent Activity</h3>
          {data.recent_activity.length === 0 ? (
            <p className="muted">No recent audit events.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Outcome</th>
                  <th>Time</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_activity.map((ev) => (
                  <tr key={ev.id}>
                    <td>
                      <strong>{ev.action}</strong>
                      <div className="muted" style={{ fontSize: "0.78rem" }}>
                        {ev.target_type}
                      </div>
                    </td>
                    <td>
                      <StatusBadge value={ev.outcome} />
                    </td>
                    <td className="muted" style={{ fontSize: "0.78rem" }}>
                      {new Date(ev.created_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}

import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import type { IntegrationInstance, WebhookDelivery } from "../types/api";

export function IntegrationsPage({ orgId }: { orgId: string }) {
  const [items, setItems] = useState<IntegrationInstance[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([]);
  const [name, setName] = useState("");
  const [providerType, setProviderType] = useState<"webhook" | "reference_echo">("reference_echo");
  const [endpointUrl, setEndpointUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [rotatedSecret, setRotatedSecret] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await api.listIntegrations(orgId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load integrations.");
    }
  }, [orgId]);

  const loadDeliveries = useCallback(
    async (id: string) => {
      try {
        setDeliveries(await api.listDeliveries(orgId, id));
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load deliveries.");
      }
    },
    [orgId],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (selectedId) void loadDeliveries(selectedId);
    else setDeliveries([]);
  }, [selectedId, loadDeliveries]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await api.createIntegration(orgId, {
        provider_type: providerType,
        name: name.trim(),
        endpoint_url: providerType === "webhook" ? endpointUrl.trim() : undefined,
        signing_secret: secret.trim() || undefined,
      });
      setName("");
      setEndpointUrl("");
      setSecret("");
      setNotice(`Integration "${created.name}" created.`);
      setSelectedId(created.id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create integration.");
    }
  }

  async function handleToggle(item: IntegrationInstance) {
    setError(null);
    const next = item.status === "active" ? "disabled" : "active";
    try {
      await api.updateIntegration(orgId, item.id, { status: next });
      setNotice(`Integration "${item.name}" is now ${next}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update status.");
    }
  }

  async function handleRotate(item: IntegrationInstance) {
    setError(null);
    setRotatedSecret(null);
    try {
      const res = await api.rotateIntegrationSecret(orgId, item.id);
      setRotatedSecret(res.signing_secret);
      setNotice(`Signing secret rotated for "${item.name}". Copy it now — shown once.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to rotate secret.");
    }
  }

  async function handleTestEvent(item: IntegrationInstance) {
    setError(null);
    try {
      const d = await api.triggerTestEvent(orgId, item.id, "integration.test");
      setSelectedId(item.id);
      setNotice(`Test event status: ${d.status} (attempts: ${d.attempts}).`);
      await loadDeliveries(item.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to dispatch test event.");
    }
  }

  async function handleDelete(item: IntegrationInstance) {
    if (!window.confirm(`Delete integration "${item.name}"?`)) return;
    setError(null);
    try {
      await api.deleteIntegration(orgId, item.id);
      if (selectedId === item.id) setSelectedId(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete integration.");
    }
  }

  return (
    <div>
      {error && <ErrorBanner message={error} onRetry={load} />}
      {notice && <div className="alert alert-info">{notice}</div>}
      {rotatedSecret && (
        <div className="alert alert-warning">
          <strong>One-time signing secret:</strong> <code>{rotatedSecret}</code>
        </div>
      )}

      <div className="card" style={{ marginBottom: "1rem" }}>
        <h3 style={{ marginTop: 0 }}>Add Integration</h3>
        <form onSubmit={handleCreate} className="grid-2">
          <div className="field">
            <label htmlFor="int-name">Name</label>
            <input
              id="int-name"
              className="input"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="int-type">Type</label>
            <select
              id="int-type"
              className="select"
              value={providerType}
              onChange={(e) => setProviderType(e.target.value as "webhook" | "reference_echo")}
            >
              <option value="reference_echo">Reference Echo Adapter</option>
              <option value="webhook">Outbound / Inbound Webhook (HMAC + Pinned-IP SSRF)</option>
            </select>
          </div>
          {providerType === "webhook" && (
            <div className="field">
              <label htmlFor="int-url">Endpoint URL (HTTPS)</label>
              <input
                id="int-url"
                className="input"
                placeholder="https://example.com/webhooks/support"
                value={endpointUrl}
                onChange={(e) => setEndpointUrl(e.target.value)}
                required
              />
            </div>
          )}
          <div className="field">
            <label htmlFor="int-secret">Signing Secret (write-only, min 32 chars)</label>
            <input
              id="int-secret"
              type="password"
              className="input"
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              minLength={32}
            />
          </div>
          <div>
            <button type="submit" className="btn btn-primary">
              + Create Integration
            </button>
          </div>
        </form>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Configured Integrations</h3>
        {items.length === 0 ? (
          <EmptyState message="No integrations configured." />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Status</th>
                <th>Secret</th>
                <th>Health</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id}>
                  <td>{item.name}</td>
                  <td>{item.provider_type}</td>
                  <td>
                    <StatusBadge value={item.status} />
                  </td>
                  <td>{item.secret_hint ?? "—"}</td>
                  <td>
                    <StatusBadge value={item.last_health_state} />
                    {item.last_error && (
                      <div className="muted" style={{ fontSize: "0.75rem" }}>
                        {item.last_error}
                      </div>
                    )}
                  </td>
                  <td className="row">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleTestEvent(item)}
                    >
                      Test Event
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setSelectedId(item.id)}
                    >
                      Deliveries
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleToggle(item)}
                    >
                      {item.status === "active" ? "Disable" : "Enable"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleRotate(item)}
                    >
                      Rotate Secret
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void api.checkIntegrationHealth(orgId, item.id).then(load)}
                    >
                      Check Health
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => void handleDelete(item)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {selectedId && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>Delivery History</h3>
          {deliveries.length === 0 ? (
            <EmptyState message="No deliveries yet." />
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Event</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>HTTP</th>
                  <th>Error</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {deliveries.map((d) => (
                  <tr key={d.id}>
                    <td>{d.event_type}</td>
                    <td>
                      <StatusBadge value={d.status} />
                    </td>
                    <td>
                      {d.attempts} / {d.max_attempts}
                    </td>
                    <td>{d.http_status ?? "—"}</td>
                    <td>{d.last_error ?? "—"}</td>
                    <td>
                      {d.status === "failed" && d.attempts < d.max_attempts && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            void api
                              .retryDelivery(orgId, selectedId, d.id)
                              .then(() => loadDeliveries(selectedId))
                          }
                        >
                          Retry
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}

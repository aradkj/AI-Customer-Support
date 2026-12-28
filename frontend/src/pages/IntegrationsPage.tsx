import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import type { IntegrationInstance } from "../types/api";

export function IntegrationsPage({ orgId }: { orgId: string }) {
  const [items, setItems] = useState<IntegrationInstance[]>([]);
  const [name, setName] = useState("");
  const [providerType, setProviderType] = useState<"webhook" | "reference_echo">("reference_echo");
  const [endpointUrl, setEndpointUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await api.listIntegrations(orgId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load integrations.");
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api.createIntegration(orgId, {
        provider_type: providerType,
        name: name.trim(),
        endpoint_url: providerType === "webhook" ? endpointUrl.trim() : undefined,
        signing_secret: secret.trim() || undefined,
      });
      setName("");
      setEndpointUrl("");
      setSecret("");
      void load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create integration.");
    }
  }

  return (
    <div>
      {error && <ErrorBanner message={error} onRetry={load} />}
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
              onChange={(e) =>
                setProviderType(e.target.value as "webhook" | "reference_echo")
              }
            >
              <option value="reference_echo">Reference Echo Adapter</option>
              <option value="webhook">Outbound / Inbound Webhook (HMAC + SSRF)</option>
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
            <label htmlFor="int-secret">Signing Secret (write-only, min 8 chars)</label>
            <input
              id="int-secret"
              type="password"
              className="input"
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              minLength={8}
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
                  <td>{item.secret_hint ?? "—"}</td>
                  <td>
                    <StatusBadge value={item.last_health_state} />
                  </td>
                  <td className="row">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() =>
                        void api.checkIntegrationHealth(orgId, item.id).then(load)
                      }
                    >
                      Check Health
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() =>
                        void api.deleteIntegration(orgId, item.id).then(load)
                      }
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
    </div>
  );
}

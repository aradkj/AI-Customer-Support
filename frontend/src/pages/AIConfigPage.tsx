import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { ErrorBanner } from "../components/States";
import type { OrgAIConfig } from "../types/api";

export function AIConfigPage({ orgId }: { orgId: string }) {
  const [config, setConfig] = useState<OrgAIConfig | null>(null);
  const [chatModel, setChatModel] = useState("");
  const [allowFallback, setAllowFallback] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const cfg = await api.getAIConfig(orgId);
      setConfig(cfg);
      setChatModel(cfg.preferred_chat_model ?? "");
      setAllowFallback(cfg.allow_cloud_fallback);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load AI configuration.");
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    try {
      const updated = await api.updateAIConfig(orgId, {
        preferred_chat_model: chatModel || null,
        allow_cloud_fallback: allowFallback,
      });
      setConfig(updated);
      setSaved(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save AI configuration.");
    }
  }

  return (
    <div className="card" style={{ maxWidth: "640px" }}>
      <h2 style={{ marginTop: 0 }}>Organization AI Configuration</h2>
      <p className="muted">
        Server-side privacy policies (LOCAL_ONLY, CLOUD_ALLOWED, HYBRID_WITH_DATA_RESTRICTIONS)
        are always enforced before routing.
      </p>
      {error && <ErrorBanner message={error} onRetry={load} />}
      {saved && <div className="alert alert-info">Configuration saved.</div>}
      {config && (
        <form onSubmit={handleSave}>
          <div className="field">
            <label htmlFor="chat-model">Preferred Chat Model</label>
            <input
              id="chat-model"
              className="input"
              value={chatModel}
              onChange={(e) => setChatModel(e.target.value)}
            />
          </div>
          <div className="field">
            <label>
              <input
                type="checkbox"
                checked={allowFallback}
                onChange={(e) => setAllowFallback(e.target.checked)}
              />{" "}
              Allow cloud fallback (only when organization data-transfer policy permits)
            </label>
          </div>
          <p className="muted">
            Embedding model: <strong>{config.preferred_embedding_model ?? "unconfigured"}</strong>
          </p>
          <button type="submit" className="btn btn-primary">
            Save Configuration
          </button>
        </form>
      )}
    </div>
  );
}

import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import { useAuthOrg } from "../context/AuthOrgContext";
import { STRINGS } from "../i18n/strings";
import type { Conversation, ConversationMessage, SendMessageResponse } from "../types/api";

export function ChatPage({ orgId }: { orgId: string }) {
  const { locale } = useAuthOrg();
  const t = STRINGS[locale];
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [lastResult, setLastResult] = useState<SendMessageResponse | null>(null);
  const [subject, setSubject] = useState("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const loadConvs = useCallback(async () => {
    try {
      const list = await api.listConversations(orgId);
      setConvs(list);
      if (!selectedId && list.length > 0) setSelectedId(list[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load conversations.");
    }
  }, [orgId, selectedId]);

  useEffect(() => {
    void loadConvs();
  }, [loadConvs]);

  useEffect(() => {
    if (!selectedId) {
      setMessages([]);
      return;
    }
    api
      .listConversationMessages(orgId, selectedId)
      .then(setMessages)
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load messages."));
  }, [orgId, selectedId]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const created = await api.createConversation(orgId, subject || t.newConversation, locale);
      setSubject("");
      setConvs((prev) => [created, ...prev]);
      setSelectedId(created.id);
      setLastResult(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create conversation.");
    }
  }

  async function handleSend(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedId || !draft.trim()) return;
    setError(null);
    setSending(true);
    try {
      const res = await api.sendChatMessage(orgId, selectedId, draft.trim());
      setDraft("");
      setLastResult(res);
      setMessages((prev) => [...prev, res.customer_message, res.assistant_message]);
      void loadConvs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSending(false);
    }
  }

  const activeConv = convs.find((c) => c.id === selectedId) ?? null;

  return (
    <div className="split-layout">
      <div className="card">
        <form onSubmit={handleCreate} style={{ marginBottom: "1rem" }}>
          <div className="field">
            <label htmlFor="conv-subject">{t.newConversation}</label>
            <input
              id="conv-subject"
              className="input"
              placeholder={locale === "fa" ? "موضوع گفتگو..." : "Conversation subject..."}
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary btn-sm" style={{ width: "100%" }}>
            + {t.newConversation}
          </button>
        </form>
        {convs.length === 0 ? (
          <EmptyState message={t.noData} />
        ) : (
          convs.map((c) => (
            <button
              key={c.id}
              type="button"
              className={`list-item ${c.id === selectedId ? "selected" : ""}`}
              onClick={() => {
                setSelectedId(c.id);
                setLastResult(null);
              }}
            >
              <div style={{ fontWeight: 600 }}>{c.subject || t.newConversation}</div>
              <div className="row" style={{ marginTop: "0.25rem" }}>
                <StatusBadge value={c.status} />
                <span className="muted">{c.language.toUpperCase()}</span>
              </div>
            </button>
          ))
        )}
      </div>

      <div className="card">
        {error && <ErrorBanner message={error} onRetry={loadConvs} />}
        {!activeConv ? (
          <EmptyState message={t.noData} />
        ) : (
          <>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: "1rem" }}>
              <h2 style={{ margin: 0, fontSize: "1.05rem" }}>
                {activeConv.subject || t.newConversation}
              </h2>
              <StatusBadge value={activeConv.status} />
            </div>

            {lastResult && (
              <div className="alert alert-info">
                <div className="row">
                  <strong>Outcome:</strong>
                  <StatusBadge value={lastResult.execution.outcome} />
                  <span className="muted">Evidence: {lastResult.execution.evidence_outcome}</span>
                </div>
                {lastResult.handoff_ticket_number && (
                  <div style={{ marginTop: "0.35rem" }}>
                    <strong>Ticket {lastResult.handoff_ticket_number}</strong> (
                    {lastResult.ticket_creation_status}) — {t.honestHandoffNotice}
                  </div>
                )}
                {lastResult.ticket_creation_status === "failed" && (
                  <div style={{ marginTop: "0.35rem", color: "#b91c1c" }}>
                    Automatic handoff ticket creation failed. Your message was saved.
                  </div>
                )}
              </div>
            )}

            <div style={{ maxHeight: "460px", overflowY: "auto", marginBottom: "1rem" }}>
              {messages.length === 0 ? (
                <EmptyState message={t.noData} />
              ) : (
                messages.map((m) => (
                  <div
                    key={m.id}
                    className={`message-bubble ${m.role === "customer" ? "customer" : ""}`}
                  >
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong style={{ fontSize: "0.8rem" }}>{m.role}</strong>
                      <span className="muted" style={{ fontSize: "0.75rem" }}>
                        {new Date(m.created_at).toLocaleString()}
                      </span>
                    </div>
                    <div style={{ marginTop: "0.35rem", whiteSpace: "pre-wrap" }}>{m.content}</div>
                    {m.citations_json && m.citations_json.length > 0 && (
                      <div className="row" style={{ marginTop: "0.5rem" }}>
                        {m.citations_json.map((cit) => (
                          <span key={cit.citation_id} className="badge badge-info">
                            {cit.display_name || cit.citation_id}
                            {cit.version_number ? ` v${cit.version_number}` : ""}
                            {cit.page_number ? ` p.${cit.page_number}` : ""}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>

            <form onSubmit={handleSend} className="row">
              <input
                className="input"
                style={{ flex: 1 }}
                placeholder={
                  locale === "fa" ? "پیام خود را بنویسید..." : "Ask a support question..."
                }
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                disabled={sending || activeConv.status === "closed"}
              />
              <button
                type="submit"
                className="btn btn-primary"
                disabled={sending || !draft.trim() || activeConv.status === "closed"}
              >
                {sending ? t.loading : t.send}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}

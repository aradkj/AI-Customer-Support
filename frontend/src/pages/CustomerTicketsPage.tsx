import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import { useAuthOrg } from "../context/AuthOrgContext";
import { STRINGS } from "../i18n/strings";
import type { Ticket, TicketMessage } from "../types/api";

export function CustomerTicketsPage({ orgId }: { orgId: string }) {
  const { locale } = useAuthOrg();
  const t = STRINGS[locale];
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [selected, setSelected] = useState<Ticket | null>(null);
  const [messages, setMessages] = useState<TicketMessage[]>([]);
  const [reply, setReply] = useState("");
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await api.listMyTickets(orgId);
      setTickets(res.items);
      if (res.items.length > 0 && !selected) setSelected(res.items[0]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load tickets.");
    }
  }, [orgId, selected]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!selected) {
      setMessages([]);
      return;
    }
    api
      .listTicketMessages(orgId, selected.id)
      .then(setMessages)
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load messages."));
  }, [orgId, selected]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const created = await api.createTicket(orgId, { subject, description });
      setSubject("");
      setDescription("");
      setTickets((prev) => [created, ...prev]);
      setSelected(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create ticket.");
    }
  }

  async function handleReply(e: React.FormEvent) {
    e.preventDefault();
    if (!selected || !reply.trim()) return;
    setError(null);
    try {
      const msg = await api.addCustomerReply(orgId, selected.id, reply.trim());
      setReply("");
      setMessages((prev) => [...prev, msg]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send reply.");
    }
  }

  async function handleReopen() {
    if (!selected) return;
    setError(null);
    try {
      const updated = await api.reopenTicket(orgId, selected.id, "Customer requested reopen");
      setSelected(updated);
      void load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reopen ticket.");
    }
  }

  return (
    <div className="split-layout">
      <div className="card">
        <form onSubmit={handleCreate} style={{ marginBottom: "1rem" }}>
          <div className="field">
            <label htmlFor="t-subj">Subject</label>
            <input
              id="t-subj"
              className="input"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="t-desc">Description</label>
            <textarea
              id="t-desc"
              className="textarea"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-primary btn-sm" style={{ width: "100%" }}>
            + Create Ticket
          </button>
        </form>
        {tickets.length === 0 ? (
          <EmptyState message={t.noData} />
        ) : (
          tickets.map((tk) => (
            <button
              key={tk.id}
              type="button"
              className={`list-item ${selected?.id === tk.id ? "selected" : ""}`}
              onClick={() => setSelected(tk)}
            >
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>{tk.ticket_number}</strong>
                <StatusBadge value={tk.status} />
              </div>
              <div className="muted" style={{ marginTop: "0.25rem" }}>
                {tk.subject}
              </div>
            </button>
          ))
        )}
      </div>

      <div className="card">
        {error && <ErrorBanner message={error} onRetry={load} />}
        {!selected ? (
          <EmptyState message={t.noData} />
        ) : (
          <>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
              <div>
                <h2 style={{ margin: 0, fontSize: "1.05rem" }}>
                  {selected.ticket_number} — {selected.subject}
                </h2>
                <div className="row" style={{ marginTop: "0.35rem" }}>
                  <StatusBadge value={selected.status} />
                  <StatusBadge value={selected.priority} />
                  <span className="badge">{selected.category}</span>
                </div>
              </div>
              {(selected.status === "resolved" || selected.status === "closed") && (
                <button type="button" className="btn btn-sm" onClick={handleReopen}>
                  Reopen
                </button>
              )}
            </div>

            <div style={{ maxHeight: "420px", overflowY: "auto", marginBottom: "1rem" }}>
              {messages.map((m) => (
                <div
                  key={m.id}
                  className={`message-bubble ${m.message_type === "customer_reply" ? "customer" : ""}`}
                >
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <strong style={{ fontSize: "0.8rem" }}>{m.message_type}</strong>
                    <span className="muted" style={{ fontSize: "0.75rem" }}>
                      {new Date(m.created_at).toLocaleString()}
                    </span>
                  </div>
                  <div style={{ marginTop: "0.35rem", whiteSpace: "pre-wrap" }}>{m.content}</div>
                </div>
              ))}
            </div>

            <form onSubmit={handleReply} className="row">
              <input
                className="input"
                style={{ flex: 1 }}
                placeholder="Write a reply..."
                value={reply}
                onChange={(e) => setReply(e.target.value)}
                disabled={selected.status === "closed"}
              />
              <button
                type="submit"
                className="btn btn-primary"
                disabled={selected.status === "closed" || !reply.trim()}
              >
                {t.send}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}

import React, { useCallback, useEffect, useState } from "react";
import { AppApiError, api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import { useAuthOrg } from "../context/AuthOrgContext";
import { STRINGS } from "../i18n/strings";
import type { Membership, Ticket, TicketHistory } from "../types/api";

export function OperatorInboxPage({ orgId }: { orgId: string }) {
  const { locale, isSupervisorPlus } = useAuthOrg();
  const t = STRINGS[locale];
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [members, setMembers] = useState<Membership[]>([]);
  const [statusFilter, setStatusFilter] = useState("");
  const [priorityFilter, setPriorityFilter] = useState("");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [history, setHistory] = useState<TicketHistory | null>(null);
  const [msgDraft, setMsgDraft] = useState("");
  const [msgMode, setMsgMode] = useState<"reply" | "internal">("reply");
  const [assigneeId, setAssigneeId] = useState("");
  const [error, setError] = useState<string | null>(null);

  const loadQueue = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      if (statusFilter) params.set("status", statusFilter);
      if (priorityFilter) params.set("priority", priorityFilter);
      if (search.trim()) params.set("q", search.trim());
      const res = await api.listTickets(orgId, params);
      setTickets(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load ticket inbox.");
    }
  }, [orgId, statusFilter, priorityFilter, search]);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        const h = await api.getTicketHistory(orgId, id);
        setHistory(h);
        setAssigneeId(h.ticket.assigned_to_user_id ?? "");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load ticket detail.");
      }
    },
    [orgId],
  );

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  useEffect(() => {
    api
      .listMembers(orgId)
      .then((res) => setMembers(res.items.filter((m) => m.role !== "viewer")))
      .catch(() => {});
  }, [orgId]);

  useEffect(() => {
    if (selectedId) void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  async function runAction(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      if (selectedId) await loadDetail(selectedId);
      await loadQueue();
    } catch (err) {
      if (err instanceof AppApiError && err.code === "ticket_version_conflict") {
        setError(t.conflictReload);
        if (selectedId) await loadDetail(selectedId);
      } else {
        setError(err instanceof Error ? err.message : "Action failed.");
      }
    }
  }

  async function handleSendMessage(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedId || !msgDraft.trim()) return;
    await runAction(async () => {
      if (msgMode === "internal") {
        await api.addInternalNote(orgId, selectedId, msgDraft.trim());
      } else {
        await api.addOperatorReply(orgId, selectedId, msgDraft.trim());
      }
      setMsgDraft("");
    });
  }

  const tk = history?.ticket ?? null;

  return (
    <div className="split-layout">
      <div className="card">
        <div className="field">
          <input
            className="input"
            placeholder="Search ticket # or subject..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="row" style={{ marginBottom: "0.75rem" }}>
          <select
            className="select"
            style={{ flex: 1 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="open">open</option>
            <option value="assigned">assigned</option>
            <option value="in_progress">in_progress</option>
            <option value="waiting_for_customer">waiting_for_customer</option>
            <option value="waiting_for_internal_review">waiting_for_internal_review</option>
            <option value="resolved">resolved</option>
            <option value="closed">closed</option>
          </select>
          <select
            className="select"
            style={{ flex: 1 }}
            value={priorityFilter}
            onChange={(e) => setPriorityFilter(e.target.value)}
          >
            <option value="">All priorities</option>
            <option value="low">low</option>
            <option value="normal">normal</option>
            <option value="high">high</option>
            <option value="urgent">urgent</option>
          </select>
        </div>
        {tickets.length === 0 ? (
          <EmptyState message={t.noData} />
        ) : (
          tickets.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`list-item ${item.id === selectedId ? "selected" : ""}`}
              onClick={() => setSelectedId(item.id)}
            >
              <div className="row" style={{ justifyContent: "space-between" }}>
                <strong>{item.ticket_number}</strong>
                <StatusBadge value={item.priority} />
              </div>
              <div style={{ margin: "0.2rem 0" }}>{item.subject}</div>
              <StatusBadge value={item.status} />
            </button>
          ))
        )}
      </div>

      <div className="card">
        {error && <ErrorBanner message={error} onRetry={loadQueue} />}
        {!tk || !history ? (
          <EmptyState message="Select a ticket from the queue." />
        ) : (
          <>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
              <div>
                <h2 style={{ margin: 0, fontSize: "1.1rem" }}>
                  {tk.ticket_number} — {tk.subject}
                </h2>
                <div className="row" style={{ marginTop: "0.35rem" }}>
                  <StatusBadge value={tk.status} />
                  <StatusBadge value={tk.priority} />
                  <span className="badge">{tk.source}</span>
                  <span className="badge">v{tk.version}</span>
                </div>
              </div>
              <div className="row">
                {tk.status !== "resolved" && tk.status !== "closed" && (
                  <>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() =>
                        void runAction(() =>
                          api.escalateTicket(orgId, tk.id, "Escalated by operator", "high", tk.version),
                        )
                      }
                    >
                      Escalate
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={() =>
                        void runAction(() => api.resolveTicket(orgId, tk.id, tk.version))
                      }
                    >
                      Resolve
                    </button>
                  </>
                )}
                {tk.status === "resolved" && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => void runAction(() => api.closeTicket(orgId, tk.id, tk.version))}
                  >
                    Close
                  </button>
                )}
              </div>
            </div>

            {tk.handoff_summary && (
              <div className="alert alert-warning">
                <strong>AI Handoff ({tk.handoff_reason}):</strong> {tk.handoff_summary}
              </div>
            )}

            {isSupervisorPlus && tk.status !== "closed" && (
              <div className="row" style={{ marginBottom: "0.9rem" }}>
                <select
                  className="select"
                  style={{ maxWidth: "240px" }}
                  value={assigneeId}
                  onChange={(e) => setAssigneeId(e.target.value)}
                >
                  <option value="">Unassigned</option>
                  {members.map((m) => (
                    <option key={m.user_id} value={m.user_id}>
                      {m.user_email || m.user_id} ({m.role})
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!assigneeId}
                  onClick={() =>
                    void runAction(() => api.assignTicket(orgId, tk.id, assigneeId, tk.version))
                  }
                >
                  Assign
                </button>
                {tk.assigned_to_user_id && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() =>
                      void runAction(() => api.unassignTicket(orgId, tk.id, tk.version))
                    }
                  >
                    Unassign
                  </button>
                )}
              </div>
            )}

            <div style={{ maxHeight: "360px", overflowY: "auto", marginBottom: "1rem" }}>
              {history.messages.map((m) => (
                <div
                  key={m.id}
                  className={`message-bubble ${
                    m.is_internal
                      ? "internal"
                      : m.message_type === "customer_reply"
                        ? "customer"
                        : ""
                  }`}
                >
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <strong style={{ fontSize: "0.8rem" }}>
                      {m.is_internal ? "PRIVATE INTERNAL NOTE" : m.message_type}
                    </strong>
                    <span className="muted" style={{ fontSize: "0.75rem" }}>
                      {new Date(m.created_at).toLocaleString()}
                    </span>
                  </div>
                  <div style={{ marginTop: "0.35rem", whiteSpace: "pre-wrap" }}>{m.content}</div>
                </div>
              ))}
            </div>

            <form onSubmit={handleSendMessage}>
              <div className="row" style={{ marginBottom: "0.5rem" }}>
                <button
                  type="button"
                  className={`btn btn-sm ${msgMode === "reply" ? "btn-primary" : ""}`}
                  onClick={() => setMsgMode("reply")}
                >
                  {t.customerReply}
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${msgMode === "internal" ? "btn-primary" : ""}`}
                  onClick={() => setMsgMode("internal")}
                >
                  {t.internalNote}
                </button>
              </div>
              <textarea
                className="textarea"
                placeholder={
                  msgMode === "internal"
                    ? "Private note (never visible to customers)..."
                    : "Customer-visible reply..."
                }
                value={msgDraft}
                onChange={(e) => setMsgDraft(e.target.value)}
              />
              <button
                type="submit"
                className="btn btn-primary"
                style={{ marginTop: "0.5rem" }}
                disabled={!msgDraft.trim()}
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

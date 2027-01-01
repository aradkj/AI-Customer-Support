import React, { useCallback, useEffect, useRef, useState } from "react";
import { AppApiError, api } from "../api/client";
import { EmptyState, ErrorBanner, StatusBadge } from "../components/States";
import { useAuthOrg } from "../context/AuthOrgContext";
import { STRINGS } from "../i18n/strings";
import type { Membership, Ticket, TicketHistory } from "../types/api";

const STATUS_OPTIONS = [
  "open",
  "assigned",
  "in_progress",
  "waiting_for_customer",
  "waiting_for_internal_review",
  "resolved",
  "closed",
] as const;

// Mirrors backend ALLOWED_TICKET_TRANSITIONS in backend/app/modules/tickets/service.py.
// Backend remains the authoritative enforcer.
const ALLOWED_STATUS_TRANSITIONS: Record<string, readonly string[]> = {
  open: ["assigned", "in_progress", "waiting_for_customer", "waiting_for_internal_review", "resolved", "closed"],
  assigned: ["open", "in_progress", "waiting_for_customer", "waiting_for_internal_review", "resolved", "closed"],
  in_progress: ["assigned", "waiting_for_customer", "waiting_for_internal_review", "resolved", "closed"],
  waiting_for_customer: ["in_progress", "waiting_for_internal_review", "resolved", "closed"],
  waiting_for_internal_review: ["assigned", "in_progress", "waiting_for_customer", "resolved", "closed"],
  resolved: ["open", "in_progress", "closed"],
  closed: ["open"],
};

const PRIORITY_OPTIONS = ["low", "normal", "high", "urgent"] as const;

export function OperatorInboxPage({ orgId }: { orgId: string }) {
  const { locale, isSupervisorPlus } = useAuthOrg();
  const t = STRINGS[locale];
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [members, setMembers] = useState<Membership[]>([]);
  const [statusFilter, setStatusFilter] = useState("");
  const [priorityFilter, setPriorityFilter] = useState("");
  const [unassignedOnly, setUnassignedOnly] = useState(false);
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [history, setHistory] = useState<TicketHistory | null>(null);
  const [msgDraft, setMsgDraft] = useState("");
  const [msgMode, setMsgMode] = useState<"reply" | "internal">("reply");
  const [assigneeId, setAssigneeId] = useState("");
  const [escalateReason, setEscalateReason] = useState("");
  const [escalatePriority, setEscalatePriority] = useState("high");
  const [error, setError] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  selectedIdRef.current = selectedId;

  const loadQueue = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      if (statusFilter) params.set("status", statusFilter);
      if (priorityFilter) params.set("priority", priorityFilter);
      if (unassignedOnly) params.set("unassigned", "true");
      if (search.trim()) params.set("q", search.trim());
      const res = await api.listTickets(orgId, params);
      setTickets(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load ticket inbox.");
    }
  }, [orgId, statusFilter, priorityFilter, unassignedOnly, search]);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        const h = await api.getTicketHistory(orgId, id);
        if (selectedIdRef.current !== id) return;
        setHistory(h);
        setAssigneeId(h.ticket.assigned_to_user_id ?? "");
      } catch (err) {
        if (selectedIdRef.current !== id) return;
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
        <div className="row" style={{ marginBottom: "0.5rem" }}>
          <select
            className="select"
            aria-label="Filter by status"
            style={{ flex: 1 }}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            {STATUS_OPTIONS.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select
            className="select"
            aria-label="Filter by priority"
            style={{ flex: 1 }}
            value={priorityFilter}
            onChange={(e) => setPriorityFilter(e.target.value)}
          >
            <option value="">All priorities</option>
            {PRIORITY_OPTIONS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>
        <label className="row" style={{ marginBottom: "0.75rem", fontSize: "0.85rem" }}>
          <input
            type="checkbox"
            checked={unassignedOnly}
            onChange={(e) => setUnassignedOnly(e.target.checked)}
          />
          Unassigned only
        </label>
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
                  <span className="badge">{tk.category}</span>
                  <span className="badge">v{tk.version}</span>
                </div>
              </div>
              <div className="row">
                {tk.status !== "resolved" && tk.status !== "closed" && (
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={() =>
                      void runAction(() => api.resolveTicket(orgId, tk.id, tk.version))
                    }
                  >
                    Resolve
                  </button>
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
                {(tk.status === "resolved" || tk.status === "closed") && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() =>
                      void runAction(() =>
                        api.reopenTicket(orgId, tk.id, "Reopened by operator", tk.version),
                      )
                    }
                  >
                    Reopen
                  </button>
                )}
              </div>
            </div>

            {tk.handoff_summary && (
              <div className="alert alert-warning">
                <strong>AI Handoff ({tk.handoff_reason}):</strong> {tk.handoff_summary}
                {tk.conversation_id && (
                  <div className="muted" style={{ marginTop: "0.25rem", fontSize: "0.8rem" }}>
                    Conversation: {tk.conversation_id}
                  </div>
                )}
              </div>
            )}

            {tk.evidence_refs_json && tk.evidence_refs_json.length > 0 && (
              <div style={{ marginBottom: "0.75rem" }}>
                <div className="muted" style={{ fontSize: "0.8rem", marginBottom: "0.25rem" }}>
                  Linked Evidence & Citations
                </div>
                <div className="row">
                  {tk.evidence_refs_json.map((cit) => (
                    <span key={cit.citation_id} className="badge badge-info">
                      {cit.display_name || cit.citation_id}
                      {cit.version_number ? ` v${cit.version_number}` : ""}
                      {cit.page_number ? ` p.${cit.page_number}` : ""}
                    </span>
                  ))}
                </div>
              </div>
            )}

            <div className="row" style={{ marginBottom: "0.75rem", flexWrap: "wrap" }}>
              <select
                className="select"
                aria-label="Ticket priority"
                style={{ maxWidth: "150px" }}
                value={tk.priority}
                disabled={tk.status === "closed"}
                onChange={(e) =>
                  void runAction(() =>
                    api.updateTicketPriority(
                      orgId,
                      tk.id,
                      e.target.value,
                      "Priority updated by operator",
                      tk.version,
                    ),
                  )
                }
              >
                {PRIORITY_OPTIONS.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>

              <select
                className="select"
                aria-label="Transition status"
                style={{ maxWidth: "220px" }}
                value={tk.status}
                onChange={(e) => {
                  const next = e.target.value;
                  if (next === tk.status) return;
                  void runAction(() =>
                    api.transitionTicketStatus(
                      orgId,
                      tk.id,
                      next,
                      "Status updated by operator",
                      tk.version,
                    ),
                  );
                }}
              >
                {STATUS_OPTIONS.map((s) => {
                  const allowed =
                    s === tk.status || (ALLOWED_STATUS_TRANSITIONS[tk.status]?.includes(s) ?? false);
                  return (
                    <option key={s} value={s} disabled={!allowed}>
                      {s}
                    </option>
                  );
                })}
              </select>

              {isSupervisorPlus && tk.status !== "closed" && (
                <>
                  <select
                    className="select"
                    aria-label="Assign operator"
                    style={{ maxWidth: "220px" }}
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
                </>
              )}
            </div>

            {tk.status !== "resolved" && tk.status !== "closed" && (
              <div className="row" style={{ marginBottom: "0.9rem" }}>
                <input
                  className="input"
                  style={{ flex: 1 }}
                  placeholder="Escalation reason..."
                  value={escalateReason}
                  onChange={(e) => setEscalateReason(e.target.value)}
                />
                <select
                  className="select"
                  aria-label="Escalation priority"
                  style={{ maxWidth: "120px" }}
                  value={escalatePriority}
                  onChange={(e) => setEscalatePriority(e.target.value)}
                >
                  <option value="high">high</option>
                  <option value="urgent">urgent</option>
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() =>
                    void runAction(async () => {
                      await api.escalateTicket(
                        orgId,
                        tk.id,
                        escalateReason.trim() || "Escalated by operator",
                        escalatePriority,
                        tk.version,
                      );
                      setEscalateReason("");
                    })
                  }
                >
                  Escalate
                </button>
              </div>
            )}

            <div style={{ maxHeight: "340px", overflowY: "auto", marginBottom: "1rem" }}>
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

            <form onSubmit={handleSendMessage} style={{ marginBottom: "1rem" }}>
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

            {(history.assignments.length > 0 ||
              history.escalations.length > 0 ||
              history.messages.some((m) => m.message_type === "system_event")) && (
              <div style={{ borderTop: "1px solid #e2e8f0", paddingTop: "0.75rem" }}>
                <h3 style={{ margin: "0 0 0.5rem", fontSize: "0.95rem" }}>Activity Timeline</h3>
                {history.escalations.map((esc) => (
                  <div key={esc.id} className="muted" style={{ fontSize: "0.82rem", marginBottom: "0.25rem" }}>
                    Escalated ({esc.previous_priority} → {esc.new_priority}): {esc.reason} ·{" "}
                    {new Date(esc.created_at).toLocaleString()}
                  </div>
                ))}
                {history.assignments.map((a) => (
                  <div key={a.id} className="muted" style={{ fontSize: "0.82rem", marginBottom: "0.25rem" }}>
                    Assignment: {a.previous_assignee_id ?? "unassigned"} →{" "}
                    {a.new_assignee_id ?? "unassigned"} ({a.reason}) ·{" "}
                    {new Date(a.created_at).toLocaleString()}
                  </div>
                ))}
                {history.messages
                  .filter((m) => m.message_type === "system_event")
                  .map((ev) => (
                    <div
                      key={ev.id}
                      className="muted"
                      style={{ fontSize: "0.82rem", marginBottom: "0.25rem" }}
                    >
                      Event: {ev.content} · {new Date(ev.created_at).toLocaleString()}
                    </div>
                  ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

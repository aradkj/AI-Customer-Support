export function StatusBadge({ value }: { value: string }) {
  const v = value.toLowerCase();
  let cls = "badge";
  if (["answered", "delivered", "healthy", "indexed", "resolved", "active"].includes(v)) {
    cls = "badge badge-success";
  } else if (
    ["abstained", "clarification", "handoff_recommended", "waiting_for_customer", "high", "pending", "processing"].includes(v)
  ) {
    cls = "badge badge-warning";
  } else if (["refused", "failed", "urgent", "unhealthy", "error"].includes(v)) {
    cls = "badge badge-danger";
  } else if (["open", "assigned", "in_progress", "waiting_for_internal_review"].includes(v)) {
    cls = "badge badge-info";
  }
  return <span className={cls}>{value.replace(/_/g, " ")}</span>;
}

export function ErrorBanner({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div className="alert alert-error row" role="alert">
      <span style={{ flex: 1 }}>{message}</span>
      {onRetry && (
        <button type="button" className="btn btn-sm" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function EmptyState({ message }: { message: string }) {
  return <div className="empty-state">{message}</div>;
}

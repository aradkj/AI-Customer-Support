"""Lightweight, bounded-cardinality operational metrics registry (zero external deps).

Never uses tenant IDs, customer IDs, raw queries, or user-controlled strings as labels.
"""

import threading
import time
from collections import defaultdict


class MetricsRegistry:
    """Thread-safe bounded counters and latency aggregates for operational diagnostics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._http_requests: dict[tuple[str, str], int] = defaultdict(int)
        self._http_duration_sum_ms: float = 0.0
        self._http_duration_max_ms: float = 0.0
        self._http_total: int = 0
        self._http_errors_5xx: int = 0

    def record_http_request(self, *, method: str, status_code: int, duration_ms: float) -> None:
        safe_method = (
            method.upper()
            if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
            else "OTHER"
        )
        status_class = f"{status_code // 100}xx" if 100 <= status_code <= 599 else "other"
        with self._lock:
            self._http_requests[(safe_method, status_class)] += 1
            self._http_total += 1
            self._http_duration_sum_ms += max(0.0, duration_ms)
            if duration_ms > self._http_duration_max_ms:
                self._http_duration_max_ms = duration_ms
            if status_code >= 500:
                self._http_errors_5xx += 1

    def snapshot(self, *, sse_active_subscribers: int = 0) -> dict[str, object]:
        with self._lock:
            avg_ms = (
                round(self._http_duration_sum_ms / self._http_total, 2) if self._http_total else 0.0
            )
            by_key = {f"{m}:{sc}": c for (m, sc), c in sorted(self._http_requests.items())}
            return {
                "uptime_seconds": round(time.time() - self._started_at, 1),
                "http_requests_total": self._http_total,
                "http_errors_5xx_total": self._http_errors_5xx,
                "http_latency_avg_ms": avg_ms,
                "http_latency_max_ms": round(self._http_duration_max_ms, 2),
                "http_requests_by_method_status": by_key,
                "sse_active_subscribers": sse_active_subscribers,
            }


app_metrics = MetricsRegistry()

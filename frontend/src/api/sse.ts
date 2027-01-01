import { getAccessToken, getApiBaseUrl } from "./client";

export type SSEConnectionState = "connecting" | "connected" | "reconnecting" | "resyncing";

export interface OrgSSEEvent {
  seq: number;
  event_type: string;
  payload: Record<string, unknown>;
  timestamp?: string;
}

export interface SubscribeOrgEventsOptions {
  orgId: string;
  onEvent: (ev: OrgSSEEvent) => void;
  onResyncRequired: () => void;
  onStateChange?: (state: SSEConnectionState) => void;
  signal: AbortSignal;
}

/**
 * Authenticated tenant-scoped SSE client using fetch() + ReadableStream.
 * Keeps the access token strictly in memory (Authorization header, never query params),
 * tracks Last-Event-ID for replay safety, ignores duplicate sequences, and handles
 * resync_required control events with bounded exponential backoff reconnection.
 */
export async function subscribeOrgEvents({
  orgId,
  onEvent,
  onResyncRequired,
  onStateChange,
  signal,
}: SubscribeOrgEventsOptions): Promise<void> {
  let lastSeq = 0;
  let attempt = 0;
  const maxDelayMs = 15_000;

  while (!signal.aborted) {
    const token = getAccessToken();
    if (!token) {
      return;
    }

    onStateChange?.(attempt === 0 ? "connecting" : "reconnecting");
    try {
      const headers: Record<string, string> = {
        Accept: "text/event-stream",
        Authorization: `Bearer ${token}`,
      };
      if (lastSeq > 0) {
        headers["Last-Event-ID"] = String(lastSeq);
      }

      const res = await fetch(
        `${getApiBaseUrl()}/api/v1/organizations/${orgId}/events/stream?after_seq=${lastSeq}`,
        { headers, signal },
      );

      if (res.status === 401 || res.status === 403 || !res.ok || !res.body) {
        if (res.status === 401 || res.status === 403) {
          return;
        }
        throw new Error(`SSE stream failed with HTTP ${res.status}`);
      }

      attempt = 0;
      onStateChange?.("connected");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!signal.aborted) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const rawBlock = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          boundary = buffer.indexOf("\n\n");

          let eventName = "message";
          let eventId: number | null = null;
          const dataLines: string[] = [];

          for (const line of rawBlock.split(/\r?\n/)) {
            if (!line || line.startsWith(":")) continue;
            if (line.startsWith("event:")) {
              eventName = line.slice(6).trim();
            } else if (line.startsWith("id:")) {
              const parsed = Number.parseInt(line.slice(3).trim(), 10);
              if (Number.isFinite(parsed) && parsed >= 0) eventId = parsed;
            } else if (line.startsWith("data:")) {
              dataLines.push(line.slice(5).trim());
            }
          }

          if (dataLines.length === 0) continue;
          const rawData = dataLines.join("\n");

          if (eventName === "resync_required") {
            onStateChange?.("resyncing");
            try {
              const parsed = JSON.parse(rawData) as { latest_known_seq?: number };
              if (
                typeof parsed.latest_known_seq === "number" &&
                parsed.latest_known_seq >= lastSeq
              ) {
                lastSeq = parsed.latest_known_seq;
              }
            } catch {
              // ignore malformed control payload
            }
            onResyncRequired();
            continue;
          }

          try {
            const parsed = JSON.parse(rawData) as OrgSSEEvent;
            const seq = typeof parsed.seq === "number" ? parsed.seq : (eventId ?? 0);
            if (seq > 0 && seq <= lastSeq) {
              // Deduplicate already-seen sequence numbers safely.
              continue;
            }
            if (seq > lastSeq) lastSeq = seq;
            onEvent({
              seq,
              event_type: parsed.event_type || eventName,
              payload: parsed.payload ?? {},
              timestamp: parsed.timestamp,
            });
          } catch {
            // ignore non-JSON event payload
          }
        }
      }
    } catch {
      if (signal.aborted) return;
    }

    if (signal.aborted) return;
    attempt += 1;
    const delay = Math.min(1_000 * 2 ** Math.min(attempt, 4), maxDelayMs);
    await new Promise<void>((resolve) => {
      const timer = window.setTimeout(resolve, delay);
      signal.addEventListener(
        "abort",
        () => {
          window.clearTimeout(timer);
          resolve();
        },
        { once: true },
      );
    });
  }
}

import { getAccessToken, getApiBaseUrl } from "./client";
import {
  createSSEParser,
  DEFAULT_MAX_SSE_BUFFER_BYTES,
  type ParsedSSEBlock,
  type SSEParser,
  type SSEParserOptions,
} from "./sseParser";

export {
  createSSEParser,
  DEFAULT_MAX_SSE_BUFFER_BYTES,
  type ParsedSSEBlock,
  type SSEParser,
  type SSEParserOptions,
};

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
  initialLastSeq?: number;
  maxDelayMs?: number;
}

/**
 * Authenticated tenant-scoped SSE client using fetch() + ReadableStream.
 * Keeps the access token strictly in memory (Authorization header, never query params),
 * tracks Last-Event-ID for replay safety, ignores duplicate sequences, handles
 * resync_required control events, and reconnects with bounded exponential backoff.
 */
export async function subscribeOrgEvents({
  orgId,
  onEvent,
  onResyncRequired,
  onStateChange,
  signal,
  initialLastSeq = 0,
  maxDelayMs = 15_000,
}: SubscribeOrgEventsOptions): Promise<void> {
  let lastSeq = Math.max(0, initialLastSeq);
  let attempt = 0;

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

      if (res.status === 401 || res.status === 403) {
        return;
      }
      if (!res.ok || !res.body) {
        throw new Error(`SSE stream failed with HTTP ${res.status}`);
      }

      attempt = 0;
      onStateChange?.("connected");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let bufferOverflowed = false;

      const parser = createSSEParser({
        onOverflow: () => {
          bufferOverflowed = true;
          onStateChange?.("resyncing");
          onResyncRequired();
        },
        onBlock: (block) => {
          if (signal.aborted) return;

          if (block.event === "resync_required") {
            onStateChange?.("resyncing");
            try {
              const parsed = JSON.parse(block.data) as {
                status?: string;
                latest_known_seq?: number;
              };
              if (parsed.status === "invalid_cursor") {
                lastSeq = 0;
              } else if (
                typeof parsed.latest_known_seq === "number" &&
                parsed.latest_known_seq >= lastSeq
              ) {
                lastSeq = parsed.latest_known_seq;
              }
            } catch {
              // ignore malformed control payload
            }
            onResyncRequired();
            return;
          }

          let eventId: number | null = null;
          if (block.id !== null && /^\d+$/.test(block.id.trim())) {
            const parsedId = Number.parseInt(block.id.trim(), 10);
            if (Number.isSafeInteger(parsedId) && parsedId >= 0) {
              eventId = parsedId;
            }
          }

          try {
            const parsed = JSON.parse(block.data) as Partial<OrgSSEEvent>;
            const seq = typeof parsed.seq === "number" && Number.isSafeInteger(parsed.seq)
              ? parsed.seq
              : (eventId ?? 0);
            if (seq > 0 && seq <= lastSeq) {
              // Suppress duplicate or out-of-order already-seen sequence numbers.
              return;
            }
            if (seq > lastSeq) lastSeq = seq;
            onEvent({
              seq,
              event_type:
                typeof parsed.event_type === "string" && parsed.event_type
                  ? parsed.event_type
                  : block.event,
              payload:
                parsed.payload && typeof parsed.payload === "object"
                  ? (parsed.payload as Record<string, unknown>)
                  : {},
              timestamp: typeof parsed.timestamp === "string" ? parsed.timestamp : undefined,
            });
          } catch {
            // ignore non-JSON event payload without advancing cursor
          }
        },
      });

      while (!signal.aborted) {
        const { value, done } = await reader.read();
        if (done) {
          parser.push(decoder.decode());
          parser.flush();
          break;
        }
        parser.push(decoder.decode(value, { stream: true }));
        if (bufferOverflowed) {
          break;
        }
      }
    } catch {
      if (signal.aborted) return;
    }

    if (signal.aborted) return;
    attempt += 1;
    const delay = Math.min(1_000 * 2 ** Math.min(attempt, 4), maxDelayMs);
    await new Promise<void>((resolve) => {
      const onAbort = () => {
        window.clearTimeout(timer);
        resolve();
      };
      const timer = window.setTimeout(() => {
        signal.removeEventListener("abort", onAbort);
        resolve();
      }, delay);
      signal.addEventListener("abort", onAbort, { once: true });
    });
  }
}

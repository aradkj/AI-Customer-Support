export interface ParsedSSEBlock {
  event: string;
  id: string | null;
  data: string;
}

export const DEFAULT_MAX_SSE_BUFFER_BYTES = 256 * 1024;

export interface SSEParserOptions {
  onBlock: (block: ParsedSSEBlock) => void;
  onOverflow?: () => void;
  maxBufferBytes?: number;
}

export interface SSEParser {
  push: (chunk: string) => void;
  flush: () => void;
  reset: () => void;
}

function stripSingleLeadingSpace(value: string): string {
  return value.startsWith(" ") ? value.slice(1) : value;
}

/**
 * Pure, spec-compliant incremental SSE parser supporting:
 * - LF (\n), CRLF (\r\n), and CR (\r) line endings
 * - Multiple events per chunk and events split across arbitrary chunk boundaries
 * - Multi-line data fields (preserving internal whitespace; stripping at most one leading space)
 * - Comment / heartbeat lines (ignored)
 * - Flushing a trailing event at EOF even without a final blank line
 * - Bounded buffer protection against runaway payloads
 */
export function createSSEParser({
  onBlock,
  onOverflow,
  maxBufferBytes = DEFAULT_MAX_SSE_BUFFER_BYTES,
}: SSEParserOptions): SSEParser {
  let lineBuffer = "";
  let currentEvent = "message";
  let currentId: string | null = null;
  let dataLines: string[] = [];
  let pendingCR = false;

  const resetEvent = () => {
    currentEvent = "message";
    currentId = null;
    dataLines = [];
  };

  const dispatchEvent = () => {
    if (dataLines.length === 0) {
      resetEvent();
      return;
    }
    const block: ParsedSSEBlock = {
      event: currentEvent,
      id: currentId,
      data: dataLines.join("\n"),
    };
    resetEvent();
    onBlock(block);
  };

  const processLine = (line: string) => {
    if (line === "") {
      dispatchEvent();
      return;
    }
    if (line.startsWith(":")) {
      return;
    }
    const colonIdx = line.indexOf(":");
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    const rawValue = colonIdx === -1 ? "" : stripSingleLeadingSpace(line.slice(colonIdx + 1));

    if (field === "event") {
      currentEvent = rawValue || "message";
    } else if (field === "id") {
      if (!rawValue.includes("\0")) {
        currentId = rawValue;
      }
    } else if (field === "data") {
      dataLines.push(rawValue);
    }
  };

  const push = (chunk: string) => {
    let i = 0;
    while (i < chunk.length) {
      const ch = chunk[i];
      if (pendingCR) {
        pendingCR = false;
        if (ch === "\n") {
          i += 1;
          continue;
        }
      }
      if (ch === "\r") {
        processLine(lineBuffer);
        lineBuffer = "";
        pendingCR = true;
      } else if (ch === "\n") {
        processLine(lineBuffer);
        lineBuffer = "";
      } else {
        lineBuffer += ch;
        if (lineBuffer.length > maxBufferBytes) {
          lineBuffer = "";
          resetEvent();
          onOverflow?.();
          return;
        }
      }
      i += 1;
    }
  };

  const flush = () => {
    pendingCR = false;
    if (lineBuffer.length > 0) {
      processLine(lineBuffer);
      lineBuffer = "";
    }
    dispatchEvent();
  };

  const reset = () => {
    lineBuffer = "";
    pendingCR = false;
    resetEvent();
  };

  return { push, flush, reset };
}

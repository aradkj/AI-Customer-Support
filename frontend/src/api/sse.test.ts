import assert from "node:assert/strict";
import test from "node:test";
import { createSSEParser, type ParsedSSEBlock } from "./sseParser.ts";

test("parses LF, CRLF, and CR line endings identically", () => {
  const cases = [
    "id: 1\nevent: alpha\ndata: {\"seq\":1}\n\n",
    "id: 1\r\nevent: alpha\r\ndata: {\"seq\":1}\r\n\r\n",
    "id: 1\revent: alpha\rdata: {\"seq\":1}\r\r",
  ];
  for (const raw of cases) {
    const out: ParsedSSEBlock[] = [];
    const parser = createSSEParser({ onBlock: (b) => out.push(b) });
    parser.push(raw);
    assert.equal(out.length, 1);
    assert.deepEqual(out[0], { event: "alpha", id: "1", data: '{"seq":1}' });
  }
});

test("handles multiple events in one chunk and split events across tiny chunks", () => {
  const out: ParsedSSEBlock[] = [];
  const parser = createSSEParser({ onBlock: (b) => out.push(b) });
  const stream =
    ": heartbeat\n\n" +
    "id: 1\nevent: a\ndata: {\"n\":1}\n\n" +
    "id: 2\r\nevent: b\r\ndata: {\"n\":2}\r\n\r\n";

  // Push 3 characters at a time to split across CRLF, fields, and delimiters
  for (let i = 0; i < stream.length; i += 3) {
    parser.push(stream.slice(i, i + 3));
  }
  parser.flush();

  assert.equal(out.length, 2);
  assert.deepEqual(out[0], { event: "a", id: "1", data: '{"n":1}' });
  assert.deepEqual(out[1], { event: "b", id: "2", data: '{"n":2}' });
});

test("preserves multi-line data and strips at most one leading space", () => {
  const out: ParsedSSEBlock[] = [];
  const parser = createSSEParser({ onBlock: (b) => out.push(b) });
  parser.push("event: multi\ndata:  leading\ndata:line2\n\n");
  assert.equal(out.length, 1);
  assert.equal(out[0].data, " leading\nline2");
});

test("flushes trailing event on EOF without trailing blank line", () => {
  const out: ParsedSSEBlock[] = [];
  const parser = createSSEParser({ onBlock: (b) => out.push(b) });
  parser.push("id: 9\nevent: final\ndata: {\"ok\":true}");
  assert.equal(out.length, 0);
  parser.flush();
  assert.equal(out.length, 1);
  assert.deepEqual(out[0], { event: "final", id: "9", data: '{"ok":true}' });
});

test("ignores id fields containing NUL and empty data/comment blocks", () => {
  const out: ParsedSSEBlock[] = [];
  const parser = createSSEParser({ onBlock: (b) => out.push(b) });
  parser.push(": just a comment\n\n");
  parser.push("event: empty\n\n");
  parser.push("id: bad\0id\nevent: ok\ndata: hello\n\n");
  assert.equal(out.length, 1);
  assert.deepEqual(out[0], { event: "ok", id: null, data: "hello" });
});

test("triggers onOverflow when unterminated buffer exceeds maxBufferBytes", () => {
  let overflowed = 0;
  const out: ParsedSSEBlock[] = [];
  const parser = createSSEParser({
    maxBufferBytes: 32,
    onOverflow: () => {
      overflowed += 1;
    },
    onBlock: (b) => out.push(b),
  });
  parser.push(`data: ${"x".repeat(64)}`);
  assert.equal(overflowed, 1);
  assert.equal(out.length, 0);
});

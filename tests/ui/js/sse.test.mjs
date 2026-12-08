// Unit tests of the SPA's event-stream client (node:test; run by tests/ui/test_spa_js.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import { RunStream, SseParser } from "../../../src/ui/static/js/sse.js";

const RUN_URL = "/api/runs/run-20261109-093000-ab12/events";
const encoder = new TextEncoder();

function frame(seq, type = "agent.message") {
  const event = { type, runId: "run-20261109-093000-ab12", seq, stage: "change_lands", title: type, data: {} };
  return `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify(event)}\n\n`;
}

function streamResponse(chunks) {
  const body = new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
}

function jsonResponse(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

/** A stream that stays open until the request is aborted (like a run waiting for the planner). */
function openResponse(signal, chunks) {
  const body = new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      signal.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")));
    },
  });
  return new Response(body, { status: 200 });
}

/** A RunStream wired to scripted responses; records requests, events, statuses and sleeps. */
function harness(responses, options = {}) {
  const record = { requests: [], events: [], statuses: [], sleeps: [] };
  const stream = new RunStream({
    url: RUN_URL,
    onEvent: (event) => record.events.push(event.seq),
    onStatus: (status, detail) => record.statuses.push(detail ? `${status}:${detail.status}` : status),
    fetchImpl: async (url, init) => {
      record.requests.push({ url, headers: { ...init.headers } });
      const next = responses.shift();
      if (next instanceof Error) throw next;
      return typeof next === "function" ? next(init) : next;
    },
    sleep: async (ms) => record.sleeps.push(ms),
    ...options,
  });
  return { stream, record };
}

function parse(chunks) {
  const messages = [];
  const comments = [];
  const parser = new SseParser(
    (message) => messages.push(message),
    (comment) => comments.push(comment),
  );
  for (const chunk of chunks) parser.push(chunk);
  return { messages, comments };
}

test("parser dispatches frames split across chunks with LF, CRLF or CR line endings", () => {
  const { messages, comments } = parse([
    "id: 1\r\nevent: run.started\r",
    '\ndata: {"seq":1}\r\n\r\n: ping\n\nid: 2\rdata: line one\r',
    "data: line two\r",
    "\r",
  ]);

  assert.deepEqual(messages, [
    { type: "run.started", data: '{"seq":1}', id: "1" },
    { type: "message", data: "line one\nline two", id: "2" },
  ]);
  assert.deepEqual(comments, ["ping"]);
});

test("parser waits for the blank line and ignores unknown fields and empty frames", () => {
  assert.deepEqual(parse(["retry: 10\n\n", "data:no-space\nfoo: bar\n", "data: tail"]).messages, []);
  assert.deepEqual(parse(["data:no-space\n", "\n"]).messages, [{ type: "message", data: "no-space", id: "" }]);
});

test("stream reconnects with Last-Event-ID, drops replayed events and ends after run.completed", async () => {
  const { stream, record } = harness([
    streamResponse([frame(0, "run.started"), ": ping\n\n", frame(1)]),
    streamResponse([frame(1), frame(2), frame(3, "run.completed")]),
  ]);

  await stream.start().done;

  assert.deepEqual(record.events, [0, 1, 2, 3]);
  assert.deepEqual(
    record.requests.map((request) => request.headers["Last-Event-ID"]),
    [undefined, "1"],
  );
  assert.equal(record.requests[0].url, RUN_URL);
  assert.equal(record.requests[0].headers.Accept, "text/event-stream");
  assert.deepEqual(record.statuses, ["connecting", "live", "reconnecting", "live", "ended"]);
  assert.deepEqual(record.sleeps, [1000]);
});

test("stream resumes after a known sequence number", async () => {
  const { stream, record } = harness([streamResponse([frame(5), frame(6), frame(7, "run.failed")])], { after: 5 });

  await stream.start().done;

  assert.equal(record.requests[0].headers["Last-Event-ID"], "5");
  assert.deepEqual(record.events, [6, 7]);
});

test("network failures and 5xx responses are retried", async () => {
  const { stream, record } = harness([
    new TypeError("Failed to fetch"),
    jsonResponse(502, { error: "UPSTREAM_ERROR", message: "Orchestrator is unreachable" }),
    streamResponse([frame(0, "run.completed")]),
  ]);

  await stream.start().done;

  assert.deepEqual(record.events, [0]);
  assert.deepEqual(record.sleeps, [1000, 1000]);
  assert.deepEqual(record.statuses, ["connecting", "reconnecting", "reconnecting", "live", "ended"]);
});

test("an expired token is refreshed once; a second 401 stops the stream", async () => {
  const flags = [];
  const getToken = async ({ forceRefresh }) => {
    flags.push(forceRefresh);
    return `token-${flags.length}`;
  };
  const { stream, record } = harness([jsonResponse(401, { error: "UNAUTHORIZED" }), jsonResponse(401, {})], {
    getToken,
  });

  await stream.start().done;

  assert.deepEqual(flags, [false, true]);
  assert.deepEqual(
    record.requests.map((request) => request.headers.Authorization),
    ["Bearer token-1", "Bearer token-2"],
  );
  assert.deepEqual(record.statuses, ["connecting", "reconnecting", "error:401"]);
  assert.deepEqual(record.sleeps, []);
});

test("a refreshed token continues the stream", async () => {
  const { stream, record } = harness([jsonResponse(401, {}), streamResponse([frame(0), frame(1, "run.completed")])], {
    getToken: async ({ forceRefresh }) => (forceRefresh ? "fresh" : "stale"),
  });

  await stream.start().done;

  assert.deepEqual(record.events, [0, 1]);
  assert.equal(record.requests[1].headers.Authorization, "Bearer fresh");
});

test("unknown runs and missing permissions are fatal and keep the error body", async () => {
  let detail = null;
  const { stream, record } = harness([jsonResponse(404, { error: "NOT_FOUND", message: "Unknown run" })], {
    onStatus: (status, info) => {
      if (status === "error") detail = info;
    },
  });

  await stream.start().done;

  assert.equal(record.requests.length, 1);
  assert.equal(detail.status, 404);
  assert.equal(detail.body.error, "NOT_FOUND");
});

test("stop() aborts an open stream without reporting the end of the run", async () => {
  const statuses = [];
  let markLive;
  const isLive = new Promise((resolve) => {
    markLive = resolve;
  });
  const { stream, record } = harness([(init) => openResponse(init.signal, [frame(0)])], {
    onStatus: (status) => {
      statuses.push(status);
      if (status === "live") markLive();
    },
  });
  stream.start();
  await isLive;

  stream.stop();
  await stream.done;

  assert.deepEqual(statuses, ["connecting", "live"]);
  assert.equal(record.requests.length, 1);
  assert.deepEqual(record.sleeps, []);
});

test("a rendering error or a malformed frame does not break the stream", async (t) => {
  t.mock.method(console, "error", () => {});
  const seen = [];
  const { stream } = harness([streamResponse([frame(0), "data: not json\n\n", frame(1, "run.completed")])], {
    onEvent: (event) => {
      seen.push(event.seq);
      if (event.seq === 0) throw new Error("render failed");
    },
  });

  await stream.start().done;

  assert.deepEqual(seen, [0, 1]);
});

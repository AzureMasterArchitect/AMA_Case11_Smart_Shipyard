// Server-sent events over fetch() streaming (06 section 4.4): fetch can send the Authorization header,
// which EventSource cannot. Frames are parsed per the WHATWG event-stream rules, events are
// de-duplicated by `seq`, and the stream reconnects with Last-Event-ID after 1 s on any disconnect
// until `run.completed` or `run.failed` arrives.

export const TERMINAL_EVENTS = new Set(["run.completed", "run.failed"]);
// Retrying cannot fix these: invalid run ID, missing role, unknown run.
export const FATAL_STATUSES = new Set([400, 403, 404]);

/** Incremental `text/event-stream` parser. Comment lines (": ping") go to `onComment`. */
export class SseParser {
  constructor(onMessage, onComment = null) {
    this.onMessage = onMessage;
    this.onComment = onComment;
    this.buffer = "";
    this.data = [];
    this.eventType = "";
    this.lastEventId = "";
    this.pendingCr = false;
  }

  push(text) {
    if (this.pendingCr && text.length > 0) {
      // The previous chunk ended with "\r": a "\n" right after it is part of the same line break.
      if (text[0] === "\n") text = text.slice(1);
      this.pendingCr = false;
    }
    this.buffer += text;
    let start = 0;
    for (;;) {
      const lf = this.buffer.indexOf("\n", start);
      const cr = this.buffer.indexOf("\r", start);
      let end;
      let next;
      if (cr !== -1 && (lf === -1 || cr < lf)) {
        end = cr;
        next = this.buffer[cr + 1] === "\n" ? cr + 2 : cr + 1;
        if (cr === this.buffer.length - 1) this.pendingCr = true;
      } else if (lf !== -1) {
        end = lf;
        next = lf + 1;
      } else {
        break;
      }
      this.line(this.buffer.slice(start, end));
      start = next;
    }
    this.buffer = this.buffer.slice(start);
  }

  line(text) {
    if (text === "") {
      this.dispatch();
      return;
    }
    if (text.startsWith(":")) {
      if (this.onComment) this.onComment(text.slice(1).trim());
      return;
    }
    const colon = text.indexOf(":");
    const field = colon === -1 ? text : text.slice(0, colon);
    let value = colon === -1 ? "" : text.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") this.data.push(value);
    else if (field === "event") this.eventType = value;
    else if (field === "id" && !value.includes("\0")) this.lastEventId = value;
  }

  dispatch() {
    if (this.data.length === 0) {
      this.eventType = "";
      return;
    }
    const message = { type: this.eventType || "message", data: this.data.join("\n"), id: this.lastEventId };
    this.data = [];
    this.eventType = "";
    this.onMessage(message);
  }
}

const defaultSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Follows the activity events of one run.
 *
 * Status callbacks: "connecting", "live", "reconnecting", "ended" (terminal event received) and
 * "error" (fatal HTTP status; the second argument has `status` and the ErrorResponse `body`).
 */
export class RunStream {
  constructor({
    url,
    getToken = null,
    onEvent,
    onStatus = () => {},
    after = -1,
    fetchImpl = null,
    sleep = defaultSleep,
    retryMs = 1000,
  }) {
    this.url = url;
    this.getToken = getToken;
    this.onEvent = onEvent;
    this.onStatus = onStatus;
    this.lastSeq = after;
    this.fetch = fetchImpl || ((...args) => fetch(...args));
    this.sleep = sleep;
    this.retryMs = retryMs;
    this.stopped = false;
    this.finished = false;
    this.controller = null;
    this.done = null;
  }

  start() {
    this.done = this.run();
    return this;
  }

  stop() {
    this.stopped = true;
    if (this.controller) this.controller.abort();
  }

  async run() {
    let connections = 0;
    let forceRefresh = false;
    let unauthorizedOnce = false;
    while (!this.stopped && !this.finished) {
      this.onStatus(connections === 0 ? "connecting" : "reconnecting");
      connections += 1;
      let result;
      try {
        result = await this.connect(forceRefresh);
      } catch (error) {
        result = { status: 0, error };
      }
      forceRefresh = false;
      if (this.stopped || this.finished) break;
      if (result.status === 401 && !unauthorizedOnce) {
        // The access token expired: get a fresh one and reconnect at once.
        unauthorizedOnce = true;
        forceRefresh = true;
        continue;
      }
      if (result.status === 401 || FATAL_STATUSES.has(result.status)) {
        this.onStatus("error", result);
        return;
      }
      if (result.status === 200) unauthorizedOnce = false;
      await this.sleep(this.retryMs);
    }
    if (this.finished && !this.stopped) this.onStatus("ended");
  }

  async connect(forceRefresh) {
    const headers = { Accept: "text/event-stream" };
    const token = this.getToken ? await this.getToken({ forceRefresh }) : null;
    if (token) headers.Authorization = `Bearer ${token}`;
    if (this.lastSeq >= 0) headers["Last-Event-ID"] = String(this.lastSeq);
    this.controller = new AbortController();
    const response = await this.fetch(this.url, { headers, signal: this.controller.signal, cache: "no-store" });
    if (!response.ok) {
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      return { status: response.status, body };
    }
    this.onStatus("live");
    const parser = new SseParser((message) => this.handle(message));
    if (!response.body || typeof response.body.getReader !== "function") {
      parser.push(await response.text());
      return { status: 200 };
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    try {
      while (!this.stopped && !this.finished) {
        const { value, done } = await reader.read();
        if (done) break;
        parser.push(decoder.decode(value, { stream: true }));
      }
    } finally {
      if (this.stopped || this.finished) {
        try {
          await reader.cancel();
        } catch {
          // already closed
        }
      }
    }
    return { status: 200 };
  }

  handle(message) {
    let event;
    try {
      event = JSON.parse(message.data);
    } catch {
      return;
    }
    if (!event || typeof event.seq !== "number" || event.seq <= this.lastSeq) return; // replayed duplicate
    this.lastSeq = event.seq;
    if (TERMINAL_EVENTS.has(event.type)) this.finished = true;
    try {
      this.onEvent(event);
    } catch (error) {
      console.error("Rendering event failed", event.type, error);
    }
  }
}

// Ledger view (06 section 4.4): the decision rows the Commit API wrote to the Azure SQL ledger table,
// with entry type, actor, time, payload hash and ledger transaction ID / sequence number.

import { h, setChildren } from "./dom.js";
import * as fmt from "./format.js";

const TYPE_CLASSES = { PROPOSAL: "badge-info", APPROVAL: "badge-success", REJECTION: "badge-danger", COMMIT: "badge-primary" };

function timestamp(value) {
  if (!value) return fmt.DASH;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  const iso = parsed.toISOString();
  return `${fmt.date(iso)} ${iso.slice(11, 19)}`;
}

export class LedgerPanel {
  constructor(root, { onRefresh, canRefresh }) {
    this.root = root;
    this.onRefresh = onRefresh;
    this.canRefresh = canRefresh;
    this.reset();
  }

  reset(message = "Ledger rows appear here after the planner decision.") {
    this.commit = null;
    this.rows = [];
    this.runId = null;
    this.loading = false;
    this.error = null;
    this.message = message;
    this.render();
  }

  setRun(runId) {
    this.runId = runId;
    this.render();
  }

  setCommit(commit) {
    this.commit = commit;
    this.rows = commit.ledger || [];
    this.error = null;
    this.render();
  }

  setRows(rows) {
    this.rows = rows || [];
    this.error = null;
    this.loading = false;
    this.render();
  }

  setLoading(loading) {
    this.loading = loading;
    this.render();
  }

  setError(message) {
    this.error = message;
    this.loading = false;
    this.render();
  }

  render() {
    const toolbar = h(
      "div",
      { class: "ledger-toolbar" },
      this.commit ? this.summary() : h("span", { class: "muted" }, this.rows.length ? `${this.rows.length} ledger rows` : this.message),
      this.runId && this.canRefresh()
        ? h(
            "button",
            { type: "button", class: "btn btn-small", disabled: this.loading, onclick: () => this.onRefresh() },
            this.loading ? "Loading…" : "Refresh ledger",
          )
        : null,
    );
    const parts = [toolbar];
    if (this.error) parts.push(h("p", { class: "inline-error" }, this.error));
    if (this.rows.length) parts.push(h("div", { class: "table-wrap" }, this.table()));
    setChildren(this.root, parts);
  }

  summary() {
    const c = this.commit;
    const decision = c.decision === "APPROVE" ? `Approved ${c.optionId}` : "Rejected";
    return h(
      "div",
      { class: "commit-summary" },
      h("span", { class: `badge ${c.decision === "APPROVE" ? "badge-success" : "badge-danger"}` }, decision),
      h("span", null, "Commit ", h("span", { class: "mono" }, c.commitId)),
      h("span", null, c.scheduleVersion != null ? `Schedule v${c.scheduleVersion}` : "Schedule unchanged"),
      h("span", { class: `pill pill-${c.hullStatus}` }, `${c.hullStatus} · ${fmt.HULL_STATUS_LABELS[c.hullStatus] || ""}`),
      c.idempotentReplay ? h("span", { class: "tag tag-info", title: "The Commit API returned the existing rows; nothing was written twice" }, "Idempotent replay") : null,
    );
  }

  table() {
    return h(
      "table",
      { class: "ledger-table" },
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          h("th", { scope: "col" }, "Entry"),
          h("th", { scope: "col" }, "Type"),
          h("th", { scope: "col" }, "Actor"),
          h("th", { scope: "col" }, "Time (UTC)"),
          h("th", { scope: "col" }, "Payload hash (SHA-256)"),
          h("th", { scope: "col", class: "num" }, "Ledger txn"),
          h("th", { scope: "col", class: "num" }, "Seq"),
        ),
      ),
      h(
        "tbody",
        null,
        this.rows.map((row) =>
          h(
            "tr",
            null,
            h("td", { class: "mono" }, row.entryId != null ? String(row.entryId) : fmt.DASH),
            h("td", null, h("span", { class: `badge ${TYPE_CLASSES[row.entryType] || ""}` }, row.entryType)),
            h(
              "td",
              { title: `${row.actorType}: ${row.actorId}` },
              h("div", null, row.actorName),
              h("div", { class: "muted small" }, row.actorType),
            ),
            h("td", { class: "nowrap" }, timestamp(row.createdAtUtc)),
            h(
              "td",
              null,
              h("span", { class: "mono hash", title: row.payloadHash }, fmt.shortHash(row.payloadHash, 16)),
              h("details", { class: "payload" }, h("summary", null, "Payload"), h("pre", null, this.payload(row.payload))),
            ),
            h("td", { class: "num mono" }, row.ledgerTransactionId != null ? String(row.ledgerTransactionId) : fmt.DASH),
            h("td", { class: "num mono" }, row.ledgerSequenceNumber != null ? String(row.ledgerSequenceNumber) : fmt.DASH),
          ),
        ),
      ),
    );
  }

  payload(text) {
    try {
      return fmt.prettyJson(JSON.parse(text));
    } catch {
      return fmt.truncate(text, 4000);
    }
  }
}

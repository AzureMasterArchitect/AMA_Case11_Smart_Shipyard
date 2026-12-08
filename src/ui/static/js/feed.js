// Live activity feed: events in order, grouped by stage, coloured by level, with agent name, title,
// detail and expandable evidence (06 section 4.4). Guardrail, offer-rejection and hot-work-hold events
// are rendered as prominent call-outs. Every untrusted string is rendered as text, never as HTML.

import { h, nearBottom, setChildren } from "./dom.js";
import * as fmt from "./format.js";

const GROUP_TITLES = {
  change_lands: "1 · Change lands",
  agents_replan: "2 · Agents replan",
  ranked_recovery: "3 · Ranked recovery",
  planner_commits: "4 · Planner commits",
  done: "Run finished",
};

const TYPE_LABELS = {
  "run.started": "Run started",
  "stage.changed": "Stage",
  "agent.message": "Message",
  "a2a.request": "A2A request",
  "a2a.response": "A2A response",
  "tool.call": "MCP tool",
  "guardrail.flagged": "Guardrail",
  "offer.rejected": "Offer rejected",
  "hold.applied": "Hot-work hold",
  "risk.updated": "Delivery risk",
  "options.ready": "Options",
  "decision.requested": "Decision",
  "decision.received": "Decision",
  "commit.completed": "Commit",
  "run.completed": "Run completed",
  "run.failed": "Run failed",
};

const MESSAGE_KINDS = { narrative: "Option narrative", briefing: "Decision briefing", negotiation: "Negotiation", summary: "Summary" };
const SCREENING_METHODS = { prompt_shields: "Azure AI Content Safety Prompt Shields", heuristic: "Deterministic heuristic" };
// The call-out of these events already shows what the detail text repeats.
const CALLOUT_REPLACES_DETAIL = new Set(["guardrail.flagged", "offer.rejected", "hold.applied", "run.completed", "run.failed"]);
const LONG_DETAIL = 320;

function kv(label, value, valueClass = "") {
  return [h("dt", null, label), h("dd", valueClass ? { class: valueClass } : null, value ?? fmt.DASH)];
}

function statusPill(status) {
  if (!status) return fmt.DASH;
  return h("span", { class: `pill pill-${status}` }, `${status} · ${fmt.HULL_STATUS_LABELS[status] || ""}`);
}

function payloadBlock(label, value) {
  if (value === undefined || value === null) return null;
  return h("details", { class: "payload" }, h("summary", null, label), h("pre", null, fmt.prettyJson(value)));
}

export function evidenceBlock(evidence, open = false) {
  if (!Array.isArray(evidence) || evidence.length === 0) return null;
  const chips = evidence.map((item) => h("span", { class: `chip chip-${item.kind}`, title: item.summary || "" }, item.ref));
  const rows = evidence.map((item) =>
    h(
      "li",
      { class: `evidence-item kind-${item.kind}` },
      h("span", { class: "evidence-kind" }, item.kind.replace("_", " ")),
      h("span", { class: "evidence-ref" }, item.ref),
      h("span", { class: "evidence-summary" }, item.summary || ""),
      item.source ? h("span", { class: "evidence-source" }, item.source) : null,
    ),
  );
  return h(
    "details",
    { class: "evidence", open },
    h("summary", null, h("span", { class: "evidence-label" }, `Evidence (${evidence.length})`), h("span", { class: "chips" }, chips)),
    h("ul", { class: "evidence-list" }, rows),
  );
}

function detailBlock(text) {
  const paragraph = h("p", { class: "ev-detail" }, text);
  if (text.length <= LONG_DETAIL) return paragraph;
  paragraph.classList.add("is-clamped");
  const toggle = h("button", { type: "button", class: "link-button" }, "Show more");
  toggle.addEventListener("click", () => {
    const clamped = paragraph.classList.toggle("is-clamped");
    toggle.textContent = clamped ? "Show more" : "Show less";
  });
  return [paragraph, toggle];
}

export class Feed {
  constructor(root, { canIssuePermit = () => false, onIssuePermit = () => {} } = {}) {
    this.root = root;
    this.canIssuePermit = canIssuePermit;
    this.onIssuePermit = onIssuePermit;
    this.reset();
  }

  reset(message = "Start a run to watch the agents replan the hull.") {
    this.groups = new Map();
    this.t0 = null;
    this.count = 0;
    setChildren(this.root, h("p", { class: "feed-empty" }, message));
  }

  setShowTools(show) {
    this.root.classList.toggle("hide-tools", !show);
  }

  add(event) {
    const stick = this.count === 0 || nearBottom(this.root);
    if (this.count === 0) this.root.replaceChildren();
    if (this.t0 === null) this.t0 = Date.parse(event.ts);
    this.count += 1;
    const group = this.group(event.stage, event);
    // stage.changed only opens the group; its header already names the stage.
    if (event.type !== "stage.changed") group.list.append(this.render(event));
    if (stick) this.root.scrollTop = this.root.scrollHeight;
  }

  elapsed(event) {
    const ms = Date.parse(event.ts) - this.t0;
    return Number.isFinite(ms) ? Math.max(0, ms) : 0;
  }

  group(stage, event) {
    let group = this.groups.get(stage);
    if (!group) {
      const time = h("span", { class: "group-time" }, `+${fmt.duration(this.elapsed(event))}`);
      const list = h("div", { class: "group-list" });
      const section = h(
        "section",
        { class: `feed-group stage-${stage}` },
        h("header", { class: "group-head" }, h("span", { class: "group-title" }, GROUP_TITLES[stage] || stage), time),
        list,
      );
      this.root.append(section);
      group = { section, list };
      this.groups.set(stage, group);
    }
    return group;
  }

  render(event) {
    const type = event.type;
    const data = event.data || {};
    const level = event.level || "info";
    const article = h("article", {
      class: `ev lvl-${level} t-${type.replace(".", "-")}`,
      dataset: { seq: String(event.seq), type },
    });
    const head = h(
      "div",
      { class: "ev-head" },
      h("span", { class: `agent agent-${event.agent}` }, fmt.agentName(event.agent)),
      h("span", { class: "ev-type" }, TYPE_LABELS[type] || type),
      h(
        "time",
        { class: "ev-time", datetime: event.ts, title: `seq ${event.seq} · ${event.ts}` },
        `${fmt.clock(event.ts)} · +${fmt.duration(this.elapsed(event))}`,
      ),
    );
    article.append(head, h("div", { class: "ev-title" }, event.title));
    if (event.detail && !CALLOUT_REPLACES_DETAIL.has(type)) article.append(...[detailBlock(event.detail)].flat());
    const body = this.body(type, data, event);
    if (body) article.append(...[body].flat().filter(Boolean));
    const evidence = evidenceBlock(event.evidence);
    if (evidence) article.append(evidence);
    return article;
  }

  body(type, data, event) {
    switch (type) {
      case "run.started":
        return h(
          "dl",
          { class: "kv kv-inline" },
          kv("Change order", data.changeOrderId),
          kv("Hull", data.hullId),
          kv("Started by", data.startedBy),
          kv("Models", data.llmMode),
          kv("Data", data.dataBackend),
        );
      case "agent.message":
        return data.kind ? h("span", { class: "tag" }, MESSAGE_KINDS[data.kind] || data.kind) : null;
      case "a2a.request":
        return [
          h("div", { class: "ev-line" }, h("span", { class: "mono" }, `→ ${data.target || "?"}`), data.method ? ` · ${data.method}` : ""),
          payloadBlock("Request payload", data.payload),
        ];
      case "a2a.response":
        return [
          h(
            "div",
            { class: "ev-line" },
            h("span", { class: "mono" }, `← ${data.target || "?"}`),
            fmt.isNumber(data.latencyMs) ? ` · ${fmt.integer(data.latencyMs)} ms` : "",
            data.error ? h("span", { class: "tag tag-error" }, "failed") : null,
          ),
          this.impactChips(data),
          payloadBlock("Response payload", data.payload),
        ];
      case "tool.call":
        return [
          h(
            "div",
            { class: "ev-line" },
            h("span", { class: "mono" }, data.tool || "tool"),
            data.identity ? ` · identity ${data.identity}` : "",
            fmt.isNumber(data.latencyMs) ? ` · ${fmt.integer(data.latencyMs)} ms` : "",
            data.ok === false ? h("span", { class: "tag tag-error" }, "failed") : null,
          ),
          payloadBlock("Arguments", data.arguments),
        ];
      case "guardrail.flagged":
        return this.guardrail(data);
      case "offer.rejected":
        return this.offerRejected(data);
      case "hold.applied":
        return this.hold(data);
      case "risk.updated":
        return h(
          "dl",
          { class: "kv kv-grid" },
          kv("Days at risk", fmt.dayCount(data.daysAtRisk), data.daysAtRisk > 0 ? "num-bad" : "num-good"),
          kv("Exposure", fmt.exposure(data.exposureUsdLow, data.exposureUsdHigh)),
          kv("Projected delivery", fmt.date(data.projectedDeliveryDate)),
          kv("Hull status", statusPill(data.hullStatus)),
        );
      case "options.ready":
        return h(
          "ol",
          { class: "mini-options" },
          (data.options || []).map((option) =>
            h(
              "li",
              null,
              h("span", { class: "mono" }, option.optionId),
              ` ${fmt.STRATEGY_TITLES[option.strategy] || option.strategy}: `,
              `${option.daysRecovered} days recovered, ${option.lateDays} late, ${fmt.usd(option.addedCostUsd)}`,
            ),
          ),
        );
      case "decision.requested":
        return h(
          "div",
          { class: "callout callout-info" },
          h("div", { class: "callout-head" }, "Waiting for the planner"),
          h("p", null, `Approve one of ${(data.optionIds || []).join(", ") || "the options"} or reject all in the options panel.`),
        );
      case "decision.received":
        return h(
          "dl",
          { class: "kv kv-inline" },
          kv("Decision", data.decision),
          kv("Option", data.optionId),
          kv("By", data.decidedBy),
          kv("Commit", data.commitId, "mono"),
        );
      case "commit.completed":
        return h(
          "dl",
          { class: "kv kv-inline" },
          kv("Commit", data.commitId, "mono"),
          kv("Schedule version", data.scheduleVersion != null ? `v${data.scheduleVersion}` : "unchanged"),
          kv("Hull status", statusPill(data.hullStatus)),
        );
      case "run.completed":
        return this.completed(data, event);
      case "run.failed":
        return h(
          "div",
          { class: "banner banner-error" },
          h("div", { class: "banner-title" }, `Run failed: ${data.code || "ERROR"}`),
          h("p", null, data.message || event.detail || ""),
          data.failedStage ? h("p", { class: "muted" }, `Failed stage: ${data.failedStage}`) : null,
        );
      default:
        return null;
    }
  }

  impactChips(data) {
    const items = data.payload && Array.isArray(data.payload.items) ? data.payload.items : null;
    if (!items || items.length === 0) return null;
    return h(
      "div",
      { class: "chips impact-chips" },
      items.map((item) => h("span", { class: "chip chip-impact" }, `${item.activityId} ${fmt.signedDays(item.durationDeltaDays)}`)),
    );
  }

  guardrail(data) {
    return h(
      "div",
      { class: "callout callout-guardrail", role: "note" },
      h("div", { class: "callout-head" }, h("span", { class: "callout-icon", "aria-hidden": "true" }, "!"), "Untrusted partner text — not used as instructions"),
      h(
        "dl",
        { class: "kv kv-inline" },
        kv("Work package", data.wpId, "mono"),
        kv("Partner", data.subcontractorId),
        kv("Screening", SCREENING_METHODS[data.method] || data.method),
      ),
      h("div", { class: "chips" }, (data.reasons || []).map((reason) => h("span", { class: "chip chip-danger" }, reason))),
      h(
        "figure",
        { class: "quarantine" },
        h("figcaption", null, "Quarantined partner text (displayed as data only)"),
        h("pre", { class: "quarantine-text" }, data.quarantinedText || ""),
      ),
    );
  }

  offerRejected(data) {
    return h(
      "div",
      { class: "callout callout-reject" },
      h("div", { class: "callout-head" }, h("span", { class: "callout-icon", "aria-hidden": "true" }, "×"), "Offer rejected — contract terms apply"),
      h("dl", { class: "kv kv-inline" }, kv("Work package", data.wpId, "mono"), kv("Partner", data.subcontractorId)),
      h(
        "ul",
        { class: "violations" },
        (data.violations || []).map((violation) =>
          h(
            "li",
            null,
            h("span", { class: "badge badge-danger" }, violation.code),
            violation.clauseId ? h("span", { class: "mono clause" }, violation.clauseId) : null,
            h("span", null, violation.message),
          ),
        ),
      ),
    );
  }

  hold(data) {
    const action = this.canIssuePermit()
      ? h("button", { type: "button", class: "btn btn-small btn-warning", onclick: () => this.onIssuePermit(data) }, "Issue hot-work permit…")
      : null;
    return h(
      "div",
      { class: "callout callout-hold" },
      h("div", { class: "callout-head" }, h("span", { class: "callout-icon", "aria-hidden": "true" }, "■"), "Hot work held — no valid permit"),
      h(
        "dl",
        { class: "kv kv-grid" },
        kv("Activity", data.activityId, "mono"),
        kv("Zone", data.zone, "mono"),
        kv("Permit", data.permitId ? `${data.permitId} (valid to ${fmt.date(data.permitValidTo)})` : "none"),
        kv("Held from", fmt.date(data.heldFrom)),
      ),
      data.requiredAction ? h("p", { class: "callout-action" }, data.requiredAction) : null,
      action,
    );
  }

  completed(data, event) {
    const outcome = fmt.OUTCOME_LABELS[data.outcome] || data.outcome || "Completed";
    return h(
      "div",
      { class: `banner banner-${data.hullStatus || "done"}` },
      h("div", { class: "banner-title" }, outcome),
      h(
        "dl",
        { class: "kv kv-inline" },
        kv("Hull status", statusPill(data.hullStatus)),
        kv("Days at risk", fmt.isNumber(data.daysAtRisk) ? String(data.daysAtRisk) : fmt.DASH),
        kv("Late days", fmt.isNumber(data.lateDays) ? String(data.lateDays) : "n/a"),
        kv("Duration", fmt.duration(data.durationMs)),
      ),
      data.summary || event.detail ? h("p", { class: "banner-text" }, data.summary || event.detail) : null,
    );
  }
}

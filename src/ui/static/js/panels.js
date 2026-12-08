// Smaller panels: hull card and header chip, run details, warm-up table and toasts.

import { describeError } from "./api.js";
import { h, setChildren } from "./dom.js";
import * as fmt from "./format.js";

const RUN_STATUS_LABELS = {
  STARTING: "Starting",
  RUNNING: "Running",
  AWAITING_DECISION: "Awaiting decision",
  COMPLETED: "Completed",
  FAILED: "Failed",
};

function kpi(label, value, sub = null, valueClass = "") {
  return h(
    "div",
    { class: "kpi" },
    h("div", { class: "kpi-label" }, label),
    h("div", { class: `kpi-value ${valueClass}`.trim() }, value),
    sub ? h("div", { class: "kpi-sub" }, sub) : null,
  );
}

/** Hull card (06 section 4.4) plus the hull chip in the header. */
export class HullCard {
  constructor(root, chip) {
    this.root = root;
    this.chip = chip;
    this.yard = null;
    this.clearRun();
  }

  clearRun() {
    this.risk = null;
    this.impact = [];
    this.statusOverride = null;
    this.render();
  }

  setYard(yard) {
    this.yard = yard;
    this.statusOverride = null;
    this.render();
  }

  setRisk(risk) {
    this.risk = risk;
    this.render();
  }

  setImpact(items) {
    this.impact = items || [];
    this.render();
  }

  /** commit.completed: an approval changes the plan (the yard is refreshed next); a rejection keeps the risk. */
  setCommitted(data) {
    if (data.decision === "APPROVE") this.risk = null;
    this.statusOverride = data.hullStatus || null;
    this.render();
  }

  status() {
    if (this.statusOverride) return this.statusOverride;
    if (this.risk && this.risk.hullStatus) return this.risk.hullStatus;
    return this.yard ? this.yard.hull.status : null;
  }

  render() {
    const status = this.status();
    this.renderChip(status);
    if (!this.yard) {
      setChildren(this.root, h("p", { class: "muted" }, "Loading hull data…"));
      return;
    }
    const hull = this.yard.hull;
    const planStart = hull.planStartDate;
    const contractIso = fmt.dayToIso(planStart, hull.contractualDeliveryDay);
    let lateDays;
    let projectedIso;
    let low;
    let high;
    let source;
    if (this.risk) {
      lateDays = this.risk.daysAtRisk;
      projectedIso = this.risk.projectedDeliveryDate;
      low = this.risk.exposureUsdLow;
      high = this.risk.exposureUsdHigh;
      source = "Projected by the Delivery Risk Agent";
    } else {
      const last = this.yard.activities.find((a) => a.activityId === hull.lastActivityId);
      const finish = last ? last.plannedFinishDay : Math.max(...this.yard.activities.map((a) => a.plannedFinishDay));
      lateDays = Math.max(0, finish - hull.contractualDeliveryDay);
      projectedIso = fmt.dayToIso(planStart, finish);
      low = lateDays * hull.lateDayCostUsdLow;
      high = lateDays * hull.lateDayCostUsdHigh;
      source = `Current plan (schedule v${this.yard.scheduleVersion})`;
    }
    const slack = fmt.isoToDay(planStart, contractIso) - fmt.isoToDay(planStart, projectedIso);
    const slackText = slack >= 0 ? `${fmt.dayCount(slack)} of float` : `${fmt.dayCount(-slack)} late`;
    setChildren(
      this.root,
      h(
        "div",
        { class: "hull-head" },
        h("div", null, h("div", { class: "hull-name" }, hull.name), h("div", { class: "muted small" }, `${hull.hullId} · ${hull.shipType} · ${hull.owner}`)),
        status ? h("span", { class: `pill pill-${status} pill-large` }, `${status.toUpperCase()} · ${fmt.HULL_STATUS_LABELS[status] || ""}`) : null,
      ),
      h(
        "div",
        { class: "kpis" },
        kpi(
          "Days at risk",
          String(lateDays ?? fmt.DASH),
          lateDays > 0 ? `${lateDays === 1 ? "day" : "days"} past the contractual date` : "No delivery risk",
          lateDays > 0 ? "num-bad" : "num-good",
        ),
        kpi("Exposure", fmt.exposure(low, high), "Liquidated damages range"),
        kpi("Projected delivery", fmt.date(projectedIso), slackText, slack < 0 ? "num-bad" : ""),
        kpi("Contractual delivery", fmt.date(contractIso), `Day ${hull.contractualDeliveryDay} of the plan`),
      ),
      h("div", { class: "muted small source" }, source),
      this.impact.length
        ? h(
            "div",
            { class: "impact" },
            h("div", { class: "kpi-label" }, "Impact delta"),
            h(
              "div",
              { class: "chips" },
              this.impact.map((item) =>
                h("span", { class: "chip chip-impact", title: `Dock need: ${item.dockNeed}` }, `${item.activityId} ${fmt.signedDays(item.durationDeltaDays)}`),
              ),
            ),
          )
        : null,
    );
  }

  renderChip(status) {
    if (!this.chip) return;
    const version = this.yard ? `Schedule v${this.yard.scheduleVersion}` : "";
    const hullId = this.yard ? this.yard.hullId : "H-2601";
    setChildren(
      this.chip,
      h("span", { class: `dot dot-${status || "unknown"}`, "aria-hidden": "true" }),
      h("span", { class: "chip-hull" }, hullId),
      h("span", { class: "chip-status" }, status ? fmt.HULL_STATUS_LABELS[status] || status : "Status unknown"),
      version ? h("span", { class: "chip-version" }, version) : null,
    );
    this.chip.title = status ? `Hull status ${status}` : "";
  }
}

/** Run details in the presenter panel. */
export class RunMeta {
  constructor(root) {
    this.root = root;
    this.timer = 0;
    this.clear();
  }

  clear() {
    clearInterval(this.timer);
    this.timer = 0;
    this.info = null;
    this.render();
  }

  start(info) {
    this.info = { status: "STARTING", ...info };
    this.render();
  }

  update(patch) {
    if (!this.info) return;
    Object.assign(this.info, patch);
    const running = this.info.startedAt && !this.info.durationMs && ["RUNNING", "AWAITING_DECISION"].includes(this.info.status);
    if (running && !this.timer) this.timer = setInterval(() => this.renderElapsed(), 500);
    if (!running && this.timer) {
      clearInterval(this.timer);
      this.timer = 0;
    }
    this.render();
  }

  elapsedText() {
    const info = this.info;
    if (fmt.isNumber(info.durationMs)) return fmt.duration(info.durationMs);
    if (!info.startedAt) return fmt.DASH;
    return fmt.duration(Math.max(0, Date.now() - Date.parse(info.startedAt)));
  }

  renderElapsed() {
    if (this.elapsed && this.info) this.elapsed.textContent = this.elapsedText();
  }

  render() {
    if (!this.info) {
      setChildren(this.root, h("p", { class: "muted small" }, "No run yet. Pick a change order and start a run."));
      return;
    }
    const info = this.info;
    this.elapsed = h("dd", { class: "mono" }, this.elapsedText());
    const status = info.status || "RUNNING";
    setChildren(
      this.root,
      h(
        "dl",
        { class: "kv kv-grid run-meta" },
        h("dt", null, "Run"),
        h("dd", { class: "mono", title: info.runId }, info.runId),
        h("dt", null, "Change order"),
        h("dd", null, info.changeOrderId || fmt.DASH),
        h("dt", null, "Status"),
        h("dd", null, h("span", { class: `tag run-${status}` }, RUN_STATUS_LABELS[status] || status)),
        h("dt", null, "Elapsed"),
        this.elapsed,
        info.llmMode ? [h("dt", null, "Models"), h("dd", null, info.llmMode)] : null,
        info.dataBackend ? [h("dt", null, "Data"), h("dd", null, info.dataBackend)] : null,
        info.traceId ? [h("dt", null, "Trace"), h("dd", { class: "mono small", title: info.traceId }, fmt.truncate(info.traceId, 20))] : null,
      ),
    );
  }
}

/** Warm-up (06 section 3): one row per component with latency and detail. */
export class WarmupPanel {
  constructor(root, { api, toast }) {
    this.root = root;
    this.api = api;
    this.toast = toast;
    this.running = false;
    this.result = null;
    this.error = null;
    this.render();
  }

  async run(button) {
    if (this.running) return;
    this.running = true;
    this.error = null;
    if (button) button.disabled = true;
    this.render();
    try {
      this.result = await this.api.post("/api/warmup");
      this.toast(this.result.ok ? "All components are warm." : "Warm-up finished with failures.", this.result.ok ? "success" : "warning");
    } catch (error) {
      this.error = describeError(error);
    } finally {
      this.running = false;
      if (button) button.disabled = false;
      this.render();
    }
  }

  render() {
    const parts = [];
    if (this.running) parts.push(h("p", { class: "muted small" }, "Warming up the agents, models and data services…"));
    if (this.error) parts.push(h("p", { class: "inline-error" }, this.error));
    if (this.result) {
      parts.push(
        h(
          "table",
          { class: "mini-table warmup-table" },
          h(
            "tbody",
            null,
            this.result.components.map((c) =>
              h(
                "tr",
                { class: c.ok ? "ok" : "fail" },
                h(
                  "td",
                  null,
                  h("div", { class: "warmup-name" }, h("span", { class: `dot ${c.ok ? "dot-green" : "dot-red"}`, "aria-hidden": "true" }), c.name),
                  h("div", { class: "muted small warmup-detail", title: c.detail || "" }, fmt.truncate(c.detail || (c.ok ? "ready" : "failed"), 90)),
                ),
                h("td", { class: "num mono" }, `${fmt.integer(c.latencyMs)} ms`),
              ),
            ),
          ),
        ),
      );
    }
    if (!parts.length) parts.push(h("p", { class: "muted small" }, "Run a warm-up a few minutes before the demo (scale-to-zero apps and models)."));
    setChildren(this.root, parts);
  }
}

/** Toast notifications (role=status, errors as role=alert). */
export class Toaster {
  constructor(root) {
    this.root = root;
  }

  show(message, kind = "info", ms = null) {
    const close = h("button", { type: "button", class: "toast-close", "aria-label": "Dismiss" }, "×");
    const toast = h("div", { class: `toast toast-${kind}`, role: kind === "error" ? "alert" : "status" }, h("span", null, message), close);
    const remove = () => toast.remove();
    close.addEventListener("click", remove);
    this.root.append(toast);
    setTimeout(remove, ms ?? (kind === "error" ? 12_000 : 6_000));
  }
}

// Ranked recovery options (06 section 4.4): comparison table, the selected option's narrative,
// preconditions, cost items and evidence, and the decision buttons (Planner only).

import { h, setChildren } from "./dom.js";
import { evidenceBlock } from "./feed.js";
import * as fmt from "./format.js";

const COST_KINDS = { overtime: "Overtime", partner_counter_offer: "Partner counter-offer", dock_swap_fee: "Dock swap fee" };

export class OptionsPanel {
  /**
   * @param root container element
   * @param handlers {onSelect(option), onApprove(option), onReject()}
   */
  constructor(root, status, handlers) {
    this.root = root;
    this.status = status;
    this.handlers = handlers;
    this.reset();
  }

  reset(message = "Ranked recovery options appear here after the solver has run.") {
    this.proposal = null;
    this.summary = null;
    this.selectedId = null;
    this.canDecide = false;
    this.busy = false;
    this.decision = null;
    this.message = message;
    this.render();
  }

  /** KPI summary from the options.ready event (used until the full proposal is loaded). */
  setSummary(data) {
    this.summary = data;
    if (!this.selectedId && data.options && data.options.length) this.selectedId = data.options[0].optionId;
    this.render();
  }

  setProposal(proposal) {
    if (!proposal || !Array.isArray(proposal.options)) return;
    this.proposal = proposal;
    if (!this.selectedId || !proposal.options.some((o) => o.optionId === this.selectedId)) {
      this.selectedId = proposal.options.length ? proposal.options[0].optionId : null;
    }
    this.render();
    this.handlers.onSelect(this.selected());
  }

  setDecisionState({ canDecide, busy = false }) {
    this.canDecide = canDecide;
    this.busy = busy;
    this.render();
  }

  /** decision: {decision, optionId, decidedBy, commitId} */
  setDecision(decision) {
    this.decision = decision;
    this.canDecide = false;
    this.busy = false;
    if (decision && decision.optionId) this.selectedId = decision.optionId;
    this.render();
  }

  options() {
    if (this.proposal) return this.proposal.options;
    if (this.summary) return this.summary.options || [];
    return [];
  }

  selected() {
    return this.options().find((o) => o.optionId === this.selectedId) || null;
  }

  select(optionId) {
    this.selectedId = optionId;
    this.render();
    this.handlers.onSelect(this.selected());
  }

  proposalId() {
    return (this.proposal && this.proposal.proposalId) || (this.summary && this.summary.proposalId) || null;
  }

  render() {
    const options = this.options();
    this.renderStatus();
    if (options.length === 0) {
      setChildren(this.root, h("p", { class: "muted" }, this.message));
      return;
    }
    const enabled = this.canDecide && !this.busy && Boolean(this.proposal);
    const rows = options.map((option) => this.row(option, enabled));
    const table = h(
      "table",
      { class: "options-table" },
      h(
        "thead",
        null,
        h(
          "tr",
          null,
          h("th", { scope: "col" }, "#"),
          h("th", { scope: "col" }, "Recovery strategy"),
          h("th", { scope: "col", class: "num" }, "Days recovered"),
          h("th", { scope: "col", class: "num" }, "Late days"),
          h("th", { scope: "col", class: "num" }, "Added cost"),
          h("th", { scope: "col", class: "num" }, "Dock adherence"),
          h("th", { scope: "col" }, "Delivery"),
          h("th", { scope: "col", class: "num", title: "Recovered days × mid late-day cost − added cost" }, "Score"),
          h("th", { scope: "col" }, h("span", { class: "sr-only" }, "Decision")),
        ),
      ),
      h("tbody", null, rows),
    );
    const rejectAll = h(
      "button",
      {
        type: "button",
        class: "btn btn-danger-outline",
        disabled: !enabled,
        title: this.disabledReason() || "Reject every option; the plan stays unchanged",
        onclick: () => this.handlers.onReject(),
      },
      "Reject all",
    );
    const footer = h(
      "div",
      { class: "options-footer" },
      h("span", { class: "muted" }, this.footerText()),
      this.decision ? null : rejectAll,
    );
    setChildren(this.root, h("div", { class: "table-wrap" }, table), footer, this.detail());
  }

  renderStatus() {
    if (!this.status) return;
    let text = "";
    let cls = "tag";
    if (this.decision) {
      text = this.decision.decision === "APPROVE" ? `Approved ${this.decision.optionId}` : "Rejected";
      cls = this.decision.decision === "APPROVE" ? "tag tag-success" : "tag tag-error";
    } else if (this.busy) {
      text = "Committing…";
      cls = "tag tag-info";
    } else if (this.canDecide) {
      text = "Awaiting decision";
      cls = "tag tag-warning";
    } else if (this.options().length) {
      text = this.proposal ? `Proposal ${this.proposal.proposalId}` : "Loading proposal…";
    }
    this.status.className = cls;
    this.status.textContent = text;
    this.status.hidden = !text;
  }

  disabledReason() {
    if (this.decision) return "The decision has been recorded";
    if (!this.handlers.isPlanner()) return "Requires the Planner role";
    if (this.busy) return "A decision is being committed";
    if (!this.canDecide) return "Available once the orchestrator requests the planner decision";
    if (!this.proposal) return "Loading the proposal";
    return "";
  }

  footerText() {
    if (this.decision) {
      const who = this.decision.decidedBy ? ` by ${this.decision.decidedBy}` : "";
      const commit = this.decision.commitId ? ` · commit ${this.decision.commitId}` : "";
      return this.decision.decision === "APPROVE"
        ? `${this.decision.optionId} approved${who}${commit}.`
        : `All options rejected${who}${commit}. The plan is unchanged.`;
    }
    const proposal = this.proposal;
    if (proposal) {
      return `${fmt.dayCount(proposal.daysAtRisk)} at risk · exposure ${fmt.exposure(proposal.exposureUsdLow, proposal.exposureUsdHigh)} · base schedule v${proposal.baseScheduleVersion}`;
    }
    return "";
  }

  row(option, enabled) {
    const decided = this.decision && this.decision.optionId === option.optionId;
    const selected = option.optionId === this.selectedId;
    const classes = ["option-row"];
    if (selected) classes.push("is-selected");
    if (decided) classes.push("is-approved");
    const title = option.title || fmt.STRATEGY_TITLES[option.strategy] || option.strategy;
    const approve = this.decision
      ? decided
        ? h("span", { class: "tag tag-success" }, "Approved")
        : null
      : h(
          "button",
          {
            type: "button",
            class: "btn btn-primary btn-small",
            disabled: !enabled,
            title: this.disabledReason() || `Approve ${option.optionId} and commit it to the ledger`,
            onclick: (event) => {
              event.stopPropagation();
              this.handlers.onApprove(option);
            },
          },
          `Approve ${option.optionId}`,
        );
    const tr = h(
      "tr",
      { class: classes.join(" "), tabindex: "0", "aria-selected": selected ? "true" : "false" },
      h("td", { class: "rank" }, h("span", { class: "rank-badge" }, String(option.rank))),
      h(
        "td",
        null,
        h("div", { class: "option-title" }, h("span", { class: "mono" }, option.optionId), " ", title),
        option.rank === 1 ? h("span", { class: "tag tag-recommended" }, "Recommended") : null,
      ),
      h("td", { class: "num" }, fmt.integer(option.daysRecovered)),
      h("td", { class: `num ${option.lateDays > 0 ? "num-bad" : "num-good"}` }, fmt.integer(option.lateDays)),
      h("td", { class: "num" }, fmt.usd(option.addedCostUsd)),
      h("td", { class: "num" }, fmt.percent(option.dockAdherence)),
      h("td", null, option.projectedDeliveryDate ? fmt.date(option.projectedDeliveryDate) : fmt.DASH),
      h("td", { class: "num" }, fmt.usd(option.scoreUsd)),
      h("td", { class: "action" }, approve),
    );
    tr.addEventListener("click", () => this.select(option.optionId));
    tr.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        this.select(option.optionId);
      }
    });
    return tr;
  }

  detail() {
    const option = this.selected();
    if (!option) return null;
    if (!this.proposal) return h("p", { class: "muted" }, "Loading narrative, preconditions and evidence…");
    const blocks = [
      h("h3", null, `${option.optionId} · ${option.title}`),
      h("p", { class: "narrative" }, option.narrative),
    ];
    if (option.preconditions && option.preconditions.length) {
      blocks.push(
        h("h4", null, "Preconditions"),
        h(
          "ul",
          { class: "preconditions" },
          option.preconditions.map((text) => h("li", null, text)),
        ),
      );
    }
    if (option.costItems && option.costItems.length) {
      blocks.push(
        h("h4", null, "Added cost"),
        h(
          "table",
          { class: "mini-table" },
          h(
            "tbody",
            null,
            option.costItems.map((item) =>
              h("tr", null, h("td", null, COST_KINDS[item.kind] || item.kind), h("td", { class: "mono" }, item.reference), h("td", { class: "num" }, fmt.usd(item.amountUsd))),
            ),
            h("tr", { class: "total" }, h("td", null, "Total"), h("td", null, ""), h("td", { class: "num" }, fmt.usd(option.addedCostUsd))),
          ),
        ),
      );
    }
    if (option.changes && option.changes.length) {
      blocks.push(
        h("h4", null, `Schedule changes (${option.changes.length})`),
        h(
          "ul",
          { class: "changes" },
          option.changes.map((change) =>
            h(
              "li",
              null,
              h("span", { class: "mono" }, change.activityId),
              ` day ${change.fromStartDay}–${change.fromFinishDay} → ${change.toStartDay}–${change.toFinishDay}`,
            ),
          ),
        ),
      );
    }
    const evidence = evidenceBlock(option.evidence, true);
    if (evidence) blocks.push(evidence);
    return h("div", { class: "option-detail" }, blocks);
  }
}

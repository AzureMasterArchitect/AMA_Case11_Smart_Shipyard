// The four-stage storyline strip: change lands → agents replan → ranked recovery → planner commits.
// The current stage is the `stage` of the latest event (06 section 6.2).

import { h, setChildren } from "./dom.js";
import { STAGES, STAGE_ORDER, duration } from "./format.js";

const STATE_LABELS = {
  pending: "",
  active: "In progress",
  waiting: "Awaiting decision",
  done: "Done",
  skipped: "Not needed",
  failed: "Failed",
};

export class StageStrip {
  constructor(root) {
    this.root = root;
    this.items = new Map();
    const list = h("ol", { class: "stage-list" });
    for (const stage of STAGES) {
      const state = h("span", { class: "stage-state" });
      const time = h("span", { class: "stage-time" });
      const alerts = h("div", { class: "stage-alerts" });
      const li = h(
        "li",
        { class: "stage is-pending", dataset: { stage: stage.id } },
        h("span", { class: "stage-num", "aria-hidden": "true" }, String(stage.step)),
        h(
          "div",
          { class: "stage-body" },
          h("div", { class: "stage-title" }, stage.title),
          h("div", { class: "stage-sub" }, stage.sub),
          alerts,
        ),
        h("div", { class: "stage-meta" }, state, time),
      );
      this.items.set(stage.id, { li, state, time, alerts });
      list.append(li);
    }
    setChildren(root, list);
  }

  /**
   * @param model null (no run) or {stage, entered: Map(stage → ms since run start), awaitingDecision,
   *   failedStage, alerts: Map(stage → [{cls, text}])}
   */
  render(model) {
    const current = model && model.stage ? STAGE_ORDER.indexOf(model.stage) : -1;
    const failedIndex = model && model.failedStage ? Math.min(STAGE_ORDER.indexOf(model.failedStage), STAGES.length - 1) : -1;
    const finished = current === STAGE_ORDER.length - 1;
    STAGES.forEach((stage, index) => {
      const item = this.items.get(stage.id);
      const entered = model ? model.entered.get(stage.id) : undefined;
      let state = "pending";
      if (current < 0) state = "pending";
      else if (failedIndex >= 0) {
        if (index < failedIndex) state = entered !== undefined ? "done" : "skipped";
        else if (index === failedIndex) state = "failed";
      } else if (finished || index < current) state = entered !== undefined ? "done" : "skipped";
      else if (index === current) state = model.awaitingDecision ? "waiting" : "active";
      item.li.className = `stage is-${state}`;
      item.li.setAttribute("aria-current", state === "active" || state === "waiting" ? "step" : "false");
      item.state.textContent = STATE_LABELS[state];
      item.time.textContent = entered !== undefined ? `+${duration(entered)}` : "";
      const alerts = (model && model.alerts && model.alerts.get(stage.id)) || [];
      setChildren(item.alerts, alerts.map((alert) => h("span", { class: `stage-alert ${alert.cls}` }, alert.text)));
    });
  }
}

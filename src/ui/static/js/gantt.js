// Hull timeline: a Gantt-like SVG of the H-2601 activities (baseline vs current plan), dock and quay
// bookings and permits to work from GET /api/yard, with run overlays: the impact delta, hot-work holds,
// the projected delivery and a preview of the selected recovery option.

import { h, s, setChildren } from "./dom.js";
import * as fmt from "./format.js";

const LABEL_W = 232;
const ROW_H = 22;
const BAR_H = 12;
const AXIS_H = 26;
const LANE_H = 14;
const SECTION_H = 22;
const PAD_R = 14;
const MIN_DAY = -3;
const CHAR_W = 6.2;

const DOCK_KINDS = { DRY_DOCK: "dry dock", QUAY: "quay" };
const PERMIT_TYPES = { HOT_WORK: "Hot work", CONFINED_SPACE: "Confined space", WORK_AT_HEIGHT: "Work at height" };

function title(text) {
  return s("title", null, text);
}

function dayRange(planStart, startDay, finishDay) {
  // finishDay is exclusive: the last working day is finishDay - 1.
  return `${fmt.date(fmt.dayToIso(planStart, startDay))} – ${fmt.date(fmt.dayToIso(planStart, finishDay - 1))} (day ${startDay}–${finishDay})`;
}

export class Gantt {
  constructor(root, legend) {
    this.root = root;
    this.legend = legend;
    this.yard = null;
    this.error = null;
    this.width = 0;
    this.clearOverlays();
    if (legend) this.renderLegend();
    if (typeof ResizeObserver === "function") {
      let frame = 0;
      new ResizeObserver(() => {
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => {
          if (Math.abs(this.root.clientWidth - this.width) > 4) this.draw();
        });
      }).observe(root);
    }
  }

  clearOverlays() {
    this.impact = new Map();
    this.holds = [];
    this.projectedFinishDay = null;
    this.preview = null;
  }

  setYard(yard) {
    this.yard = yard;
    this.error = null;
    this.draw();
  }

  setError(message) {
    this.error = message;
    if (!this.yard) this.draw();
  }

  setImpact(items) {
    this.impact = new Map((items || []).map((item) => [item.activityId, item.durationDeltaDays]));
    this.draw();
  }

  setProjection(projectedFinishDay) {
    this.projectedFinishDay = fmt.isNumber(projectedFinishDay) ? projectedFinishDay : null;
    this.draw();
  }

  addHold(hold) {
    if (!this.holds.some((item) => item.activityId === hold.activityId && item.heldFrom === hold.heldFrom)) {
      this.holds.push(hold);
      this.draw();
    }
  }

  setPreview(option) {
    this.preview = option && Array.isArray(option.schedule) && option.schedule.length ? option : null;
    this.draw();
  }

  /** After a committed recovery the yard plan already contains the new schedule. */
  commitApplied() {
    this.clearOverlays();
    this.draw();
  }

  renderLegend() {
    const item = (cls, label) => h("span", { class: "legend-item" }, h("span", { class: `swatch ${cls}` }), label);
    setChildren(
      this.legend,
      item("sw-plan", "Current plan"),
      item("sw-hot", "Hot work"),
      item("sw-base", "Baseline"),
      item("sw-impact", "Impact (change order)"),
      item("sw-hold", "Hot-work hold"),
      item("sw-preview", "Selected option"),
      item("sw-own", "H-2601 dock booking"),
      item("sw-other", "Other hull booking"),
      item("sw-permit", "Permit to work"),
    );
  }

  maxDay() {
    const { hull, activities } = this.yard;
    let max = Math.max(75, hull.contractualDeliveryDay + 8);
    for (const a of activities) {
      max = Math.max(max, a.baselineFinishDay + 3, a.plannedFinishDay + Math.max(0, this.impact.get(a.activityId) || 0) + 3);
    }
    if (this.projectedFinishDay !== null) max = Math.max(max, this.projectedFinishDay + 3);
    if (this.preview) for (const row of this.preview.schedule) max = Math.max(max, row.finishDay + 3);
    return Math.ceil(max / 7) * 7 + 1;
  }

  draw() {
    if (!this.yard) {
      setChildren(this.root, h("p", { class: this.error ? "inline-error" : "muted" }, this.error || "Loading the yard plan…"));
      return;
    }
    this.width = this.root.clientWidth || 960;
    const width = Math.max(720, this.width);
    const { hull, activities, docks, permits } = this.yard;
    const planStart = hull.planStartDate;
    const maxDay = this.maxDay();
    const plotW = width - LABEL_W - PAD_R;
    const x = (day) => LABEL_W + ((Math.min(Math.max(day, MIN_DAY), maxDay) - MIN_DAY) / (maxDay - MIN_DAY)) * plotW;
    const dayW = plotW / (maxDay - MIN_DAY);

    const markers = [{ cls: "m-status", day: fmt.isoToDay(planStart, hull.statusDate), label: `Status date ${fmt.shortDate(hull.statusDate)}` }];
    const contractIso = fmt.dayToIso(planStart, hull.contractualDeliveryDay);
    markers.push({ cls: "m-contract", day: hull.contractualDeliveryDay, label: `Contract delivery ${fmt.shortDate(contractIso)}` });
    if (this.projectedFinishDay !== null) {
      const iso = fmt.dayToIso(planStart, this.projectedFinishDay);
      markers.push({ cls: "m-projected", day: this.projectedFinishDay, label: `Projected delivery ${fmt.shortDate(iso)}` });
    } else {
      // Without a run projection, show where the current schedule delivers (the finish of the last activity).
      const last = activities.find((a) => a.activityId === hull.lastActivityId);
      if (last) {
        const iso = fmt.dayToIso(planStart, last.plannedFinishDay);
        markers.push({ cls: "m-planned", day: last.plannedFinishDay, label: `Planned delivery ${fmt.shortDate(iso)}` });
      }
    }
    if (this.preview && this.preview.projectedDeliveryDate) {
      const day = fmt.isoToDay(planStart, this.preview.projectedDeliveryDate);
      markers.push({ cls: "m-preview", day, label: `${this.preview.optionId} delivery ${fmt.shortDate(this.preview.projectedDeliveryDate)}` });
    }

    const sortedPermits = [...permits].sort((a, b) => a.validFrom.localeCompare(b.validFrom) || a.permitId.localeCompare(b.permitId));
    const top = AXIS_H + markers.length * LANE_H + 4;
    const rows = activities.length + docks.length + sortedPermits.length;
    const height = top + 3 * SECTION_H + rows * ROW_H + 8;

    const svg = s("svg", {
      class: "gantt-svg",
      width,
      height,
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": `Timeline of hull ${this.yard.hullId}: activities, dock bookings and permits`,
    });
    svg.append(
      s(
        "defs",
        null,
        s(
          "pattern",
          { id: "gantt-hatch", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
          s("rect", { width: 6, height: 6, class: "hatch-bg" }),
          s("line", { x1: 0, y1: 0, x2: 0, y2: 6, class: "hatch-line" }),
        ),
      ),
    );

    // Axis: weekly ticks from the plan start (day 0 is a Monday).
    const grid = s("g", { class: "g-grid" });
    for (let day = 0; day <= maxDay; day += 7) {
      const gx = x(day);
      const text = fmt.shortDate(fmt.dayToIso(planStart, day));
      grid.append(s("line", { x1: gx, x2: gx, y1: AXIS_H - 6, y2: height - 6, class: "g-tick" }));
      if (gx + 3 + text.length * CHAR_W <= width) grid.append(s("text", { x: gx + 3, y: 14, class: "g-axis-label" }, text));
    }
    grid.append(s("line", { x1: LABEL_W, x2: width - PAD_R, y1: AXIS_H - 6, y2: AXIS_H - 6, class: "g-axis" }));
    svg.append(grid);

    let y = top;
    const section = (text) => {
      svg.append(s("text", { x: 4, y: y + 15, class: "g-section" }, text));
      svg.append(s("line", { x1: 0, x2: width - PAD_R, y1: y + SECTION_H - 2, y2: y + SECTION_H - 2, class: "g-section-rule" }));
      y += SECTION_H;
    };
    const label = (text, full, cls = "g-label") => {
      const maxChars = Math.floor((LABEL_W - 10) / CHAR_W);
      svg.append(s("text", { x: 4, y: y + 15, class: cls }, fmt.truncate(text, maxChars), title(full)));
    };
    const stripe = (index) => {
      if (index % 2 === 0) svg.append(s("rect", { x: 0, y, width: width - PAD_R, height: ROW_H, class: "g-stripe" }));
    };
    const barText = (x1, x2, text, cls) => {
      const room = x2 - x1 - 6;
      if (room < 24) return;
      svg.append(s("text", { x: x1 + 4, y: y + 15, class: cls }, fmt.truncate(text, Math.floor(room / CHAR_W))));
    };

    // Activities
    section(`Hull ${this.yard.hullId} activities · schedule v${this.yard.scheduleVersion}`);
    const previewRows = new Map(this.preview ? this.preview.schedule.map((row) => [row.activityId, row]) : []);
    const ordered = [...activities].sort((a, b) => a.activityId.localeCompare(b.activityId));
    ordered.forEach((a, index) => {
      stripe(index);
      label(`${a.activityId}  ${a.name}`, `${a.activityId} ${a.name} · zone ${a.zone}${a.hotWork ? " · hot work" : ""}`);
      const by = y + (ROW_H - BAR_H) / 2;
      // Baseline: a thin line under the bar.
      svg.append(
        s(
          "line",
          { x1: x(a.baselineStartDay), x2: x(a.baselineFinishDay), y1: y + ROW_H - 3, y2: y + ROW_H - 3, class: "g-base" },
          title(`Baseline ${dayRange(planStart, a.baselineStartDay, a.baselineFinishDay)}`),
        ),
      );
      const classes = ["g-bar"];
      if (a.hotWork) classes.push("is-hot");
      if (a.status === "DONE") classes.push("is-done");
      if (this.preview) classes.push("is-ghost");
      svg.append(
        s(
          "rect",
          {
            x: x(a.plannedStartDay),
            y: by,
            width: Math.max(2, x(a.plannedFinishDay) - x(a.plannedStartDay)),
            height: BAR_H,
            rx: 2,
            class: classes.join(" "),
          },
          title(`${a.activityId} ${a.name}\nPlan ${dayRange(planStart, a.plannedStartDay, a.plannedFinishDay)}\nStatus ${a.status}`),
        ),
      );
      const delta = this.impact.get(a.activityId);
      if (delta) {
        const x1 = x(a.plannedFinishDay);
        if (delta > 0) {
          const x2 = x(a.plannedFinishDay + delta);
          svg.append(
            s(
              "rect",
              { x: x1, y: by, width: Math.max(2, x2 - x1), height: BAR_H, class: "g-impact", fill: "url(#gantt-hatch)" },
              title(`${a.activityId}: +${delta} days from the change order`),
            ),
          );
          svg.append(s("text", { x: x2 + 3, y: y + 15, class: "g-impact-label" }, fmt.signedDays(delta)));
        } else {
          svg.append(s("text", { x: x1 + 3, y: y + 15, class: "g-impact-label" }, fmt.signedDays(delta)));
        }
      }
      for (const hold of this.holds.filter((item) => item.activityId === a.activityId)) {
        const hx = x(fmt.isoToDay(planStart, hold.heldFrom));
        svg.append(
          s(
            "g",
            { class: "g-hold" },
            s("line", { x1: hx, x2: hx, y1: y + 1, y2: y + ROW_H - 1 }),
            s("text", { x: hx + 3, y: y + 9 }, "HOLD"),
            title(`Hot work held from ${fmt.date(hold.heldFrom)} in ${hold.zone}: ${hold.requiredAction || ""}`),
          ),
        );
      }
      const option = previewRows.get(a.activityId);
      if (option) {
        const x1 = x(option.startDay);
        const x2 = x(option.finishDay);
        svg.append(
          s(
            "rect",
            { x: x1, y: by + 3, width: Math.max(2, x2 - x1), height: BAR_H - 6, rx: 1.5, class: "g-preview" },
            title(
              `${this.preview.optionId}: ${a.activityId} ${dayRange(planStart, option.startDay, option.finishDay)}` +
                (option.overtimeDays ? `\nOvertime ${option.overtimeDays} days` : ""),
            ),
          ),
        );
        if (option.overtimeDays) {
          svg.append(s("text", { x: x2 + 3, y: y + 15, class: "g-ot-label" }, `OT ${option.overtimeDays} d`));
        }
      }
      y += ROW_H;
    });

    // Docks and quays
    section("Docks & quays");
    docks.forEach((dock, index) => {
      stripe(index);
      label(`${dock.dockId}  ${DOCK_KINDS[dock.kind] || dock.kind}`, `${dock.dockId} (${DOCK_KINDS[dock.kind] || dock.kind})`);
      for (const booking of dock.bookings) {
        if (booking.finishDay <= MIN_DAY || booking.startDay >= maxDay) continue;
        const own = booking.hullId === this.yard.hullId;
        const x1 = x(booking.startDay);
        const x2 = x(booking.finishDay);
        svg.append(
          s(
            "rect",
            { x: x1, y: y + 4, width: Math.max(2, x2 - x1 - 1), height: ROW_H - 8, rx: 2, class: own ? "g-booking is-own" : "g-booking" },
            title(`${booking.bookingId} · ${booking.hullId} · ${booking.purpose}\n${dayRange(planStart, booking.startDay, booking.finishDay)}`),
          ),
        );
        barText(x1, x2, `${booking.hullId} ${booking.purpose}`, own ? "g-bar-text is-own" : "g-bar-text");
      }
      y += ROW_H;
    });

    // Permits to work
    section("Permits to work");
    sortedPermits.forEach((permit, index) => {
      stripe(index);
      const type = PERMIT_TYPES[permit.permitType] || permit.permitType;
      label(`${permit.permitId}  ${type}`, `${permit.permitId} ${type} · ${permit.zone} · ${permit.status} · issued by ${permit.issuedBy}`);
      const startDay = fmt.isoToDay(planStart, permit.validFrom);
      const finishDay = fmt.isoToDay(planStart, permit.validTo) + 1;
      const x1 = x(startDay);
      const x2 = x(finishDay);
      svg.append(
        s(
          "rect",
          {
            x: x1,
            y: y + 4,
            width: Math.max(2, x2 - x1),
            height: ROW_H - 8,
            rx: 2,
            class: `g-permit type-${permit.permitType} status-${permit.status}`,
          },
          title(`${permit.permitId} ${type} in ${permit.zone}: ${fmt.date(permit.validFrom)} – ${fmt.date(permit.validTo)} (${permit.status})`),
        ),
      );
      barText(x1, x2, permit.zone, "g-bar-text");
      y += ROW_H;
    });

    // Markers on top of everything, each with its own label lane under the axis.
    markers.forEach((marker, lane) => {
      const mx = x(marker.day);
      const ly = AXIS_H + lane * LANE_H + 10;
      const right = mx > width - 170;
      svg.append(
        s(
          "g",
          { class: `g-marker ${marker.cls}` },
          s("line", { x1: mx, x2: mx, y1: ly - 9, y2: y }),
          s("text", { x: right ? mx - 4 : mx + 4, y: ly, "text-anchor": right ? "end" : "start" }, marker.label),
        ),
      );
    });

    svg.dataset.dayWidth = dayW.toFixed(2);
    setChildren(this.root, svg);
  }
}

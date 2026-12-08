// Permits to work: the list from GET /api/yard and the "Issue hot-work permit" form of the PTW
// simulator (SafetyOfficer only; the BFF exchanges the user token for Permit.Issue, SEC-04).

import { describeError } from "./api.js";
import { h, setChildren } from "./dom.js";
import * as fmt from "./format.js";

const PERMIT_TYPES = [
  ["HOT_WORK", "Hot work"],
  ["CONFINED_SPACE", "Confined space"],
  ["WORK_AT_HEIGHT", "Work at height"],
];
const TYPE_LABELS = Object.fromEntries(PERMIT_TYPES);

export class PermitsPanel {
  constructor(root, { api, isSafetyOfficer, currentRunId, onIssued, toast }) {
    this.root = root;
    this.api = api;
    this.isSafetyOfficer = isSafetyOfficer;
    this.currentRunId = currentRunId;
    this.onIssued = onIssued;
    this.toast = toast;
    this.permits = [];
    this.zones = [];
    this.issued = new Set();
    this.list = h("div", { class: "permit-list" });
    this.formArea = h("div", { class: "permit-form-area" });
    setChildren(root, this.formArea, this.list);
    this.buildForm();
    this.renderList();
  }

  setYard(yard) {
    this.permits = yard.permits || [];
    const zones = new Set();
    for (const activity of yard.activities || []) if (activity.zone) zones.add(activity.zone);
    for (const permit of this.permits) if (permit.zone) zones.add(permit.zone);
    this.zones = [...zones].sort();
    if (this.zoneList) setChildren(this.zoneList, this.zones.map((zone) => h("option", { value: zone })));
    this.renderList();
  }

  buildForm() {
    if (!this.isSafetyOfficer()) {
      setChildren(
        this.formArea,
        h("p", { class: "muted" }, "Only a user with the SafetyOfficer role can issue permits (PTW simulator)."),
      );
      return;
    }
    this.zoneList = h("datalist", { id: "permit-zones" });
    this.zone = h("input", {
      id: "permit-zone",
      name: "zone",
      required: true,
      minlength: "3",
      maxlength: "40",
      list: "permit-zones",
      placeholder: "DOCK-1/ER",
      autocomplete: "off",
    });
    this.type = h(
      "select",
      { id: "permit-type", name: "permitType" },
      PERMIT_TYPES.map(([value, label]) => h("option", { value }, label)),
    );
    this.validFrom = h("input", { id: "permit-from", name: "validFrom", type: "date", required: true });
    this.validTo = h("input", { id: "permit-to", name: "validTo", type: "date", required: true });
    this.linkRun = h("input", { id: "permit-run", name: "linkRun", type: "checkbox", checked: true });
    this.error = h("p", { class: "inline-error", hidden: true });
    this.submit = h("button", { type: "submit", class: "btn btn-warning" }, "Issue permit");
    this.form = h(
      "form",
      { class: "permit-form", novalidate: true },
      h("div", { class: "field" }, h("label", { for: "permit-zone" }, "Zone"), this.zone, this.zoneList),
      h("div", { class: "field" }, h("label", { for: "permit-type" }, "Permit type"), this.type),
      h("div", { class: "field" }, h("label", { for: "permit-from" }, "Valid from"), this.validFrom),
      h("div", { class: "field" }, h("label", { for: "permit-to" }, "Valid to"), this.validTo),
      h(
        "label",
        { class: "check", for: "permit-run" },
        this.linkRun,
        h("span", null, "Link to the current run (trace correlation)"),
      ),
      h("div", { class: "form-actions" }, this.submit),
      this.error,
    );
    this.form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.issue();
    });
    setChildren(this.formArea, this.form);
  }

  /** Prefills the form from a hold.applied event. */
  prefill(hold, validTo) {
    if (!this.form) return;
    this.zone.value = hold.zone || "";
    this.type.value = "HOT_WORK";
    this.validFrom.value = hold.heldFrom || "";
    this.validTo.value = validTo || (hold.heldFrom ? fmt.addDays(hold.heldFrom, 6) : "");
    this.linkRun.checked = Boolean(this.currentRunId());
    this.showError("");
    this.root.scrollIntoView({ behavior: "smooth", block: "nearest" });
    this.zone.focus({ preventScroll: true });
  }

  showError(message) {
    this.error.textContent = message;
    this.error.hidden = !message;
  }

  validate() {
    const zone = this.zone.value.trim();
    if (zone.length < 3 || zone.length > 40) return "Zone must have 3 to 40 characters.";
    if (!this.validFrom.value || !this.validTo.value) return "Enter both validity dates.";
    if (this.validTo.value < this.validFrom.value) return "Valid to must be on or after valid from.";
    return "";
  }

  async issue() {
    const problem = this.validate();
    this.showError(problem);
    if (problem) return;
    const body = {
      zone: this.zone.value.trim(),
      permitType: this.type.value,
      validFrom: this.validFrom.value,
      validTo: this.validTo.value,
    };
    const runId = this.currentRunId();
    if (runId && this.linkRun.checked) body.runId = runId;
    this.submit.disabled = true;
    this.submit.textContent = "Issuing…";
    try {
      const permit = await this.api.post("/api/permits", body);
      this.issued.add(permit.permitId);
      this.toast(`Permit ${permit.permitId} issued: ${TYPE_LABELS[permit.permitType] || permit.permitType} in ${permit.zone}, ${fmt.shortDate(permit.validFrom)} – ${fmt.date(permit.validTo)}.`, "success");
      this.onIssued(permit);
    } catch (error) {
      this.showError(describeError(error));
    } finally {
      this.submit.disabled = false;
      this.submit.textContent = "Issue permit";
    }
  }

  renderList() {
    if (!this.permits.length) {
      setChildren(this.list, h("p", { class: "muted" }, "No permits loaded."));
      return;
    }
    const sorted = [...this.permits].sort((a, b) => a.permitId.localeCompare(b.permitId));
    setChildren(
      this.list,
      h(
        "div",
        { class: "table-wrap" },
        h(
          "table",
          { class: "permit-table" },
          h(
            "thead",
            null,
            h(
              "tr",
              null,
              h("th", { scope: "col" }, "Permit"),
              h("th", { scope: "col" }, "Type"),
              h("th", { scope: "col" }, "Zone"),
              h("th", { scope: "col" }, "Valid"),
              h("th", { scope: "col" }, "Status"),
              h("th", { scope: "col" }, "Issued by"),
            ),
          ),
          h(
            "tbody",
            null,
            sorted.map((permit) =>
              h(
                "tr",
                { class: this.issued.has(permit.permitId) ? "is-new" : null },
                h("td", { class: "mono" }, permit.permitId),
                h("td", null, h("span", { class: `badge permit-${permit.permitType}` }, TYPE_LABELS[permit.permitType] || permit.permitType)),
                h("td", { class: "mono" }, permit.zone),
                h("td", { class: "nowrap" }, `${fmt.shortDate(permit.validFrom)} – ${fmt.date(permit.validTo)}`),
                h("td", null, permit.status),
                h("td", null, permit.issuedBy),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

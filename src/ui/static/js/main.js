// Control tower SPA entry point: configuration, sign-in, run lifecycle and event handling.

import { ApiError, createApi, describeError } from "./api.js";
import { initAuth, isRedirectBridge, runRedirectBridge } from "./auth.js";
import { $, h, setChildren, show } from "./dom.js";
import { Feed } from "./feed.js";
import * as fmt from "./format.js";
import { Gantt } from "./gantt.js";
import { LedgerPanel } from "./ledger.js";
import { OptionsPanel } from "./options.js";
import { HullCard, RunMeta, Toaster, WarmupPanel } from "./panels.js";
import { PermitsPanel } from "./permits.js";
import { RunStream } from "./sse.js";
import { StageStrip } from "./stages.js";

const RUN_KEY = "shipyard.ui.runId";
const RUN_ID_RE = /^run-\d{8}-\d{6}-[0-9a-f]{4}$/;
const DESIGN_AGENT = "design-change-agent";
const CO_HINTS = {
  "CO-117": "Main storyline: delivery at risk, a partner prompt injection and a hot-work hold",
  "CO-118": "Smaller change: a few days at risk, quick recovery",
  "CO-119": "Control case: no delivery risk, no recovery needed",
};
const STREAM_LABELS = {
  connecting: "Connecting…",
  live: "Live",
  reconnecting: "Reconnecting…",
  ended: "Complete",
  error: "Stream error",
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function newRun(runId, changeOrderId) {
  return {
    runId,
    changeOrderId,
    status: "RUNNING",
    stage: null,
    entered: new Map(),
    alerts: new Map(),
    t0: null,
    awaitingDecision: false,
    decided: false,
    failedStage: null,
    traceId: null,
  };
}

class App {
  constructor({ config, auth, api, me }) {
    this.config = config;
    this.auth = auth;
    this.api = api;
    this.me = me;
    this.roles = new Set(me.roles || []);
    this.run = null;
    this.stream = null;
    this.yard = null;
    this.deciding = false;
    this.proposalLoading = null;
    this.pendingDecision = null;
  }

  isPlanner() {
    return this.roles.has("Planner");
  }

  isSafetyOfficer() {
    return this.roles.has("SafetyOfficer");
  }

  toast(message, kind = "info") {
    this.toaster.show(message, kind);
  }

  init() {
    this.toaster = new Toaster($("toasts"));
    this.renderHeader();
    this.stages = new StageStrip($("stages"));
    this.stages.render(null);
    this.hullCard = new HullCard($("hull-card"), $("hull-chip"));
    this.runMeta = new RunMeta($("run-meta"));
    this.gantt = new Gantt($("gantt"), $("gantt-legend"));
    this.feed = new Feed($("feed"), {
      canIssuePermit: () => this.isSafetyOfficer(),
      onIssuePermit: (hold) => this.permits.prefill(hold, this.suggestPermitEnd(hold)),
    });
    this.options = new OptionsPanel($("options"), $("options-status"), {
      isPlanner: () => this.isPlanner(),
      onSelect: (option) => this.gantt.setPreview(option),
      onApprove: (option) => this.openDecision("APPROVE", option),
      onReject: () => this.openDecision("REJECT", null),
    });
    this.ledger = new LedgerPanel($("ledger"), {
      onRefresh: () => this.loadLedger(),
      canRefresh: () => this.isPlanner(),
    });
    this.permits = new PermitsPanel($("permits"), {
      api: this.api,
      isSafetyOfficer: () => this.isSafetyOfficer(),
      currentRunId: () => (this.run ? this.run.runId : null),
      onIssued: () => this.refreshYard(),
      toast: (message, kind) => this.toast(message, kind),
    });
    this.warmup = new WarmupPanel($("warmup-panel"), { api: this.api, toast: (message, kind) => this.toast(message, kind) });
    this.renderPresenter();
    this.wireDialogs();

    $("show-tools").addEventListener("change", (event) => this.feed.setShowTools(event.target.checked));
    $("yard-refresh").addEventListener("click", () => this.refreshYard());
    window.addEventListener("hashchange", () => this.onHashChange());

    show($("boot"), false);
    show($("app"), true);
    this.refreshYard();
    this.restoreRun();
  }

  // -- header and presenter ------------------------------------------------------------
  renderHeader() {
    $("user-name").textContent = this.me.name || "Signed in";
    setChildren(
      $("user-roles"),
      [...this.roles].sort().map((role) => h("span", { class: "tag tag-role" }, role)),
      this.roles.size ? null : h("span", { class: "tag tag-error", title: "Ask an administrator for the Planner or SafetyOfficer app role" }, "No app role"),
    );
    show($("auth-badge"), this.auth.mode === "dev");
    const signOut = $("signout-button");
    show(signOut, this.auth.mode !== "dev");
    signOut.addEventListener("click", () => this.auth.signOut());
  }

  renderPresenter() {
    const picker = $("co-picker");
    const orders = this.config.changeOrders || [];
    setChildren(
      picker,
      orders.map((order, index) =>
        h(
          "label",
          { class: "co-option" },
          h("input", { type: "radio", name: "changeOrder", value: order.id, checked: index === 0 }),
          h(
            "span",
            { class: "co-body" },
            h("span", { class: "co-id" }, order.id),
            h("span", { class: "co-title" }, order.title),
            CO_HINTS[order.id] ? h("span", { class: "co-hint" }, CO_HINTS[order.id]) : null,
          ),
        ),
      ),
    );
    const start = $("start-button");
    const warm = $("warmup-button");
    const reset = $("reset-button");
    start.addEventListener("click", () => this.startRun());
    warm.addEventListener("click", () => this.warmup.run(warm));
    reset.addEventListener("click", () => $("reset-dialog").showModal());
    const planner = this.isPlanner();
    for (const button of [start, warm, reset]) {
      button.disabled = !planner;
      if (!planner) button.title = "Requires the Planner role";
    }
    if (!planner) {
      const hint = $("start-hint");
      hint.textContent = "Starting runs, decisions, warm-up and reset require the Planner role.";
      show(hint, true);
    }
  }

  selectedChangeOrder() {
    const checked = document.querySelector('input[name="changeOrder"]:checked');
    return checked ? checked.value : "CO-117";
  }

  /** Keeps the picker in sync with the run on screen (for example after restoring a run from the URL). */
  selectChangeOrder(changeOrderId) {
    for (const input of document.querySelectorAll('input[name="changeOrder"]')) {
      if (input.value === changeOrderId) input.checked = true;
    }
  }

  // -- yard ------------------------------------------------------------------------------
  async refreshYard() {
    try {
      const hullId = encodeURIComponent(this.config.hullId || "H-2601");
      const yard = await this.api.get(`/api/yard?hullId=${hullId}`);
      this.yard = yard;
      this.hullCard.setYard(yard);
      this.gantt.setYard(yard);
      this.permits.setYard(yard);
    } catch (error) {
      this.gantt.setError(`The yard plan could not be loaded: ${describeError(error)}`);
      this.toast(`Yard plan: ${describeError(error)}`, "error");
    }
  }

  // -- runs ------------------------------------------------------------------------------
  async startRun() {
    const button = $("start-button");
    const changeOrderId = this.selectedChangeOrder();
    button.disabled = true;
    button.textContent = "Starting…";
    try {
      const accepted = await this.api.post("/api/runs", { changeOrderId });
      this.beginRun(accepted.runId, changeOrderId, accepted.eventsUrl);
      this.refreshYard();
    } catch (error) {
      this.toast(`The run could not be started: ${describeError(error)}`, "error");
    } finally {
      button.disabled = !this.isPlanner();
      button.textContent = "Start run";
    }
  }

  beginRun(runId, changeOrderId, eventsUrl = null) {
    if (this.stream) this.stream.stop();
    this.run = newRun(runId, changeOrderId);
    this.deciding = false;
    this.pendingDecision = null;
    this.proposalLoading = null;
    sessionStorage.setItem(RUN_KEY, runId);
    if (window.location.hash !== `#run=${runId}`) window.history.replaceState(null, "", `#run=${runId}`);
    this.feed.reset("Waiting for the first event…");
    this.options.reset();
    this.ledger.reset();
    this.ledger.setRun(runId);
    this.gantt.clearOverlays();
    this.gantt.draw();
    this.hullCard.clearRun();
    this.runMeta.start({ runId, changeOrderId });
    this.selectChangeOrder(changeOrderId);
    this.renderStages();
    const run = this.run;
    this.stream = new RunStream({
      url: eventsUrl || `/api/runs/${encodeURIComponent(runId)}/events`,
      getToken: (options) => this.auth.getToken(options),
      onEvent: (event) => {
        if (this.run === run) this.onEvent(event);
      },
      onStatus: (status, info) => {
        if (this.run === run) this.onStreamStatus(status, info);
      },
    }).start();
  }

  clearRun() {
    if (this.stream) this.stream.stop();
    this.stream = null;
    this.run = null;
    sessionStorage.removeItem(RUN_KEY);
    if (window.location.hash) window.history.replaceState(null, "", window.location.pathname);
    this.feed.reset();
    this.options.reset();
    this.ledger.reset();
    this.gantt.clearOverlays();
    this.gantt.draw();
    this.hullCard.clearRun();
    this.runMeta.clear();
    this.renderStream(null);
    this.stages.render(null);
  }

  runIdFromHash() {
    const match = /(?:^#|&)run=([^&]+)/.exec(window.location.hash);
    return match ? decodeURIComponent(match[1]) : null;
  }

  async restoreRun() {
    const runId = this.runIdFromHash() || sessionStorage.getItem(RUN_KEY);
    if (!runId || !RUN_ID_RE.test(runId)) return;
    try {
      const view = await this.api.get(`/api/runs/${runId}`);
      this.beginRun(runId, view.run.changeOrderId);
      this.applyRunView(view);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        sessionStorage.removeItem(RUN_KEY);
        window.history.replaceState(null, "", window.location.pathname);
      } else {
        this.toast(`Run ${runId} could not be restored: ${describeError(error)}`, "error");
      }
    }
  }

  onHashChange() {
    const runId = this.runIdFromHash();
    if (runId && RUN_ID_RE.test(runId) && (!this.run || this.run.runId !== runId)) this.restoreRun();
  }

  applyRunView(view) {
    const run = this.run;
    if (!run || !view || !view.run || view.run.runId !== run.runId) return;
    const record = view.run;
    if (record.traceId) {
      run.traceId = record.traceId;
      this.runMeta.update({ traceId: record.traceId });
    }
    if (view.proposal) this.options.setProposal(view.proposal);
  }

  /** The proposal is persisted around options.ready; poll GET /api/runs/{id} until it is there. */
  loadProposal() {
    const run = this.run;
    if (!run || this.proposalLoading || this.options.proposal) return;
    this.proposalLoading = (async () => {
      for (let attempt = 0; attempt < 6 && this.run === run && !this.options.proposal; attempt += 1) {
        try {
          this.applyRunView(await this.api.get(`/api/runs/${run.runId}`));
        } catch (error) {
          if (attempt === 5) this.toast(`Proposal: ${describeError(error)}`, "error");
        }
        if (this.options.proposal) break;
        await sleep(600 * (attempt + 1));
      }
    })().finally(() => {
      this.proposalLoading = null;
      this.updateDecisionState();
    });
  }

  async loadLedger() {
    const run = this.run;
    if (!run || !this.isPlanner()) return;
    this.ledger.setLoading(true);
    try {
      const response = await this.api.get(`/api/runs/${run.runId}/ledger`);
      if (this.run === run) this.ledger.setRows(response.rows);
    } catch (error) {
      if (this.run === run) this.ledger.setError(describeError(error));
    }
  }

  // -- events ----------------------------------------------------------------------------
  stageModel() {
    const run = this.run;
    if (!run) return null;
    return {
      stage: run.stage,
      entered: run.entered,
      awaitingDecision: run.awaitingDecision && !run.decided,
      failedStage: run.failedStage,
      alerts: run.alerts,
    };
  }

  renderStages() {
    this.stages.render(this.stageModel());
  }

  addAlert(stage, cls, text) {
    const list = this.run.alerts.get(stage) || [];
    list.push({ cls, text });
    this.run.alerts.set(stage, list);
  }

  onEvent(event) {
    const run = this.run;
    const data = event.data || {};
    const ts = Date.parse(event.ts);
    if (run.t0 === null && Number.isFinite(ts)) run.t0 = ts;
    if (!run.entered.has(event.stage)) run.entered.set(event.stage, Number.isFinite(ts) ? Math.max(0, ts - run.t0) : 0);
    run.stage = event.stage;
    if (event.traceId && !run.traceId) {
      run.traceId = event.traceId;
      this.runMeta.update({ traceId: event.traceId });
    }
    this.feed.add(event);

    switch (event.type) {
      case "run.started":
        this.runMeta.update({
          status: "RUNNING",
          startedAt: event.ts,
          changeOrderId: data.changeOrderId || run.changeOrderId,
          llmMode: data.llmMode,
          dataBackend: data.dataBackend,
        });
        break;
      case "a2a.response":
        if (data.target === DESIGN_AGENT && data.payload && Array.isArray(data.payload.items)) {
          this.hullCard.setImpact(data.payload.items);
          this.gantt.setImpact(data.payload.items);
        }
        break;
      case "guardrail.flagged":
        this.addAlert(event.stage, "alert-danger", `Prompt injection blocked · ${data.subcontractorId || "partner"}`);
        break;
      case "offer.rejected":
        this.addAlert(event.stage, "alert-warning", `Offer rejected · ${data.wpId || ""}`.trim());
        break;
      case "hold.applied":
        this.addAlert(event.stage, "alert-hold", `Hot-work hold · ${data.activityId || ""}`.trim());
        this.gantt.addHold(data);
        break;
      case "risk.updated":
        this.hullCard.setRisk(data);
        this.gantt.setProjection(data.projectedFinishDay);
        break;
      case "options.ready":
        this.options.setSummary(data);
        this.loadProposal();
        break;
      case "decision.requested":
        run.awaitingDecision = true;
        run.status = "AWAITING_DECISION";
        this.runMeta.update({ status: run.status });
        this.updateDecisionState();
        this.loadProposal();
        break;
      case "decision.received":
        run.awaitingDecision = false;
        run.decided = true;
        run.status = "RUNNING";
        this.runMeta.update({ status: run.status });
        this.options.setDecision(data);
        break;
      case "commit.completed":
        this.hullCard.setCommitted(data);
        if (data.decision === "APPROVE") this.gantt.commitApplied();
        this.refreshYard();
        if (!this.ledger.commit) this.loadLedger();
        break;
      case "run.completed":
        run.status = "COMPLETED";
        run.awaitingDecision = false;
        this.runMeta.update({ status: run.status, durationMs: data.durationMs });
        this.updateDecisionState();
        if (data.outcome === "no_recovery_needed") this.options.reset("No recovery needed: the change does not put the delivery date at risk.");
        break;
      case "run.failed":
        run.status = "FAILED";
        run.awaitingDecision = false;
        run.failedStage = data.failedStage || event.stage;
        this.runMeta.update({ status: run.status, durationMs: Number.isFinite(ts) ? Math.max(0, ts - run.t0) : undefined });
        this.updateDecisionState();
        this.toast(`Run failed: ${data.message || event.title}`, "error");
        break;
      default:
        break;
    }
    this.renderStages();
  }

  onStreamStatus(status, info) {
    this.renderStream(status, info);
    if (status === "error" && info) {
      const body = info.body || {};
      this.toast(`Event stream: ${body.message || `HTTP ${info.status}`}`, "error");
    }
  }

  renderStream(status) {
    const pill = $("stream-status");
    if (!status) {
      show(pill, false);
      return;
    }
    pill.className = `stream-status stream-${status}`;
    pill.textContent = STREAM_LABELS[status] || status;
    show(pill, true);
  }

  // -- decision --------------------------------------------------------------------------
  updateDecisionState() {
    const run = this.run;
    const canDecide = Boolean(run) && this.isPlanner() && run.awaitingDecision && !run.decided && run.status !== "FAILED";
    this.options.setDecisionState({ canDecide, busy: this.deciding });
  }

  openDecision(decision, option) {
    const proposal = this.options.proposal;
    if (!this.run || !proposal) return;
    this.pendingDecision = { decision, option };
    const dialog = $("decision-dialog");
    const confirm = $("decision-confirm");
    if (decision === "APPROVE") {
      $("decision-title").textContent = `Approve ${option.optionId}: ${option.title}`;
      $("decision-summary").textContent =
        `${option.daysRecovered} days recovered, ${option.lateDays} late days, added cost ${fmt.usd(option.addedCostUsd)}, ` +
        `projected delivery ${fmt.date(option.projectedDeliveryDate)}. The new schedule is committed and the hull status updated.`;
      setChildren($("decision-preconditions"), (option.preconditions || []).map((text) => h("li", null, text)));
      confirm.textContent = `Approve ${option.optionId}`;
      confirm.className = "btn btn-primary";
    } else {
      $("decision-title").textContent = "Reject all options";
      $("decision-summary").textContent =
        `The schedule stays unchanged and ${proposal.changeOrderId} remains a delivery risk (${fmt.dayCount(proposal.daysAtRisk)}). The rejection is recorded in the ledger.`;
      setChildren($("decision-preconditions"));
      confirm.textContent = "Reject all";
      confirm.className = "btn btn-danger";
    }
    $("decision-comment").value = "";
    dialog.returnValue = "";
    dialog.showModal();
  }

  wireDialogs() {
    const decisionDialog = $("decision-dialog");
    decisionDialog.addEventListener("close", () => {
      const pending = this.pendingDecision;
      this.pendingDecision = null;
      if (decisionDialog.returnValue === "confirm" && pending) {
        this.submitDecision(pending.decision, pending.option, $("decision-comment").value.trim());
      }
    });
    const resetDialog = $("reset-dialog");
    resetDialog.addEventListener("close", () => {
      if (resetDialog.returnValue === "confirm") this.resetDemo();
      resetDialog.returnValue = "";
    });
  }

  async submitDecision(decision, option, comment) {
    const run = this.run;
    const proposalId = this.options.proposalId();
    if (!run || !proposalId || this.deciding) return;
    this.deciding = true;
    this.updateDecisionState();
    try {
      const body = { proposalId, decision, comment };
      if (option) body.optionId = option.optionId;
      const commit = await this.api.post(`/api/runs/${run.runId}/decision`, body);
      if (this.run !== run) return;
      run.decided = true;
      this.ledger.setCommit(commit);
      this.options.setDecision({
        decision: commit.decision,
        optionId: commit.optionId,
        decidedBy: this.me.name,
        commitId: commit.commitId,
      });
      const what = commit.decision === "APPROVE" ? `${commit.optionId} approved and committed as schedule v${commit.scheduleVersion}` : "All options rejected";
      this.toast(`${what}. ${commit.ledger.length} ledger rows${commit.idempotentReplay ? " (idempotent replay)" : ""}.`, "success");
    } catch (error) {
      const committed = error instanceof ApiError && error.details.some((detail) => detail.startsWith("commitId:"));
      this.toast(
        committed
          ? `${describeError(error)} Press the same button again to retry.`
          : `The decision was not committed: ${describeError(error)}`,
        committed ? "warning" : "error",
      );
    } finally {
      this.deciding = false;
      if (this.run === run) this.updateDecisionState();
    }
  }

  async resetDemo() {
    const button = $("reset-button");
    button.disabled = true;
    try {
      const result = await this.api.post("/api/reset");
      const total = Object.values(result.containers || {}).reduce((sum, count) => sum + count, 0);
      this.clearRun();
      await this.refreshYard();
      this.toast(`Demo data reset by ${result.resetBy}: ${total} documents restored. Runs, proposals and ledger rows are kept.`, "success");
    } catch (error) {
      this.toast(`Reset failed: ${describeError(error)}`, "error");
    } finally {
      button.disabled = !this.isPlanner();
    }
  }

  // -- permits ---------------------------------------------------------------------------
  /** Suggested permit end for a hold: the held activity's last day in the selected (or recommended) option. */
  suggestPermitEnd(hold) {
    const option = this.options.selected() || this.options.options()[0];
    const row = option && Array.isArray(option.schedule) ? option.schedule.find((r) => r.activityId === hold.activityId) : null;
    return row ? row.finishDate : null;
  }
}

// -- boot ------------------------------------------------------------------------------------
function fail(message) {
  show($("signin"), false);
  show($("app"), false);
  show($("boot"), true);
  const text = $("boot-message");
  text.textContent = message;
  text.className = "inline-error";
}

async function loadConfig() {
  const response = await fetch("/api/config", { cache: "no-store", headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`The configuration could not be loaded (HTTP ${response.status}).`);
  return response.json();
}

function showSignIn(auth) {
  show($("boot"), false);
  show($("signin"), true);
  const error = $("signin-error");
  if (auth.redirectError) {
    error.textContent = `Sign-in failed: ${auth.redirectError.errorMessage || auth.redirectError.message || auth.redirectError}`;
    show(error, true);
  }
  $("signin-button").addEventListener("click", () =>
    auth.signIn().catch((err) => {
      error.textContent = `Sign-in failed: ${err.message || err}`;
      show(error, true);
    }),
  );
}

async function boot() {
  if (isRedirectBridge()) {
    // Loaded in a hidden iframe or popup by MSAL.js: hand the response to the main window.
    $("boot-message").textContent = "Completing sign-in…";
    await runRedirectBridge();
    return;
  }
  let config;
  let auth;
  try {
    config = await loadConfig();
    auth = await initAuth(config);
  } catch (error) {
    fail(error.message || String(error));
    return;
  }
  if (!auth.isSignedIn()) {
    showSignIn(auth);
    return;
  }
  const api = createApi(auth);
  let me;
  try {
    me = await api.get("/api/me");
  } catch (error) {
    fail(`Your account could not be verified: ${describeError(error)}`);
    return;
  }
  const app = new App({ config, auth, api, me });
  app.init();
  window.shipyard = app; // handy in the browser console during a demo
}

boot().catch((error) => fail(`The control tower failed to start: ${error.message || error}`));

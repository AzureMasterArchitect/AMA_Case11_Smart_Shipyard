// Formatting helpers and display labels (pure functions: no DOM access).
// Money is USD with thousands separators; exposure is a range in millions ("USD 7.7M–15.4M").

const INTEGER = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const DATE_LONG = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const DATE_SHORT = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const CLOCK = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const DAY_MS = 86_400_000;

export const DASH = "—";

export const AGENT_NAMES = {
  orchestrator: "Orchestrator",
  "design-change-agent": "Design-Change Impact Agent",
  "risk-agent": "Delivery Risk Agent",
  "negotiation-agent": "Subcontractor Negotiation Agent",
  "safety-agent": "Skill & Safety Sequencing Agent",
  "schedule-agent": "Yard Schedule Agent",
};

export const STAGES = [
  { id: "change_lands", step: 1, title: "Change lands", sub: "Design change → impact delta from the enclave" },
  { id: "agents_replan", step: 2, title: "Agents replan", sub: "Negotiation and safety sequencing in parallel" },
  { id: "ranked_recovery", step: 3, title: "Ranked recovery", sub: "Solver options ranked by cost and risk" },
  { id: "planner_commits", step: 4, title: "Planner commits", sub: "Human approval, schedule and ledger commit" },
];

export const STAGE_ORDER = ["change_lands", "agents_replan", "ranked_recovery", "planner_commits", "done"];

export const HULL_STATUS_LABELS = {
  green: "On schedule",
  amber: "Late days reduced",
  red: "Delivery at risk",
};

export const OUTCOME_LABELS = {
  committed: "Recovery plan committed",
  rejected: "Options rejected",
  no_recovery_needed: "No recovery needed",
};

// The same titles as shipyard_common.ranking.STRATEGY_TITLES (options.ready carries only the strategy).
export const STRATEGY_TITLES = {
  resequence_overtime: "Resequence + targeted overtime",
  dock_swap: "Dock swap + in-dock ER outfitting",
  absorb: "Absorb: zero-cost resequence",
};

export function isNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

export function integer(value) {
  return isNumber(value) ? INTEGER.format(value) : DASH;
}

/** "USD 336,000" */
export function usd(value) {
  return isNumber(value) ? `USD ${INTEGER.format(value)}` : DASH;
}

/** "7.7M" */
export function millions(value) {
  return `${(value / 1_000_000).toFixed(1)}M`;
}

/** "USD 7.7M–15.4M" (the same display string as the narration facts, 07 section 8). */
export function exposure(low, high) {
  if (!isNumber(low) || !isNumber(high)) return DASH;
  if (low === 0 && high === 0) return "USD 0";
  return `USD ${millions(low)}–${millions(high)}`;
}

/** Dock adherence ratio 0..1 → "83.3%" */
export function percent(ratio) {
  return isNumber(ratio) ? `${(ratio * 100).toFixed(1)}%` : DASH;
}

/** "1 day", "11 days" */
export function dayCount(value) {
  if (!isNumber(value)) return DASH;
  return `${value} ${Math.abs(value) === 1 ? "day" : "days"}`;
}

/** "+7 d", "−3 d", "0 d" */
export function signedDays(value) {
  if (!isNumber(value)) return DASH;
  if (value > 0) return `+${value} d`;
  if (value < 0) return `\u2212${Math.abs(value)} d`;
  return "0 d";
}

/** Milliseconds (UTC midnight) of an ISO date "YYYY-MM-DD" (a datetime prefix is accepted). */
export function parseIsoDate(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(typeof value === "string" ? value : "");
  return match ? Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : Number.NaN;
}

export function isoDate(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

export function addDays(iso, count) {
  return isoDate(parseIsoDate(iso) + count * DAY_MS);
}

/** Plan day index → ISO date ("day 0" is the hull's plan start date). */
export function dayToIso(planStart, day) {
  return isoDate(parseIsoDate(planStart) + day * DAY_MS);
}

/** ISO date → plan day index. */
export function isoToDay(planStart, value) {
  return Math.round((parseIsoDate(value) - parseIsoDate(planStart)) / DAY_MS);
}

/** "6 Jan 2027" */
export function date(value) {
  const ms = parseIsoDate(value);
  return Number.isNaN(ms) ? DASH : DATE_LONG.format(ms);
}

/** "6 Jan" */
export function shortDate(value) {
  const ms = parseIsoDate(value);
  return Number.isNaN(ms) ? DASH : DATE_SHORT.format(ms);
}

/** Local wall-clock time of a timestamp: "14:03:12". */
export function clock(timestamp) {
  const parsed = new Date(timestamp);
  return Number.isNaN(parsed.getTime()) ? "" : CLOCK.format(parsed);
}

/** "8.4 s", "2 min 05 s" */
export function duration(ms) {
  if (!isNumber(ms) || ms < 0) return DASH;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.floor((ms % 60_000) / 1000);
  return `${minutes} min ${String(seconds).padStart(2, "0")} s`;
}

export function shortHash(value, length = 12) {
  if (!value) return DASH;
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function truncate(text, length) {
  const value = String(text ?? "");
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

export function agentName(agent) {
  return AGENT_NAMES[agent] || agent || "Unknown agent";
}

export function stageIndex(stage) {
  return STAGE_ORDER.indexOf(stage);
}

/** Pretty JSON for payload boxes, capped so a huge payload cannot freeze the feed. */
export function prettyJson(value, limit = 4000) {
  let text;
  try {
    text = JSON.stringify(value, null, 2);
  } catch {
    text = String(value);
  }
  return truncate(text ?? "", limit);
}

// What the dispatcher starts at each five-minute tick (pure; no I/O).
//
// GitHub starts this repo's scheduled runs hours late or not at all (Dec 2026:
// Refresh Data 2-3 of ~26 a day, Intraday 1-3 of ~108). A run started through
// the API (workflow_dispatch) starts at once, so a Cloudflare Worker cron calls
// the API on this timetable, which copies the GitHub crons (all times UTC):
//
//   full       11:15 daily              (cron "17 11 * * *")
//              00:20 Tue-Sat            (cron "23 0 * * 2-6")
//   news-only  hourly at :40            (cron "41 * * * *")
//   intraday   every 5 min, 13:00-21:55 Mon-Fri (cron "2-57/5 13-21 * * 1-5")
//
// Refresh Data and Intraday share the data-write concurrency group, in which
// GitHub keeps one waiting run and a newer one cancels it. So at most one run is
// started per tick, and none while a data-write run is already waiting: a run we
// start never cancels a run it saw queued. GitHub offers no atomic check-and-
// dispatch, so a run that joins the queue in the round trip between the last
// check and the dispatch can still be replaced (Codex S-05, runbook section 10). News and intraday also wait while
// a Refresh Data run is in progress (a full refresh runs there). A full refresh
// that could not start, was cancelled (waiting or running), or turned out to be
// another mode is started again each tick for 55 minutes; that hour's news run is
// skipped while it is outstanding.

export const REFRESH = "refresh-data.yml";
export const INTRADAY = "intraday-refresh.yml";
export const DATA_WRITE = [REFRESH, INTRADAY];
export const TICK_MINUTES = 5;
export const FULL_WINDOW_MINUTES = 55;
// getUTCDay(): 0 = Sunday ... 6 = Saturday
export const TIMETABLE = {
  full: [
    { hour: 11, minute: 15, days: [0, 1, 2, 3, 4, 5, 6] },
    { hour: 0, minute: 20, days: [2, 3, 4, 5, 6] },
  ],
  news: { minute: 40, days: [0, 1, 2, 3, 4, 5, 6] },
  intraday: { fromHour: 13, toHour: 21, days: [1, 2, 3, 4, 5] },
};
// Run states in which a run is waiting to start (GitHub REST "status" values).
export const WAITING = ["queued", "pending", "waiting", "requested"];
// The Refresh Data step that resolves the mode, and the step that runs only in
// full mode (`if: steps.mode.outputs.mode == 'full'`). Every step between them
// continues on error, so a run whose mode step succeeded and whose full-only step
// was skipped is not a full refresh. A skip alone proves nothing: an earlier
// failure (checkout, Python setup, the mode step itself) skips it too.
export const MODE_STEP = "Resolve refresh mode";
export const FULL_ONLY_STEP = "Install dependencies (full)";

const MINUTE = 60 * 1000;

/** The tick a time belongs to: floored to five minutes, seconds dropped. */
export function tickOf(date) {
  const step = TICK_MINUTES * MINUTE;
  return new Date(Math.floor(date.getTime() / step) * step);
}

/** The full-refresh slot whose retry window holds `tick`, or null. */
export function openFullSlot(tick) {
  for (const s of TIMETABLE.full) {
    const slot = new Date(Date.UTC(tick.getUTCFullYear(), tick.getUTCMonth(), tick.getUTCDate(), s.hour, s.minute));
    const since = tick.getTime() - slot.getTime();
    if (since >= 0 && since < FULL_WINDOW_MINUTES * MINUTE && s.days.includes(slot.getUTCDay())) return slot;
  }
  return null;
}

function workflowFile(run) {
  return String(run.path || "").split("@")[0].split("/").pop();
}

/** True when some data-write run is waiting to start. `runs` are GitHub run objects. */
export function dataWriteWaiting(runs) {
  return runs.some((r) => DATA_WRITE.includes(workflowFile(r)) && WAITING.includes(r.status));
}

/** True when some Refresh Data run (any mode, any trigger) is in progress. */
export function refreshRunning(runs) {
  return runs.some((r) => workflowFile(r) === REFRESH && r.status === "in_progress");
}

/**
 * True only when a run's jobs prove it is not a full refresh: in one job its mode
 * step succeeded and its full-only step was skipped. A run that failed before its
 * mode was known stays a possible full refresh (it is not started again).
 */
export function provenNotFull(jobs) {
  const conclusion = (j, name) => (j.steps || []).find((s) => s.name === name)?.conclusion;
  return (jobs || []).some((j) => conclusion(j, MODE_STEP) === "success" && conclusion(j, FULL_ONLY_STEP) === "skipped");
}

/**
 * The Refresh Data runs started through the API on main at or after `slot` that
 * were not cancelled: the candidates for this slot's full refresh. A run on
 * another branch never counts: only main's run publishes the playbook and wakes
 * the memo queues. Their mode is not
 * in GitHub's run object, so each is read from its jobs (`fullDispatchedSince`).
 */
export function fullCandidates(runs, slot) {
  return runs.filter((r) => workflowFile(r) === REFRESH && r.event === "workflow_dispatch" && r.head_branch === "main"
    && r.conclusion !== "cancelled" && new Date(r.created_at).getTime() >= slot.getTime());
}

/**
 * True when one of the candidates may be this slot's full refresh: anything not
 * proven otherwise (`provenNotFull`). A run still waiting, or one that failed
 * before its mode was resolved, counts (it is not started twice); a news-only,
 * market-only or verify-only run the owner started by hand does not, once its
 * mode step has run. `jobsByRun` maps run id to its jobs.
 */
export function fullDispatchedSince(runs, slot, jobsByRun = {}) {
  return fullCandidates(runs, slot).some((r) => !provenNotFull(jobsByRun[r.id]));
}

/**
 * Decide this tick. `state` = { waiting, refreshRunning, fullDone } (booleans;
 * fullDone is read only when a full slot is open). Returns { tick, dispatch: null |
 * { workflow, inputs }, skipped: [{ job, reason }] }.
 */
export function decide(now, state) {
  const tick = tickOf(now);
  const out = { tick: tick.toISOString(), dispatch: null, skipped: [] };
  const due = [];
  const slot = openFullSlot(tick);
  const fullOutstanding = slot !== null && !state.fullDone;
  if (fullOutstanding) due.push({ job: "full", workflow: REFRESH, inputs: { mode: "full" } });
  const day = tick.getUTCDay();
  if (tick.getUTCMinutes() === TIMETABLE.news.minute && TIMETABLE.news.days.includes(day)) {
    if (fullOutstanding) out.skipped.push({ job: "news-only", reason: "the full refresh for this slot has not started" });
    else due.push({ job: "news-only", workflow: REFRESH, inputs: { mode: "news-only" } });
  }
  const h = tick.getUTCHours();
  if (TIMETABLE.intraday.days.includes(day) && h >= TIMETABLE.intraday.fromHour && h <= TIMETABLE.intraday.toHour) {
    due.push({ job: "intraday", workflow: INTRADAY, inputs: {} });
  }
  for (const d of due) {
    if (out.dispatch) out.skipped.push({ job: d.job, reason: "one run per tick" });
    else if (state.waiting) out.skipped.push({ job: d.job, reason: "a data-write run is already waiting" });
    else if (d.job !== "full" && state.refreshRunning) out.skipped.push({ job: d.job, reason: "a Refresh Data run is in progress" });
    else out.dispatch = { job: d.job, workflow: d.workflow, inputs: d.inputs };
  }
  return out;
}

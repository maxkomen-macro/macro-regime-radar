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
// started per tick, and none while a data-write run is waiting or while a run this
// Worker started is not listed yet: a run we start never cancels a run we could
// see. GitHub offers no atomic check-and-dispatch, so a run that joins the queue
// in the round trip between the last read and the dispatch can still be replaced
// (runbook section 10). News and intraday also wait while a Refresh Data run is
// in progress.
//
// A slot's full refresh is done only on evidence: a Refresh Data run on main,
// dispatched or scheduled, created in the slot's window, that completed with
// success and whose jobs show the full-mode step ran. A run that may still be the
// full refresh (waiting or running, mode not yet disproved) holds the slot while
// it is active. Anything else (failed, cancelled, another mode) leaves the slot
// due, and the Worker starts the full refresh again, at most MAX_FULL_STARTS times
// a slot, for 55 minutes. That hour's news run is skipped while the full is due.

export const REFRESH = "refresh-data.yml";
export const INTRADAY = "intraday-refresh.yml";
export const DATA_WRITE = [REFRESH, INTRADAY];
export const TICK_MINUTES = 5;
export const FULL_WINDOW_MINUTES = 55;
// The Worker starts a slot's full refresh at most this many times (a failure that
// repeats, like the Nov 2026 validation failure, would only fail again).
export const MAX_FULL_STARTS = 3;
// After a dispatch, how long a run the listing does not show yet still counts as
// on its way (GitHub creates the run after answering, and lists it a little later).
export const LISTING_GRACE_MINUTES = 10;
// Runs created this long ago or earlier are not read: nothing waits or runs that long.
export const LOOKBACK_HOURS = { [REFRESH]: 12, [INTRADAY]: 8 };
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
// was skipped is not a full refresh, and one whose full-only step succeeded is.
// A skip alone proves nothing: an earlier failure (checkout, Python setup, the
// mode step itself) skips it too.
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

/** Which jobs the timetable makes due at this tick, before anything is read. */
export function dueAt(tick) {
  const day = tick.getUTCDay();
  const h = tick.getUTCHours();
  return {
    slot: openFullSlot(tick),
    news: tick.getUTCMinutes() === TIMETABLE.news.minute && TIMETABLE.news.days.includes(day),
    intraday: TIMETABLE.intraday.days.includes(day) && h >= TIMETABLE.intraday.fromHour && h <= TIMETABLE.intraday.toHour,
  };
}

export function workflowFile(run) {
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

const stepConclusion = (j, name) => (j.steps || []).find((s) => s.name === name)?.conclusion;

/** The run's jobs prove another mode: the mode step succeeded and the full-only step was skipped. */
export function provenNotFull(jobs) {
  return (jobs || []).some((j) => stepConclusion(j, MODE_STEP) === "success" && stepConclusion(j, FULL_ONLY_STEP) === "skipped");
}

/** The run's jobs prove full mode: the mode step succeeded and the full-only step ran and succeeded. */
export function provenFull(jobs) {
  return (jobs || []).some((j) => stepConclusion(j, MODE_STEP) === "success" && stepConclusion(j, FULL_ONLY_STEP) === "success");
}

/**
 * The Refresh Data runs on main, started through the API or by GitHub's schedule,
 * created at or after `slot`: the candidates for this slot's full refresh. A run
 * on another branch never counts: only main's run publishes the playbook and wakes
 * the memo queues. Their mode is not in GitHub's run object; it is read from jobs.
 */
export function fullCandidates(runs, slot) {
  return runs.filter((r) => workflowFile(r) === REFRESH && ["workflow_dispatch", "schedule"].includes(r.event)
    && r.head_branch === "main" && new Date(r.created_at).getTime() >= slot.getTime());
}

/**
 * The state of this slot's full refresh: "covered" (a candidate completed with
 * success and its jobs prove full mode), "active" (a candidate is waiting or
 * running and its jobs do not disprove full mode: hold, read again next tick),
 * "exhausted" (the Worker already started it MAX_FULL_STARTS times) or "due".
 * A failed, cancelled or unproven completed run is never coverage.
 * `jobsByRun` maps run id to its jobs; `starts` is how often the Worker started it.
 */
export function fullState(runs, slot, jobsByRun = {}, starts = 0) {
  const cands = fullCandidates(runs, slot);
  if (cands.some((r) => r.status === "completed" && r.conclusion === "success" && provenFull(jobsByRun[r.id]))) return "covered";
  if (cands.some((r) => r.status !== "completed" && !provenNotFull(jobsByRun[r.id]))) return "active";
  if (starts >= MAX_FULL_STARTS) return "exhausted";
  return "due";
}

/**
 * True while a run this Worker dispatched (`last` = { workflow, at, runId }, times in
 * ms) is not listed yet, within LISTING_GRACE_MINUTES. GitHub names the new run's id
 * in its answer (return_run_details); the hold ends when a listing shows that id.
 * Without an id (an answer lost, a 5xx, or no run details) nothing can tell the
 * Worker's run from another, so the hold lasts the whole grace period (reviewer P1:
 * a feature-branch run created just before the dispatch cleared a hold matched by
 * workflow and time). Every dispatch waits for it.
 */
export function ownRunUnlisted(runs, last, nowMs) {
  if (!last || nowMs - last.at >= LISTING_GRACE_MINUTES * MINUTE) return false;
  if (!Number.isInteger(last.runId)) return true;
  return !runs.some((r) => r.id === last.runId);
}

/**
 * Decide this tick. `state` = { waiting, refreshRunning, unlisted, full } where
 * `full` is fullState's answer (read only when a slot is open; null otherwise).
 * Returns { tick, dispatch: null | { job, workflow, inputs }, skipped: [{ job, reason }] }.
 */
export function decide(now, state) {
  const tick = tickOf(now);
  const out = { tick: tick.toISOString(), dispatch: null, skipped: [] };
  const due = [];
  const at = dueAt(tick);
  if (at.slot && state.full === "due") due.push({ job: "full", workflow: REFRESH, inputs: { mode: "full" } });
  if (at.slot && state.full === "exhausted") {
    out.skipped.push({ job: "full", reason: `started ${MAX_FULL_STARTS} times for this slot without a successful full refresh` });
  }
  if (at.news) {
    if (at.slot && state.full === "due") out.skipped.push({ job: "news-only", reason: "the full refresh for this slot has not started" });
    else due.push({ job: "news-only", workflow: REFRESH, inputs: { mode: "news-only" } });
  }
  if (at.intraday) due.push({ job: "intraday", workflow: INTRADAY, inputs: {} });
  for (const d of due) {
    if (out.dispatch) out.skipped.push({ job: d.job, reason: "one run per tick" });
    else if (state.unlisted) out.skipped.push({ job: d.job, reason: "a run this Worker started is not listed yet" });
    else if (state.waiting) out.skipped.push({ job: d.job, reason: "a data-write run is already waiting" });
    else if (d.job !== "full" && state.refreshRunning) out.skipped.push({ job: d.job, reason: "a Refresh Data run is in progress" });
    else out.dispatch = { job: d.job, workflow: d.workflow, inputs: d.inputs };
  }
  return out;
}

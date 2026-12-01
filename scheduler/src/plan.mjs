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
// start can never cancel a queued full refresh. A full refresh that could not
// start, or was cancelled while waiting, is retried each tick for 55 minutes.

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

/**
 * True when a Refresh Data run started through the API at or after `slot` has
 * not been cancelled. Within a full slot's window the dispatcher starts no
 * news-only run before the full one, so such a run is the full refresh (or a
 * run the owner started by hand, which also counts).
 */
export function fullDispatchedSince(runs, slot) {
  return runs.some((r) => workflowFile(r) === REFRESH && r.event === "workflow_dispatch"
    && r.conclusion !== "cancelled" && new Date(r.created_at).getTime() >= slot.getTime());
}

/**
 * Decide this tick. `state` = { waiting: boolean, fullDone: boolean } (fullDone
 * is read only when a full slot is open). Returns { tick, dispatch: null |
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
    else out.dispatch = { job: d.job, workflow: d.workflow, inputs: d.inputs };
  }
  return out;
}

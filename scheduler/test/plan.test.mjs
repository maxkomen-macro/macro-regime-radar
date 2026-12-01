import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FULL_ONLY_STEP, INTRADAY, MODE_STEP, REFRESH, TIMETABLE, dataWriteWaiting, decide, fullDispatchedSince, openFullSlot,
  provenNotFull, refreshRunning, tickOf,
} from "../src/plan.mjs";

const at = (iso) => new Date(iso);
const idle = { waiting: false, refreshRunning: false, fullDone: false };

test("ticks floor to five minutes", () => {
  assert.equal(tickOf(at("2026-12-01T11:19:59.900Z")).toISOString(), "2026-12-01T11:15:00.000Z");
  assert.equal(tickOf(at("2026-12-01T11:20:00Z")).toISOString(), "2026-12-01T11:20:00.000Z");
});

test("the morning full slot is open daily for 55 minutes from 11:15", () => {
  for (const day of ["2026-11-29", "2026-11-30", "2026-12-05"]) { // Sun, Mon, Sat
    assert.equal(openFullSlot(at(`${day}T11:15:00Z`))?.toISOString(), `${day}T11:15:00.000Z`);
    assert.equal(openFullSlot(at(`${day}T12:05:00Z`))?.toISOString(), `${day}T11:15:00.000Z`);
    assert.equal(openFullSlot(at(`${day}T12:10:00Z`)), null);
    assert.equal(openFullSlot(at(`${day}T11:10:00Z`)), null);
  }
});

test("the evening full slot (00:20 UTC) runs Tuesday to Saturday only, like cron 23 0 * * 2-6", () => {
  const open = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]; // Tue..Sat
  const shut = ["2026-11-29", "2026-11-30"]; // Sun, Mon
  for (const d of open) assert.ok(openFullSlot(at(`${d}T00:20:00Z`)), d);
  for (const d of shut) assert.equal(openFullSlot(at(`${d}T00:20:00Z`)), null, d);
});

test("a full slot starts the full refresh, one run per tick", () => {
  const p = decide(at("2026-12-01T11:15:03Z"), idle);
  assert.deepEqual(p.dispatch, { job: "full", workflow: REFRESH, inputs: { mode: "full" } });
});

test("a started full refresh is not started again in its window", () => {
  const p = decide(at("2026-12-01T11:20:00Z"), { ...idle, fullDone: true });
  assert.equal(p.dispatch, null);
});

test("nothing starts while a data-write run waits, so a queued run is never cancelled", () => {
  for (const iso of ["2026-12-01T11:15:00Z", "2026-12-01T14:40:00Z", "2026-12-01T15:05:00Z", "2026-12-06T03:40:00Z"]) {
    const p = decide(at(iso), { ...idle, waiting: true });
    assert.equal(p.dispatch, null, iso);
    assert.ok(p.skipped.length >= 1, iso);
  }
});

test("news-only runs hourly at :40 every day, and waits for an outstanding full refresh", () => {
  assert.deepEqual(decide(at("2026-12-06T03:40:00Z"), idle).dispatch, { job: "news-only", workflow: REFRESH, inputs: { mode: "news-only" } });
  const held = decide(at("2026-12-01T11:40:00Z"), idle);
  assert.equal(held.dispatch.job, "full"); // the outstanding full is retried instead
  assert.ok(held.skipped.some((s) => s.job === "news-only" && /full refresh/.test(s.reason)));
  // once the full refresh has started and finished, :40 news runs as usual
  assert.equal(decide(at("2026-12-01T11:40:00Z"), { ...idle, fullDone: true }).dispatch.job, "news-only");
  assert.equal(decide(at("2026-12-06T03:45:00Z"), idle).dispatch, null);
});

test("intraday runs every tick 13:00-21:55 UTC on weekdays only", () => {
  assert.deepEqual(decide(at("2026-12-01T13:00:00Z"), idle).dispatch, { job: "intraday", workflow: INTRADAY, inputs: {} });
  assert.equal(decide(at("2026-12-01T21:55:00Z"), idle).dispatch.job, "intraday");
  assert.equal(decide(at("2026-12-01T22:00:00Z"), idle).dispatch, null);
  assert.equal(decide(at("2026-12-01T12:55:00Z"), idle).dispatch, null);
  assert.equal(decide(at("2026-12-05T15:00:00Z"), idle).dispatch, null); // Saturday
  // at :40 in market hours news goes first; intraday waits for the next tick
  const p = decide(at("2026-12-01T15:40:00Z"), idle);
  assert.equal(p.dispatch.job, "news-only");
  assert.deepEqual(p.skipped, [{ job: "intraday", reason: "one run per tick" }]);
});

test("a whole weekday starts the expected number of runs when GitHub is idle", () => {
  const counts = {};
  let fullDone = false;
  for (let m = 0; m < 24 * 60; m += 5) {
    const now = new Date(Date.UTC(2026, 11, 1, 0, m)); // Tue 2026-12-01
    if (!openFullSlot(tickOf(now))) fullDone = false;
    const p = decide(now, { ...idle, fullDone });
    if (p.dispatch) {
      counts[p.dispatch.job] = (counts[p.dispatch.job] || 0) + 1;
      if (p.dispatch.job === "full") fullDone = true;
    }
  }
  // 2 full; 24 news; 108 intraday ticks less the 9 :40 ticks news takes in 13:00-21:55
  assert.deepEqual(counts, { full: 2, "news-only": 24, intraday: 99 });
});

const run = (o) => ({ id: o.id ?? 1, head_branch: o.branch ?? "main", path: `.github/workflows/${o.wf}`, event: o.event ?? "schedule",
  status: o.status ?? "completed", conclusion: o.conclusion ?? null, created_at: o.created ?? "2026-12-01T11:16:00Z" });
// The jobs GitHub lists for a Refresh Data run whose mode step has resolved `mode`.
const jobsFor = (mode) => [{ name: "refresh", steps: [
  { name: "Resolve refresh mode", conclusion: "success" },
  { name: "Install dependencies (full)", conclusion: mode === "full" ? "success" : "skipped" },
  { name: "Install dependencies (news-only)", conclusion: mode === "news-only" ? "success" : "skipped" },
] }];

test("waiting means a data-write run in queued, pending, waiting or requested", () => {
  for (const status of ["queued", "pending", "waiting", "requested"]) {
    assert.equal(dataWriteWaiting([run({ wf: "intraday-refresh.yml", status })]), true, status);
    assert.equal(dataWriteWaiting([run({ wf: "refresh-data.yml", status })]), true, status);
  }
  assert.equal(dataWriteWaiting([run({ wf: "refresh-data.yml", status: "in_progress" })]), false);
  assert.equal(dataWriteWaiting([run({ wf: "daily-memo.yml", status: "queued" })]), false);
  assert.equal(dataWriteWaiting([]), false);
});

test("a full refresh counts as started unless it was cancelled or predates the slot", () => {
  const slot = at("2026-12-01T11:15:00Z");
  const d = (o) => run({ wf: "refresh-data.yml", event: "workflow_dispatch", ...o });
  assert.equal(fullDispatchedSince([d({ status: "queued" })], slot), true);
  assert.equal(fullDispatchedSince([d({ status: "completed", conclusion: "success" })], slot), true);
  assert.equal(fullDispatchedSince([d({ status: "completed", conclusion: "cancelled" })], slot), false);
  assert.equal(fullDispatchedSince([d({ created: "2026-12-01T10:40:00Z" })], slot), false);
  assert.equal(fullDispatchedSince([run({ wf: "refresh-data.yml", event: "schedule" })], slot), false);
  assert.equal(fullDispatchedSince([run({ wf: "intraday-refresh.yml", event: "workflow_dispatch" })], slot), false);
});

test("a running Refresh Data run (a full refresh past its slot) holds news and intraday, not a full slot", () => {
  // Codex S-01: a full created 11:15 still in_progress at 11:40 and into market hours
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "in_progress" })]), true);
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "queued" })]), false);
  assert.equal(refreshRunning([run({ wf: "intraday-refresh.yml", status: "in_progress" })]), false);
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "completed", conclusion: "success" })]), false);
  const busy = { ...idle, refreshRunning: true, fullDone: true };
  for (const iso of ["2026-12-01T11:40:00Z", "2026-12-01T13:00:00Z", "2026-12-01T13:05:00Z", "2026-12-01T15:40:00Z"]) {
    const p = decide(at(iso), busy);
    assert.equal(p.dispatch, null, iso);
    assert.ok(p.skipped.length >= 1 && p.skipped.every((s) => /in progress|one run per tick/.test(s.reason)), iso);
  }
  // a full slot is not held by a running news-only run: its full starts and waits in the group
  assert.equal(decide(at("2026-12-01T11:15:00Z"), { ...idle, refreshRunning: true }).dispatch.job, "full");
  // the evening slot too, when an intraday-hours refresh is still running
  assert.equal(decide(at("2026-12-02T00:20:00Z"), { ...idle, refreshRunning: true }).dispatch.job, "full");
});

test("only a resolved mode with the full-only step skipped proves a run is not a full refresh", () => {
  assert.equal(FULL_ONLY_STEP, "Install dependencies (full)");
  assert.equal(MODE_STEP, "Resolve refresh mode");
  assert.equal(provenNotFull(jobsFor("news-only")), true);
  assert.equal(provenNotFull(jobsFor("market-only")), true);
  assert.equal(provenNotFull(jobsFor("verify-only")), true);
  assert.equal(provenNotFull(jobsFor("full")), false);
  assert.equal(provenNotFull(undefined), false); // jobs not listed yet
  assert.equal(provenNotFull([]), false);
  assert.equal(provenNotFull([{ name: "refresh", steps: [{ name: FULL_ONLY_STEP, conclusion: null, status: "queued" }] }]), false);
  // Codex S-03: a run that failed before its mode was known skips the full-only step too
  const failedEarly = (failing) => [{ name: "refresh", conclusion: "failure", steps: [
    { name: "Checkout repo", conclusion: failing === "checkout" ? "failure" : "success" },
    { name: "Set up Python 3.12", conclusion: failing === "python" ? "failure" : failing === "checkout" ? "skipped" : "success" },
    { name: MODE_STEP, conclusion: failing === "mode" ? "failure" : "skipped" },
    { name: FULL_ONLY_STEP, conclusion: "skipped" },
  ] }];
  for (const failing of ["checkout", "python", "mode"]) assert.equal(provenNotFull(failedEarly(failing)), false, failing);
});

test("a full refresh on another branch is not main's full refresh for the slot", () => {
  // Codex S-04: a successful full dispatched by hand on a feature branch at 11:16
  const slot = at("2026-12-01T11:15:00Z");
  const other = [run({ id: 5, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success",
    branch: "feature/test" })];
  const done = fullDispatchedSince(other, slot, { 5: jobsFor("full") });
  assert.equal(done, false);
  assert.equal(decide(at("2026-12-01T11:20:00Z"), { ...idle, fullDone: done }).dispatch.job, "full");
  const onMain = [{ ...other[0], head_branch: "main" }];
  assert.equal(fullDispatchedSince(onMain, slot, { 5: jobsFor("full") }), true);
  // a run whose branch GitHub does not report is not trusted either
  assert.equal(fullDispatchedSince([{ ...other[0], head_branch: undefined }], slot, { 5: jobsFor("full") }), false);
});

test("a full dispatch that failed before its mode was resolved is not dispatched again in its window", () => {
  const slot = at("2026-12-01T11:15:00Z");
  const failed = [run({ id: 9, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "failure" })];
  const jobs = { 9: [{ name: "refresh", steps: [
    { name: "Checkout repo", conclusion: "success" },
    { name: "Set up Python 3.12", conclusion: "failure" },
    { name: MODE_STEP, conclusion: "skipped" },
    { name: FULL_ONLY_STEP, conclusion: "skipped" },
  ] }] };
  const done = fullDispatchedSince(failed, slot, jobs);
  assert.equal(done, true);
  assert.equal(decide(at("2026-12-01T11:20:00Z"), { ...idle, fullDone: done }).dispatch, null);
});

test("a hand-started news, market or verify run in the window is not the slot's full refresh", () => {
  // Codex S-02: a completed manual news run created 11:16 must not satisfy the 11:15 slot
  const slot = at("2026-12-01T11:15:00Z");
  const d = (o) => run({ wf: "refresh-data.yml", event: "workflow_dispatch", ...o });
  for (const mode of ["news-only", "market-only", "verify-only"]) {
    const runs = [d({ id: 7, status: "completed", conclusion: "success" })];
    assert.equal(fullDispatchedSince(runs, slot, { 7: jobsFor(mode) }), false, mode);
  }
  assert.equal(fullDispatchedSince([d({ id: 7, status: "completed", conclusion: "success" })], slot, { 7: jobsFor("full") }), true);
  // a run whose mode is not known yet (queued, or no jobs listed) still counts, so it is not started twice
  assert.equal(fullDispatchedSince([d({ id: 8, status: "queued" })], slot, {}), true);
  // Codex S-02: a cancelled full and a later news run leave the slot open, so the full is retried
  const runs = [d({ id: 1, conclusion: "cancelled", created: "2026-12-01T11:15:01Z" }),
    d({ id: 2, status: "completed", conclusion: "success", created: "2026-12-01T11:40:02Z" })];
  const done = fullDispatchedSince(runs, slot, { 1: jobsFor("full"), 2: jobsFor("news-only") });
  assert.equal(done, false);
  assert.equal(decide(at("2026-12-01T11:45:00Z"), { ...idle, fullDone: done }).dispatch.job, "full");
});

test("the timetable is the one the docs and the GitHub crons describe", () => {
  assert.deepEqual(TIMETABLE.full.map((s) => [s.hour, s.minute]), [[11, 15], [0, 20]]);
  assert.equal(TIMETABLE.news.minute, 40);
});

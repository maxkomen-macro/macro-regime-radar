import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FULL_ONLY_STEP, INTRADAY, MAX_FULL_STARTS, MODE_STEP, REFRESH, TIMETABLE, dataWriteWaiting, decide, dueAt, fullState,
  openFullSlot, ownRunUnlisted, provenFull, provenNotFull, refreshRunning, tickOf,
} from "../src/plan.mjs";

const at = (iso) => new Date(iso);
const idle = { waiting: false, refreshRunning: false, unlisted: false, full: "due" };
const covered = { ...idle, full: "covered" };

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
  for (const full of ["covered", "active"]) assert.equal(decide(at("2026-12-01T11:20:00Z"), { ...idle, full }).dispatch, null, full);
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
  assert.equal(decide(at("2026-12-01T11:40:00Z"), covered).dispatch.job, "news-only");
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
  let full = "due";
  for (let m = 0; m < 24 * 60; m += 5) {
    const now = new Date(Date.UTC(2026, 11, 1, 0, m)); // Tue 2026-12-01
    if (!openFullSlot(tickOf(now))) full = "due";
    const p = decide(now, { ...idle, full });
    if (p.dispatch) {
      counts[p.dispatch.job] = (counts[p.dispatch.job] || 0) + 1;
      if (p.dispatch.job === "full") full = "covered";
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

test("a running Refresh Data run (a full refresh past its slot) holds news and intraday, not a full slot", () => {
  // Codex S-01: a full created 11:15 still in_progress at 11:40 and into market hours
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "in_progress" })]), true);
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "queued" })]), false);
  assert.equal(refreshRunning([run({ wf: "intraday-refresh.yml", status: "in_progress" })]), false);
  assert.equal(refreshRunning([run({ wf: "refresh-data.yml", status: "completed", conclusion: "success" })]), false);
  const busy = { ...idle, refreshRunning: true, full: "active" };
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

const slot = at("2026-12-01T11:15:00Z");
const cand = (o) => run({ wf: "refresh-data.yml", event: "workflow_dispatch", ...o });

test("only a successful run proven full covers the slot, dispatched or scheduled", () => {
  // Reviewer P1: a completed scheduled full must count, or the Worker starts a second one
  for (const event of ["workflow_dispatch", "schedule"]) {
    const ok = [cand({ id: 1, event, status: "completed", conclusion: "success" })];
    assert.equal(fullState(ok, slot, { 1: jobsFor("full") }), "covered", event);
  }
  // Reviewer P1: a known full that failed validation is not coverage; it is started again
  assert.equal(fullState([cand({ id: 1, status: "completed", conclusion: "failure" })], slot, { 1: jobsFor("full") }), "due");
  // a successful run whose mode is not proven (jobs unreadable or empty) is not coverage either
  assert.equal(fullState([cand({ id: 1, status: "completed", conclusion: "success" })], slot, {}), "due");
  for (const mode of ["news-only", "market-only", "verify-only"]) {
    assert.equal(fullState([cand({ id: 1, status: "completed", conclusion: "success" })], slot, { 1: jobsFor(mode) }), "due", mode);
  }
  assert.equal(provenFull(jobsFor("full")), true);
  assert.equal(provenFull(jobsFor("news-only")), false);
  assert.equal(provenFull(undefined), false);
});

test("a failed run whose mode was never resolved does not hold the slot once it has finished", () => {
  // Reviewer P1: a hand-started news run that fails at checkout suppressed the full for the whole window
  const failedEarly = [{ name: "refresh", conclusion: "failure", steps: [
    { name: "Checkout repo", conclusion: "failure" }, { name: MODE_STEP, conclusion: "skipped" }, { name: FULL_ONLY_STEP, conclusion: "skipped" },
  ] }];
  assert.equal(fullState([cand({ id: 9, status: "completed", conclusion: "failure" })], slot, { 9: failedEarly }), "due");
  assert.equal(decide(at("2026-12-01T11:20:00Z"), { ...idle, full: "due" }).dispatch.job, "full");
});

test("a run that may still be the full refresh holds the slot only while it is waiting or running", () => {
  for (const status of ["queued", "pending", "waiting", "requested", "in_progress"]) {
    assert.equal(fullState([cand({ id: 3, status })], slot, {}), "active", status);
    assert.equal(fullState([cand({ id: 3, status })], slot, { 3: jobsFor("full") }), "active", status);
    // an active run already proven another mode holds nothing
    assert.equal(fullState([cand({ id: 3, status })], slot, { 3: jobsFor("news-only") }), "due", status);
  }
  assert.equal(fullState([cand({ id: 3, status: "completed", conclusion: "cancelled" })], slot, {}), "due");
});

test("only main's runs in the slot's window are candidates", () => {
  // Codex S-04: a successful full on a feature branch, and one whose branch GitHub does not report
  for (const branch of ["feature/test", undefined]) {
    const r = { ...cand({ id: 5, status: "completed", conclusion: "success" }), head_branch: branch };
    assert.equal(fullState([r], slot, { 5: jobsFor("full") }), "due", String(branch));
  }
  assert.equal(fullState([cand({ id: 5, status: "completed", conclusion: "success", created: "2026-12-01T10:40:00Z" })], slot,
    { 5: jobsFor("full") }), "due");
  assert.equal(fullState([run({ id: 5, wf: "intraday-refresh.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" })],
    slot, { 5: jobsFor("full") }), "due");
  assert.equal(fullState([run({ id: 5, wf: "refresh-data.yml", event: "push", status: "completed", conclusion: "success" })],
    slot, { 5: jobsFor("full") }), "due");
});

test("the Worker starts a slot's full refresh at most MAX_FULL_STARTS times", () => {
  assert.equal(MAX_FULL_STARTS, 3);
  assert.equal(fullState([], slot, {}, MAX_FULL_STARTS - 1), "due");
  assert.equal(fullState([], slot, {}, MAX_FULL_STARTS), "exhausted");
  const p = decide(at("2026-12-01T11:40:00Z"), { ...idle, full: "exhausted" });
  assert.equal(p.dispatch.job, "news-only"); // the hour's news is no longer held for it
  assert.ok(p.skipped.some((s) => s.job === "full" && /3 times/.test(s.reason)));
});

test("every dispatch waits while a run this Worker started is not listed yet", () => {
  // Reviewer P1: a second invocation reading a snapshot taken before GitHub listed the first's run
  const now = at("2026-12-01T14:10:00Z").getTime();
  const last = { workflow: "intraday-refresh.yml", at: at("2026-12-01T14:05:10Z").getTime(), runId: 9001 };
  assert.equal(ownRunUnlisted([], last, now), true);
  assert.equal(ownRunUnlisted([run({ id: 9001, wf: "intraday-refresh.yml", created: "2026-12-01T14:05:12Z" })], last, now), false);
  assert.equal(ownRunUnlisted([], last, last.at + 10 * 60 * 1000), false); // gives up after the grace period
  assert.equal(ownRunUnlisted([], null, now), false);
  for (const iso of ["2026-12-01T11:15:00Z", "2026-12-01T14:40:00Z", "2026-12-01T15:05:00Z"]) {
    const p = decide(at(iso), { ...idle, unlisted: true });
    assert.equal(p.dispatch, null, iso);
    assert.ok(p.skipped.some((s) => /not listed yet/.test(s.reason)), iso);
  }
});

test("only the Worker's own run, by id, ends the hold", () => {
  // Reviewer P1: a completed feature-branch run created 30 s before the POST matched by workflow and time
  const now = at("2026-12-01T14:10:00Z").getTime();
  const last = { workflow: "intraday-refresh.yml", at: at("2026-12-01T14:05:10Z").getTime(), runId: 9001 };
  const others = [
    run({ id: 77, wf: "intraday-refresh.yml", branch: "feature/x", event: "workflow_dispatch", created: "2026-12-01T14:04:40Z" }),
    run({ id: 78, wf: "intraday-refresh.yml", event: "workflow_dispatch", created: "2026-12-01T14:05:11Z" }),
  ];
  assert.equal(ownRunUnlisted(others, last, now), true);
  // without an id (answer lost, 5xx, no run details) the hold lasts the whole grace period
  const unknown = { ...last, runId: null };
  assert.equal(ownRunUnlisted([...others, run({ id: 9001, wf: "intraday-refresh.yml", created: "2026-12-01T14:05:12Z" })], unknown, now), true);
  assert.equal(ownRunUnlisted([], unknown, unknown.at + 10 * 60 * 1000), false);
});

test("what is due is known from the time alone", () => {
  assert.deepEqual(dueAt(at("2026-12-06T03:05:00Z")), { slot: null, news: false, intraday: false }); // Sat night: nothing
  assert.equal(dueAt(at("2026-12-06T03:40:00Z")).news, true);
  assert.equal(dueAt(at("2026-12-01T14:05:00Z")).intraday, true);
  assert.equal(dueAt(at("2026-12-01T11:20:00Z")).slot.toISOString(), "2026-12-01T11:15:00.000Z");
});

test("the timetable is the one the docs and the GitHub crons describe", () => {
  assert.deepEqual(TIMETABLE.full.map((s) => [s.hour, s.minute]), [[11, 15], [0, 20]]);
  assert.equal(TIMETABLE.news.minute, 40);
});

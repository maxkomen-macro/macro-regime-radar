import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { DispatchGate, memoryStore, rateLimitWait, sqlStore, tick } from "../src/index.mjs";

const ENV = { GITHUB_TOKEN: "test-token-value", GITHUB_REPO: "owner/repo", DRY_RUN: "false" };
let calls, logs, realFetch, realLog, answers, store;

// A fake GitHub: `answers.runs` are the repo's runs; a listing returns those of its
// workflow created at or after its `created` filter, whatever their status.
beforeEach(() => {
  calls = []; logs = []; store = memoryStore();
  answers = { runs: [], jobs: {}, listStatus: 200, listHeaders: {}, dispatchStatus: 200, dispatchHeaders: {}, onDispatch: null, onList: null, nextRunId: 9001 };
  realFetch = globalThis.fetch; realLog = console.log;
  console.log = (line) => logs.push(line);
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || "GET", headers: init.headers, body: init.body });
    const u = new URL(url);
    if (u.pathname.endsWith("/dispatches")) {
      if (answers.onDispatch) return answers.onDispatch(JSON.parse(init.body));
      if (answers.dispatchStatus === 200) { // GitHub with return_run_details: the new run's id
        const id = answers.nextRunId++;
        return Response.json({ workflow_run_id: id, run_url: `https://api.github.com/repos/owner/repo/actions/runs/${id}` });
      }
      return new Response(null, { status: answers.dispatchStatus, headers: answers.dispatchHeaders });
    }
    if (answers.listStatus !== 200) return new Response("{}", { status: answers.listStatus, headers: answers.listHeaders });
    const perWf = answers.listByWorkflow?.[u.pathname.split("/").at(-2)];
    if (perWf && u.pathname.includes("/actions/workflows/")) {
      if (perWf.delay) await new Promise((r) => setTimeout(r, perWf.delay));
      return new Response("{}", { status: perWf.status, headers: perWf.headers || {} });
    }
    if (answers.workflowListStatus && u.pathname.includes("/actions/workflows/")) {
      return new Response("{}", { status: answers.workflowListStatus, headers: answers.listHeaders });
    }
    if (answers.onStatusRead && u.pathname.endsWith("/actions/runs")) await answers.onStatusRead(init.signal);
    if (answers.onStatusResponse && u.pathname.endsWith("/actions/runs")) {
      const r = answers.onStatusResponse(u.searchParams.get("status"));
      if (r) return r;
    }
    const jobsPath = u.pathname.match(/\/actions\/runs\/(\d+)\/attempts\/(\d+)\/jobs$/);
    if (jobsPath) return Response.json({ jobs: answers.jobs[`${jobsPath[1]}:${jobsPath[2]}`] ?? answers.jobs[jobsPath[1]] ?? [] });
    const view = (r) => ({ id: r.id ?? 1, head_branch: r.branch ?? "main", path: `.github/workflows/${r.wf}`, event: r.event ?? "schedule",
      status: typeof r.status === "function" ? r.status() : (r.status ?? "completed"), conclusion: r.conclusion ?? null,
      run_attempt: r.attempt ?? 1, created_at: r.created ?? "2026-12-01T11:16:00Z" });
    if (u.pathname.endsWith("/actions/runs")) { // repo-wide, one status, any creation date
      const runs = answers.runs.map(view).filter((r) => r.status === u.searchParams.get("status"));
      return Response.json({ total_count: runs.length, workflow_runs: runs });
    }
    const wf = u.pathname.split("/").at(-2);
    const override = answers.onList ? await answers.onList(wf) : undefined;
    if (override instanceof Response) return override.clone();
    const since = new Date(u.searchParams.get("created").replace(/^>=/, "")).getTime();
    const runs = answers.runs.filter((r) => r.wf === wf && new Date(r.created ?? "2026-12-01T11:16:00Z").getTime() >= since).map(view);
    return Response.json({ total_count: runs.length, workflow_runs: runs });
  };
});
afterEach(() => { globalThis.fetch = realFetch; console.log = realLog; });

const posts = () => calls.filter((c) => c.method === "POST");
const gets = () => calls.filter((c) => c.method === "GET");
const jobsFor = (mode) => [{ name: "refresh", steps: [
  { name: "Resolve refresh mode", conclusion: "success" },
  { name: "Install dependencies (full)", conclusion: mode === "full" ? "success" : "skipped" },
] }];
const at = (iso) => new Date(iso);
const run = (t) => tick(at(t), ENV, store);

test("a due run is started through workflow_dispatch on main with its mode", async () => {
  const plan = await run("2026-12-01T11:15:00Z");
  assert.equal(plan.dispatch.job, "full");
  const [post] = posts();
  assert.equal(post.url, "https://api.github.com/repos/owner/repo/actions/workflows/refresh-data.yml/dispatches");
  assert.deepEqual(JSON.parse(post.body), { ref: "main", inputs: { mode: "full" }, return_run_details: true });
  assert.equal(post.headers.Authorization, "Bearer test-token-value");
  assert.ok(calls.every((c) => c.url.startsWith("https://api.github.com/repos/owner/repo/actions/")));
  assert.ok(logs.every((l) => !l.includes("test-token-value")));
});

test("each workflow is listed once per tick, every status at once, with an encoded created filter", async () => {
  await run("2026-12-01T14:05:00Z");
  const lists = gets().map((c) => c.url).filter((u) => u.includes("/actions/workflows/"));
  assert.equal(lists.length, 2, lists.join("\n"));
  assert.ok(lists.some((u) => u.includes("/actions/workflows/refresh-data.yml/runs?created=%3E%3D2026-12-01T02:05:00Z&per_page=100&page=1")), lists.join("\n"));
  assert.ok(lists.some((u) => u.includes("/actions/workflows/intraday-refresh.yml/runs?created=%3E%3D2026-12-01T06:05:00Z&per_page=100&page=1")), lists.join("\n"));
  assert.ok(lists.every((u) => !u.includes("status=")));
});

test("a run moving from waiting to in progress during the reads is still seen", async () => {
  // Reviewer P1: in_progress was read before the waiting lists, so a full that started in between was missed
  let reads = 0;
  answers.runs = [{ id: 7, wf: "refresh-data.yml", event: "schedule", created: "2026-12-01T14:30:00Z",
    status: () => (reads++ === 0 ? "pending" : "in_progress") }];
  const plan = await run("2026-12-01T14:40:00Z");
  assert.equal(plan.dispatch, null);
  assert.equal(posts().length, 0);
});

test("an idle tick makes no read, and a market-hours tick seven", async () => {
  await run("2026-12-06T03:05:00Z"); // Saturday night, not :40
  assert.equal(calls.length, 0);
  const plan = await run("2026-12-01T14:05:00Z");
  assert.equal(plan.reads, 9); // two workflow listings, seven active-status reads (Codex S-09, S-12)
});

test("active runs are read by status one after another, in progress last", async () => {
  await run("2026-12-01T14:05:00Z");
  const byStatus = gets().map((c) => new URL(c.url)).filter((u) => u.pathname.endsWith("/actions/runs")).map((u) => u.searchParams.get("status"));
  assert.deepEqual(byStatus, ["requested", "queued", "pending", "waiting", "queued", "pending", "in_progress"]);
});

for (const [state, reason] of [["pending", /already waiting/], ["in_progress", /in progress/]]) {
  test(`a re-run of an older Refresh Data run that is ${state} holds intraday`, async () => {
    // Codex S-09: a re-run keeps its first creation date, so the created>= listing never showed it
    answers.runs = [{ id: 50, attempt: 2, wf: "refresh-data.yml", event: "schedule", status: state, created: "2026-11-30T11:17:00Z" }];
    const plan = await run("2026-12-02T14:05:00Z");
    assert.equal(plan.dispatch, null);
    assert.ok(plan.skipped.some((s) => s.job === "intraday" && reason.test(s.reason)), JSON.stringify(plan));
    assert.equal(posts().length, 0);
  });
}

// Every change of state GitHub can make while a run stays active, at every point in the status reads
// (Codex S-12: a re-run moving from requested to queued between concurrent reads was missed).
const TRANSITIONS = [["requested", "queued"], ["requested", "pending"], ["requested", "in_progress"], ["queued", "pending"],
  ["pending", "queued"], ["queued", "waiting"], ["waiting", "queued"], ["pending", "waiting"], ["waiting", "pending"],
  ["queued", "in_progress"], ["pending", "in_progress"], ["waiting", "in_progress"]];
test("an old run's re-run changing state once during the status reads is always seen", async () => {
  for (const [from, to] of TRANSITIONS) {
    for (let k = 0; k <= 8; k += 1) {
      store = memoryStore(); calls = [];
      let reads = 0; // the run is `from` for the first k status reads, then `to`
      answers.runs = [{ id: 52, attempt: 2, wf: "refresh-data.yml", created: "2026-11-30T11:17:00Z", status: () => (reads++ < k ? from : to) }];
      const plan = await run("2026-12-02T14:05:00Z");
      assert.equal(plan.dispatch, null, `${from} -> ${to} after ${k} reads: ${JSON.stringify(plan)}`);
    }
  }
  assert.equal(posts().length, 0);
});

test("a run moving from pending to in progress between the status reads is still seen", async () => {
  let n = 0; // every read of this run sees it one step further on
  answers.runs = [{ id: 51, attempt: 2, wf: "refresh-data.yml", created: "2026-11-30T11:17:00Z",
    status: () => (n++ < 3 ? "pending" : "in_progress") }];
  assert.equal((await run("2026-12-02T14:05:00Z")).dispatch, null);
});

test("a completed scheduled full refresh covers the slot", async () => {
  // Reviewer P1: scheduled runs were left out, so a finished scheduled full left the slot open
  answers.runs = [{ id: 40, wf: "refresh-data.yml", event: "schedule", status: "completed", conclusion: "success", created: "2026-12-01T11:17:30Z" }];
  answers.jobs = { 40: jobsFor("full") };
  const plan = await run("2026-12-01T11:25:00Z");
  assert.equal(plan.full, "covered");
  assert.equal(posts().length, 0);
});

test("a hand-started news run that failed at checkout does not stand in for the full refresh", async () => {
  // Reviewer P1: its unknown mode suppressed the Worker's full for the rest of the window
  answers.runs = [{ id: 41, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "failure" }];
  answers.jobs = { 41: [{ name: "refresh", steps: [{ name: "Checkout repo", conclusion: "failure" },
    { name: "Resolve refresh mode", conclusion: "skipped" }, { name: "Install dependencies (full)", conclusion: "skipped" }] }] };
  const plan = await run("2026-12-01T11:20:00Z");
  assert.equal(plan.dispatch.job, "full");
});

test("a full refresh that failed validation is started again", async () => {
  answers.runs = [{ id: 42, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "failure" }];
  answers.jobs = { 42: jobsFor("full") };
  assert.equal((await run("2026-12-01T11:45:00Z")).dispatch.job, "full");
});

test("a full refresh on another branch does not satisfy the slot", async () => {
  answers.runs = [{ id: 43, branch: "feature/test", wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" }];
  answers.jobs = { 43: jobsFor("full") };
  assert.equal((await run("2026-12-01T11:20:00Z")).dispatch.job, "full");
  assert.ok(!calls.some((c) => c.url.includes("/actions/runs/43/")));
});

test("a finished run's jobs are read once, then remembered", async () => {
  answers.runs = [{ id: 44, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" }];
  answers.jobs = { 44: jobsFor("full") };
  await run("2026-12-01T11:20:00Z");
  await run("2026-12-01T11:25:00Z");
  assert.equal(calls.filter((c) => c.url.includes("/actions/runs/44/attempts/1/jobs")).length, 1);
});

test("a rerun attempt that completes as a full refresh covers the slot", async () => {
  // Codex S-07: attempt 1 failed before its mode was known and was remembered as "unknown",
  // so the successful full rerun of the same run id never covered the slot
  answers.runs = [{ id: 45, attempt: 1, wf: "refresh-data.yml", event: "schedule", status: "completed", conclusion: "failure" }];
  answers.jobs = { "45:1": [{ name: "refresh", steps: [{ name: "Checkout repo", conclusion: "failure" },
    { name: "Resolve refresh mode", conclusion: "skipped" }, { name: "Install dependencies (full)", conclusion: "skipped" }] }],
  "45:2": jobsFor("full") };
  answers.dispatchStatus = 422; // keep the first tick's full from being recorded as started
  await assert.rejects(run("2026-12-01T11:20:00Z"), /HTTP 422/);
  answers.dispatchStatus = 204;
  answers.runs = [{ id: 45, attempt: 2, wf: "refresh-data.yml", event: "schedule", status: "completed", conclusion: "success" }];
  const plan = await run("2026-12-01T11:25:00Z");
  assert.equal(plan.full, "covered");
  assert.equal(plan.dispatch, null);
  assert.ok(calls.some((c) => c.url.includes("/actions/runs/45/attempts/2/jobs")));
});

test("two invocations at once start one run", async () => {
  // Reviewer P1: two invocations that read the same idle snapshot both dispatched
  answers.onList = () => new Promise((r) => setTimeout(r, 5));
  const plans = await Promise.all([run("2026-12-01T14:05:00Z"), run("2026-12-01T14:05:01Z")]);
  assert.equal(posts().length, 1);
  assert.ok(plans.some((p) => p.skipped.some((s) => /another tick is still running/.test(s.reason))));
});

test("a delayed invocation of an earlier tick and the next tick start one run", async () => {
  // Codex S-10: the lease was stamped with the scheduled time, so the 11:15 event delivered at
  // 11:20:30 took a lease that had already expired and both ticks dispatched a full refresh
  answers.onList = () => new Promise((r) => setTimeout(r, 5));
  const clock = Date.parse("2026-12-01T11:20:30Z");
  const plans = await Promise.all([
    tick(at("2026-12-01T11:15:00Z"), ENV, store, clock),
    tick(at("2026-12-01T11:20:00Z"), ENV, store, clock + 1000),
  ]);
  assert.equal(posts().length, 1);
  assert.ok(plans.some((p) => p.skipped.some((s) => /another tick is still running/.test(s.reason))), JSON.stringify(plans));
  assert.deepEqual(store.get("fullSlot"), { slot: "2026-12-01T11:15:00.000Z", starts: 1 });
  assert.equal(store.get("lastDispatch").at, clock); // the time the run was really asked for
});

test("a second invocation of a tick that already started a run starts nothing", async () => {
  await run("2026-12-01T14:05:00Z");
  const again = await run("2026-12-01T14:05:30Z");
  assert.equal(posts().length, 1);
  assert.ok(again.skipped.some((s) => /already started at this tick/.test(s.reason)));
});

test("the next tick waits while the run it started is not listed yet", async () => {
  await run("2026-12-01T14:05:00Z"); // starts intraday; the fake never lists it
  const next = await run("2026-12-01T14:10:00Z");
  assert.equal(next.dispatch, null);
  assert.ok(next.skipped.some((s) => /not listed yet/.test(s.reason)));
  answers.runs = [{ id: 9001, wf: "intraday-refresh.yml", status: "completed", conclusion: "success", created: "2026-12-01T14:05:02Z" }];
  assert.equal((await run("2026-12-01T14:10:30Z")).dispatch.job, "intraday"); // listed by its id: the hold ends
});

test("an unrelated run does not end the hold on the Worker's own run", async () => {
  // Reviewer P1: a completed feature-branch run created 30 s before the POST cleared the hold
  answers.runs = [{ id: 77, wf: "intraday-refresh.yml", branch: "feature/x", event: "workflow_dispatch", status: "completed",
    conclusion: "success", created: "2026-12-01T14:04:30Z" }];
  await run("2026-12-01T14:05:00Z");
  const next = await run("2026-12-01T14:10:00Z");
  assert.equal(next.dispatch, null);
  assert.ok(next.skipped.some((s) => /not listed yet/.test(s.reason)));
  assert.equal(posts().length, 1);
});

test("a 5xx answer to a dispatch keeps the reservation, since the run may exist", async () => {
  // Reviewer P1: a 502 released the reservation and the next tick posted again
  answers.dispatchStatus = 502;
  await assert.rejects(run("2026-12-01T11:15:00Z"), /HTTP 502/);
  assert.deepEqual(store.get("fullSlot"), { slot: "2026-12-01T11:15:00.000Z", starts: 1 });
  assert.equal(store.get("lastDispatch").runId, null);
  answers.dispatchStatus = 200;
  const next = await run("2026-12-01T11:20:00Z");
  assert.equal(next.dispatch, null);
  assert.ok(next.skipped.some((s) => /not listed yet/.test(s.reason)));
  assert.equal(posts().length, 1);
});

test("a replayed event starts nothing even after a later tick dispatched", async () => {
  // Reviewer P2: 14:05, then 14:10, then a replay of 14:05 made three POSTs
  await run("2026-12-01T14:05:00Z");
  answers.runs = [{ id: 9001, wf: "intraday-refresh.yml", status: "completed", conclusion: "success", created: "2026-12-01T14:05:02Z" }];
  await run("2026-12-01T14:10:00Z");
  answers.runs.push({ id: 9002, wf: "intraday-refresh.yml", status: "completed", conclusion: "success", created: "2026-12-01T14:10:02Z" });
  const replay = await tick(at("2026-12-01T14:05:00Z"), ENV, store, Date.parse("2026-12-01T14:11:00Z"));
  assert.ok(replay.skipped.some((s) => /already started at this tick/.test(s.reason)), JSON.stringify(replay));
  assert.equal(posts().length, 2);
});

test("a tick whose lease ran out starts nothing and leaves its successor's lease alone", async () => {
  // Reviewer P1: an expired holder still dispatched, then cleared the next tick's lease
  let clock = Date.parse("2026-12-01T14:05:00Z");
  const now = () => clock;
  const gates = [];
  let gate = null;
  answers.onList = () => gate;
  const open = () => { let release; const p = new Promise((r) => { release = r; }); gates.push(release); return p; };
  gate = open();
  const a = tick(at("2026-12-01T14:05:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5)); // A is waiting on its listings
  clock = Date.parse("2026-12-01T14:10:00Z"); // past A's four-minute lease
  gate = open();
  const b = tick(at("2026-12-01T14:10:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5)); // B took the lease and is reading
  gates[0]();
  const planA = await a;
  assert.equal(planA.dispatch, null);
  assert.ok(planA.skipped.some((s) => /lease ran out/.test(s.reason)), JSON.stringify(planA));
  assert.ok(store.get("lease").owner.startsWith("2026-12-01T14:10:00.000Z"), JSON.stringify(store.get("lease")));
  gates[1]();
  assert.equal((await b).dispatch.job, "intraday");
  assert.equal(posts().length, 1);
  assert.equal(store.get("lease"), null);
});

test("a tick that outlived its lease never erases its successor's cooldown", async () => {
  // Codex S-14: A paused in its reads, B got a 429 with Retry-After 600, then A reset the cooldown to 0
  let clock = Date.parse("2026-12-01T14:05:00Z");
  const now = () => clock;
  let release;
  const paused = new Promise((r) => { release = r; });
  let pauseA = true;
  answers.onList = () => (pauseA ? paused : undefined);
  answers.runs = [{ id: 60, wf: "refresh-data.yml", status: "queued", created: "2026-12-01T14:00:00Z" }]; // A will start nothing
  const a = tick(at("2026-12-01T14:05:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5));
  pauseA = false;
  clock = Date.parse("2026-12-01T14:10:00Z");
  answers.listStatus = 429; answers.listHeaders = { "retry-after": "600" };
  await assert.rejects(tick(at("2026-12-01T14:10:00Z"), ENV, store, now), /rate limited/);
  const wait = store.get("cooldown");
  assert.equal(wait.until, clock + 600 * 1000);
  answers.listStatus = 200; answers.listHeaders = {};
  release();
  await a;
  assert.deepEqual(store.get("cooldown"), wait);
  const later = await tick(at("2026-12-01T14:15:00Z"), ENV, store, Date.parse("2026-12-01T14:15:00Z"));
  assert.equal(later.reads, 0);
});

test("a tick sends nothing once an earlier tick has been told to wait, and keeps that wait", async () => {
  // Codex S-16: A outlived its lease and got a 429 while B was reading; B then posted and reset the cooldown
  let clock = Date.parse("2026-12-01T14:05:00Z");
  const now = () => clock;
  let releaseA, releaseB;
  const gateA = new Promise((r) => { releaseA = r; });
  const gateB = new Promise((r) => { releaseB = r; });
  let gate = gateA;
  answers.onList = () => gate;
  const a = tick(at("2026-12-01T14:05:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5));
  clock = Date.parse("2026-12-01T14:10:00Z"); // A's lease has run out
  gate = gateB;
  const b = tick(at("2026-12-01T14:10:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5));
  releaseA(new Response("{}", { status: 429, headers: { "retry-after": "600" } }));
  await assert.rejects(a, /rate limited/);
  const wait = store.get("cooldown");
  assert.equal(wait.until, Date.parse("2026-12-01T14:20:00Z"));
  releaseB(undefined);
  const planB = await b;
  assert.equal(planB.dispatch, null);
  assert.ok(planB.skipped.every((x) => /wait until 2026-12-01T14:20:00/.test(x.reason)), JSON.stringify(planB));
  assert.equal(posts().length, 0);
  assert.deepEqual(store.get("cooldown"), wait);
});

test("a dispatch stopped by another tick's wait records nothing", async () => {
  // Codex S-17: B's POST was blocked by A's 429, yet B kept a start, a hold and a replay record
  let clock = Date.parse("2026-12-01T11:15:00Z");
  const now = () => clock;
  let releaseA, releaseB;
  const gateA = new Promise((r) => { releaseA = r; });
  const gateB = new Promise((r) => { releaseB = r; });
  let gate = gateA;
  answers.onList = () => gate;
  const a = tick(at("2026-12-01T11:15:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5));
  clock = Date.parse("2026-12-01T11:20:00Z");
  gate = gateB;
  const b = tick(at("2026-12-01T11:20:00Z"), ENV, store, now);
  await new Promise((r) => setTimeout(r, 5));
  releaseA(new Response("{}", { status: 429, headers: { "retry-after": "60" } }));
  await assert.rejects(a, /rate limited/);
  releaseB(undefined);
  const planB = await b;
  assert.equal(planB.dispatch, null);
  assert.equal(posts().length, 0);
  assert.equal(store.get("fullSlot") ?? null, null);
  assert.equal(store.get("lastDispatch") ?? null, null);
  assert.deepEqual(store.get("dispatchedTicks") ?? [], []);
  answers.onList = null;
  const next = await tick(at("2026-12-01T11:25:00Z"), ENV, store, Date.parse("2026-12-01T11:25:00Z")); // the wait is over
  assert.equal(next.dispatch.job, "full");
  assert.equal(posts().length, 1);
});

test("a refused dispatch with a full history keeps every earlier replay record", async () => {
  // Reviewer P2 at 3fb6a49c: the reservation pushed the oldest of 300 ticks out, the
  // rollback removed only its own, and a replay of that oldest tick posted again
  const start = Date.parse("2026-11-30T09:40:00Z"); // oldest: a news-only tick; newest 2026-12-01T10:35
  const history = Array.from({ length: 300 }, (_, i) => new Date(start + i * 5 * 60000).toISOString());
  const oldest = history[0];
  store.put("dispatchedTicks", history);
  answers.dispatchStatus = 422;
  await assert.rejects(run("2026-12-01T11:15:00Z"), /HTTP 422/);
  assert.deepEqual(store.get("dispatchedTicks"), history);
  answers.dispatchStatus = 200;
  const replay = await tick(new Date(oldest), ENV, store, Date.parse("2026-12-01T11:16:00Z"));
  assert.equal(replay.dispatch, null);
  assert.equal(posts().length, 1); // only the refused one
});

test("a refused dispatch undoes every record it made", async () => {
  answers.dispatchStatus = 422;
  await assert.rejects(run("2026-12-01T11:15:00Z"), /HTTP 422/);
  assert.equal(store.get("fullSlot") ?? null, null);
  assert.equal(store.get("lastDispatch") ?? null, null);
  assert.deepEqual(store.get("dispatchedTicks") ?? [], []);
  answers.dispatchStatus = 200;
  assert.equal((await run("2026-12-01T11:15:30Z")).dispatch.job, "full"); // the same tick may try again
});

test("a cooldown runs from GitHub's answer, not from the tick's start", async () => {
  // Reviewer P2: the deadline started at tick entry, so a POST could precede Retry-After's end
  let clock = Date.parse("2026-12-01T14:05:00Z");
  answers.onList = () => { clock += 90 * 1000; }; // the reads take a minute and a half
  answers.dispatchStatus = 429; answers.dispatchHeaders = { "retry-after": "120" };
  await assert.rejects(tick(at("2026-12-01T14:05:00Z"), ENV, store, () => clock), /rate limited/);
  assert.equal(store.get("cooldown").until, clock + 120 * 1000);
  const early = await tick(at("2026-12-01T14:10:00Z"), ENV, store, clock + 119 * 1000);
  assert.equal(early.reads, 0);
  assert.equal(posts().length, 1);
});

test("a rate limit arriving after another failure still sets the cooldown", async () => {
  // Codex S-15: a 502 won Promise.all, so the 429 that came 20 ms later was never recorded
  answers.listByWorkflow = {
    "refresh-data.yml": { status: 502 },
    "intraday-refresh.yml": { status: 429, headers: { "retry-after": "600" }, delay: 20 },
  };
  await assert.rejects(run("2026-12-01T14:05:00Z"), /HTTP 502/);
  assert.equal(store.get("cooldown").until, Date.parse("2026-12-01T14:15:00Z"));
  answers.listByWorkflow = null;
  const next = await run("2026-12-01T14:10:00Z");
  assert.equal(next.reads, 0);
  assert.equal(posts().length, 0);
  const afterFailure = gets().length;
  assert.ok(afterFailure <= 3, gets().map((c) => c.url).join("\n")); // no read started after the 502
});

test("the longest wait wins when several rate-limited answers arrive together", async () => {
  // Codex S-18: once halted, a later 429 asking for a longer wait was thrown away
  answers.listByWorkflow = {
    "refresh-data.yml": { status: 429, headers: { "retry-after": "60" } },
    "intraday-refresh.yml": { status: 429, headers: { "retry-after": "600" }, delay: 20 },
  };
  await assert.rejects(run("2026-12-01T14:05:00Z"), /rate limited/);
  assert.equal(store.get("cooldown").until, Date.parse("2026-12-01T14:15:00Z"));
  assert.equal(store.get("cooldown").strikes, 1); // one tick, one strike
  answers.listByWorkflow = null;
  const before = gets().length;
  const next = await run("2026-12-01T14:10:00Z");
  assert.equal(next.reads, 0);
  assert.equal(gets().length, before);
  assert.equal(posts().length, 0);
});

test("a body that fails to parse ends the tick only after every read in flight, and nothing is sent after", async () => {
  // Codex S-19: the tick released its lease while a status read's body was still coming,
  // and the scan went on sending requests after the tick had ended
  answers.onList = (wf) => (wf === "refresh-data.yml" ? new Response("not json", { status: 200 }) : undefined);
  let release;
  answers.onStatusResponse = (status) => {
    if (status !== "requested") return null;
    const body = new ReadableStream({ start(c) {
      release = () => { c.enqueue(new TextEncoder().encode('{"total_count":0,"workflow_runs":[]}')); c.close(); };
    } });
    return new Response(body, { status: 200, headers: { "content-type": "application/json" } });
  };
  let done = false;
  const ticking = run("2026-12-01T14:05:00Z").then(() => { done = true; }, (err) => { done = true; return err; });
  await new Promise((r) => setTimeout(r, 50));
  assert.equal(done, false); // still waiting for the status read's body
  assert.ok(store.get("lease")); // and still holding its lease
  release();
  const err = await ticking;
  assert.match(String(err), /JSON|Unexpected/);
  await new Promise((r) => setTimeout(r, 50));
  assert.equal(gets().length, 3, gets().map((c) => c.url).join("\n")); // two listings and the one status read
  assert.equal(posts().length, 0);
  assert.equal(store.get("lease"), null);
});

test("no request goes out after a rate-limited answer", async () => {
  // Reviewer P2: the status reads went on after a workflow listing answered 429
  answers.workflowListStatus = 429; answers.listHeaders = { "retry-after": "60" };
  answers.onStatusRead = (signal) => new Promise((resolve, reject) => {
    const t = setTimeout(resolve, 20);
    signal?.addEventListener("abort", () => { clearTimeout(t); reject(signal.reason); });
  });
  await assert.rejects(run("2026-12-01T14:05:00Z"), /rate limited/);
  await new Promise((r) => setTimeout(r, 200)); // anything still queued would have gone out by now
  const statusReads = gets().filter((c) => new URL(c.url).pathname.endsWith("/actions/runs"));
  assert.equal(gets().length, 3, gets().map((c) => c.url).join("\n")); // the two listings and the one status read in flight
  assert.equal(statusReads.length, 1);
});

test("a lost dispatch answer counts as started; a refused one does not", async () => {
  answers.onDispatch = () => { throw new TypeError("network connection lost"); };
  await assert.rejects(run("2026-12-01T14:05:00Z"), /network connection lost/);
  assert.equal((await run("2026-12-01T14:10:00Z")).dispatch, null); // it may exist: wait for it to be listed
  store = memoryStore(); answers.onDispatch = null; answers.dispatchStatus = 403; calls = [];
  await assert.rejects(run("2026-12-01T14:05:00Z"), /dispatch of intraday-refresh.yml answered HTTP 403/);
  answers.dispatchStatus = 200;
  assert.equal((await run("2026-12-01T14:10:00Z")).dispatch.job, "intraday"); // nothing was started: try again
});

test("a 429 with Retry-After stops every call until GitHub's wait is over", async () => {
  // Reviewer P2: a 429 with Retry-After: 3600 still produced 11 dispatches in one full-refresh window
  answers.dispatchStatus = 429; answers.dispatchHeaders = { "retry-after": "3600" };
  await assert.rejects(run("2026-12-01T11:15:00Z"), /rate limited/);
  for (let m = 20; m < 70; m += 5) {
    const t = new Date(at("2026-12-01T11:15:00Z").getTime() + (m - 15) * 60000);
    const plan = await tick(t, ENV, store);
    assert.equal(plan.dispatch, null);
    assert.ok(plan.skipped.every((s) => /GitHub asked to wait until 2026-12-01T12:15:00Z/.test(s.reason)), JSON.stringify(plan));
  }
  assert.equal(posts().length, 1);
  assert.equal(calls.length, 10); // the first tick's nine reads and its one dispatch
});

test("rate-limited dispatches do not use up the slot's full-refresh starts", async () => {
  // Codex S-06: RateLimited carried no status, so a refused dispatch still counted as a start
  answers.dispatchStatus = 429; answers.dispatchHeaders = { "retry-after": "60" };
  for (const iso of ["2026-12-01T11:15:00Z", "2026-12-01T11:25:00Z", "2026-12-01T11:35:00Z"]) {
    await assert.rejects(run(iso), /rate limited/);
  }
  answers.dispatchStatus = 204; answers.dispatchHeaders = {};
  const plan = await run("2026-12-01T11:45:00Z");
  assert.equal(plan.full, "due");
  assert.equal(plan.dispatch?.job, "full");
  assert.equal(posts().length, 4);
});

test("a rate-limited listing backs off without a Retry-After", async () => {
  answers.listStatus = 403; answers.listHeaders = { "x-ratelimit-remaining": "0", "x-ratelimit-reset": String(Date.parse("2026-12-01T14:30:00Z") / 1000) };
  await assert.rejects(run("2026-12-01T14:05:00Z"), /rate limited/);
  assert.equal((await run("2026-12-01T14:25:00Z")).reads, 0);
  answers.listStatus = 200;
  assert.equal((await run("2026-12-01T14:30:00Z")).dispatch.job, "intraday");
});

test("rate limits are read the way GitHub documents them", () => {
  const r = (status, h) => new Response(null, { status, headers: h });
  const now = Date.parse("2026-12-01T14:00:00Z");
  assert.equal(rateLimitWait(r(429, { "retry-after": "120" }), now, 0), 120000);
  assert.equal(rateLimitWait(r(403, { "retry-after": "5" }), now, 0), 60000); // at least a minute
  assert.equal(rateLimitWait(r(403, { "x-ratelimit-remaining": "0", "x-ratelimit-reset": String(now / 1000 + 900) }), now, 0), 900000);
  assert.equal(rateLimitWait(r(429, {}), now, 0), 60000);
  assert.equal(rateLimitWait(r(429, {}), now, 3), 480000);
  assert.equal(rateLimitWait(r(429, {}), now, 10), 3600000);
  assert.equal(rateLimitWait(r(403, {}), now, 0), null); // a plain 403 is a permission problem, not a rate limit
  assert.equal(rateLimitWait(r(502, {}), now, 0), null);
});

test("a slot's full refresh is started at most three times when each attempt fails", async () => {
  let id = 100;
  answers.onDispatch = (body) => {
    id += 1;
    answers.runs.push({ id, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "failure",
      created: new Date(Date.now()).toISOString() });
    answers.jobs[id] = jobsFor(body.inputs.mode);
    return new Response(null, { status: 204 });
  };
  const realNow = Date.now;
  try {
    for (let m = 0; m < 55; m += 5) {
      const t = new Date(at("2026-12-01T11:15:00Z").getTime() + m * 60000);
      Date.now = () => t.getTime() + 1000;
      await tick(t, ENV, store);
    }
  } finally { Date.now = realNow; }
  assert.equal(posts().filter((p) => JSON.parse(p.body).inputs.mode === "full").length, 3);
});

test("a Refresh Data run in progress holds news and intraday", async () => {
  answers.runs = [{ wf: "refresh-data.yml", status: "in_progress", created: "2026-12-01T13:30:00Z" }];
  for (const iso of ["2026-12-01T13:40:00Z", "2026-12-01T14:05:00Z"]) assert.equal((await run(iso)).dispatch, null, iso);
  assert.equal(posts().length, 0);
});

test("a waiting intraday run holds every dispatch", async () => {
  answers.runs = [{ wf: "intraday-refresh.yml", status: "pending", created: "2026-12-01T14:01:00Z" }];
  assert.equal((await run("2026-12-01T14:05:00Z")).dispatch, null);
  assert.equal(posts().length, 0);
});

test("an unreadable run list starts nothing, fails the tick and frees the lease", async () => {
  answers.listStatus = 502;
  await assert.rejects(run("2026-12-01T14:05:00Z"), /HTTP 502/);
  assert.equal(posts().length, 0);
  answers.listStatus = 200;
  assert.equal((await run("2026-12-01T14:05:10Z")).dispatch.job, "intraday");
});

test("DRY_RUN logs the decision and starts nothing", async () => {
  const plan = await tick(at("2026-12-01T14:05:00Z"), { ...ENV, DRY_RUN: "true" }, store);
  assert.equal(plan.dispatch.job, "intraday");
  assert.equal(posts().length, 0);
  assert.equal(JSON.parse(logs.at(-1)).dryRun, true);
});

test("a missing token or malformed repo starts nothing and makes no call", async () => {
  await assert.rejects(tick(at("2026-12-01T14:05:00Z"), { ...ENV, GITHUB_TOKEN: "" }, store), /GITHUB_TOKEN/);
  await assert.rejects(tick(at("2026-12-01T14:05:00Z"), { ...ENV, GITHUB_REPO: "owner/repo/../x?y" }, store), /GITHUB_REPO/);
  assert.equal(calls.length, 0);
});

// The Durable Object's storage, on Node's own SQLite (same SQL as Cloudflare's).
async function sqliteStorage() {
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(":memory:");
  return { sql: { exec: (q, ...params) => {
    const stmt = db.prepare(q);
    if (/^\s*select/i.test(q)) { const rows = stmt.all(...params); return { toArray: () => rows }; }
    stmt.run(...params); return { toArray: () => [] };
  } } };
}

test("the Durable Object keeps state in SQLite between ticks and runs each tick", async () => {
  const storage = await sqliteStorage();
  const s = sqlStore(storage.sql);
  s.put("lease", 5); assert.equal(s.get("lease"), 5);
  s.put("lease", { a: 1 }); assert.deepEqual(s.get("lease"), { a: 1 });
  assert.equal(s.get("missing"), undefined);
  const gate = new DispatchGate({ storage }, ENV);
  const first = await gate.fetch(new Request("https://dispatch-gate.internal/tick", { method: "POST", body: JSON.stringify({ now: Date.parse("2026-12-01T14:05:00Z") }) }));
  assert.equal((await first.json()).dispatch.job, "intraday");
  // a second gate on the same storage (the object restarted) remembers the dispatch
  const again = new DispatchGate({ storage }, ENV);
  const second = await again.fetch(new Request("https://dispatch-gate.internal/tick", { method: "POST", body: JSON.stringify({ now: Date.parse("2026-12-01T14:05:20Z") }) }));
  assert.ok((await second.json()).skipped.some((x) => /already started at this tick/.test(x.reason)));
  assert.equal(posts().length, 1);
  // the gate times its bookkeeping by the clock, not by the event's scheduled time (Codex S-10)
  const recorded = s.get("lastDispatch").at;
  assert.ok(Math.abs(recorded - Date.now()) < 60000, String(recorded));
});

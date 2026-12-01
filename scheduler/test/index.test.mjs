import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { tick } from "../src/index.mjs";

const ENV = { GITHUB_TOKEN: "test-token-value", GITHUB_REPO: "owner/repo", DRY_RUN: "false" };
let calls, logs, realFetch, realLog, answers;

beforeEach(() => {
  calls = []; logs = []; answers = { waiting: [], dispatched: [], jobs: {}, listStatus: 200, dispatchStatus: 204 };
  realFetch = globalThis.fetch; realLog = console.log;
  console.log = (line) => logs.push(line);
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || "GET", headers: init.headers, body: init.body });
    const u = new URL(url);
    if (u.pathname.endsWith("/dispatches")) return new Response(null, { status: answers.dispatchStatus });
    if (answers.listStatus !== 200) return new Response("{}", { status: answers.listStatus });
    const jobsPath = u.pathname.match(/\/actions\/runs\/(\d+)\/jobs$/);
    if (jobsPath) return Response.json({ jobs: answers.jobs[jobsPath[1]] ?? [] });
    const wf = u.pathname.split("/").at(-2);
    let runs;
    if (u.searchParams.get("status")) runs = answers.waiting.filter((r) => r.wf === wf && r.status === u.searchParams.get("status"));
    else runs = answers.dispatched;
    return Response.json({ workflow_runs: runs.map((r) => ({ id: r.id ?? 1, head_branch: r.branch ?? "main", path: `.github/workflows/${r.wf}`, event: r.event ?? "schedule",
      status: r.status ?? "completed", conclusion: r.conclusion ?? null, created_at: r.created ?? "2026-12-01T11:16:00Z" })) });
  };
});
afterEach(() => { globalThis.fetch = realFetch; console.log = realLog; });

const dispatches = () => calls.filter((c) => c.method === "POST");
const jobsFor = (mode) => [{ name: "refresh", steps: [
  { name: "Resolve refresh mode", conclusion: "success" },
  { name: "Install dependencies (full)", conclusion: mode === "full" ? "success" : "skipped" },
] }];

test("a due run is started through workflow_dispatch on main with its mode", async () => {
  const plan = await tick(new Date("2026-12-01T11:15:00Z"), ENV);
  assert.equal(plan.dispatch.job, "full");
  const [post] = dispatches();
  assert.equal(post.url, "https://api.github.com/repos/owner/repo/actions/workflows/refresh-data.yml/dispatches");
  assert.deepEqual(JSON.parse(post.body), { ref: "main", inputs: { mode: "full" } });
  assert.equal(post.headers.Authorization, "Bearer test-token-value");
  // every call goes to this repo's API only
  assert.ok(calls.every((c) => c.url.startsWith("https://api.github.com/repos/owner/repo/actions/")));
  // the token never reaches the log
  assert.ok(logs.every((l) => !l.includes("test-token-value")));
});

test("the full slot looks for its own earlier dispatch with an encoded created filter", async () => {
  answers.dispatched = [{ wf: "refresh-data.yml", event: "workflow_dispatch", status: "in_progress" }];
  const plan = await tick(new Date("2026-12-01T11:20:00Z"), ENV);
  assert.equal(plan.dispatch, null);
  const q = calls.find((c) => c.url.includes("event=workflow_dispatch"));
  assert.ok(q.url.includes("created=%3E%3D2026-12-01T11:15:00Z"), q.url);
  assert.equal(dispatches().length, 0);
});

test("the full slot reads each candidate run's jobs and ignores a hand-started news run", async () => {
  answers.dispatched = [{ id: 41, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" }];
  answers.jobs = { 41: jobsFor("news-only") };
  const plan = await tick(new Date("2026-12-01T11:20:00Z"), ENV);
  assert.ok(calls.some((c) => c.url === "https://api.github.com/repos/owner/repo/actions/runs/41/jobs?per_page=100"));
  assert.equal(plan.dispatch.job, "full");
  assert.deepEqual(JSON.parse(dispatches()[0].body), { ref: "main", inputs: { mode: "full" } });
});

test("a hand-started full in the window satisfies the slot", async () => {
  answers.dispatched = [{ id: 42, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" }];
  answers.jobs = { 42: jobsFor("full") };
  const plan = await tick(new Date("2026-12-01T11:20:00Z"), ENV);
  assert.equal(plan.dispatch, null);
  assert.equal(dispatches().length, 0);
});

test("a full refresh on another branch does not satisfy the slot, and its jobs are not read", async () => {
  answers.dispatched = [{ id: 43, branch: "feature/test", wf: "refresh-data.yml", event: "workflow_dispatch",
    status: "completed", conclusion: "success" }];
  answers.jobs = { 43: jobsFor("full") };
  const plan = await tick(new Date("2026-12-01T11:20:00Z"), ENV);
  assert.equal(plan.dispatch.job, "full");
  assert.ok(!calls.some((c) => c.url.includes("/actions/runs/43/jobs")));
});

test("a Refresh Data run in progress holds news and intraday", async () => {
  answers.waiting = [{ wf: "refresh-data.yml", status: "in_progress" }];
  for (const iso of ["2026-12-01T13:40:00Z", "2026-12-01T14:05:00Z"]) {
    const plan = await tick(new Date(iso), ENV);
    assert.equal(plan.dispatch, null, iso);
  }
  assert.ok(calls.some((c) => c.url.endsWith("/actions/workflows/refresh-data.yml/runs?status=in_progress&per_page=100")));
  assert.equal(dispatches().length, 0);
});

test("the waiting-run lists are read together and last, right before the dispatch", async () => {
  let inFlight = 0, peak = 0;
  const inner = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const waitingList = /status=(queued|pending|waiting|requested)/.test(String(url));
    if (waitingList) { inFlight += 1; peak = Math.max(peak, inFlight); await new Promise((r) => setTimeout(r, 5)); }
    try { return await inner(url, init); } finally { if (waitingList) inFlight -= 1; }
  };
  answers.dispatched = [{ id: 41, wf: "refresh-data.yml", event: "workflow_dispatch", status: "completed", conclusion: "success" }];
  answers.jobs = { 41: jobsFor("news-only") };
  await tick(new Date("2026-12-01T11:20:00Z"), ENV); // a full slot: every kind of read happens
  assert.equal(peak, 8); // 4 statuses x 2 workflows, all in flight at once
  const reads = calls.filter((c) => c.method === "GET").map((c) => c.url);
  const lastNonWaiting = reads.findLastIndex((u) => !/status=(queued|pending|waiting|requested)/.test(u));
  assert.equal(reads.length - lastNonWaiting - 1, 8, reads.join("\n"));
  assert.equal(calls.at(-1).method, "POST");
});

test("a waiting intraday run holds every dispatch", async () => {
  answers.waiting = [{ wf: "intraday-refresh.yml", status: "pending" }];
  const plan = await tick(new Date("2026-12-01T14:05:00Z"), ENV);
  assert.equal(plan.dispatch, null);
  assert.equal(dispatches().length, 0);
});

test("outside a full slot no dispatch lookup is made", async () => {
  await tick(new Date("2026-12-01T14:05:00Z"), ENV);
  assert.ok(!calls.some((c) => c.url.includes("event=workflow_dispatch")));
});

test("an unreadable run list starts nothing and fails the tick", async () => {
  answers.listStatus = 502;
  await assert.rejects(tick(new Date("2026-12-01T14:05:00Z"), ENV), /HTTP 502/);
  assert.equal(dispatches().length, 0);
});

test("a refused dispatch fails the tick", async () => {
  answers.dispatchStatus = 403;
  await assert.rejects(tick(new Date("2026-12-01T14:05:00Z"), ENV), /dispatch of intraday-refresh.yml answered HTTP 403/);
});

test("DRY_RUN logs the decision and starts nothing", async () => {
  const plan = await tick(new Date("2026-12-01T14:05:00Z"), { ...ENV, DRY_RUN: "true" });
  assert.equal(plan.dispatch.job, "intraday");
  assert.equal(dispatches().length, 0);
  assert.equal(JSON.parse(logs.at(-1)).dryRun, true);
});

test("a missing token or malformed repo starts nothing and makes no call", async () => {
  await assert.rejects(tick(new Date("2026-12-01T14:05:00Z"), { ...ENV, GITHUB_TOKEN: "" }), /GITHUB_TOKEN/);
  await assert.rejects(tick(new Date("2026-12-01T14:05:00Z"), { ...ENV, GITHUB_REPO: "owner/repo/../x?y" }), /GITHUB_REPO/);
  assert.equal(calls.length, 0);
});

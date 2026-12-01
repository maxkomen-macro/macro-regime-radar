// Cloudflare Worker: every five minutes, start the refresh run that is due
// through GitHub's workflow_dispatch API (timetable and rules: plan.mjs).
//
// Secret GITHUB_TOKEN: a fine-grained token for this one repository with
// Actions read and write only. Var GITHUB_REPO: "owner/name". Var DRY_RUN:
// "true" logs the decision and starts nothing. The token is never logged.

import {
  DATA_WRITE, REFRESH, WAITING, dataWriteWaiting, decide, fullCandidates, fullDispatchedSince, openFullSlot,
  refreshRunning, tickOf,
} from "./plan.mjs";

const API = "https://api.github.com";
const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function headers(env) {
  return {
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "refresh-dispatcher",
  };
}

async function getJson(env, path) {
  const res = await fetch(`${API}/repos/${env.GITHUB_REPO}${path}`, { headers: headers(env) });
  if (!res.ok) throw new Error(`GET ${path.split("?")[0]} answered HTTP ${res.status}`);
  return res.json();
}

/**
 * Every data-write run that is waiting to start, any workflow, as GitHub lists
 * them. The eight lists are read at once and last, right before the dispatch, so
 * the gap in which a run can join the queue unseen is one round trip plus GitHub's
 * own listing delay (Codex S-05:
 * GitHub has no atomic check-and-dispatch, so the gap cannot be closed here).
 */
async function waitingRuns(env) {
  const paths = WAITING.flatMap((status) => DATA_WRITE.map((wf) => `/actions/workflows/${wf}/runs?status=${status}&per_page=100`));
  const bodies = await Promise.all(paths.map((path) => getJson(env, path)));
  return bodies.flatMap((body) => body.workflow_runs);
}

async function runningRefreshRuns(env) {
  const body = await getJson(env, `/actions/workflows/${REFRESH}/runs?status=in_progress&per_page=100`);
  return body.workflow_runs;
}

/** Whether this slot's full refresh was already started: its candidate runs, each with its jobs. */
async function fullDone(env, slot) {
  const since = slot.toISOString().replace(/\.\d{3}Z$/, "Z");
  const body = await getJson(env, `/actions/workflows/${REFRESH}/runs?event=workflow_dispatch&created=%3E%3D${since}&per_page=100`);
  const jobsByRun = {};
  for (const r of fullCandidates(body.workflow_runs, slot)) {
    jobsByRun[r.id] = (await getJson(env, `/actions/runs/${r.id}/jobs?per_page=100`)).jobs;
  }
  return fullDispatchedSince(body.workflow_runs, slot, jobsByRun);
}

async function dispatch(env, workflow, inputs) {
  const res = await fetch(`${API}/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`, {
    method: "POST",
    headers: { ...headers(env), "Content-Type": "application/json" },
    body: JSON.stringify({ ref: "main", inputs }),
  });
  if (!res.ok) throw new Error(`dispatch of ${workflow} answered HTTP ${res.status}`);
}

/** One tick. Returns the decision; throws (so the Worker logs a failure) when GitHub cannot be read or refuses. */
export async function tick(now, env) {
  if (!env.GITHUB_TOKEN) throw new Error("the GITHUB_TOKEN secret is not set; nothing started");
  if (!REPO.test(env.GITHUB_REPO || "")) throw new Error("GITHUB_REPO must be owner/name; nothing started");
  const slot = openFullSlot(tickOf(now));
  const done = slot ? await fullDone(env, slot) : false;
  const running = refreshRunning(await runningRefreshRuns(env));
  const waiting = dataWriteWaiting(await waitingRuns(env)); // last read before the dispatch
  const plan = decide(now, { waiting, refreshRunning: running, fullDone: done });
  if (plan.dispatch && env.DRY_RUN !== "true") await dispatch(env, plan.dispatch.workflow, plan.dispatch.inputs);
  console.log(JSON.stringify({ ...plan, dryRun: env.DRY_RUN === "true" }));
  return plan;
}

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(tick(new Date(controller.scheduledTime), env));
  },
};

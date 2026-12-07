// Cloudflare Worker: every five minutes, start the refresh run that is due
// through GitHub's workflow_dispatch API (timetable and rules: plan.mjs).
//
// Every tick runs inside one Durable Object (DispatchGate, SQLite-backed, on the
// Workers Free plan), which keeps the little state the rules need between ticks:
// a lease so two invocations never decide off the same snapshot, the ticks and
// time of the last dispatch, how often this slot's full refresh was started, the
// mode of finished runs, and GitHub's cooldown after a rate limit.
//
// Secret GITHUB_TOKEN: a fine-grained token for this one repository with
// Actions read and write only. Var GITHUB_REPO: "owner/name". Var DRY_RUN:
// "true" logs the decision and starts nothing. The token is never logged.

import {
  DATA_WRITE, FULL_ONLY_STEP, LOOKBACK_HOURS, MODE_STEP, dataWriteWaiting, decide, dueAt, fullCandidates, fullState, ownRunUnlisted,
  provenFull, provenNotFull, refreshRunning, tickOf, workflowFile,
} from "./plan.mjs";

const API = "https://api.github.com";
const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const MINUTE = 60 * 1000;
const REQUEST_TIMEOUT_MS = 15 * 1000;
const MAX_PAGES = 5;
// A tick holds the lease at most this long (a few bounded requests; the next tick is 5 minutes away).
const LEASE_MS = 4 * MINUTE;
// After a rate limit with no wait named by GitHub: one minute, doubling, capped.
const COOLDOWN_FLOOR_MS = MINUTE;
const COOLDOWN_CAP_MS = 60 * MINUTE;
const COOLDOWN_HEADER_CAP_MS = 24 * 60 * MINUTE;
const RUN_CACHE_SIZE = 200;

function headers(env) {
  return {
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "refresh-dispatcher",
  };
}

/**
 * GitHub asked the Worker to slow down. `until` is when it may call again, counted
 * from the moment the answer arrived (reviewer P2: from tick entry, a POST could go
 * out before Retry-After had passed).
 */
export class RateLimited extends Error {
  constructor(what, status, waitMs, atMs) {
    super(`${what} answered HTTP ${status} (rate limited); waiting ${Math.ceil(waitMs / 1000)} s`);
    this.status = status; // GitHub answered: a refused dispatch started nothing
    this.waitMs = waitMs;
    this.until = atMs + waitMs;
  }
}

/** A wait recorded by another tick, seen before a request was sent: the request is not made (Codex S-16). */
export class CoolingDown extends Error {
  constructor(until) {
    super(`GitHub asked to wait until ${new Date(until).toISOString()}`);
    this.until = until;
  }
}

/** A definite refusal: GitHub answered 4xx, so the dispatch started nothing. A 5xx, a timeout or a lost answer may have started a run. */
export const refused = (err) => Number.isInteger(err.status) && err.status >= 400 && err.status < 500;

/** The wait a rate-limited response asks for, or null when it is not one (GitHub's REST guidance). */
export function rateLimitWait(res, nowMs, strikes) {
  const h = res.headers;
  const remaining = h.get("x-ratelimit-remaining");
  const limited = res.status === 429 || (res.status === 403 && (h.has("retry-after") || remaining === "0"));
  if (!limited) return null;
  const retryAfter = Number(h.get("retry-after"));
  const reset = Number(h.get("x-ratelimit-reset"));
  let wait;
  if (h.has("retry-after") && Number.isFinite(retryAfter) && retryAfter >= 0) wait = retryAfter * 1000;
  else if (remaining === "0" && Number.isFinite(reset) && reset > 0) wait = reset * 1000 - nowMs;
  else return Math.min(COOLDOWN_FLOOR_MS * 2 ** strikes, COOLDOWN_CAP_MS);
  return Math.min(Math.max(wait, COOLDOWN_FLOOR_MS), COOLDOWN_HEADER_CAP_MS);
}

/**
 * GitHub's REST API as this tick uses it. The first rate-limited answer halts the
 * client: requests still in flight are aborted and every later call fails at once
 * without reaching GitHub (reviewer P2: the status reads went on after a 429), and
 * `onLimited` records the wait the moment the answer arrives. After any other
 * failure (a body that fails to arrive or parse included, or the tick's own error
 * through `close`) no new request is sent, and `settle()` waits for those in flight,
 * bodies included, so a 429 that arrives after a 502 still sets the cooldown (Codex
 * S-15) and no read outlives the tick (S-19).
 */
function client(env, clock, strikes, onLimited = () => {}, waitUntil = () => 0) {
  const stop = new AbortController();
  const pending = new Set();
  let halted = null;
  let closed = null;
  async function send(what, url, init, read) {
    let res;
    try {
      res = await fetch(url, { ...init, headers: { ...headers(env), ...(init.headers || {}) },
        signal: AbortSignal.any([AbortSignal.timeout(REQUEST_TIMEOUT_MS), stop.signal]) });
    } catch (err) {
      if (halted) throw halted;
      throw err;
    }
    if (res.ok) {
      if (halted) throw halted;
      // The body is read inside the request, so a body that fails to arrive or parse
      // closes the client like any other failure, and settle() waits for the whole read
      // (Codex S-19: a parse failure ended the tick while another body was still coming).
      try {
        return await read(res);
      } catch (err) {
        if (halted) throw halted;
        throw err;
      }
    }
    // Every rate-limited answer is recorded, even one that lands after the first: two
    // answers in flight together can ask for different waits, and the longer one must
    // hold (Codex S-18). The store keeps the later deadline.
    const at = clock();
    const wait = rateLimitWait(res, at, strikes);
    if (wait !== null) {
      const limit = new RateLimited(what, res.status, wait, at);
      onLimited(limit);
      if (!halted) {
        halted = limit;
        stop.abort(halted);
      }
      throw halted;
    }
    if (halted) throw halted;
    const err = new Error(`${what} answered HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  function call(what, url, init = {}, read = (res) => res) {
    if (halted) return Promise.reject(halted);
    if (closed) return Promise.reject(closed);
    // The shared cooldown is read before every request, the dispatch included: another
    // tick may have been rate-limited since this one started.
    const until = waitUntil();
    if (until > clock()) { closed = new CoolingDown(until); return Promise.reject(closed); }
    const p = send(what, url, init, read).catch((err) => { closed = closed || err; throw err; });
    pending.add(p);
    p.then(() => pending.delete(p), () => pending.delete(p));
    return p;
  }
  return {
    halted: () => halted,
    /** No request is sent after this; one in flight still finishes and is recorded. */
    close(err) { closed = closed || err; },
    /** Waits until no request of this tick is in flight (each is bounded by its timeout). */
    async settle() {
      while (pending.size) await Promise.allSettled([...pending]);
    },
    async get(path) {
      return call(`GET ${path.split("?")[0]}`, `${API}/repos/${env.GITHUB_REPO}${path}`, {}, (res) => res.json());
    },
    /** Starts the run; returns its id when GitHub names it (return_run_details), else null. */
    async dispatch(workflow, inputs) {
      // An unreadable answer to an accepted dispatch still means the run started: its id is unknown.
      const body = await call(`dispatch of ${workflow}`, `${API}/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ref: "main", inputs, return_run_details: true }),
      }, (res) => (res.status === 200 ? res.json().catch(() => null) : null));
      return Number.isInteger(body?.workflow_run_id) ? body.workflow_run_id : null;
    },
  };
}

const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

/**
 * Every run of `workflow` created in its lookback window, whatever its status, in
 * one listing (pages only when GitHub has more than 100). A run is listed once in
 * whatever state it is in at that moment, so a run moving from waiting to in
 * progress cannot fall between two status-filtered reads. A re-run of an older
 * run is not in it (its created_at is the first attempt's); activeRuns covers it.
 */
async function recentRuns(gh, workflow, nowMs) {
  const since = iso(nowMs - LOOKBACK_HOURS[workflow] * 60 * MINUTE);
  return allPages(gh, `/actions/workflows/${workflow}/runs?created=%3E%3D${since}`);
}

/** Every page of a run listing (GitHub lists at most 100 a page). */
async function allPages(gh, path) {
  const out = [];
  for (let page = 1; page <= MAX_PAGES; page += 1) {
    const body = await gh.get(`${path}&per_page=100&page=${page}`);
    out.push(...body.workflow_runs);
    if (body.workflow_runs.length < 100 || out.length >= (body.total_count ?? 0)) break;
  }
  return out;
}

/**
 * The order of the status reads for active runs. GitHub filters on one status per
 * call, so the reads are made one after another, and a run that changes state
 * between two of them is still seen when each state it can leave is read before
 * the last read of each state it can enter: requested -> queued -> pending or
 * waiting (and back to queued) -> in_progress. A run that changes state once
 * during these reads is always seen; one that changed twice inside them could be
 * missed, the same order of gap as the accepted queue race (RUNBOOK section 10).
 */
const ACTIVE_READ_ORDER = ["requested", "queued", "pending", "waiting", "queued", "pending", "in_progress"];

/**
 * The data-write runs waiting or in progress, whatever their creation date: a
 * re-run keeps its run's first created_at, so the created>= listing misses an
 * old run re-run today (Codex S-09; read order: Codex S-12).
 */
async function activeRuns(gh) {
  const out = [];
  for (const status of ACTIVE_READ_ORDER) out.push(...await allPages(gh, `/actions/runs?status=${status}`));
  return out.filter((r) => DATA_WRITE.includes(workflowFile(r)));
}

/** A finished attempt's mode, from its jobs: "full", "other" or "unknown". Cached, since a finished attempt never changes. */
function modeOf(jobs) {
  if (provenFull(jobs)) return "full";
  if (provenNotFull(jobs)) return "other";
  return "unknown";
}

/**
 * The jobs fullState needs for each candidate: those of the attempt the listing
 * shows (a re-run keeps the run id and raises run_attempt), from the cache once
 * that attempt has finished. Keyed by run id and attempt, so a failed first
 * attempt never stands for a re-run.
 */
async function candidateJobs(gh, store, cands) {
  const cache = store.get("runModes") || {};
  const jobsByRun = {};
  const asJobs = (mode) => (mode === "unknown" ? [] : [{ steps: [
    { name: MODE_STEP, conclusion: "success" }, { name: FULL_ONLY_STEP, conclusion: mode === "full" ? "success" : "skipped" }] }]);
  await Promise.all(cands.map(async (r) => {
    const attempt = r.run_attempt || 1;
    const key = `${r.id}:${attempt}`;
    if (r.status === "completed" && cache[key]) { jobsByRun[r.id] = asJobs(cache[key]); return; }
    const jobs = (await gh.get(`/actions/runs/${r.id}/attempts/${attempt}/jobs?per_page=100`)).jobs;
    jobsByRun[r.id] = jobs;
    if (r.status === "completed") cache[key] = modeOf(jobs);
  }));
  const byNewest = (a, b) => { const [ia, aa] = a.split(":").map(Number); const [ib, ab] = b.split(":").map(Number); return ib - ia || ab - aa; };
  const keys = Object.keys(cache).filter((k) => k.includes(":")).sort(byNewest).slice(0, RUN_CACHE_SIZE);
  store.put("runModes", Object.fromEntries(keys.map((k) => [k, cache[k]])));
  return jobsByRun;
}

/** An in-memory store (tests, and a tick run outside the Durable Object). */
export function memoryStore() {
  const m = new Map();
  return { get: (k) => (m.has(k) ? JSON.parse(m.get(k)) : undefined), put: (k, v) => { m.set(k, JSON.stringify(v)); } };
}

/** The Durable Object's SQLite storage as a synchronous get/put store. */
export function sqlStore(sql) {
  sql.exec("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)");
  return {
    get(k) {
      const row = sql.exec("SELECT v FROM kv WHERE k = ?", k).toArray()[0];
      return row ? JSON.parse(row.v) : undefined;
    },
    put(k, v) {
      sql.exec("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", k, JSON.stringify(v));
    },
  };
}

function finish(plan, env, extra = {}) {
  const out = { ...plan, ...extra, dryRun: env.DRY_RUN === "true" };
  console.log(JSON.stringify(out));
  return out;
}

function skipAll(tick, due, reason) {
  const jobs = [...(due.slot ? ["full"] : []), ...(due.news ? ["news-only"] : []), ...(due.intraday ? ["intraday"] : [])];
  return { tick: tick.toISOString(), dispatch: null, skipped: jobs.map((job) => ({ job, reason })) };
}

/** How many dispatched ticks are remembered against replays (a day of five-minute ticks). */
const DISPATCHED_TICKS_KEPT = 300;

/**
 * One tick. `now` is the event's scheduled time and picks what is due; `clock`
 * (a function, or a fixed time in ms) is when the tick really runs (Date.now in the
 * Durable Object) and times the lease, the cooldown and the dispatch record, so an
 * event delivered late never takes a lease that has already expired (Codex S-10).
 * `store` keeps state between ticks (get/put, synchronous); inside the Durable
 * Object no other tick runs between a check of the store and the write after it.
 * Returns the decision; throws (so the Worker logs a failure) when GitHub cannot
 * be read or refuses.
 */
export async function tick(now, env, store = memoryStore(), clock = now.getTime()) {
  if (!env.GITHUB_TOKEN) throw new Error("the GITHUB_TOKEN secret is not set; nothing started");
  if (!REPO.test(env.GITHUB_REPO || "")) throw new Error("GITHUB_REPO must be owner/name; nothing started");
  const clockNow = typeof clock === "function" ? clock : () => clock;
  const nowMs = clockNow();
  const t = tickOf(now);
  const tickKey = t.toISOString();
  const due = dueAt(t);
  if (!due.slot && !due.news && !due.intraday) return finish({ tick: tickKey, dispatch: null, skipped: [] }, env, { reads: 0 });

  const cooldown = store.get("cooldown") || { until: 0, strikes: 0 };
  if (cooldown.until > nowMs) {
    return finish(skipAll(t, due, `GitHub asked to wait until ${iso(cooldown.until)}`), env, { reads: 0 });
  }
  const lease = store.get("lease");
  if (lease && lease.until > nowMs) return finish(skipAll(t, due, "another tick is still running"), env, { reads: 0 });
  // Every tick that dispatched is remembered, so a replayed event never starts a second
  // run even after a later tick dispatched (reviewer P2: only the last tick was kept).
  if ((store.get("dispatchedTicks") || []).includes(tickKey)) {
    return finish(skipAll(t, due, "a run was already started at this tick"), env, { reads: 0 });
  }
  const owner = `${tickKey}/${nowMs}/${Math.random().toString(36).slice(2)}`;
  store.put("lease", { owner, until: nowMs + LEASE_MS }); // no await between the check and this write

  let reads = 0;
  // A rate limit is recorded when its answer arrives, and never shortens a wait already
  // recorded, whoever wrote it. One tick adds one strike however many limited answers
  // it gets.
  const gh = client(env, clockNow, cooldown.strikes, (limit) => {
    const prev = store.get("cooldown") || { until: 0, strikes: 0 };
    store.put("cooldown", { until: Math.max(prev.until, limit.until), strikes: Math.max(prev.strikes, cooldown.strikes + 1) });
  }, () => (store.get("cooldown") || { until: 0 }).until);
  const counted = { get: async (p) => { reads += 1; return gh.get(p); }, dispatch: gh.dispatch };
  try {
    const slotKey = due.slot ? due.slot.toISOString() : null;
    // The listings are read together, last before the dispatch apart from the
    // candidates' jobs (one more round trip, only the first time a finished run is seen).
    const [[refreshRuns, intradayRuns], active] = await Promise.all([
      Promise.all(DATA_WRITE.map((wf) => recentRuns(counted, wf, Math.min(now.getTime(), nowMs)))), activeRuns(counted)]);
    const runs = [...refreshRuns, ...intradayRuns, ...active];
    const own = store.get("fullSlot");
    const starts = own && own.slot === slotKey ? own.starts : 0;
    let full = null;
    if (due.slot) {
      const cands = fullCandidates(refreshRuns, due.slot);
      full = fullState(refreshRuns, due.slot, await candidateJobs(counted, store, cands), starts);
    }
    const state = {
      waiting: dataWriteWaiting(runs),
      refreshRunning: refreshRunning(runs),
      unlisted: ownRunUnlisted(runs, store.get("lastDispatch"), clockNow()),
      full,
    };
    let plan = decide(now, state);
    if (plan.dispatch && env.DRY_RUN !== "true") {
      const { workflow, inputs, job } = plan.dispatch;
      // The lease is checked again and renewed right before the request, with no await
      // in between: a tick whose reads outlasted its lease, so another tick may have
      // taken over, starts nothing (reviewer P1).
      const at = clockNow();
      const held = store.get("lease");
      const skip = (reason) => finish({ ...plan, dispatch: null, skipped: [...plan.skipped, { job, reason }] }, env, { full, reads });
      if (!held || held.owner !== owner || held.until <= at) return skip("this tick's lease ran out before its dispatch; nothing started");
      // A wait another tick recorded while this one read: nothing is recorded or sent (Codex S-17).
      const wait = (store.get("cooldown") || { until: 0 }).until;
      if (wait > at) return skip(`GitHub asked to wait until ${iso(wait)}`);
      store.put("lease", { owner, until: at + LEASE_MS });
      // Recorded before the request: if its answer is lost, the run may exist, so this
      // tick never sends it twice and the next ones wait until it is listed.
      const before = { ticks: store.get("dispatchedTicks") || [], last: store.get("lastDispatch") ?? null, slot: store.get("fullSlot") ?? null };
      store.put("dispatchedTicks", [...before.ticks, tickKey].slice(-DISPATCHED_TICKS_KEPT));
      store.put("lastDispatch", { workflow, at, runId: null });
      if (job === "full") store.put("fullSlot", { slot: slotKey, starts: starts + 1 });
      let runId;
      try {
        runId = await counted.dispatch(workflow, inputs);
      } catch (err) {
        // Only a 4xx, or a request never sent, is a definite "nothing started": every
        // record this dispatch made is undone. A 5xx or a lost answer may have started a
        // run, so the reservation stands and the next ticks hold (reviewer P1: a 502).
        if (refused(err) || err instanceof CoolingDown) {
          // The history goes back to what it was, so a full history keeps the oldest tick
          // the reservation pushed out (reviewer P2: its replay posted again). A tick
          // recorded meanwhile by another holder is kept.
          const added = (store.get("dispatchedTicks") || []).filter((k) => k !== tickKey && !before.ticks.includes(k));
          store.put("dispatchedTicks", [...before.ticks, ...added].slice(-DISPATCHED_TICKS_KEPT));
          store.put("lastDispatch", before.last);
          if (job === "full") store.put("fullSlot", before.slot);
        }
        throw err;
      }
      store.put("lastDispatch", { workflow, at, runId });
    }
    // Only the lease holder clears the cooldown: a tick that outlived its lease must not
    // erase a wait its successor was given (Codex S-14).
    // Nor one that another tick recorded while this one ran (Codex S-16).
    const cur = store.get("cooldown") || { until: 0, strikes: 0 };
    const unchanged = cur.until === cooldown.until && cur.strikes === cooldown.strikes;
    if (store.get("lease")?.owner === owner && !gh.halted() && unchanged) store.put("cooldown", { until: 0, strikes: 0 });
    return finish(plan, env, { full, reads });
  } catch (err) {
    gh.close(err); // whatever failed, this tick sends nothing more
    await gh.settle(); // a rate limit still in flight is recorded before the tick ends
    if (err instanceof CoolingDown) return finish(skipAll(t, due, err.message), env, { reads });
    throw err;
  } finally {
    // Released only by its holder: a tick that outlived its lease never clears its successor's.
    if (store.get("lease")?.owner === owner) store.put("lease", null);
  }
}

/** The one Durable Object every tick runs in (named "refresh"). */
export class DispatchGate {
  constructor(state, env) {
    this.env = env;
    this.store = sqlStore(state.storage.sql);
  }

  async fetch(request) {
    const { now } = await request.json();
    try {
      return Response.json(await tick(new Date(now), this.env, this.store, Date.now));
    } catch (err) {
      return Response.json({ error: String(err.message || err) }, { status: 500 });
    }
  }
}

export default {
  async scheduled(controller, env, ctx) {
    const gate = env.GATE.get(env.GATE.idFromName("refresh"));
    ctx.waitUntil((async () => {
      const res = await gate.fetch("https://dispatch-gate.internal/tick", {
        method: "POST", body: JSON.stringify({ now: controller.scheduledTime }),
      });
      if (!res.ok) throw new Error((await res.json()).error);
    })());
  },
};

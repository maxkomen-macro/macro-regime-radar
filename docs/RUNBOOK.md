# Macro Regime Radar — operations runbook (React/FastAPI build)

Written 2026-09-06 for the owner, before launch, and amended since. The site is
now live (static bundle on Vercel, API on Render: `docs/redesign/DEPLOY.md`).
Commands assume the repo root.

## 1. What runs where

| Layer | What | Cadence | Where it lives |
|---|---|---|---|
| Data pipeline | FRED series, regimes, signals, market bars, analytics, news | `Refresh Data` workflow: full at 11:17 and 00:23 UTC (Tue–Sat), news-only hourly at :41; `Intraday Market Refresh` every 5 min at :02/:07/… during the US session | GitHub Actions → `data-latest` Release (`macro_radar.db`, `snapshot-latest.json`) |
| API | FastAPI `api/` (read-only SQLite, provider layer, EODHD relay, assistant) | always-on or sleeping host | one instance only (the relay holds one EODHD socket per feed) |
| Frontend | Vite bundle in `web/dist` + `public/snapshot/latest.json` | static | any static host, or served by the API same-origin |
| Memos | daily / weekly HTML + email | one per NYSE session / ISO week, from the first validated full refresh that covered it (section 4) | `Daily Memo Email`, `Weekly Memo Email` (woken by Refresh Data) |

## 2. Daily checks (two minutes)

```bash
curl -s https://<api-host>/health/ready
curl -s https://<api-host>/api/freshness | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["overall"]); [print(r["feed"], r["verdict"], "-", r["reason"]) for r in d["sla"]]'
curl -s https://<api-host>/api/stream/debug | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["feeds"], d["degraded"], d["degraded_reasons"])'
curl -s https://<api-host>/api/providers/status | python3 -c 'import json,sys; d=json.load(sys.stdin); print({k:(v["available"],v["status"]) for k,v in d["entitlements"].items()})'
```

What the words mean (`api/freshness.py`, mirrored in the shell):

- **current** — inside the feed's own cycle (market close by 06:00 UTC next day; intraday within 20 min in session; news within 90 min on weekday business hours, 6 h otherwise; FRED daily within 2 business days; monthly prints by their release date; regime = latest complete common feature month).
- **delayed** — one cycle late, still usable; the reason says which.
- **stale** — older than that; the refresh workflow fails validation rather than publish it (unless a dispatch documents `allow_stale_reason`).
- The `regime.blockers` list names exactly which monthly input holds the regime month back and whether that is the publication calendar (nothing newer exists yet) or a print that is public but not stored (run a full refresh).

Observed on 2026-09-05 (Saturday, Labor Day weekend): regime month July 2026 is correct — August INDPRO (due ~Sep 16) and August CPI (due ~Sep 11) are not yet published; August UNRATE (published Sep 4) is stored. FRED daily yields in the snapshot ended 2026-09-01, three business days behind: a pipeline lag to watch on the next full refresh, not a code defect in this build.

## 3. Refreshing data

- **Scheduled:** nothing to do. The mode is resolved by `scripts/workflow_mode.py`; an unrecognised cron can only become `verify-only`.
- **Manual:** Actions → Refresh Data → Run workflow → choose `full`, `news-only`, `market-only` or `verify-only`. Fill `allow_stale_reason` only when publishing an outside-SLA snapshot on purpose (the reason is printed in the step summary).
- **Every run** downloads the current asset (four attempts, `scripts/gh_retry.sh`; a run that still cannot read it stops before building anything, so a brand-new `data-latest` release must be seeded by hand), keeps it as `data/previous.db`, refreshes, then runs `scripts/validate_db.py` (integrity_check, required tables, row counts and max dates, no max-date regression, no core-table row loss over a fifth, mode-scoped SLA verdicts, source labels). The step summary shows the mode, previous → new maxima per table, SLA verdicts, blockers, warnings and failures.
- **Upload happens only when** the verdict is `pass` **and** something changed for that mode. Otherwise the previous asset — the last-known-good — stays. A failed validation fails the run loudly.
- **Full runs additionally** build `snapshot-latest.json` (the public static snapshot), upload it beside the DB, and publish a `validated-db` run artifact (3-day retention) and a `validated-meta-<attempt>` artifact (45 days, coverage metadata only) that the memo queue reads.
- **Local copy:** `make sync-data` (needs `gh auth login` with read access). It validates the download against the current file and swaps atomically; a failed validation leaves the local file untouched.

## 4. Memos

Since CS-2 the memos run from a durable queue in git: one daily memo per completed NYSE session and one weekly memo per ISO week, each built from the **first validated full refresh that covered it**. For a week that is the first validated full refresh whose refresh job started in that ISO week, any day Monday through Sunday UTC (until 2026-12-01 it had to start on the Monday, and a failed or late Monday run left the week without a source). That is at most once for automation, not exactly-once email delivery. A key that fails, becomes `ambiguous` or is `blocked` fails its run; a key that is `skipped` (its source expired, or no refresh covered it in time) does not, and shows only in the run summary and the ledger. A week the queue itself skipped because no refresh had covered it by its hold deadline (Monday+2 06:00 UTC; ledger `skip_reason` `hold-deadline`) is reopened and queued like any other key if a validated source for it arrives while that source is unexpired, provided nothing was ever claimed or resent for it; a daily skip is never reopened.

- **Records.** `docs/memo/sources.json` says which validated refresh attempt first covered each session or week (written only by Refresh Data's "Record memo sources" step). `docs/memo/ledger-daily.json` and `ledger-weekly.json` hold each key's state: `attempt`, `sending`, `sent`, `not_sent`, `ambiguous`, `failed`, `skipped` or `blocked`. A `skipped` entry says why in `skip_reason`: `hold-deadline`, `source-expired` or `abandoned` (written by the queue) or `owner`; the `note` is for people and decides nothing. `sources.json` is format 2 (`"version": 2`): the same layout as format 1, numbered so that memo code older than PR 81 refuses to run. Every write is a compare-and-swap (`scripts/publish_artifacts.sh --expect`): if a reviewed PR changed the file during a run, the run stops and the next one re-reads it. Nothing before `QUEUE_START` in `scripts/memo_queue.py` is ever queued; before that date only manual runs produce memos.
- **Wake-ups.** Every validated full main refresh wakes both memo workflows (`-f wake=<run id>`); a memo run that sends one key and finds more chains the next run. A lost wake-up is recovered by the next refresh: the queue drains from the records, not from the wake-up.
- **Where to look.** The memo run's summary names the key, its source run and attempt, the pinned session and the database hash. Each send uploads `memo-outcome-<kind>-<key>-<run>-<attempt>` (30 days) with what SMTP answered. Refused recipients appear by their position in `MEMO_RECIPIENTS`, and addresses in server replies are replaced by `<address>`, because run logs and artifacts can be public.
- **A run fails on purpose** when a key becomes `ambiguous`, `failed` or `blocked`, so it shows in Actions. None of them is retried automatically.

Owner actions (each is a deliberate step; none is needed in normal operation):

1. **Resend a key** (any terminal state, when its `sources.json` record is a `source`; a `blocked` key has none): first open that key's `memo-outcome-…` artifact (or the run's "Send memo email" log) and the inbox. If SMTP may have accepted it (`ambiguous`), check the recipients before resending: automation never resends after possible acceptance. Then run the memo workflow manually with `resend_key` = the session (`YYYY-MM-DD`) or week (`GGGG-Www`). It works only while the source run's `validated-db` artifact exists (3 days); the ledger keeps the key's state and appends an `overrides` entry. A key listed in `ABANDONED` (`scripts/memo_queue.py`; today 2026-W48 and 2026-W49) cannot be resent at all.
2. **Abandon a key** that holds the queue: open a PR that sets its ledger entry to `skipped` (with a `note` and `"skip_reason": "owner"`; never write `hold-deadline` by hand) or its `sources.json` record to `blocked` (with a `reason`). The next run moves past it. Never edit these files on `main` directly. To forbid a key for good, owner resend included, also add it to `ABANDONED` in `scripts/memo_queue.py` in the same PR.
3. **A missing or unreadable ledger or registry** stops every memo run rather than being treated as empty. Restore the file from git history (`git log -- docs/memo/<file>`) through a reviewed PR.
4. **Do not re-run a pre-CS-2 Refresh Data run.** It records no coverage metadata, so a re-run attempt that validates blocks the sessions it might have covered instead of feeding them. A re-run more than 31 days after the run was created is recorded as `ineligible=late-rerun` and never becomes a source.
5. **Runs on older code stop by themselves.** A re-run reuses its run's original checkout, and a dispatch on an older ref runs older code. Memo code older than PR 81 cannot read format 2 of `sources.json` (or the weekly ledger's `skip_reason`), so such a memo run fails at its plan, publish or finalize step before any email, and such a refresh run fails at "Record memo sources" without recording anything. Only an execution already past its finalize step when the change reached `main` could still send (the owner accepted that window, 2026-12-02). A weekly entry with the hold note but no `skip_reason` (written by older code, or by hand) is never reopened automatically: while its source is still usable the memo run fails with a line saying so; resend it, or set its `skip_reason` by PR.
6. **A manual run with no inputs** works as before: the current Release asset, the page commit and the email, never recorded in the ledger. It can duplicate a queued memo.

The memo commits go through `scripts/publish_artifacts.sh`, which builds each commit in a fresh worktree of the current `main` with only the memo files staged; stash/rebase and the old `git reset --soft origin/main` loop are gone. Hourly news runs never wake the memo workflows.

## 5. Rolling back data

The Release asset is overwritten only after validation, so the usual rollback is "do nothing — the bad snapshot never uploaded". If a bad snapshot did get through (a documented `allow_stale_reason`, or a defect):

Run it only while no Refresh Data or Intraday Refresh run is in progress or queued: the workflows serialize their own publishes (the `data-write` group), and a hand publish is outside that group. Run it from a checkout of this repository, as one script, so any failed command stops it.

```bash
gh run list --workflow "Refresh Data" --limit 10    # pick the last good run's id
RUN_ID=<run-id> bash -euo pipefail <<'ROLLBACK'
# The repository whose data-latest release the workflows write: the DATA_RELEASE_REPO Actions
# variable if it is set (the private storage cutover), else this repository. The variables list
# fails on any error (no access, no permission, network) and stops the script; only a list that
# succeeds without the variable means it is unset.
REPO=$(gh api "repos/maxkomen-macro/macro-regime-radar/actions/variables?per_page=30" --jq \
  'if .total_count > 30 then error("more than 30 variables: read DATA_RELEASE_REPO in the repository settings")
   else ([.variables[] | select(.name == "DATA_RELEASE_REPO") | .value] | first // "") end')
REPO=${REPO:-maxkomen-macro/macro-regime-radar}
echo "data release repository: $REPO"
# the previous validated DB, from that run's artifact
gh run download "$RUN_ID" --name validated-db --dir /tmp/validated
python scripts/validate_db.py /tmp/validated/macro_radar.db --mode verify-only --allow-stale "rollback"
# replace the asset the way the workflows do: upload under a temporary name, check its digest,
# then rename it into place, so the release is never left without a database (scripts/gh_retry.sh)
. scripts/gh_retry.sh
gh_upload_retry gh release upload data-latest /tmp/validated/macro_radar.db --clobber --repo "$REPO"
ROLLBACK
```

If a publish stopped between its two renames (a cancelled run, a lost runner), the release lists `macro_radar.replaced-<run>-<attempt>-<pid>-<n>.db` and no `macro_radar.db`, and the next refresh's fetch step stops with "Could not read data-latest". The helper never deletes its own copies, so the previous database (`*.replaced-*`) and the checked new one (`*.upload-*`, from the same run) are both there. With `REPO` set as above and no data workflow running:

1. List the copies: `gh api "repos/$REPO/releases/tags/data-latest" --jq '.assets[] | "\(.id) \(.name) \(.state) \(.digest) \(.updated_at)"'`.
2. Pick a candidate: that run's `*.upload-*` copy (the run validated the file before uploading it), else its `*.replaced-*` copy (the database that was serving). It must be `uploaded`.
3. Check it: download it by id and compare its hash with the digest the listing shows (the bytes are whole), then validate it:

   ```bash
   gh api -H "Accept: application/octet-stream" "repos/$REPO/releases/assets/<id>" > /tmp/candidate.db
   shasum -a 256 /tmp/candidate.db        # equals the listed digest after "sha256:"
   python scripts/validate_db.py /tmp/candidate.db --mode verify-only --allow-stale "recovery"
   ```

   A full Refresh Data run that got as far as "Record the validated run for downstream memos" also recorded the hash of the database it validated: `db_sha256=` in its `validated-meta-<attempt>` artifact (`gh run download <run> --name validated-meta-<attempt>`), which the new copy's digest should equal. An intraday run, or a full run stopped before that step, records none; then the validation above is the check.
4. Rename it: `gh api -X PATCH "repos/$REPO/releases/assets/<id>" -f name=macro_radar.db`.

The same applies to `snapshot-latest.json`, `validation.json` and `refresh-status.json`, though those are filled again by their next publish without help. Leftover `*.upload-*` and `*.replaced-*` assets beside a present name are harmless (no reader asks for those names). A release holds at most 1,000 assets, so each successful publish deletes, by id, the leftovers of its own asset that nothing has changed for two hours (at most 20 a publish), never the copies it made or moved itself; a failed publish deletes nothing.

The API swaps it in at its next bootstrap check (`BOOTSTRAP_DB_REFRESH_MIN`) or restart: the upload gives the asset a new id, and a new asset identity is what makes the API download (fix/prelaunch-1). It builds the new generation in the background and switches every screen to it at once; no restart is needed for consistency.

## 6. API host

Environment (host secret store only; never in git, never in the image):

| Var | Purpose |
|---|---|
| `GH_DB_TOKEN` | read-only Contents PAT; `api/bootstrap.py` checks the `data-latest` asset at start and every `BOOTSTRAP_DB_REFRESH_MIN` minutes and downloads only when the asset's identity (id, updated_at, size, digest, recorded in `data/macro_radar.db.asset.json`) has changed, validating the download (header, quick_check, regime rows) before an atomic swap |
| `BOOTSTRAP_DB_REFRESH_MIN` | periodic identity check (production: `10`). Safe to arm since fix/prelaunch-1: an unchanged asset is no download, no swap and no rebuild; a changed one is rebuilt in the background and published whole |
| `BOOTSTRAP_DB_MAX_AGE_MIN` | legacy: still reported in `/api/freshness`, decides nothing (the asset identity does) |
| `PREFETCH_MARKET` | `1` (default) keeps the strip's and the default watchlist's 5D candles warm when `EODHD_API_TOKEN` is set; `0` turns it off |
| `GC_FREEZE` | `1` (default) freezes the server's heap after its first build, so a full garbage collection walks only newer objects (it walked ~180k, ~30 ms and more on a busy host, and held the GIL); `0` turns it off |
| `EODHD_API_TOKEN` | provider layer + live relay. **Owner action: add it on the host.** GitHub Actions does not need it (no workflow step calls EODHD) |
| `EODHD_PROBE_ON_START` | `1` (default) runs one bounded entitlement probe per API family at startup |
| `DEPLOY_PUBLIC` | `1` on any deploy that serves the internet (launch-1). It closes the diagnostics without an ops key, turns off `/docs`, defaults the assistant to `off` and stops the relay socket from accepting localhost origins. `CORS_ORIGINS` implies it |
| `CORS_ORIGINS` | the frontend origin(s) for a split deploy, and the relay socket's Origin allowlist; setting it implies `DEPLOY_PUBLIC` |
| `ASSISTANT_ACCESS` | `off` (default on a public deploy) · `key` (requires `X-Assistant-Key` = `ASSISTANT_ACCESS_KEY`) · `open` (the launch deploy: open to the public under `ASSISTANT_DAILY_CAP_USD`). Set it explicitly |
| `ANTHROPIC_API_KEY` | assistant model; unused when the assistant is off. Use a key from its own Console workspace with a monthly spend limit (DEPLOY.md §3c) |
| `ASSISTANT_DAILY_CAP_USD` | the assistant's spend ceiling per UTC day (default `1.0`; anything not a finite number falls back to it, `0` or less rests the analyst) |
| `ASSISTANT_LEDGER_PATH` | the spend ledger (default `data/assistant_spend.db`). Put it on a persistent disk (`/var/data/assistant_spend.db`): on ephemeral storage a restart starts a fresh ledger and the day can spend its cap again |
| `ASSISTANT_MAX_CONCURRENCY` | answers in flight before a 429 (default 4) |
| `FINNHUB_API_KEY` | company fundamentals for the single-name panel (free tier, US listings, 60 requests a minute; the API keeps itself under 60) |
| `RATE_LIMIT_PER_CLIENT_PER_MIN` / `RATE_LIMIT_PER_CLIENT_BURST` | defaults 600 / 120 (a screen load is ~25 requests); the assistant has its own 10/min per client |
| `RATE_LIMIT_GLOBAL_PER_MIN` / `RATE_LIMIT_GLOBAL_BURST` | defaults 4000 / 600 |
| `DB_MAX_CONCURRENCY` | stored-data reads in flight (default 24); beyond it the API answers 429 instead of queueing the worker pool |
| `WS_MAX_PER_CLIENT` / `WS_MAX_TOTAL` | relay sockets per client id / in total (defaults 20 / 200 — a NAT address counts as one client unless `TRUSTED_PROXY_HOPS` is set); refused sockets close before accept |
| `CLIENT_IP_HEADER` | a single-value header the host's edge sets on every request, read as the visitor's address and preferred over `X-Forwarded-For`: `cf-connecting-ip` on Render (fronted by Cloudflare), `fly-client-ip` on Fly. Only a header the edge overwrites, or a visitor could choose its own key |
| `TRUSTED_PROXY_HOPS` | how many entries from the right of `X-Forwarded-For` the visitor's address sits, the fallback when `CLIENT_IP_HEADER` is absent: `2` on Render (the chain is `visitor, Cloudflare edge`), `1` on Fly; never the spoofable left. `0` (default) keys limits on the socket peer. `TRUST_X_FORWARDED_FOR=1` is an alias for one hop. Check with `GET /api/ops/whoami` and the `X-Ops-Key` header: `client_id` must be your own address |
| `OPS_ACCESS_KEY` | when set, `/api/providers/status` and `/api/stream/debug` require the `X-Ops-Key` header; on a public deploy with no key they answer 503 |
| `CSP_CONNECT_SRC` | extra `connect-src` origins for the served shell (split API/WS host) |
| `PROVIDER_MAX_CONCURRENCY` | upstream provider calls in flight (default 8) |

Health: `/health/live` (event loop only — it keeps answering even if the worker pool is wedged, so point the host's liveness/health probe at **`/health/ready`**, which touches the database), `/health/ready` (DB opens, regime rows present, and the background worker's first pass complete: 503 `warming` until then, about 4 s after start on a laptop; its body carries the worker's generation and build time), `/api/freshness`, `/api/stream/debug`, `/api/providers/status` (both diagnostics gated by `OPS_ACCESS_KEY` when set).

Derived results (fix/prelaunch-1): a background worker (`api/worker.py`) builds every database-derived result (credit, recession model, Regime Lab, LBO defaults, allocation) into a generation, an in-memory copy of the database plus those results. When the database file changes (bootstrap swap, `make sync-data`, a file copied into place) it builds the next generation in the background and switches reads and results together when it is complete; until then the previous generation answers, and each request reads one generation from start to finish. Handlers never compute; a request arriving before the first pass waits up to 5 s, then gets 503 with `Retry-After`. If an item the served generation answers well fails on the new file, the new generation is held back and the previous one keeps serving everything (`/health/ready` shows `worker.held` and `worker.last_error`); the worker retries after 30 s and 60 s, and after three failed builds in a row publishes with that item answering as an error. A failure the served generation already has is no reason to wait: that file publishes at once. A file that cannot be read at all leaves the previous generation serving and is retried with a backoff. Allocation builds in a child process, from the price histories the full refresh stores in `asset_prices`; the API never calls Yahoo.

Assistant spend (launch-1): the ledger (`ASSISTANT_LEDGER_PATH`, the `ai_spend_ledger` schema, append-only) holds every model call at its worst case before the call is made, then records the real cost and releases the hold. A visitor who hangs up leaves the hold charged; a request Anthropic refused before streaming is released. The day's sum decides the chip: `GET /api/assistant/status` answers `resting` once the day cannot pay for another first call, or when the ledger cannot be written (`ledger: read-only` or `unwritable`). To see the day: `sqlite3 "$ASSISTANT_LEDGER_PATH" "SELECT status, ROUND(SUM(cost_usd), 4) FROM ai_spend_ledger WHERE ts LIKE date('now') || '%' GROUP BY status"`. Deleting the file resets the day, so do not.

Database connections (2026-09-06): one read-only SQLite connection per worker thread, reused across requests, reading the published generation. The Docker image runs uvicorn with `--limit-concurrency 64`.

Logs: `api/logsafe.py` holds httpx at WARNING and redacts `api_token=`/Bearer values on every handler — read the startup block after each deploy (dist mounted, DB mtime, token presence yes/no, CORS, entitlement probe verdicts).

## 7. Incidents

| Symptom | Read | Do |
|---|---|---|
| `/api/stream/debug` feed `auth_failed` | EODHD rejected the token | rotate `EODHD_API_TOKEN` on the host; the relay retries every 5 min |
| `degraded_reasons` says a feed is silent during its session | upstream stall or network | wait one reconnect cycle (backoff ≤30 s); if persistent, restart the instance |
| Provider errors `kind=rate_limited` | EODHD or the app's own bucket (5 calls/s, burst 20) | nothing; they retry; sustained → check `/api/providers/status` counters |
| `kind=unauthorized` on candles/search | plan changed | probe with `curl /api/providers/status`. There is no Yahoo fallback on the API (fix/prelaunch-1): the visitor sees the typed error until the plan covers the family again |
| `/api/allocation` answers 503 `not_stored` | the database predates the stored price histories | dispatch Refresh Data → `full`; its "Store allocation price histories" step writes `asset_prices` |
| `/health/ready` stays `warming` | the worker's first pass has not completed | read `worker.state` and `worker.last_error` in the `/health/ready` body and the `mrr.worker` log lines |
| `/health/ready` shows `worker.held` | an item failed on the new database, so the previous generation keeps serving everything | read `worker.held.items` and the `mrr.worker` log; the worker retries twice, then publishes with that item answering as an error. Fix the cause and let the next refresh swap in a good file |
| Shell shows **Validated snapshot** | the API host is asleep or down | wait for wake-up (free hosts: ~1 min) or check the host; stored screens stay readable |
| Regime month did not advance after a print | run a `full` refresh; check `regime.blockers` | if a print is "published, not yet stored", the FRED fetch missed it — inspect the run log |
| Validation failed in Actions | step summary lists the failure | fix the cause and rerun; never `allow_stale_reason` a regression |
| A burst of 429s under normal use | `DB_MAX_CONCURRENCY` or the per-client burst is too low for the host's proxy layout | check `TRUSTED_PROXY_HOPS` first (all visitors sharing the proxy's IP look like one client), then raise the burst |

## 8. After the merge (fix/prelaunch-1)

The API computes allocation only from the `asset_prices` table, which the `full` refresh writes ("Store allocation price histories"). A database published before the merge does not have it, and on such a database `/api/allocation` answers 503 `not_stored` in plain words and never downloads. So:

1. Before merging, once the branch is pushed, dispatch Refresh Data → `full` on it (Actions → Run workflow → branch `fix/prelaunch-1`). The table is additive, so the code on `main` ignores it, and the published database already carries the histories when `main` deploys; the Streamlit app deploys `main` automatically and its allocation tab reads the same table. Or merge first and dispatch `full` at once; until it publishes, allocation says the histories are not stored yet.
2. Confirm the published database carries the table: the run's validation summary lists `asset_prices` with rows and a max date equal to the last completed session, and the `asset_prices` watermark names its providers.
3. Only then point the deployed API at the new database (deploy it, or let `BOOTSTRAP_DB_REFRESH_MIN` pick the new asset up).

No restart is needed after a refresh: the new database is rebuilt in the background and published to every screen at once.


## 9. Private SPY option-chain snapshots (Desk D3)

`python -m src.market_data.option_snapshots` runs as one step of every `full` refresh ("Collect private SPY option snapshot (Desk D3)"). It stores the raw EODHD end-of-day SPY chain as release assets in a separate **private** repository, never in this repository, the database or the `data-latest` release. It does nothing until the owner adds three Actions secrets and then switches it on (below):

| Secret | Value |
|---|---|
| `EODHD_OPTIONS_TOKEN` | the same EODHD token the API host uses, under this name only (`EODHD_API_TOKEN` in Actions would switch the stored price histories to EODHD) |
| `OPTION_SNAPSHOT_REPO` | `owner/name` of the private archive repository (created with a README, so a release has a commit to tag) |
| `OPTION_SNAPSHOT_GH_TOKEN` | a fine-grained personal access token: repository access *Only select repositories* → the archive alone; repository permission *Contents: Read and write* (Metadata: Read is added automatically); nothing else |

**On/off switch (off by default).** The step collects only when the Actions repository *variable* `OPTION_SNAPSHOT_ENABLED` (Settings → Secrets and variables → Actions → Variables) is `true`. Unset, empty or `false` prints `held detail=disabled`; any other value prints `held detail=disabled_invalid_setting`. Either way the run makes no EODHD call, no call to the archive and no write. Turning it on is the owner's separate decision, after D1's account and retention checks. Each run reads the switch when it starts, so changing it affects later runs only: it does not cancel a run already in progress. `--report` is read-only and works either way.

Each run prints one line: `held` (switched off, or a secret is missing), `already_stored` (no call, or one probe when the provider has not moved), `stored` / `stored_partial` (attempt number, expiries complete/listed, contracts, requests), or a failure state that also raises a workflow warning (`not_entitled`, `provider_error`, `session_unknown`, `storage_refused`, `storage_failed`, `attempts_exhausted`). At most 200 EODHD requests a run, no retries, and it stops on a 429 or a 402: the options quota (10,000 requests per rolling 24 h) is shared with the API's Options lens and Finder.

History is append-only: every attempt at a session is its own pair of assets (`SPY-options-<session>-aNN.jsonl.gz` and `.manifest.json`, in the monthly release `spy-options-YYYY-MM`), never deleted or replaced. The manifest carries the schema version, provider, quote session, retrieval start and end, per-expiry completeness and the data file's SHA-256. A session with a complete attempt is not collected again; one with only partial attempts is retried, at most four times.

`python -m src.market_data.option_snapshots --report` (with the two archive variables in the environment) prints the complete sessions, the partial-only ones, the attempts interrupted before their manifest, and the NYSE sessions with nothing stored, and makes no EODHD call. If the token expires, runs report `storage_failed` (HTTP 401) until a new one is set.

## 10. Refresh dispatcher (Cloudflare Worker, owner-run)

GitHub starts this repo's scheduled runs late or drops them (late Nov 2026: Refresh Data 2–3 of ~26 a day, Intraday 1–3 of ~108, full refreshes 8–13 h late). A run started through the API (`workflow_dispatch`) starts at once. `scheduler/` is a Cloudflare Worker on a five-minute cron that starts the same runs that way (timetable and rules in `scheduler/src/plan.mjs`, all UTC):

| Run | When | Copies cron |
|---|---|---|
| Refresh Data `full` | 11:15 daily; 00:20 Tue–Sat | `17 11 * * *`, `23 0 * * 2-6` |
| Refresh Data `news-only` | hourly at :40 | `41 * * * *` |
| Intraday Market Refresh | every 5 min, 13:00–21:55 Mon–Fri | `2-57/5 13-21 * * 1-5` |

- **One run per tick, none while a `data-write` run is waiting.** GitHub keeps one waiting run per concurrency group and a newer one cancels it, so the Worker never adds a run behind one it can see queued, or behind one it started that GitHub does not list yet (up to 10 minutes). It knows its own run by the id GitHub returns for the dispatch (`return_run_details`); when there is no id (a lost answer, a 5xx), it waits the full 10 minutes, since no other run can stand in for it. Each tick lists each data-write workflow's runs of the last hours once, every status in the same answer, so a run moving from waiting to running between two reads cannot be missed. A re-run keeps its run's first creation date, so the tick also reads the repository's active runs one status at a time, whatever their date (requested, queued, pending, waiting, queued, pending, then in progress), an order in which a run that changes state once during the reads is still seen: a re-run of an older Refresh Data run started from the Actions page holds the Worker like any other. GitHub has no atomic check-and-dispatch, so a run that joins the queue in the gap between that listing and the dispatch (a round trip or two, plus GitHub's listing delay; for example a late GitHub-scheduled full refresh) can still be replaced. GitHub's own intraday and news crons, while they stay on, can replace a queued full the same way. **If the run replaced is a scheduled full refresh, that slot loses its earnings calls**: only a scheduled first attempt makes them (`actions_gate`), so the Worker's own full refresh refreshes the data but not the earnings cache, which waits for the next scheduled full. The race itself was accepted on 2026-12-02; closing it, or keeping a displaced slot's earnings calls, needs a change outside the Worker.
- **A slot's full refresh is done only on evidence**: a Refresh Data run on `main`, dispatched or scheduled, created in the slot's window (11:15–12:10, 00:20–01:15), that finished with success and whose "Install dependencies (full)" step ran. A run that may still be the full refresh (waiting or running, and not shown to be another mode) holds the slot while it lasts. A failed or cancelled run, a run in another mode, and a run that failed before its mode was known do not count, so the Worker starts the full refresh again, at most three times a slot (a failure that repeats would only fail again). A re-run is judged by its latest attempt, so a failed run re-run to success as a full refresh covers the slot. A dispatch GitHub refused (a 4xx answer, a rate limit included) is not counted as a start; one answered with a 5xx, or whose answer was lost, is, since the run may exist. While the full refresh is due, that hour's :40 news run is skipped, not run later. To stop a retry inside the window, remove the Worker's trigger (below).
- **News and intraday also wait while a Refresh Data run is in progress**, so they never start beside a full refresh that runs past its slot (they would only queue behind it). A full slot does not wait: its run queues in the group, and nothing else is started while it waits.
- **The GitHub crons stay on** for the first week beside the Worker. The two full-refresh crons stay after that: only a scheduled run makes the Options Finder's earnings calls (`actions_gate`, `src/events/earnings_cache.py`), and they are the backup if the Worker stops. So a slot can get two full refreshes, the Worker's on time and GitHub's scheduled one hours later; that second run is what makes the earnings calls. Memos are once per session, so it sends nothing twice. If GitHub's scheduled full arrives first, it covers the slot and the Worker starts none.
- **A full refresh you start by hand on `main`** inside a full slot's window counts as that slot's full refresh once it succeeds. A run on another branch never does (only `main`'s run publishes the playbook and wakes the memo queues).
- **State between ticks.** Every tick runs in one Durable Object (`DispatchGate`, SQLite storage, on the Workers Free plan), which holds a lease (two invocations at once never both decide, a late-delivered one included: the lease is timed by the clock, not the event's scheduled time; a tick checks and renews it right before its dispatch, so one whose reads outlasted it starts nothing, and only its holder releases it), every tick that dispatched in the last day (a replayed event starts nothing), the last dispatch and its run id, how often this slot's full refresh was started, the mode of finished attempts (each attempt's jobs are read once), and GitHub's cooldown. A tick with nothing due makes no request; a market-hours tick makes nine reads (two workflow listings, seven by status), plus the dispatch.
- **Rate limits.** When GitHub answers 429, or 403 with `retry-after` or `x-ratelimit-remaining: 0`, the Worker records the wait as soon as that answer arrives (even when another request of the tick failed first; when several such answers arrive, the longest wait holds), stops the tick at once (requests still in flight are aborted, none is sent after) and makes no request until the time GitHub names, counted from its answer (every request, the dispatch included, checks the recorded wait first, so a tick that started before another was rate-limited sends nothing more) (at least a minute; without one, one minute doubling to an hour).

**Setup (owner, once).** Needs Node 22 and a free Cloudflare account; no card.

1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token. Repository access: only this repository. Permissions → Repository → **Actions: Read and write** (nothing else). Set an expiry and a reminder to rotate it.
2. From a checkout of `main`, in `scheduler/`: `npx wrangler@4 login`, then `npx wrangler@4 deploy`, then `npx wrangler@4 secret put GITHUB_TOKEN` and paste the token. The first deploy also creates the Durable Object (the `[[migrations]]` entry in `wrangler.toml`); nothing to set up by hand. Ticks before the secret exists log "the GITHUB_TOKEN secret is not set" and start nothing.
3. Check: `npx wrangler@4 tail` prints one JSON line per tick (`dispatch`, `skipped`); the Actions tab shows new runs with event `workflow_dispatch` within five minutes.

**Stop or roll back.** Cloudflare dashboard → Workers → `refresh-dispatcher` → Settings → Triggers → remove the cron (or `npx wrangler@4 delete`). The GitHub crons are unchanged. To watch decisions without starting runs, set `DRY_RUN = "true"` in `scheduler/wrangler.toml` and deploy again. **Rotate the token** with `npx wrangler@4 secret put GITHUB_TOKEN` again, then delete the old token on GitHub.

**If it fails.** A tick that cannot read GitHub's run list, or whose dispatch is refused (a 4xx), starts nothing and logs the HTTP status (Cloudflare keeps three days of logs, and sends no alert). A dispatch answered with a 5xx, or whose answer is lost, may have started a run, so it counts as started and the next ticks wait 10 minutes. A 401 or 403 on every tick means the token expired or lacks Actions write.

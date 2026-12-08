# Plan: protection-cost card on Desk › Technicals

Status: **revision 4, proposed, awaiting the owner's approval** (2026-12-08). Nothing here is built. Method name: `pc-v1`.

History:
- Revision 1 (`837a1aa`), revision 2 (`e428635b`) and revision 3 (`0207c8c5`) each drew REQUEST CHANGES from the outside review. Revision 3's re-check raised findings 27–36 and left some earlier ones partly open.
- On 2026-12-07 the owner set v1's scope (OWNER DECISION 4): today's readings only.

This revision answers every open finding. The table at the end maps each finding to its section and to the test or acceptance item that proves it.

## Summary

**Why the card is empty.** No SPY option data has ever been collected. The daily collector exists on `main`, but its switch, `OPTION_SNAPSHOT_ENABLED`, is off; the 2026-12-06 full refresh logged `held ... detail=disabled`. The API answers the card's `vol` block with "needs stored SPY option snapshots and a versioned skew method", and the page prints that reason.

**What v1 shows**, for **today's reading only** (the newest session whose chain is due, defined under States):
- 1-month skew (25-delta put minus call)
- ATM implied vol at 1, 3 and 6 months
- 1-month ATM implied vol against 21-session realized vol
- one real protective put with its closing bid and ask

Every number traces to that session's stored chain and stored inputs. When today's reading is not available, the card says why and gives the date of the last stored reading, but shows no older numbers. Older readings stay stored for a later version.

**How it works:**
1. **Collect.** Turn the existing collector on, so one full SPY chain a session lands in the private archive. The collector gains a result file and records its classification clock.
2. **Capture inputs.** Every full refresh captures, per collected session, an immutable snapshot of that session's inputs and its realized vol. This starts as soon as PR 1 merges, before any threshold is frozen.
3. **Calibrate, then freeze.** Once 10 or more sessions have captured inputs, the owner runs a read-only calibration report from those pinned inputs. A small freeze PR sets the method's thresholds.
4. **Derive.** From then on, the refresh computes `pc-v1` results for every captured session.
5. **Serve.** A worker item reads the tables and fills the `/technicals` `vol` block and `GET /vol`.

**Effort:** about 10 to 12 working days of build in three PRs:
1. data and capture
2. freeze
3. serving

There are also at least 10 sessions (about two weeks) of capture between PR 1's merge and the freeze. PR 87 has merged, so nothing waits on it.

## What exists today

| Piece | Where | State on 2026-12-08 |
| --- | --- | --- |
| Live card layout | `web/src/screens/desk/technicals/TechnicalsPage.tsx` `VolCard` | Built. Reads `skew_25d_1m_pts`, `skew_pct_2y`, `skew_trend`, `atm_iv_1m`, `realized_20d`, `term.1m/3m/6m`, `source`, `history_from`. Prints the served reason today. |
| Response shape | `docs/desk/DESK_FRAME3_SPEC.md` §12.13 and the `vol` row of §12.7; client schema `web/src/screens/desk/data/schema.ts` (`skew_trend: "s"`, `history_from: "s"`, `realized_20d: "n"`) and its types | Deferred in §12.13 |
| Awaiting reason | `api/desk_envelope.py` `VOL_REASON` | Served for `/technicals` `vol` and `GET /vol` |
| Daily chain collector | `src/market_data/option_snapshots.py`; step "Collect private SPY option snapshot (Desk D3)" in `refresh-data.yml`, full mode | Merged dormant. Writes each SPY contract's EODHD attributes as sorted gzip JSON lines (`encode`) with a manifest: `session`, `retrieval_started_at`, `retrieval_finished_at`, completeness, SHA-256. Ends each run with one `Result` (`state`, one `session` field, `detail`), prints one line, exits 0. Its `already_stored` path can return before any provider call. Its `Store` cannot read a chain back. Switch off. |
| Full refresh schedule | `refresh-data.yml` crons | 11:17 UTC daily (before the US open) and 00:23 UTC Tue–Sat (after the close), plus the outside dispatcher |
| Provider row decoder | `api/providers/market.finder_row(row, now)` | Dates each quote side with `eod_session(stamp, now)`, which refuses a stamp later than `now`: the result depends on `now` |
| Option library | `src/desk/options_finder.py`, `src/desk/options_math.py` | The Finder's accepted Tier 1 code. Imported, never copied or changed. `calibrate_all` keeps the first qualifying leg per side and strike from the ordered quotes it receives. `normalize_dividends` de-duplicates on (ex-date, amount, period). |
| Dividend adapter | `api/desk_options._dividends` | EODHD rows to `{ex_date, cum_session, amount, period, declared_on}` |
| Realized volatility | `src/analytics/technicals.realized_vol` | 100 × √252 × sample s.d. (ddof 1) of 21 log returns from 22 contiguous closes |
| SPY daily closes | `asset_prices` (`symbol='SPY'`), "Store allocation price histories" step | Dividend-adjusted, refetched whole every full run, with `provider` |
| Workflow pins | `tests/test_option_snapshots.py` | Asserts the collector step's exact command (`python -m src.market_data.option_snapshots`) and that the three secrets appear only in that step |

v1 adds no marketplace requests. Each full run makes two ordinary EODHD requests through `EodhdClient`: `/eod/SPY.US` for raw closes, and `/div/SPY.US` from two years back. The options token is read only through `option_snapshots.options_token()`.

## Collection and the collector's record (findings 21, 30, 34)

The collector gains two things, both additive. Its existing tests stay and are extended.

1. **Classification clock.** `run()` already takes one `now` for naming the session. The manifest gains `classified_at`, that `now`.
   - The derive step passes the manifest's `classified_at` to `finder_row` on every derive and replay, never the derive's own clock. A replay of the same bytes at any time therefore accepts the same contracts.
   - Archives written before this field exist fall back to `retrieval_finished_at`, which is recorded as such.
2. **`--result-file PATH`.** It writes one JSON object atomically (temporary file, then rename), with:
   - `run_id` and `attempt` (`GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`)
   - `expected_session` (`last_completed_session(now)`)
   - `observed_session`, null when no provider observation was made (`held`, and the `already_stored` fast path)
   - `state`, `detail`, `requests`, `complete`, `classified_at`

   No prices, names or secrets. The collector still exits 0.

## Capture: inputs and status before any threshold (findings 22, 27)

`python -m src.market_data.option_vol` runs in every full refresh, after the collector and after "Store allocation price histories". It works in three independent stages, each choosing its own queue, newest first, at most 10 sessions per stage per run.

### Stage A: capture inputs (always, before and after freeze)

For each complete archived session without a row in `option_vol_inputs`, the stage writes one immutable row. It holds:
- the asset name and SHA-256 (checked by `Store.read` before use)
- the manifest's `classified_at`
- **spot:** EODHD raw `close` for the session, with provider and fetch time
- **curve:** the stored DGS3MO, DGS2 and DGS5 observations on or before the session, with their dates
- **dividends:** a reference to the dividend observation chosen below, and its status
- the capture run

The rules for each input:
- **Spot not served yet:** nothing is written, and the next run retries. After 10 sessions the session gets a final row with status `spot_unavailable`.
- **Curve:** if any tenor's observation is more than 7 calendar days before the session (`CURVE_STALE_DAYS`, enforced here because `build_curve` only warns), the stage retries. After 10 sessions the status is `curve_stale`.
- **Dividends:** see the next section. No pre-close observation within 7 days gives the status `no_preclose_dividends`.

### Stage B: realized vol (always)

Covered in its own section below.

### Stage C: pc-v1 results (only once `PC_V1` is frozen)

For each session with an inputs row and no `pc-v1` daily row, the method runs from the **stored inputs only** and the archived chain. All of the session's result rows are written in one transaction.

Before the freeze, stage C writes nothing and logs `held: pc-v1 not frozen`. Stages A and B, the status events and the calibration report all run before the freeze, so calibration and acceptance read pinned, contemporaneous inputs.

Sessions collected before PR 1 merges get their inputs captured late. Their dividend status is `no_preclose_dividends`, so they never produce a card reading. They still serve calibration's quote-only statistics. Card readings start with sessions collected after PR 1 merges.

### Status events (findings 21, 34)

`option_vol_events` is append-only, and each event is committed on its own, so a crash keeps everything written before it. Each event holds:
- `run_id`, `seq`, `at`
- `kind`
- `session` (nullable)
- `stage`
- `outcome`
- `detail`

The kinds:
- `collector_result`: from the result file. `no_result` when the file is missing or unreadable, which means a timeout or crash.
- `derive_start`: the derive clock, and whether the method is frozen.
- `session_outcome`: one per stage per session touched (`captured`, `retry` with reason, `final` with reason, `derived`, `error`).
- `derive_end`.

A run with `derive_start` and no `derive_end` reads as **interrupted**. The collector's clock (`classified_at`) and the derive's clock are separate fields, never one. No row is ever updated.

## Dividends (findings 02, 16, 28, 29)

**Observations.** Every full run fetches `/div/SPY.US` (two years back) and records an observation in `spy_dividend_obs`: `obs_id`, `fetched_at`, the SHA-256 of the canonical rows, and its run. The rows themselves go into `spy_dividend_rows`, stored once per distinct content hash.

**The observation for session t** is the latest one fetched **before t's close**: the close comes from `api.calendar.session_bounds`, early closes included, and the observation must be at most 7 calendar days old. The 11:17 UTC refresh fetches before every session's close. So the amounts used were provably on record before the close. An amendment published after the close, even one fetched on the same night, is never used for t. If no such observation exists, the dividend status is `no_preclose_dividends` and the session's forward-dependent results are final nulls with that reason.

**Admission within that one observation:**
- a row with a declaration date on or before t (it was on record before t's close)
- a row without a declaration date only once its ex-date is on or before t

**Distribution identity.** Only one observation is used per session, so no versions are compared across fetches; the provider's current list at that moment is the record. Within the admitted rows, the identity is (ex-date, payment date, period), with a missing payment date kept as null. Two cases are recorded as `dividend_identity_ambiguous` and never guessed:
- two admitted rows share an identity
- two different identities share (ex-date, amount, period), which `normalize_dividends` would merge into one

Every expiry whose life spans that ex-date becomes a final null with that reason. Other expiries proceed. The unambiguous rows go through the Finder's adapter, `normalize_dividends` and `schedule()` unchanged. The rows used and the projections are stored per session.

## Realized vol (findings 20, 31, 32)

v1 shows 21-return realized vol only (22 closes). The 63- and 126-return figures are out of v1.

Stage B selects sessions that have an inputs row and no `option_vol_realized` row, independent of stage C. For each one, it reads SPY from `asset_prices` **once**, a single snapshot, and decides:

| Case | Outcome |
| --- | --- |
| The series ends before session t | **Delayed.** Nothing written; retried next run |
| t's close and the 21 prior XNYS sessions' closes all present | The 22 closes are copied into `option_vol_closes` with provider, and the realized value is computed by `realized_vol` over exactly those values. All of it goes into `option_vol_realized` in **one transaction**. |
| The series contains a session after t, but t's close or a close inside the window is missing | **Confirmed gap.** A final row, null value, reason "a close is missing on <date>" |

Closes from two snapshots are never mixed. A later restatement of `asset_prices` cannot change a stored value.

## Method pc-v1: the exact math

Calendar days count from the chain's session to expiry; τ = days / 365. Expiries under 7 days are never used. Values marked **[freeze]** are set by the freeze PR from the calibration report; the number given is the proposal.

**Step 1, screen quotes.**
1. `Store.read` (checksum).
2. JSON lines.
3. `finder_row(row, now=classified_at)`.
4. `quote_screen`: standard symbol, bid ≥ $0.01, ask ≥ bid, both sides dated to the session.
5. 10% relative spread and `_informative`.

Rejections are counted per reason.

**Step 2, forward per expiry (finding 17).**
- `calibrate_all` runs with the session's stored schedule and curve, and with the quotes in the archive's stored order.
- Each solved pair is re-solved with `pair_forward_gen` and `options_math.drive`, using the same strike and the same legs: the first call and put at that strike passing `single_bounds_ok`, `_spread_ok(PAIR_SPREAD)` and `_informative`.
- Two checks:
  - each re-solved sigma equals `calibrate_all`'s within 1e-12
  - the median of the re-solved forwards equals `calibrate_all`'s forward within 1e-12

  Otherwise the result is a final null, "pair re-solve mismatch".
- Each pair's strike, call and put contract IDs, mids, forward and sigma are stored.
- The forward is accepted only if the carry source is `market`, at least 2 pairs solved, and (max − min pair forward) ≤ **0.0005 × spot** [freeze].
- Otherwise it is a final null with its reason.

**Step 3, implied vol and delta.**
- OTM contracts only (puts K < F, calls K ≥ F).
- `iv_american`, or `iv_european` where the library proves early exercise cannot matter.
- Delta is the undiscounted forward Black-76 delta:

    d1 = (ln(F/K) + σ²τ/2) / (σ√τ),   Δcall = N(d1),   Δput = N(d1) − 1

**Step 4, points on each expiry (findings 14, 25, 35).**
- **25-delta put / call.** Order the surviving OTM puts (calls) by strike, then classify:
  1. **Hits first.** A contract whose delta is within 1e-9 of the target is a hit. Each hit counts once.
  2. **Straddles.** An adjacent pair counts as a straddle only if **both** endpoints are outside the 1e-9 band and their deltas lie on opposite sides of the target.
  3. **Exactly one** hit-or-straddle is required. Otherwise the point is a final null: "no 25-delta crossing", or "ambiguous 25-delta crossing (n)".
  4. A straddle's strikes may be at most **2% of F** apart [freeze]; vol is linear in delta between them.
- **ATM.** A strike equal to F within 1e-9 × F is used directly. Otherwise use the nearest surviving put below F and call at or above F, at most **1% of F** apart [freeze], linear in ln(K/F) at 0.
- No extrapolation.

**Step 5, constant maturity** at 30, 91 and 182 days.
- An expiry exactly on the tenor is used alone.
- Otherwise take the nearest expiry on each side within ±15 / ±30 / ±60 days [freeze], with w = σ²τ linear in τ:

    w* = w1 + (w2 − w1)(τ* − τ1)/(τ2 − τ1),   σ* = √(w*/τ*)

- If w2 < w1 − 1e-6, the result is a final null, "decreasing interpolated total variance". This is a data-quality stop on interpolated mids, not a claim of executable arbitrage.
- Every point stores its bracket expiries, contracts, strikes, deltas, vols and weights.

**Skew** = 25-delta put vol − 25-delta call vol, in vol points; positive when puts are richer.

**The protection put.**
- **Eligible:**
  - expiry 23–37 calendar days out
  - its expiry's forward accepted
  - |Δ| 0.20–0.30
  - passing the screen and the 10% spread
- **Choice:** the expiry nearest 30 days (tie: the later), then the delta nearest −0.25 (tie: the tighter relative spread, then the lower contract ID).
- It comes from the whole archived chain.
- **OWNER DECISION 3:** stored and shown:
  - contract, expiry and days, strike
  - delta and vol, labelled "calculated"
  - the closing bid and ask as quoted
  - the spread in dollars and as % of mid
  - the mid, and the mid as % of spot

## Cross-check against EODHD's own IV (findings 07, 19, 33)

EODHD's IV per contract arrives as `implied_vol` after `finder_row`; calibration confirms its unit. Each check covers **the contracts that support the field it governs**, and only contracts with an EODHD IV are compared.

| Check | Population | Minimum n [freeze] | Governs |
| --- | --- | --- | --- |
| Wings, 30 days | unique contributors of the 30-day 25-delta put and call points (up to 8) | 4 | `skew_25d_1m_pts`, `iv_25d_put_1m`, `iv_25d_call_1m` |
| ATM, 30 days | unique contributors of the 30-day ATM point (up to 4) | 2 | `atm_iv_1m` = `term.1m`, and the implied-vs-realized line |
| ATM, 91 days | the 91-day ATM point's contributors | 2 | `term.3m` |
| ATM, 182 days | the 182-day ATM point's contributors | 2 | `term.6m` |
| The put | that one contract | 1 | label only |

Order of decisions:
1. **Below the minimum:** "not cross-checked (n)", and the field is shown.
2. **Median absolute difference ≤ 3 vol points** [freeze]: passed.
3. **Above it:** flagged. Only the governed fields are withheld, with "our value and EODHD's differ by X points".

The put's quote fields always show. If its own IV differs by more than the threshold, its calculated delta and vol carry "differs from EODHD's by X points" and stay shown (decision 3). Each check's population, n, median and status are stored in `option_vol_check`.

## The card's numbers (v1)

Vols are annualized percentage points throughout the `vol` block. The existing `/technicals.realized_vol.value` stays a fraction, and the block says so in `units`.

| Card label | Field | Definition |
| --- | --- | --- |
| Puts vs calls · 1 month out | `skew_25d_1m_pts`, `iv_25d_put_1m`, `iv_25d_call_1m` | 30-day 25-delta put vol minus call vol |
| What protection costs | `protection` | The put, with its quote |
| What options expect vs what happened | `atm_iv_1m` vs `realized_21d` | "SPY 30-calendar-day ATM implied vol" against "SPY trailing 21-session realized vol (dividend-adjusted closes)". The source line notes it can differ from Overview's S&P 500 figure. `realized_20d` is an alias of `realized_21d`. The wording becomes "the last 21 sessions' realized vol". |
| 1 month · 3 months · 6 months | `term.1m/3m/6m` | ATM vol at 30, 91 and 182 days; each tenor rendered on its own |
| Advanced | `provenance` | Session, asset and SHA-256, method, input dates and fetch times, dividend observation and status, checks, rejected rows by reason |

**Null in v1 (decision 4):** `skew_pct_2y`, `skew_pct_n`, `skew_trend`, `skew_chg_21`, `skew_series`, `history_from` and `realized.3m/6m` are served null with the reason "not served in pc-v1".
- `schema.ts` and its types make these fields nullable.
- A v1 payload with them null is a contract test.
- The card omits those lines.

All fields are additive; none is renamed. Both routes read the same generation-pinned worker result.

## States and today's reading (findings 08, 32)

**Today's reading.** The chain for session t is **due** at 16:00 UTC on the calendar day after t. That covers EODHD's overnight publication, the 11:17 UTC refresh and its usual late start.

- At answer time, the **expected session** E is the newest XNYS session whose due time has passed.
- The card shows numbers only from the daily row for E, or for a later session if it arrived early.
- No number from an older row is shown.

This is computed when the route answers, so a frozen database ages on screen.

| Situation | What the viewer sees |
| --- | --- |
| Today's row present | Values, stamped "SPY chain, close of <session>" |
| No row for E, an older reading stored | "Today's reading is not available: <reason>. Last stored reading: close of <session>." No numbers. |
| Nothing ever derived, collector `held disabled` | "SPY option collection is switched off." |
| Nothing derived, `held no_options_token` / `no_private_store` | "SPY option collection is not configured." |
| Nothing derived, newest run healthy and capture or freeze pending | "Collecting SPY option snapshots; readings start once the method is calibrated." Shown only when the newest `collector_result` is `stored` or `already_stored` and no later failure is recorded |
| Nothing derived, newest run failing | "No reading yet: <reason>", from the newest events |
| A field null, withheld, or failing its reference check | That stat alone reads "not available" with its reason |

Reasons come from the newest events for E:
- the collector state for E (`disabled`, `stored_partial`, `attempts_exhausted`, `provider_error`, `no_result`)
- interrupted
- the stage A, B or C outcome for E: waiting on an input, `no_preclose_dividends`, a final null

The card stays for the S&P 500 only.

## Storage, lineage and integrity (findings 09, 34)

Raw chains stay in the private archive. Public tables, all insert-only:

| Table | Key | Holds |
| --- | --- | --- |
| `option_vol_inputs` | session | asset and SHA-256, `classified_at`, spot, curve observations, dividend `obs_id` and status, capture run |
| `option_vol_realized` | session | 21-return realized vol or null with reason; snapshot run |
| `option_vol_closes` | session, close date | the 22 adjusted closes used, provider |
| `spy_dividend_obs` / `spy_dividend_rows` | obs_id / content hash, row | each `/div` fetch, rows stored once per content |
| `option_vol_daily` | session, method | references to inputs and realized, the protection put, rejected-row counts, `computed_at` |
| `option_vol_expiry` | session, method, expiry | days, rate, discount factor, forward, pairs, range, residual yield, dividends owed, identity status |
| `option_vol_pair` | session, method, expiry, strike | leg contract IDs, mids, forward, sigma |
| `option_vol_point` | session, method, tenor or expiry, point | value or null, reason, final or retryable, full bracket |
| `option_vol_check` | session, method, check | population IDs, n, median, status |
| `option_vol_events` | run_id, seq | as above |

**Integrity.** For the row it serves, the worker item checks:
- an inputs row with the same asset SHA-256 exists
- every point's bracket expiries exist in `option_vol_expiry`
- every forward's pairs exist
- realized recomputed from the 22 stored closes equals the stored value within 1e-12
- every check row exists for each governed field

A field whose references fail is withheld, with "reference check failed", while the rest serves. `validate_db` runs the same checks over every row and warns, never blocks, so the refresh stays publishable.

Daily rows hold observations only, never ranks, counts or trends. A method change gets a new method name.

## Calibration and freezing (findings 17, 22, 27)

`scripts/option_vol_calibrate.py` is read-only. The owner runs it with the archive credentials, which only he and the workflow hold, once at least 10 sessions have inputs captured by stage A after PR 1 merges. It reads the pinned inputs and the archived chains, evaluates the method in memory with the bracketed values as parameters, and prints counts and distributions only, no prices:

- usable sessions; sessions by input status, including `no_preclose_dividends`
- contracts kept per tenor
- the pair-forward range in bp by tenor and spread, and rejection at 3, 5 and 10 bp
- point coverage by tenor at the proposed gap limits and at ×0.5 and ×2
- tenor windows hit
- ambiguous crossings and decreasing-variance counts
- EODHD's IV unit
- per-check n and median distributions
- put availability

Ten sessions are a smoke sample, so any boundary the sample does not reach is exercised by synthetic tests rather than tuned. The freeze PR sets `PC_V1` in one constant block, with a table of each value against the report. Changing a value later means a new method name.

## Tests and verification

Committed test data is invented (`.claude/rules/test-data.md`). The build prompt lists each finding with the test that proves it.

- **Independent pricing.** QuantLib American prices with discrete dividends 1 and 20 days ahead, a sloped smile, and separate put and call terms. Tolerances are fixed before any run: forward 1e-4 × spot; wings and ATM 0.10 vol points; skew sign; variance interpolation 1e-9; put ID exact.
- **Edges.** Every rule above gets a named test; see the build prompt's finding table.
- **Stress and missing data.** Synthetic stressed (ATM 45%, steep skew) and missing-wing chains run through capture, derive, worker and both routes. The first real VIX-above-30 session and the first real missing wing are hand-checked after launch, as a tracked follow-up.
- **Acceptance before PR 2 opens.** The calibration sessions recomputed from pinned inputs by an independent script (its own parity, inversion and interpolation); one session hand-checked; VIX shown as context only.

## Owner decisions

| # | Decision | Status |
| --- | --- | --- |
| Approval | The plan and its method | Open |
| 1 | Realized series | Decided 2026-12-07: SPY, dividend-adjusted closes |
| 2 | Unverified history | Superseded by 4 |
| 3 | Publish the put's bid and ask | Decided 2026-12-07: bid, ask, strike, expiry, delta, spread width |
| 4 | Scope | Decided 2026-12-07: today's readings only; history in a later version |
| Freeze | The [freeze] values from the calibration report | Freeze PR |
| Then, each separately | `OPTION_SNAPSHOT_ENABLED` on (recommended now); the workflow step and test changes; merges; the Render deploy after `pc-v1` rows exist | |

## Effort, sequencing and risks

| Step | Work | Effort | Gate |
| --- | --- | --- | --- |
| Now | Collection on | minutes | Owner |
| PR 1, data and capture | Collector clock and result file, `Store.read`, stages A–C (C held), dividends, realized, events, tables, integrity checks, calibration script, tests, workflow step | 6 to 7 days | Review, workflow approval, merge |
| Capture | At least 10 sessions with inputs | about 2 weeks elapsed | Calibration report |
| Freeze PR | `PC_V1` values | under a day | Owner confirms values, merge |
| PR 2, serving | Worker item, integrity, states, both routes, contract, schema, card, docs, acceptance | 3 to 4 days | Acceptance, review, merge, Render deploy |

**Risks:**
- Sparse 6-month quotes leave that tenor null on some days.
- The lattice cost of 10 sessions per stage C run is measured against the 10-minute timeout, and the cap lowered if needed.
- `api/calendar`'s holiday table runs through 2027. `eod_session`, the collector and the due-time rule stop naming sessions on 2028-01-01 unless it is extended. That is a repo-wide follow-up.

## Review findings: where answered and how proven

Test names are for `tests/test_option_vol.py` unless another file is named.

| Finding | Section | Proof |
| --- | --- | --- |
| 01 quote dating | Method step 1 | `test_mixed_date_chain_rejects_stale_side`, `test_unparseable_stamp_rejected` |
| 02, 16, 28 dividend knowability | Dividends | `test_amendment_after_close_not_used`, `test_preclose_observation_chosen`, `test_no_preclose_observation_nulls_forward`, `test_declaration_on_session_admitted_only_if_on_record_before_close` |
| 05 spot, curve | Stage A | `test_curve_older_than_7_days_retries_then_final`, `test_spot_retry_then_final` |
| 06 put | Method | `test_put_choice_and_ties`, `test_put_needs_accepted_forward` |
| 07, 19, 33 cross-check | Cross-check | `test_check_population_per_field`, `test_long_tenor_atm_check_ignores_wings`, `test_minimum_before_median`, `test_put_quote_survives_flag` |
| 08, 32 states, today only | States | `tests/test_desk_v2_vol.py::test_today_only_no_older_numbers`, `::test_due_time_boundary`, `::test_healthy_vs_failing_no_reading_message` |
| 09, 34 lineage, integrity | Storage | `test_reference_check_withholds_field`, `tests/test_validate_db.py::test_option_vol_reference_warnings` |
| 10 realized | Realized | `test_realized_uses_stored_closes_only` |
| 11, 24 acceptance | Tests | acceptance items 1–3 in the build prompt |
| 13, 36 workflow pins | Collection, What exists | `tests/test_option_snapshots.py::test_exact_command_with_result_file`, `::test_secrets_only_in_collector_and_derive`, `::test_no_other_module_reads_the_collector_token` (unchanged) |
| 14, 25, 35 crossings | Method step 4 | `test_near_exact_hit_beside_straddle_counts_once`, `test_two_separate_crossings_ambiguous`, `test_gap_limits_inside_outside`, `test_decreasing_variance_tolerance` |
| 15 conventions | Method step 3 | `test_forward_delta_convention`, `test_skew_sign_richer_puts` |
| 17 pairs | Method step 2 | `test_pair_resolve_matches_sigma_and_median`, `test_pair_range_below_at_above_limit` |
| 20, 31 realized retries | Realized | `test_realized_retried_after_surface_row`, `test_terminal_close_delayed_vs_gap`, `test_one_snapshot_no_mixed_vintages`, `test_replay_after_restatement` |
| 21, 34 status | Collection, Status events | `tests/test_option_snapshots.py::test_result_file_atomic_all_states`, `::test_already_stored_has_null_observed`, `test_interrupted_run_detected`, `test_no_result_recorded` |
| 22, 27 capture before freeze | Capture, Calibration | `test_stage_a_b_run_before_freeze`, `test_stage_c_held_until_frozen`, `test_calibration_reads_pinned_inputs` |
| 26, 36 web contract | Card numbers | `web/src/screens/desk/data/api.test.tsx` (a v1 `/vol` payload with the historical fields null decodes); `tests/desk_contract.py` |
| 29 identity | Dividends | `test_regular_and_special_same_key_ambiguous`, `test_equal_amount_different_pay_date_ambiguous`, `test_missing_pay_date_duplicate_ambiguous` |
| 30 replay clock | Collection | `test_derive_time_does_not_change_accepted_contracts`, `tests/test_option_snapshots.py::test_manifest_records_classified_at` |
| 03, 04, 12, 18, 23 | — | Out of scope by decision 4 |

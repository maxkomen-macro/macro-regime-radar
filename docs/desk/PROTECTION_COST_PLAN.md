# Plan: protection-cost card on Desk › Technicals

Status: **revision 6, proposed, awaiting the owner's approval** (2026-12-08). Nothing here is built. Method name: `pc-v1`.

History: revisions 1 to 5 (`837a1aa`, `e428635b`, `0207c8c5`, `d425b106`, `443f1c58`) each drew REQUEST CHANGES from the outside review. Revision 5's re-check raised findings 48–54 and left some earlier ones partly open. Where a rule would get complex, this revision withholds conservatively instead. On 2026-12-07 the owner set v1's scope (OWNER DECISION 4): today's readings only.

This revision answers every open finding. The last table maps each finding to its section and to the named test or acceptance item that proves it.

## Summary

**Why the card is empty.** No SPY option data has ever been collected. The daily collector exists on `main`, but its switch, `OPTION_SNAPSHOT_ENABLED`, is off; the 2026-12-06 full refresh logged `held ... detail=disabled`. The API answers the card's `vol` block with "needs stored SPY option snapshots and a versioned skew method".

**What v1 shows**, for **today's reading only** (the newest session whose chain is due; see States):
- 1-month skew (25-delta put minus call)
- ATM implied vol at 1, 3 and 6 months
- 1-month ATM implied vol against 21-session realized vol
- one real protective put with its closing bid and ask

Every number traces to that session's stored chain and stored inputs. When today's reading is not available, the card says why and gives the last stored reading's date, with no older numbers. Older readings stay stored for a later version.

**How it works:**
1. **Collect.** Turn the existing collector on: one full SPY chain a session goes to the private archive. The collector gains a result file and records its classification clock.
2. **Capture.** From the day PR 1 merges, every full refresh captures each collected session's inputs and realized vol as immutable rows, before any threshold is frozen.
3. **Calibrate, then freeze.** Once 10 post-PR-1 sessions are usable, the owner runs a read-only calibration report from the pinned inputs. A small freeze PR sets the thresholds.
4. **Derive.** From then on, the refresh computes `pc-v1` results.
5. **Serve.** A worker item fills the `/technicals` `vol` block and `GET /vol`.

**Effort:** about 12 to 14 working days of build in three PRs (data and capture; freeze; serving), plus about two weeks of capture between PR 1's merge and the freeze.

## What exists today

| Piece | Where | State on 2026-12-08 |
| --- | --- | --- |
| Live card layout | `web/src/screens/desk/technicals/TechnicalsPage.tsx` `VolCard` | Built. Reads `skew_25d_1m_pts`, `skew_pct_2y`, `skew_trend`, `atm_iv_1m`, `realized_20d`, `term.1m/3m/6m`, `source`, `history_from`. Prints the served reason today. |
| Response shape | `docs/desk/DESK_FRAME3_SPEC.md` §12.13 and the `vol` row of §12.7; client schema `web/src/screens/desk/data/schema.ts` (`skew_trend: "s"`, `history_from: "s"`) and its types; `web/src/screens/desk/data/api.ts` queries (`staleTime`, no periodic refetch) | Deferred in §12.13 |
| Daily chain collector | `src/market_data/option_snapshots.py`; step "Collect private SPY option snapshot (Desk D3)" in `refresh-data.yml`, full mode | Merged dormant. Writes sorted gzip JSON lines plus a manifest (`session`, `retrieval_started_at`, `retrieval_finished_at`, completeness, SHA-256). Ends each run with one `Result` and exits 0. It has two `already_stored` paths: one before any provider call (expected session already complete), and one after the probe (probed session already complete). Its `Store` cannot read a chain back. Switch off. |
| Publication | `scripts/validate_db.py` `MODE_TABLES["full"]`, `ADVISORY_TABLES`; `refresh-data.yml` uploads when `upload` is true, and then asks Vercel to rebuild | A full run publishes only when a table in `MODE_TABLES["full"]` changed |
| Full refresh schedule | `refresh-data.yml` crons | 11:17 UTC daily and 00:23 UTC Tue–Sat, plus the outside dispatcher |
| Provider row decoder | `api/providers/market.finder_row(row, now)` | Dates each quote side with `eod_session(stamp, now)`, which refuses a stamp later than `now`. Converts numbers with `_f`, which passes zero, negative and infinite values. |
| Option library | `src/desk/options_finder.py`, `src/desk/options_math.py` | The Finder's accepted Tier 1 code, imported and unchanged. `calibrate_all` keeps the first qualifying leg per side and strike. `normalize_dividends` de-duplicates on (ex-date, amount, period). `schedule()` projects regular dividends from the last paid regular one. |
| Dividend adapter | `api/desk_options._dividends(symbol, through)` | Fetches corporate actions itself, then maps rows to `{ex_date, cum_session, amount, period, declared_on}` |
| Dividend client | `api/providers/eodhd.EodhdClient.dividends` | Turns a non-list answer into `[]` |
| Realized volatility | `src/analytics/technicals.realized_vol` | 100 × √252 × sample s.d. (ddof 1) of 21 log returns from 22 contiguous closes |
| SPY daily closes | `asset_prices` (`symbol='SPY'`) | Dividend-adjusted, refetched whole every full run, with `provider` |
| Workflow pins | `tests/test_option_snapshots.py` | The collector step's exact command; the three secrets appear only in that step |

v1 adds no marketplace requests. Each full run makes two ordinary EODHD requests with the options token, read only through `option_snapshots.options_token()`: `/eod/SPY.US` for raw closes and `/div/SPY.US` from two years back.

## Three small shared-code changes (owner approves with the plan)

All three preserve behaviour for existing callers, and tests prove it. Together they define one conversion path from EODHD's wire rows to the Finder's input, shared by the Finder and the derive step (finding 48).

1. **`api/providers/market.dividend_from_wire(d)`.** A pure function factored out of `corporate_actions`'s list comprehension. It maps a wire row (`date`, `value`, `unadjustedValue`, `currency`, `period`, `declarationDate`, `recordDate`, `paymentDate`) to the corporate-actions shape (`date`, `value` as a float via `_f`, `declaration_date`, `record_date`, `payment_date`, ...).
2. **`api/desk_options.dividend_rows(ca_rows, through)`.** A pure function factored out of `_dividends`. It maps corporate-actions rows to the Finder's `{ex_date, cum_session, amount, period, declared_on}`. `_dividends` keeps fetching, then calls it.
3. **`EodhdClient.dividends(..., strict=False)`.** With `strict=True` it raises on a non-list answer or on any element that is not an object, exactly as `splits(strict=True)` does. The lenient default is unchanged.

**The derive step's path** for stored wire rows:
1. `dividend_from_wire`
2. identity resolution on the corporate-actions shape, which still carries `payment_date`
3. `dividend_rows`
4. `normalize_dividends`
5. `schedule()`

The derive step never fetches inside stages B or C.

## Collection and the collector's record (findings 21, 30, 44, 47)

The collector gains two things, both additive. Its existing tests stay and are extended.

1. **Classification clock.** The manifest gains `classified_at`, the `now` that `run()` used to name the session. The derive passes it to `finder_row` on every derive and replay, never its own clock.
   - Archives written before this field exist fall back to `retrieval_finished_at`. The session is marked `legacy_clock`, its screening counts are labelled approximate, and it is excluded from every threshold decision and from card readings.
2. **`--result-file PATH`.** One JSON object, written atomically (temporary file, then rename), holding:
   - `run_id` and `attempt` (`GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`)
   - `expected_session`
   - `observed_session`: null on `held` and on the zero-request `already_stored` path; the probed session on the post-probe path
   - `state`, `detail`, `requests`, `complete`, `classified_at`

   No prices, names or secrets. The collector still exits 0.

## Capture: three stages (findings 22, 27, 37, 40)

`python -m src.market_data.option_vol` is a new full-mode step in `refresh-data.yml`. It runs after the collector and after "Store allocation price histories", with `continue-on-error: true` and `timeout-minutes: 10`, so its failure never stops other feeds or publication.

Each run has three independent stages. **Acquisition deadlines apply only to inputs still being acquired**, in stages A and B (finding 50). Within stages A and B:
1. **Expirations first, uncapped and cheap.** Every session whose input is still unresolved more than **10 XNYS sessions** after its own session (counted on the Desk's XNYS calendar) gets its final input outcome without an attempt.
2. **Then up to 10 attempts,** least recently attempted first, newest session breaking ties.

**Stage C has no age deadline.** A session whose inputs are complete and usable stays eligible until it is derived or gets a pricing-specific final reason; three `error` outcomes in a row give final `pricing_error`. So a freeze that lands late never discards a ready session. Stage C makes up to 10 attempts a run, least recently attempted first, newest breaking ties.

### Stage A: inputs (always)

For each complete archived session without a row in `option_vol_inputs`, one immutable row is written. It holds:
- asset name and SHA-256 (verified by `Store.read`)
- `classified_at`, or `legacy_clock`
- **spot:** EODHD raw `close` for the session, with fetch time
- **curve:** stored DGS3MO, DGS2 and DGS5 on or before the session, with dates
- **dividends:** the selected observation and its status (below)

Rules:
- **Spot not yet served:** retry; at the deadline the status is `spot_unavailable`.
- **Curve:** any tenor more than 7 calendar days old means retry (enforced here, since `build_curve` only warns); at the deadline the status is `curve_stale`.

### Stage B: realized vol (always)

See Realized vol.

### Stage C: pc-v1 results (only once `PC_V1` is frozen)

For each session with a usable inputs row and no `pc-v1` daily row, the method runs from stored inputs and the archived chain, with **no provider call**. All of the session's result rows are written in one transaction. Before the freeze it writes nothing and records `held: pc-v1 not frozen`.

### Publication (findings 37, 53)

Each run's observations, results and events are durable only once that run's database is published. So `MODE_TABLES["full"]` gains five publication triggers:
- `option_vol_inputs`, `option_vol_realized`, `option_vol_daily`
- `spy_dividend_obs`
- `option_vol_events`

An option-only change, including an event-only run, then publishes. **Every option-owned table** in Storage is in `ADVISORY_TABLES`, the child tables included, so no option table ever blocks a publish (finding 53).

Consequence: every full run now records at least one event, so every full run publishes. Where the deploy hook is configured, it also asks Vercel to rebuild, weekends included. On trading days that already happens.

### Status events (findings 21, 34, 44)

`option_vol_events` is append-only, keyed **(run_id, attempt, seq)**. Each event is committed on its own and holds `at`, `kind`, `session`, `stage`, `outcome` and `detail`.

Kinds:
- `collector_result` (from the file, keeping `expected_session` and `observed_session` apart; `no_result` when the file is missing)
- `derive_start` (derive clock, frozen or not)
- `session_outcome` (per stage per session)
- `derive_end`

A `derive_start` without a `derive_end` **in the same (run_id, attempt)** reads as interrupted. A rerun is a new attempt and never closes an earlier one. Nothing is updated.

## Dividends (findings 02, 16, 28, 29, 38, 39, 48, 49)

**Observations.** Every full run fetches `/div/SPY.US` with `strict=True` and records one `spy_dividend_obs` row: `obs_id`, `requested_at`, `completed_at`, run, status, and the content SHA-256. Rows are stored once per content in `spy_dividend_rows`.

- An error, a non-list answer, a non-object element or an empty list is recorded with status `failed` and its kind (SPY pays quarterly, so an empty two-year list is not a valid answer).
- A failed observation is never selected.

**Selection for session t.** The latest observation with status `ok` whose **`completed_at`** is before t's close. The close comes from `api.calendar.session_bounds`, early closes included, and the observation must be at most 7 calendar days old.
- A late morning fetch that completes after an early close does not qualify for that session.
- None qualifying gives status `no_preclose_dividends`, and the session's forward-dependent results are final nulls.

**Admission within that observation:**
- a row with a declaration date on or before t
- a row without one, only when its ex-date is on or before t

**Identity.** Identity resolution runs on the corporate-actions shape, which still carries `payment_date`. The identity is (ex-date, payment date, period), with a missing payment date kept as null; rows with different periods (a regular and a special) are distinct. There are two kinds of conflict.

- **Kind 1, a revised amount.** Two admitted rows share an identity but have different amounts. Only one can be true.
  - **Resolution:** for each expiry, compute the owed schedule once per candidate amount (each alone, through `dividend_rows`, `normalize_dividends` and `schedule()`).
  - If any two candidates give different owed dates or amounts for that expiry, the expiry is a final null, "dividend record ambiguous". This catches a past regular dividend that seeds future projections.
  - Otherwise the expiry proceeds with the common schedule.
- **Kind 2, identities the library cannot represent** (finding 49). Two different identities share (ex-date, amount, period). `normalize_dividends` keys on exactly that and would merge them into one payment, though the truth may be two. No resolution is computed through the library. The affected expiries are withheld instead, conservatively:
  - **Ex-date after the session:** every expiry whose life spans that ex-date is a final null, "dividend record cannot be represented".
  - **Ex-date on or before the session, period regular:** it could seed projections, so every expiry of the session is a final null.
  - **Ex-date on or before the session, period not regular:** it is neither owed nor a seed, so nothing is withheld.

**Bound.** Kind 1 resolutions are the product of the candidates per conflicting set. Above 16 combinations, every expiry of the session is a final null, "dividend record too ambiguous".

The rows used, the resolutions compared and the projections are stored per session.

## Realized vol (findings 20, 31, 32, 40)

v1 shows 21-return realized vol only. Stage B selects sessions with an inputs row and no `option_vol_realized` row, independent of stage C and of any daily row. Each attempt reads SPY from `asset_prices` **once**:

| Snapshot | Outcome |
| --- | --- |
| Series ends before t (t's close not yet stored) | **Delayed:** retry; at the deadline, final `closes_unavailable` |
| t's close and the 21 prior XNYS sessions' closes present | The 22 closes are copied into `option_vol_closes` and `realized_vol` is computed over exactly those values. All of it is written in one transaction. |
| t's close present, and a close inside the window missing, whether the series ends at t or later | **Gap:** final, "a close is missing on <date>" |
| t's close missing while a later session is stored | **Gap:** final |

Closes from two snapshots are never mixed. A later restatement cannot change a stored value.

## Method pc-v1: the exact math

τ = calendar days to expiry / 365. Expiries under 7 days are never used. **[freeze]** marks a value set by the freeze PR; the number given is the proposal.

**Step 1, screen quotes.**
1. `Store.read` (checksum).
2. JSON lines.
3. `finder_row(row, now=classified_at)`.
4. `quote_screen`.
5. 10% relative spread and `_informative`.

Rejections are counted per reason.

**Step 2, forward per expiry.**
- `calibrate_all` runs with the session's schedule and curve and the archive's quote order.
- Each solved pair is re-solved with `pair_forward_gen` and `options_math.drive`, using the same legs (the first qualifying call and put at that strike).
- Two checks, each to 1e-12: the re-solved sigma equals `calibrate_all`'s, and the median of the re-solved forwards equals its forward.
- Strike, leg IDs, mids, forward and sigma are stored per pair.
- The forward is accepted only if the source is `market`, at least 2 pairs solved, and the pair-forward range is ≤ **0.0005 × spot** [freeze].

**Step 3, implied vol and delta.**
- OTM contracts only.
- `iv_american`, or `iv_european` where the library proves early exercise cannot matter.
- Undiscounted forward Black-76 delta: d1 = (ln(F/K) + σ²τ/2)/(σ√τ), Δcall = N(d1), Δput = N(d1) − 1.

**Step 4, points on each expiry.**
- **25-delta put / call.** Order the surviving OTM contracts by strike.
  1. A contract within 1e-9 of the target is a **hit**, counted once.
  2. An adjacent pair is a **straddle** only if both endpoints are outside that band and on opposite sides of the target.
  3. Exactly one hit-or-straddle is required. Otherwise the point is a final null, "no crossing" or "ambiguous crossing (n)".
  4. Straddle strikes may be at most **2% of F** apart [freeze]; vol is linear in delta.
- **ATM.** A strike within 1e-9 × F of F is used directly. Otherwise the nearest put below F and call at or above F, at most **1% of F** apart [freeze], linear in ln(K/F).
- No extrapolation.

**Step 5, constant maturity (findings 14, 46)** at 30, 91 and 182 days, **per point** (ATM, put wing, call wing separately).
- An expiry exactly on the tenor is used alone only if **it has that point**.
- Otherwise use the nearest expiry on each side **that has that point**, within ±15 / ±30 / ±60 days [freeze], with w = σ²τ linear in τ: w* = w1 + (w2 − w1)(τ* − τ1)/(τ2 − τ1), σ* = √(w*/τ*).
- If w2 < w1 − 1e-6, the point is a final null, "decreasing interpolated total variance" (a data-quality stop, not a claim of executable arbitrage).

**Skew** = 25-delta put vol − 25-delta call vol, in vol points.

**The protection put.**
- **Eligible:** expiry 23–37 days out, its expiry's forward accepted, |Δ| 0.20–0.30, passing the screen and the 10% spread.
- **Choice:** the expiry nearest 30 days (tie: the later), then the delta nearest −0.25 (tie: the tighter relative spread, then the lower contract ID).
- **Stored and shown (decision 3):** contract, expiry and days, strike, delta and vol labelled "calculated", the closing bid and ask as quoted, the spread in dollars and as % of mid, the mid, and the mid as % of spot.

## Cross-check against EODHD's own IV (findings 07, 19, 33, 41, 51, 54)

**Unit first (finding 54).** Calibration establishes EODHD's IV unit from raw matched contracts: the median ratio of vendor IV to our IV over comparable-candidate contracts must lie within [0.8, 1.25] (decimal) or [80, 125] (percent). Otherwise calibration refuses with "ambiguous vendor IV unit" and the freeze cannot proceed. The unit is frozen in `PC_V1` as `VENDOR_IV_SCALE` (1 or 100), and vendor IVs are divided by it. A vendor IV is then **comparable** only if it is finite and 0 < IV < 5.0 in decimal units (exactly 5.0 is excluded). Others are counted and excluded. Each check compares only comparable contracts among the contributors of the field it governs.

| Check | Population | Minimum n [freeze] | Governs |
| --- | --- | --- | --- |
| Put wing, 30 days | the 30-day 25-delta put point's contributors (up to 4) | 2 | `iv_25d_put_1m` |
| Call wing, 30 days | the 30-day 25-delta call point's contributors (up to 4) | 2 | `iv_25d_call_1m` |
| Skew, 30 days | derived from the two wing checks, with fixed precedence (finding 51) | — | `skew_25d_1m_pts`: (1) **any flagged wing withholds skew**, whatever the other wing's status, so a withheld wing can never be recovered by subtraction; (2) otherwise any wing below its minimum gives "not cross-checked"; (3) two passes give passed |
| ATM, 30 / 91 / 182 days | that tenor's ATM contributors (up to 4) | 2 | `atm_iv_1m` = `term.1m` and the implied-vs-realized line; `term.3m`; `term.6m` |
| The put | that contract | 1 | label only |

Each check decides in order:
1. Below the minimum: shown, labelled "not cross-checked (n)".
2. Median absolute IV difference ≤ **3 vol points** [freeze]: passed.
3. Above it: flagged. The governed fields are withheld with "our implied vol and EODHD's differ by X points". The label always says implied vol, never skew or delta.

The put's quote fields always show. When its own IV differs by more than the threshold, its calculated delta and vol carry that label and stay shown. Each check's contributor IDs, comparable IDs, n, median and status are stored in `option_vol_check`.

## The card's numbers (v1)

Vols are annualized percentage points throughout the `vol` block, as `units` says.

| Card label | Field | Definition |
| --- | --- | --- |
| Puts vs calls · 1 month out | `skew_25d_1m_pts`, `iv_25d_put_1m`, `iv_25d_call_1m` | 30-day 25-delta put vol minus call vol |
| What protection costs | `protection` | The put, with its quote |
| What options expect vs what happened | `atm_iv_1m` vs `realized_21d` | "SPY 30-calendar-day ATM implied vol" against "SPY trailing 21-session realized vol (dividend-adjusted closes)". `realized_20d` is an alias. The UI says "the last 21 sessions". |
| 1 month · 3 months · 6 months | `term.1m/3m/6m` | ATM vol at 30, 91, 182 days, each on its own |
| Advanced | `provenance` | Session, asset and SHA-256, method, input dates and fetch times, dividend observation and status, checks, rejected rows by reason |
| (not shown) | `expires_at` | When this reading stops being today's: the next session's due time |

**Null in v1 (decision 4):** `skew_pct_2y`, `skew_pct_n`, `skew_trend`, `skew_chg_21`, `skew_series`, `history_from` and `realized.3m/6m` are served null with "not served in pc-v1".
- `schema.ts` and its types make them nullable.
- The existing decoded-payload **equality** assertion on both routes is kept and extended to a v1 payload with these fields null, so a silently dropped null fails.

## States and today's reading (findings 08, 32, 44, 45)

**Due time.** The chain for session t is due at 16:00 UTC on the calendar day after t. At answer time, the **expected session** E is the newest XNYS session whose due time has passed. Numbers come only from the daily row for E, or for a later session that arrived early. This is computed per response, so a frozen database ages.

**On an open page (finding 45).**
- The response carries `expires_at`, the due time of the session after the one shown.
- The card sets a timer for it. At `expires_at` it masks every number ("Today's reading has expired; checking for the new one") and refetches.
- If the refetch brings a newer reading, it shows that. If the refetch fails or brings nothing newer, the values stay masked with the reason.
- This works with an unchanged generation.

| Situation | What the viewer sees |
| --- | --- |
| Today's row present | Values, stamped "SPY chain, close of <session>" |
| No row for E, an older reading stored | "Today's reading is not available: <reason>. Last stored reading: close of <session>." No numbers. |
| No event mentions E (nothing published for it) | Reason "no report for the <E> session" |
| Collector's latest `observed_session` is older than E | Reason "the provider has not published <E> yet (latest seen <session>)". Healthy capture of E requires `observed_session` = E or an inputs row for E. |
| Nothing ever derived, collector `held disabled` | "SPY option collection is switched off." |
| Nothing derived, `held no_options_token` / `no_private_store` | "SPY option collection is not configured." |
| Nothing derived, newest attempt healthy, capture or freeze pending | "Collecting SPY option snapshots; readings start once the method is calibrated." |
| Nothing derived, newest attempt failing or interrupted | "No reading yet: <reason>" |
| A field null, withheld, or failing integrity | That stat alone reads "not available" with its reason |

## Storage and integrity (findings 09, 34, 43, 52)

Raw chains stay in the private archive. Public tables, all insert-only:

| Table | Key | Holds |
| --- | --- | --- |
| `option_vol_inputs` | session | asset and SHA-256, clock, spot, curve, dividend `obs_id` and status |
| `option_vol_realized` | session | 21-return realized vol or null with reason |
| `option_vol_closes` | session, close date | the 22 closes used, provider |
| `spy_dividend_obs` / `spy_dividend_rows` | obs_id / content hash, row | each fetch, with status |
| `option_vol_daily` | session, method | references, the put, rejected counts, `computed_at` |
| `option_vol_expiry` | session, method, expiry | forward and its source, pairs count, range, dividends owed, ambiguity status |
| `option_vol_pair` | session, method, expiry, strike | leg IDs, mids, forward, sigma |
| `option_vol_quote` | session, method, expiry, contract | every **contributing** quote, and only those: pair legs, point bracket contracts, the selected put. Holds kind, strike, bid, ask, both quote sessions, vendor IV, our IV and delta, and role(s). Usually a few dozen rows a session |
| `option_vol_point` | session, method, tenor or expiry, point | value or null, reason, bracket expiries, contracts, strikes, deltas, vols, weights |
| `option_vol_check` | session, method, check | contributor IDs, comparable IDs, n, median, status |
| `option_vol_events` | run_id, attempt, seq | as above |

**Integrity.** For each served field, the worker verifies that field's own dependency chain under the same session and method. A field whose chain fails is withheld, "integrity check failed", and only fields depending on the broken link disappear. The chain covers:
1. **Inputs:** the inputs row exists and its SHA-256 matches the daily row's.
2. **Dividends:** the selected `obs_id` exists, has status `ok`, its rows hash to its content SHA, and it is the observation the selection rule picks for that session.
3. **Forwards:** every expiry the field uses has an accepted `market` forward. Its stored pairs number at least 2, with a median equal to the forward, and each pair's legs exist in `option_vol_quote` with role `pair_leg`.
4. **Points:** the point's bracket expiries exist in `option_vol_expiry`, and each bracket contract exists in `option_vol_quote` under that expiry with role `bracket` and the stored strike, delta and vol. Wings and the put usually lie outside the parity strikes; they are verified against their own quote rows, never against pair rows (finding 52).
5. **Checks:** the governing check row's contributor IDs equal the point's bracket contracts as a set.
6. **The put:** its expiry has an accepted forward, and its contract exists in `option_vol_quote` with role `put`, with the bid, ask and strike the daily row serves.
7. **Realized:** exactly 22 stored closes, and recomputation equals the stored value within 1e-12.

`validate_db` runs the same checks over all rows and warns, never blocks.

## Calibration and freezing (findings 22, 27, 42, 47)

`scripts/option_vol_calibrate.py` is read-only. The owner runs it with the archive credentials. It evaluates the method in memory from pinned inputs and prints counts only, never prices.

**The freeze gate is 10 qualifying sessions.** Each must have been collected after PR 1 merged, with:
- a complete chain
- `classified_at`, not `legacy_clock`
- an inputs row with spot, a fresh curve, a pre-close dividend observation, and no ambiguity on the 30-day expiries
- at least one computable 30-day forward

The gate also needs the vendor IV unit established from raw matched contracts (Cross-check, "Unit first") before any comparability is applied, and at least one session where the full 30-day surface and the put are computable, for the hand-check.

The report covers:
- qualifying vs non-qualifying sessions by reason
- contracts per tenor
- pair-forward ranges by tenor and spread, with rejection at 3, 5 and 10 bp
- point coverage at the proposed gaps and at ×0.5 and ×2
- tenor windows hit
- ambiguous crossings
- decreasing-variance counts
- check n and medians
- put availability

Legacy and pre-PR-1 sessions appear only in a separate quote-only section, marked approximate. Any boundary the sample does not reach is tested synthetically rather than tuned. The freeze PR sets `PC_V1` with a table of each value against the report.

## Tests and acceptance

Committed test data is invented (`.claude/rules/test-data.md`).

**Independent pricing.** QuantLib American prices with discrete dividends 1 and 20 days ahead, a sloped smile, and separate put and call terms. Tolerances are fixed before any run: forward 1e-4 × spot, wings and ATM 0.10 vol points, skew sign, variance interpolation 1e-9, put ID exact.

**Acceptance before PR 2 opens (findings 11, 24):**
- **A1.** Every qualifying calibration session recomputed from pinned inputs by an independent script (its own parity, inversion and interpolation), within the pricing tolerances.
- **A2.** One computable session hand-checked end to end.
- **A3.** Synthetic stressed (ATM 45%, steep skew) and missing-wing chains run end to end through capture, derive, worker and both routes.
- **A4.** The first real VIX-above-30 session and the first real missing wing are hand-checked after launch, as a tracked follow-up, not a gate.

## Owner decisions

| # | Decision | Status |
| --- | --- | --- |
| Approval | The plan, including the three small shared-code changes | Open |
| 1 | Realized series | Decided: SPY, dividend-adjusted closes |
| 3 | Publish the put's bid and ask | Decided |
| 4 | Scope: today's readings only | Decided 2026-12-07 (supersedes decision 2) |
| Freeze | The [freeze] values | Freeze PR |
| Then, each separately | `OPTION_SNAPSHOT_ENABLED` on; the workflow step and test changes; merges; the Render deploy after `pc-v1` rows exist | |

## Effort, sequencing and risks

| Step | Effort | Gate |
| --- | --- | --- |
| PR 1, data and capture | 8 to 9 days | Review, workflow approval, merge |
| Capture | about 2 weeks elapsed | 10 qualifying sessions |
| Freeze PR | under a day | Owner confirms values |
| PR 2, serving | 3 to 4 days | A1–A3, review, merge, Render deploy |

**Risks:**
- Sparse 6-month quotes leave that tenor null on some days.
- Stage C's lattice cost is measured against the 10-minute timeout.
- Every full run now publishes and triggers a Vercel rebuild.
- `api/calendar`'s holiday table ends with 2027. Session naming and the due-time rule stop on 2028-01-01 unless it is extended, a repo-wide follow-up.

## Review findings: where answered and how proven

Tests are in `tests/test_option_vol.py` unless another file is named. **P1** marks findings 37–45 and 48–52, whose tests are required build acceptance tests. Each P1 fixture below is the reviewer's own counter-example, so the test fails if the defect returns.

| Finding | Section | Proof |
| --- | --- | --- |
| 01 quote dating | Method step 1 | `test_mixed_date_chain_rejects_stale_side`, `test_unparseable_stamp_rejected` |
| 02, 16, 28 dividend cutoff | Dividends | `test_amendment_after_close_not_used`, `test_preclose_observation_by_completed_at`, `test_no_preclose_observation_nulls_forward` |
| 05 spot, curve | Stage A | `test_curve_older_than_7_days_retries_then_final`, `test_spot_retry_then_final` |
| 06 put | Method | `test_put_choice_and_ties`, `test_put_needs_accepted_forward` |
| 07, 19, 33 cross-check | Cross-check | `test_long_tenor_atm_check_ignores_wings`, `test_minimum_before_median` |
| 08 states | States | `tests/test_desk_v2_vol.py::test_today_only_no_older_numbers`, `::test_due_time_boundary` |
| 10 realized label | Card numbers | `test_realized_uses_stored_closes_only` |
| 11, 24 acceptance | Tests and acceptance A1–A4 | A1–A3 in PR 2; A4 tracked |
| 13, 36 workflow and decoder | Capture, Card numbers | `tests/test_option_snapshots.py::test_exact_command_with_result_file`, `::test_secrets_only_in_collector_and_derive`, `::test_derive_step_continue_on_error_and_timeout`; `web/src/screens/desk/data/api.test.tsx` decoded-payload equality on both routes with the v1 nulls |
| 14, 46 constant maturity | Method step 5 | `test_exact_tenor_without_point_uses_neighbours` |
| 15 conventions | Method step 3 | `test_forward_delta_convention`, `test_skew_sign_richer_puts` |
| 17 pairs | Method step 2 | `test_pair_resolve_matches_sigma_and_median`, `test_pair_range_below_at_above_limit` |
| 25, 35 crossings | Method step 4 | `test_near_exact_hit_beside_straddle_counts_once`, `test_two_separate_crossings_ambiguous` |
| 30, 47 replay clock | Collection | `test_derive_time_does_not_change_accepted_contracts`, `test_legacy_clock_marked_and_excluded` (a 00:31 stamp under 00:23 vs 00:34 clocks), `tests/test_option_snapshots.py::test_manifest_records_classified_at` |
| **37 P1**, 53 publication | Publication | `tests/test_validate_db.py::test_observation_only_run_publishes`, `::test_event_only_run_publishes`; `::test_option_tables_never_block`, parameterized over **every** option-owned table, including a pair-row fall from 30 to 20 |
| **38 P1, 48 P1** dividend source and shape | Shared-code changes, Dividends | `test_wire_fixture_same_through_both_paths`: one wire row with `declarationDate`, `paymentDate` and `"value":"1.00"`, run through the Finder path (mocked client, `corporate_actions`, `_dividends`) and through the derive path. It asserts one identical normalized dividend with the declaration date kept. Also `test_stage_c_makes_no_provider_call` (a client that raises), `test_failed_or_empty_fetch_never_selected`, `test_late_fetch_after_early_close_not_eligible`, `tests/test_desk_options_api.py::test_dividend_rows_extraction_is_identical`, `tests/test_providers.py::test_dividend_from_wire_extraction_is_identical`, `::test_dividends_strict_raises_on_non_list_and_non_object_element`, `::test_dividends_default_still_lenient` |
| **39 P1, 49 P1**, 02, 29 ambiguity | Dividends | `test_two_one_dollar_records_different_pay_dates_withheld`: a prior $1 quarterly payment plus two future $1 records with the same ex-date and period but different pay dates. Every expiry spanning that ex-date is withheld, never certified at $1. Also `test_ambiguous_past_seed_withholds_projected_expiry` ($1.00 vs $1.10 September seed, December expiry withheld), `test_unaffected_shorter_expiry_proceeds`, `test_distinct_regular_special_pair_proceeds`, `test_past_regular_collision_withholds_session`, `test_past_special_collision_withholds_nothing`, `test_two_ambiguous_sets_combined`, `test_more_than_16_combinations_withholds_session` |
| **40 P1, 50 P1**, 27 queues | Capture | `test_eleven_pending_inputs_attempt_order`: asserts which sessions are attempted in each run, not merely that each reaches an outcome. Also `test_freeze_delayed_twelve_sessions_still_derives`: 12 sessions captured and usable, freeze lands 12 sessions later, and a daily row is written for every one. Also `test_input_deadline_only_for_unresolved_inputs`, `test_interior_gap_with_series_ending_at_t`, `test_realized_after_daily_row`, `test_three_pricing_errors_final` |
| **41 P1, 51 P1**, 07, 19 skew status | Cross-check | `test_put_flagged_call_insufficient_withholds_skew` and `test_call_flagged_put_insufficient_withholds_skew` (both through both routes, put quote preserved); `test_four_agreeing_puts_zero_calls_not_cross_checked` vs `test_four_disagreeing_puts_zero_calls_put_withheld`; `test_label_says_implied_vol` |
| **54** unit | Cross-check, Calibration | `test_ambiguous_vendor_unit_refuses_freeze`, `test_comparable_boundary_at_five` (4.999 in, 5.0 out, 0 and negative and infinite out) |
| **42 P1** freeze gate | Calibration | `test_gate_counts_only_qualifying_sessions`, `test_legacy_sessions_only_in_quote_section`, `test_gate_needs_hand_check_case`, `test_unit_established_before_comparability` |
| **43 P1, 52 P1**, 09, 34 integrity | Storage and integrity | `test_integrity_each_link`: the fixture's 25-delta wings and the selected put lie **outside** the three parity strikes. It first asserts both are served. Then it corrupts each of the 7 links in turn (including a deleted dividend observation, a swapped contributor set, and a deleted `option_vol_quote` row for a wing and for the put), asserting each time that only the dependent fields are withheld |
| **44 P1** attempts, observed | Status events, States | `test_interrupted_first_attempt_then_rerun`, `test_probe_reports_friday_when_monday_due`, `tests/test_option_snapshots.py::test_already_stored_both_paths`, `tests/test_desk_v2_vol.py::test_no_report_for_due_session` |
| **45 P1** open page | States | `web/src/screens/desk/technicals/TechnicalsPage.test.tsx` "masks at expires_at and refetches" (fake timers, unchanged generation, failed refetch, newer reading) |
| 20, 21, 31, 32 | as above | covered by the tests above |
| 03, 04, 12, 18, 23 | — | Out of scope (decision 4) |

# Plan: protection-cost card on Desk › Technicals

Status: **revision 3, proposed, awaiting the owner's approval** (2026-12-08). Nothing here is built. Method name: `pc-v1`.

History:
- Revision 1 (`837a1aa`) had an outside review: REQUEST CHANGES.
- Revision 2 (`e428635b`) answered it. A re-check returned REQUEST CHANGES again, with new findings 16–26.
- On 2026-12-07 the owner narrowed v1 (OWNER DECISION 4). v1 serves today's readings only. The percentile, trend, history backfill and the history-equivalence probe move to a later version that ranks the readings v1 stores.

This revision is written to that scope and answers every open finding. The table at the end maps each finding to its answer.

## Summary

**Why the card is empty.** No SPY option data has ever been collected. The daily collector exists on `main`, but its switch, `OPTION_SNAPSHOT_ENABLED`, is off; the 2026-12-06 full refresh logged `held ... detail=disabled`. The API answers the card's `vol` block with "needs stored SPY option snapshots and a versioned skew method", and the page prints that reason.

**What v1 shows** for the newest collected session, each number traced to that session's stored chain and stored inputs:
- 1-month skew (25-delta put minus call)
- ATM implied vol at 1, 3 and 6 months
- 1-month implied vs realized vol
- one real protective put with its closing bid and ask

**How it works:**
1. **Collect.** Turn the existing collector on, so one full SPY chain a session lands in the private archive. The collector gains one addition: it writes its outcome to a small result file the next step reads.
2. **Calibrate, then freeze.** Before any `pc-v1` row is written, the owner runs a read-only calibration report over the collected sessions. The method's thresholds are frozen from it. Rows are only ever written under frozen values.
3. **Derive.** A new refresh step turns each stored chain into numbers under `pc-v1`. Every input, input version and interpolation bracket goes into public tables keyed by session and method.
4. **Serve.** A worker item reads the tables and fills the `/technicals` `vol` block and `GET /vol`. The card's live layout, already built, shows them with dated stamps.

**Effort:** about 8 to 10 working days of build, in two PRs. Calibration needs at least 10 collected sessions, so collection should be switched on now; it then runs in parallel with the build. PR 87 has merged (`b43c04ba`), so neither PR waits on it.

## What exists today

| Piece | Where | State on 2026-12-08 |
| --- | --- | --- |
| Live card layout | `web/src/screens/desk/technicals/TechnicalsPage.tsx` `VolCard` | Built. Reads `skew_25d_1m_pts`, `skew_pct_2y`, `skew_trend`, `atm_iv_1m`, `realized_20d`, `term.1m/3m/6m`, `source`, `history_from`. Prints the served reason today. |
| Field shape | `docs/desk/DESK_FRAME3_SPEC.md` §12.13 "Vol" and the `vol` row of §12.7 | Deferred in §12.13; awaiting in §12.7. |
| Awaiting reason | `api/desk_envelope.py` `VOL_REASON` | Served for `/technicals` `vol` and `GET /vol`. |
| Daily chain collector | `src/market_data/option_snapshots.py`; step "Collect private SPY option snapshot (Desk D3)" in `refresh-data.yml` (full mode) | Merged dormant 2026-11-05. Writes every SPY contract's EODHD attributes as gzip JSON lines, sorted (`encode`), with a manifest (session, completeness, checksum), to monthly releases in the private archive. Ends every run with a `Result` (`held`, `already_stored`, `stored`, `stored_partial`, `not_entitled`, `provider_error`, `session_unknown`, `storage_refused`, `storage_failed`, `attempts_exhausted`), prints one line and exits 0. Its `Store` cannot read a chain back. Switch off. |
| Provider row decoder | `api/providers/market.finder_row` | Maps one EODHD option row to the Finder's row: numbers, EODHD's `volatility` as `implied_vol`, and `bid_session`/`ask_session` from `eod_session(stamp, now)` |
| Option library | `src/desk/options_finder.py`, `src/desk/options_math.py` | The Finder's accepted Tier 1 code: `quote_screen`, `single_bounds_ok`, `_spread_ok` with `PAIR_SPREAD`, `_informative`, `build_curve`, `normalize_dividends`, `schedule`, `calibrate_all`, `pair_forward_gen`, `iv_american`, `iv_european`, Black-76. Imported, never copied. |
| Dividend rows | `api/desk_options._dividends` | The Finder's adapter from EODHD rows to `{ex_date, cum_session, amount, period, declared_on}` |
| Realized volatility | `src/analytics/technicals.realized_vol` | Shared: 100 × √252 × sample s.d. (ddof 1) of 21 daily log returns from 22 contiguous closes |
| SPY daily closes | `asset_prices` (`symbol='SPY'`), written by the full refresh's "Store allocation price histories" step | Dividend-adjusted closes, refetched whole every full run (adjustments restate), with `provider` |
| Prototype card | `web/src/screens/desk/prototypes/ProtectionCard.tsx` | Hidden since 2026-11-16 (`shown: false`). The target design. |

EODHD's options add-on serves the current chain at `/mp/unicornbay/options/contracts`. Each request costs 10 marketplace calls; the limit is 100,000 calls in a rolling 24 hours, shared with the Options lens and the Finder. The collector already caps itself at 200 requests a run and stops on 429 or 402. v1 adds no marketplace requests. Its derive step makes two ordinary EODHD requests a run, for raw SPY closes and dividends (`EodhdClient.eod` and `.dividends`).

## Inputs and their provenance

Every input is stored with its provider, its own date or fetch time, and its value. Each number on screen traces to stored rows, not to a later re-read of a provider.

| Input | Source | Rule | Missing or bad |
| --- | --- | --- | --- |
| Option quotes | The session's complete chain in the private archive | Read through a new `Store.read(asset)`. It checks the SHA-256 against the manifest (refusing on mismatch), gunzips, splits JSON lines (the inverse of `encode`), and maps each row with `api.providers.market.finder_row(row, now=<derive time>)`. Each row then passes `quote_screen`: standard SPY symbol, bid ≥ $0.01, ask ≥ bid, and both `bid_session` and `ask_session` equal to the chain's session (an unparseable stamp fails). Then the 10% relative spread (`2(ask − bid) ≤ 0.10 (ask + bid)`) and `_informative`. Rejections are counted per reason. | A row that fails is dropped and counted. It can never feed a point or the displayed put. |
| Spot | EODHD `/eod/SPY.US` raw `close` for the chain's session (the share basis of listed strikes and premiums) | Fetched by the derive step and stored in `option_vol_inputs` with fetch time, provider and date | Retryable: "SPY close for <session> not fetched yet" |
| Treasury curve | Stored FRED DGS3MO, DGS2, DGS5 through `build_curve` | `build_curve` only warns past 7 days; the derive step refuses: any tenor's observation more than `CURVE_STALE_DAYS` (7) calendar days before the session makes the session retryable. Dates and values stored. | Retryable: "Treasury curve older than 7 days" |
| Dividends | EODHD `/div/SPY.US`, fetched on **every** derive run and stored as an observation (`spy_dividend_obs`: fetch time, every raw row) | See "Dividend knowability" below | Retryable: "SPY dividends not fetched" |
| Realized closes | **OWNER DECISION 1:** SPY on both sides, dividend-adjusted closes from `asset_prices` | The 127 closes ending on the chain's session (enough for 21, 63 and 126 returns) are **copied** into `option_vol_closes` with provider, read at the moment of derive. Realized vol is the shared `realized_vol` over those stored values only, so a later restatement of `asset_prices` cannot change a stored reading. | See "Realized vol: delayed vs gap" |

### Dividend knowability (finding 16)

1. **One version per distribution.**
   - A distribution is identified by (ex-date, payment date).
   - Two rows with the same key and different amounts are an amendment, not two payments.
   - Rows with different payment dates, or a special beside a regular, are distinct payments.
   - The cutoff in step 2 is applied **before** normalization, and the derive step hands `normalize_dividends` exactly one row per distribution. So the Finder's (ex, amount, period) key never sees two versions. This avoids the double schedule the review reproduced: $1.00 and $1.10 on one ex-date.
2. **Which observation is used for session t.** The earliest stored dividend observation fetched after t's close. It is normally that night's derive run, a few hours after the close. A catch-up derive for an older t still uses that earliest post-close observation, never a later one, so a correction published later cannot reach back. If no observation was fetched within one session after t's close, the reading records "dividends observed late (<fetch time>)" in its provenance.
3. **Declared by the close.** EODHD gives a declaration date but no release time. A declaration dated on session t is therefore treated as unknown on t and effective from the next session. A row counts for t only if its declaration date is strictly before t. A row without a declaration date counts only once its ex-date is on or before t.
4. **The schedule.** The schedule for t is the Finder's `schedule()`: the admitted declared dividends plus regular projections from the last paid regular dividend. The rows used, the projections and their versions are stored per session.

Tests:
- an amendment next to two genuinely distinct payments on one ex-date
- a declaration dated on the session, which takes effect at the next session
- a correction observed after the first post-close observation, which is not used
- a catch-up derive that uses the earliest post-close observation

### Realized vol: delayed vs gap (finding 20)

Realized fields live in their own row, `option_vol_realized`, written once per session and method, separately from the surface rows.

- **Not stored yet (retryable).** The chain session's own close is not yet in `asset_prices`. The card shows "realized vol for <session> not stored yet". The next run retries.
- **Confirmed gap (final, stored with its reason).** A close inside the window is missing, an NYSE session per the Desk's XNYS calendar, while a later close is stored. The windows that need that close are null with "a close is missing on <date>". The others are stored.

Replay test: derive a session, change the `asset_prices` history (a restated adjustment), and derive the stored session's realized fields again from `option_vol_closes`. The result is identical.

## Collection, derive and status flow (finding 21)

1. **Collect.** The collector gains `--result-file PATH`. It writes its existing `Result` as one bounded JSON object: state, expected session, observed session, detail, requests, and `complete`, without prices or names. It still exits 0. The workflow passes `$RUNNER_TEMP/option_snapshot_result.json` to the collector and the derive step.
2. **Record status.** The derive step first writes one `option_vol_status` row in its own transaction, whatever happens next. The row holds:
   - run time
   - expected session (`api.calendar.last_completed_session` at run time)
   - the collector's state and detail, or `no_result` when the file is missing (a timeout or crash)
   - then, per session it touched, the derive outcome: `derived`, `retry` with its reason, `final` with its reason, or `derive_error`

   `held` with detail `disabled`, `no_options_token` or `no_private_store`, `already_stored`, `stored_partial` followed by a retryable derive failure, and `no_result` are all distinct, tested outcomes.
3. **Derive.** `python -m src.market_data.option_vol` derives the complete archived sessions that have no `pc-v1` daily row:
   - Newest first, at most 10 a run.
   - Each session's surface rows are written in **one transaction**, so a session is either fully present or absent.
   - A retryable null writes no surface rows, so the next run retries. Retryable nulls: missing spot, stale curve, no dividend observation, or an unreadable or mismatched asset.
   - A final null is stored with its reason and never retried under this method. Final nulls: no bracket, an ambiguous crossing, no market forward, or pair forwards that disagree.
4. **Publish.** `validate_db.py` checks the tables:
   - value ranges
   - keys, with one daily row per session and method
   - every point's bracket refers to stored contracts
   - every reading refers to its input rows

   They are advisory: a failure warns and never blocks the publish. The API worker rebuilds the `vol` item with each generation.

**Workflow change** (the owner approves it):
- `refresh-data.yml` gets a new full-mode step after the collector and after "Store allocation price histories". It is `continue-on-error`, with a 10-minute timeout, and its env carries `EODHD_OPTIONS_TOKEN`, `OPTION_SNAPSHOT_REPO` and `OPTION_SNAPSHOT_GH_TOKEN`. The collector step gains the result-file argument.
- The derive module reads the token only through `option_snapshots.options_token()` and builds its archive through `option_snapshots.store_from_env()`. So `test_no_other_module_reads_the_collector_token` (the only module naming `EODHD_OPTIONS_TOKEN` stays `option_snapshots.py`) passes unchanged.
- `test_the_three_secrets_appear_only_in_that_step` changes to name exactly two steps, the collector and the derive, and keeps every other step free of the three secrets.

## Method pc-v1: the exact math

Calendar days count from the chain's session to expiry; τ = days / 365 (ACT/365). Expiries under 7 days are never used. Thresholds marked **[frozen at calibration]** are frozen by the owner from the calibration report before any `pc-v1` row is written (see Calibration). The value given is the proposal.

**Step 1, screen quotes** as in Inputs.

**Step 2, forward per expiry (finding 17).**
- Run `calibrate_all` with the stored dividend schedule and curve. It uses de-Americanized put-call parity on up to 3 strikes nearest the dividend-adjusted forward (`PAIRS_PER_EXPIRY`), each pair's legs screened. It returns the median forward, the pair count and each solved pair's (strike, common sigma), but not the individual pair forwards.
- So `pc-v1` re-solves each solved pair:
  - Same strike, the same screened legs (the first call and put at that strike after `single_bounds_ok`, `_spread_ok(PAIR_SPREAD)` and `_informative`, in the chain's stored order), same inputs, through `pair_forward_gen` and `options_math.drive`.
  - The re-solved sigma must equal `calibrate_all`'s within 1e-12. Otherwise the expiry is a final null "pair re-solve mismatch".
  - Each pair's strike, leg contract IDs, forward and sigma are stored in `option_vol_pair`.
- The Finder's code is imported and not changed.
- The expiry's forward is accepted only if all three hold:
  - the carry source is `market`
  - at least 2 pairs solved
  - (max pair forward − min pair forward) ≤ **0.0005 × spot** [frozen at calibration]
- Otherwise it is a final null with its reason: "fewer than 2 parity pairs", "parity forwards disagree by X bp", or "solver outside its validated domain".
- Tests: ranges just below, exactly at (accepted) and just above the limit.

**Step 3, implied vol per contract.**
- Out-of-the-money contracts only: puts with K < F, calls with K ≥ F.
- Each mid is inverted with `iv_american` on the dividend-exact lattice, or with `iv_european` where the library proves early exercise cannot matter.
- A solver failure drops that contract with its reason.
- Delta is the undiscounted forward Black-76 delta at that vol:

    d1 = (ln(F/K) + σ²τ/2) / (σ√τ),   Δcall = N(d1),   Δput = N(d1) − 1

**Step 4, points on each expiry (findings 14, 25).**
- **25-delta put / call.**
  - Order the expiry's surviving OTM puts (calls) by strike.
  - A crossing is a contract whose delta equals the target within 1e-9, or an adjacent pair whose deltas straddle −0.25 (+0.25).
  - There must be **exactly one** crossing; otherwise the point is a final null, "ambiguous 25-delta crossing (n)" or "no 25-delta crossing".
  - The crossing pair's two strikes may be at most **2% of F** apart [frozen at calibration].
  - Vol is interpolated linearly in delta between them.
- **ATM.** A strike equal to F within 1e-9 × F is used directly. Otherwise use the nearest surviving put below F and call at or above F, at most **1% of F** apart [frozen at calibration], interpolated linearly in ln(K/F) at 0.
- No point is extrapolated. A missing bracket is a final null with its reason.

**Step 5, constant maturity** at T* = 30, 91 and 182 days.
- An expiry exactly on T* with the point is used alone.
- Otherwise take the nearest expiry on each side that has the point, each within ±15 days of T* for 30, ±30 for 91 and ±60 for 182 [frozen at calibration], and interpolate total variance w = σ²τ linearly in τ:

    w* = w1 + (w2 − w1)(τ* − τ1)/(τ2 − τ1),   σ* = √(w*/τ*)

- If w2 < w1 − 1e-6, the tenor point is a final null: "decreasing interpolated total variance". These are mids from two interpolations, so this is a data-quality stop, not a claim of executable calendar arbitrage.
- Every point stores its bracket expiries, contracts, strikes, deltas, vols and weights.

**Skew sign.** Skew = 25-delta put vol − 25-delta call vol, in vol points. It is positive when puts are richer, the usual state of equity index options.

**The protection put.**
- **Eligible:**
  - expiry 23 to 37 calendar days out
  - its expiry's forward accepted in step 2
  - |Δ| between 0.20 and 0.30
  - passing the screen and the 10% spread
- **Choice:** the expiry nearest 30 days (tie: the later), then the delta nearest −0.25 (tie: the tighter relative spread, then the lower contract ID).
- It comes from the whole archived chain, so the eligible universe is the full chain.
- **OWNER DECISION 3:** stored and shown:
  - contract, expiry and days, strike
  - delta and vol
  - the closing bid and ask, as quoted
  - the spread in dollars and as % of mid
  - the mid, and the mid as % of spot
- None eligible: "not available: no 23–37-day put between 20 and 30 delta with a tight quote."

## The card's numbers (v1)

Vols are annualized percentage points throughout the `vol` block. The existing `/technicals.realized_vol.value` stays a fraction, and the block says so in its `units` field. The card shows **one session**: the newest session with a stored `pc-v1` daily row. A field withheld or null for that session says so; it never falls back to an older session's value.

| Card label | Field | Definition (pc-v1) |
| --- | --- | --- |
| Puts vs calls · 1 month out | `skew_25d_1m_pts`, `iv_25d_put_1m`, `iv_25d_call_1m` | 30-calendar-day 25-delta put vol minus call vol |
| What protection costs | `protection` | The put above, with its quote |
| What options expect vs what happened | `atm_iv_1m` vs `realized_21d` | "SPY 30-calendar-day ATM implied vol" against "SPY trailing 21-session realized vol (dividend-adjusted closes)", both annualized. The source line says this can differ from Overview's S&P 500 figure. `realized_20d` stays as an alias of `realized_21d` for the current card. The UI's "the last 20 days delivered" becomes "the last 21 sessions' realized vol". |
| 1 month · 3 months · 6 months | `term.1m/3m/6m`, `realized.3m/6m` | ATM vol at 30, 91 and 182 days, each tenor rendered on its own (one null tenor never hides the others). Realized over 63 and 126 returns under Advanced. |
| Advanced | `provenance` | Chain session, asset and SHA-256, method, input dates and versions, cross-check results per tenor, rejected rows by reason |

**Not in v1 (OWNER DECISION 4):** `skew_pct_2y`, `skew_pct_n`, `skew_trend`, `skew_chg_21`, `skew_series` and `history_from` are served as null with the reason `"history not served in pc-v1"`. The card omits the "where it sits" line and the trend sentence. All fields are additive; none is renamed. `/vol` and the S&P `/technicals` block read the same generation-pinned worker result.

## Cross-check against EODHD's own IV (finding 19)

EODHD sends an IV per contract (`implied_vol` after `finder_row`; its unit is confirmed by calibration). The check runs **per tenor**:

1. **Population.** All unique contract IDs contributing to that tenor's ATM, 25-delta put and 25-delta call points, across both bracket expiries. That is up to 12 contracts, and as few as 3 on exact hits. Contracts without an EODHD IV are counted and left out.
2. **Sample minimum first.** Fewer than 4 compared contracts → **unavailable**. The tenor's values are shown, labelled "not cross-checked (n contracts)".
3. Otherwise compute the median absolute difference in vol points:
   - **Passed:** median ≤ **3** [frozen at calibration].
   - **Flagged:** above it. Only that tenor's fields are withheld, with "our surface and EODHD's disagree by X points at <tenor>".
     - A flagged 30-day tenor withholds skew, both 25-delta wings, ATM 1m and the implied-vs-realized line.
     - A flagged 91- or 182-day tenor withholds only that term point.

**The put** never loses its quote fields: contract, expiry, strike, bid, ask and spread are stored market values. Its delta and vol are our calculation, always labelled "calculated". When that put's own EODHD IV differs from ours by more than the threshold, they carry "differs from EODHD's by X points" and stay shown (OWNER DECISION 3).

Every tenor's status, population, count and median are stored. v2 decides how flagged sessions enter any ranking.

## Empty, partial and stale states

Freshness is computed when the route answers: the newest daily row's session against `api.calendar.last_completed_session(now)`. So a frozen database ages on screen even when the worker's generation is unchanged. The "why" comes from the newest `option_vol_status` rows.

| Situation | What the viewer sees |
| --- | --- |
| Collector `held disabled`, no reading stored | "SPY option collection is switched off." |
| Collector `held no_options_token` / `no_private_store`, no reading | "SPY option collection is not configured." |
| Collecting, no reading derived yet | "Collecting SPY option snapshots; the first reading follows the next full refresh." |
| Newest reading is the last completed session | All values, stamped "SPY chain, close of <session>" |
| Newest reading 1 to 3 sessions old | All values, labelled "as of <session> close", plus why. Examples: "collection is switched off" (disabled after an older reading), "the <date> chain was partial", "collection stopped after 4 attempts", "the <date> reading is waiting on <input>", "the refresh did not report" (`no_result`) |
| More than 3 sessions old | Values withheld: "The SPY chain has not updated since <session>", with the same why |
| A field is a final null, or withheld by the cross-check, for that session | That stat alone reads "not available" or "withheld" with its reason; the others show |

The card stays for the S&P 500 only. A stock's Technicals page keeps its "not available for this instrument" state.

## Storage and lineage

Raw chains stay in the private archive: about 10,000 rows a session would roughly double the public 30 MB database within a year. Public tables:

| Table | Key | Holds |
| --- | --- | --- |
| `option_vol_daily` | session, method | asset name and SHA-256, input row references (spot fetch, curve dates, dividend observation id, closes snapshot), the protection put, cross-check per tenor, rejected-row counts, `computed_at` |
| `option_vol_expiry` | session, method, expiry | days, rate, discount factor, forward, pairs solved, pair-forward range, residual yield, dividends owed, quotes kept |
| `option_vol_pair` | session, method, expiry, strike | leg contract IDs, mids, pair forward, sigma |
| `option_vol_point` | session, method, tenor or expiry, point | value or null, reason, final or retryable, bracket expiries, contracts, strikes, deltas, vols, weights |
| `option_vol_realized` | session, method | 21/63/126-return realized vols or nulls with reasons |
| `option_vol_closes` | session, method, close date | the adjusted close used, provider |
| `option_vol_inputs` | session, input | spot raw close and the curve observations used, with fetch time and provider |
| `spy_dividend_obs` | observation id, row | every raw `/div` row of each fetch, with fetch time |
| `option_vol_status` | run | as in the status flow |

Rows are never edited in place. A method change gets a new method name. The API reads one method, named in code. The daily rows hold observations only, never ranks, counts or trends, so later history can never make a stored row wrong (finding 22). v2 builds its percentile and trend in the worker from these rows.

## Calibration and freezing (findings 17, 22, 25)

`scripts/option_vol_calibrate.py` is read-only: it writes no table. The owner runs it on the PR 1 branch against the archive; it needs the archive credentials, which only the owner and the workflow hold. It needs at least 10 complete collected sessions. It prints counts and distributions only, no prices:

- pair-forward range, in bp of spot, by tenor bucket and relative spread
- the rejection rate at 3, 5 and 10 bp
- 25-delta and ATM point coverage by tenor at the proposed gap limits and at ×0.5 and ×2
- tenor windows hit or missed
- ambiguous-crossing and decreasing-variance counts
- EODHD's IV unit
- the cross-check median distribution per tenor
- protection-put availability

The owner freezes the bracketed values from that report in PR 1's last commit, `PC_V1` in one constant block. Until those values are frozen, `option_vol` writes nothing (status `derive_error: pc-v1 not frozen`). Every `pc-v1` row is therefore written under one definition. Changing a value later means a new method name.

## Tests and verification

Committed test data is invented (`.claude/rules/test-data.md`). Real-session evidence goes to the project's private files, with summary statistics in the PR.

**Independent pricing check (`tests/test_option_vol.py`).**
- A synthetic chain priced by an independent American pricer (QuantLib, already used by the options bench tests).
- It has a discrete dividend 1 day and 20 days ahead, a known sloped smile, and separate put and call term structures.
- Tolerances are fixed before any run:
  - forward within 1e-4 × spot
  - each wing and ATM within 0.10 vol points
  - skew sign right
  - variance interpolation exact to 1e-9
  - protection put ID exact
- Comparison chains with no dividend input, and with the schedule dropped, must show the difference the dividend makes.

**Edges.**
- Quotes: a mixed-date chain, a stale ask on one contract, an unparseable stamp, an early-close session.
- Points: exact strike and delta hits; two separate 25-delta crossings (ambiguous); widely separated brackets just inside and outside each gap limit; decreasing total variance at the 1e-6 boundary; a missing wing.
- Forwards: pair-forward ranges below, at and above the limit; pair re-solve agreement.
- Cross-check: per-tenor withholding, n = 3 unavailable vs n = 4 checked.
- Positive skew from a richer-puts chain.
- The put's eligibility when its expiry's forward fails.
- Dividends: every case in "Dividend knowability".
- Realized: the cases in "delayed vs gap", plus the replay.
- Writes: atomic (a failure mid-session leaves nothing); retryable vs final nulls; deterministic numeric columns on two runs (`computed_at` excluded); refusal to write before freeze.

**Stress and missing data (finding 24).** Synthetic chains with stressed vols (ATM 45%, steep skew) and with a missing 25-delta call wing run end to end through derive, worker and both routes. That is enough for launch. The first real stressed session (VIX close above 30) and the first real missing-wing session are recomputed and hand-checked when they first occur after launch, as a tracked follow-up, not a launch gate.

**Pipeline.**
- The derive step runs against a fake archive and fake result files: checksum refusal, newest-first order, the 10 cap, every collector and derive outcome above, one count line with no prices, and exit 0 on every end.
- The collector's `--result-file`: written on every `Result` path, bounded size, no secrets or prices.

**API and web.**
- Every state above on both routes, including a frozen database across a session close and a disabled collector after an older reading.
- §12.7 and §12.13 updated, plus `tests/desk_contract.py`, `web/src/data/schema.ts`, `types.ts`, fixtures (invented values), the e2e Desk spec, Build Notes, `scope.ts` and the README line.
- The prototype leaves `prototypes/` and the registry together.

**Real-data acceptance before PR 2 opens.**
- The 10 or more calibration sessions.
- Every point recomputed from the archived rows by an independent script (its own parity, inversion and interpolation, not `option_vol`).
- One session hand-checked end to end.
- VIX is shown as context only, with no pass/fail bound: it is an SPX variance strip, not SPY ATM vol.

## Owner decisions

| # | Decision | Status |
| --- | --- | --- |
| Approval | The plan and its method | Open |
| 1 | Realized series | **Decided 2026-12-07:** SPY on both sides, dividend-adjusted closes |
| 2 | Unverified history | **Superseded by 4:** v1 uses no history; collected readings accrue for v2 |
| 3 | Publish the protection put's bid and ask | **Decided 2026-12-07:** bid, ask, strike, expiry, delta and spread width |
| 4 | Scope | **Decided 2026-12-07:** v1 = today's readings only. Percentile, trend, backfill and history probe go to a later version built from v1's stored readings. |
| Freeze | The bracketed thresholds, from the calibration report | Before PR 1 merges |
| Then, each separately | `OPTION_SNAPSHOT_ENABLED` to `true` (recommended now); the workflow step and credential-test change; merges; the Render deploy after a full refresh has written the tables | |

## Effort, sequencing and risks

| Step | Work | Effort | Gate |
| --- | --- | --- | --- |
| Now | Owner switches collection on | minutes | Owner |
| PR 1, data | Collector result file, inputs, method, tables, `Store.read`, derive step, status, validation, calibration script, tests | 5 to 6 days | Calibration run on ≥ 10 sessions, freeze, review, workflow approval, merge |
| PR 2, serving | Worker item, both routes, contract and spec, card, docs, acceptance | 3 to 4 days | Acceptance, review, merge, Render deploy |

**Risks:**
- **Sparse 6-month quotes** leave that tenor null on some days (shown as not available).
- **Lattice cost:** a 10-session catch-up run is measured in PR 1 against the 10-minute step timeout, and the cap is lowered if needed.
- **`api/calendar`'s holiday table runs through 2027.** `eod_session`, the collector's session check and the answer-time staleness count all stop naming sessions on 2028-01-01 unless it is extended. That is a repo-wide follow-up, not this card's; v2's availability date needs the same extension.

## Review findings and where they are answered

| Finding | Answered in |
| --- | --- |
| 01 mixed-date quotes | Inputs (option quotes), Tests (edges) |
| 02 dividends and forward | Dividend knowability, Method step 2 |
| 03 historical dating | Out of scope (decision 4) |
| 04 backfill universe | Out of scope (decision 4) |
| 05 spot, curve | Inputs (spot; curve refusal is the derive step's) |
| 06 protection put | Method (protection put) |
| 07 cross-check | Cross-check |
| 08 states | States, Status flow |
| 09 reader, lineage | Inputs, Storage |
| 10 implied vs realized | Inputs, Card numbers |
| 11 acceptance | Tests |
| 12 percentile, trend | Out of scope (decision 4); fields null with reason |
| 13 quota, workflow | What exists today (quota), Workflow change |
| 14 interpolation, spec | Method steps 4–5, Tests |
| 15 conventions | Method step 3, Skew sign |
| 16 dividend knowability | Dividend knowability |
| 17 parity agreement | Method step 2, Calibration |
| 18 backfill widening | Out of scope (decision 4); the put uses the full chain |
| 19 cross-check withholding | Cross-check |
| 20 realized lineage | Realized vol: delayed vs gap; Storage |
| 21 collector status | Status flow |
| 22 immutable rows, calibration | Storage (observations only), Calibration and freezing |
| 23 percentile date | Out of scope (decision 4); calendar risk noted |
| 24 current-only acceptance | Tests (stress and missing data) |
| 25 crossings, variance wording | Method steps 4–5 |
| 26 quota, token, decoder | Inputs (decoder), Workflow change (token), no backfill quota |

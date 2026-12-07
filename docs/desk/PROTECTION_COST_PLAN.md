# Plan: protection-cost card on Desk › Technicals

Status: **revision 2, proposed, awaiting the owner's approval** (2026-12-07). Nothing here is built. Method name: `pc-v1`. Revision 1 (commit `837a1aa`) had an outside review: REQUEST CHANGES, 2 P0, 9 P1, 3 P2, 1 P3. This revision answers every finding; the table at the end maps each finding to the section that answers it. The review's three owner questions were answered on 2026-12-07 and are folded in (marked **OWNER DECISION**): realized vol on SPY, launch without unverified history, publish the put's bid and ask.

## Summary

The card "What protection costs right now" is empty because no SPY option data has ever been collected: the daily collector exists on `main` but its switch, `OPTION_SNAPSHOT_ENABLED`, is off (the 2026-12-06 full refresh logged `held ... detail=disabled`). The API answers the card's `vol` block with "needs stored SPY option snapshots and a versioned skew method", and the page prints that reason.

The plan has four parts:

1. **Collect.** Turn the existing collector on, so one full SPY chain a session lands in the private archive.
2. **Derive.** A new refresh step turns each stored chain into a small set of numbers under a named method (`pc-v1`), with every input and every interpolation bracket recorded, in three new database tables keyed by session and method.
3. **Backfill, only if proven equivalent.** Pull SPY history back to Q4 2023 from EODHD's historical options endpoint, but only if a Phase 0 probe proves that endpoint reconstructs a session's chain the way the daily collector sees it. If it cannot, history is not filled: the card launches with current readings and the percentile accrues (OWNER DECISION 2).
4. **Serve.** A worker item reads the tables and fills the `/technicals` `vol` block and `GET /vol`; the card's live layout, which is already built, shows it with dated stamps.

Effort: about 11 to 14 working days of build in two PRs, plus the backfill's elapsed time if it goes ahead. The serving PR touches `TechnicalsPage.tsx`, so it starts after PR 87 merges.

## What exists today

| Piece | Where | State on 2026-12-07 |
| --- | --- | --- |
| Live card layout | `web/src/screens/desk/technicals/TechnicalsPage.tsx` `VolCard` | Built. Reads `skew_25d_1m_pts`, `skew_pct_2y`, `skew_trend`, `atm_iv_1m`, `realized_20d`, `term.1m/3m/6m`, `source`, `history_from`. Prints the served reason today. |
| Field shape | `docs/desk/DESK_FRAME3_SPEC.md` §12.13 "Vol" and the `vol` row of §12.7 | Deferred in §12.13; awaiting in §12.7. |
| Awaiting reason | `api/desk_envelope.py` `VOL_REASON` | Served for `/technicals` `vol` and `GET /vol`. |
| Daily chain collector | `src/market_data/option_snapshots.py`, step in `refresh-data.yml` (full mode) | Merged dormant 2026-11-05 (`1a433a6`). Writes every SPY contract's EODHD attributes object (gzip JSON lines plus a manifest with session, per-row session histogram, checksum and completeness) to monthly releases in the private archive repository. Its `Store` can list manifests and add assets but has no operation that reads a raw chain back. Switch off. |
| Option library | `src/desk/options_finder.py`, `src/desk/options_math.py` | The Finder's accepted Tier 1 code: `quote_screen` (standard contract, bid/ask sanity, both sides from the session), `build_curve` (latest stored DGS3MO/DGS2/DGS5 on or before the session), `normalize_dividends` and `schedule` (declared plus projected regular dividends), `calibrate_all` (market forward per expiry from de-Americanized parity with the dividend schedule), `iv_american`, `iv_european`, Black-76. |
| Realized volatility | `src/analytics/technicals.realized_vol` | Shared: 100 × √252 × sample s.d. (ddof 1) of 21 daily log returns from 22 contiguous closes; null when any close is missing. Used by Overview's VIX tile. |
| Prototype card | `web/src/screens/desk/prototypes/ProtectionCard.tsx`, `proto-protection.json` | Hidden since 2026-11-16 (`shown: false`). The target design. |

EODHD's options add-on serves the current chain at `/mp/unicornbay/options/contracts` and history at `/mp/unicornbay/options/eod` (coverage from Q4 2023; 10 marketplace calls a request; 100,000 calls a rolling 24 hours, shared with the Options lens and the Finder) ([EODHD options guide](https://eodhd.com/financial-academy/stocks-data-analysis-examples/options-data-api-guide), read 2026-12-07). Dividends come from `/div/SPY.US` and raw daily closes from `/eod/SPY.US` (1 call each), both already wrapped in `api/providers/eodhd.py`.

## Inputs and their provenance

Every input is stored with its provider, its own date and its value, so each number on screen traces to stored rows.

| Input | Source | Rule | Missing or bad |
| --- | --- | --- | --- |
| Option quotes | The session's complete chain in the private archive (collected), or a proven-equivalent backfill asset | Each row passes the Finder's `quote_screen`: standard SPY contract symbol, bid ≥ $0.01, ask ≥ bid, and **both `bid_session` and `ask_session` equal the chain's session** (via `api/providers/market.eod_session`; an unparseable stamp fails). Then a relative spread of at most 10% of mid (`2(ask − bid) ≤ 0.10 (ask + bid)`, the Finder's `PAIR_SPREAD`) and the Finder's `_informative` test. Rejections are counted per reason | A row that fails is dropped and counted; it can never feed a point or the displayed put |
| Spot | EODHD `/eod/SPY.US` **raw `close`** (not `adjusted_close`) for the chain's session: the share basis of listed strikes and premiums | Fetched by the derive step (1 request a run) and once over the range by the backfill; stored with provider and date | Retryable null: "SPY close for <session> not stored yet" |
| Treasury curve | Stored FRED DGS3MO, DGS2, DGS5 through the Finder's `build_curve` | The latest observation of each on or before the session (bond-market holidays fall back to the prior day) and **at most 7 calendar days old** (`CURVE_STALE_DAYS`); dates and values stored | Retryable null: "Treasury curve older than 7 days" |
| Dividends | EODHD `/div/SPY.US`, stored as raw rows in a small public table `spy_dividends` | Knowable on session t: a row counts only if its declaration date is on or before t; rows without a declaration date count only once their ex-date is on or before t. The schedule for t is the Finder's `schedule()`: those declared dividends plus regular projections from the last paid regular dividend. The schedule used per expiry is stored | Retryable null: "SPY dividend history not stored" |
| Realized closes | **OWNER DECISION 1: SPY on both sides.** Dividend-adjusted SPY closes (EODHD `/eod/SPY.US` `adjusted_close`, stored with provider and date), so an ex-dividend drop is not counted as a move. Overview's VIX tile keeps its S&P 500 series | The shared `realized_vol`, 21 returns ending on the chain's session | Final null for that field: "a close is missing in the 22-session window" |

## Collection, derive and catch-up flow

1. **Collect.** The collector (unchanged) stores the last completed session's full chain. EODHD publishes it after midnight UTC, so the first full refresh of the next morning picks it up.
2. **Record the collection state.** The derive step reads the collector's run result and the archive inventory and stores, in `option_vol_status`: the newest session attempted, its outcome (`stored`, `partial`, `attempts_exhausted`, `disabled`, `not_configured`, `provider_error`), and the last session with a usable reading. The card uses this to explain any gap (see States).
3. **Derive.** `python -m src.market_data.option_vol` reads chains through a new `Store.read(asset)` that verifies the asset's SHA-256 against its manifest before use (refusing on mismatch). It handles the newest unprocessed complete session first, then older ones, at most 40 sessions a run. Each session's rows in all three tables are written in **one transaction**: a session is either fully present or absent. A retryable null (missing spot, stale curve, no dividend rows, unreadable asset) writes nothing, so the next run retries; a final null (no bracket, non-monotone deltas, no market forward) is stored with its reason and never retried under this method.
4. **Publish.** `validate_db.py` checks the tables (ranges, keys, one daily row per session and method, every point's bracket references existing contracts), then the refresh publishes as today, and the API worker rebuilds the `vol` item with each generation.

Throughput: 504 sessions at 40 a run take at least 13 successful full refreshes (about a week at two a day). Download completion, derive completion and card readiness are reported as separate dates.

The workflow step is a new `refresh-data.yml` step after the collector, full mode only, `continue-on-error`, 10-minute timeout, with `EODHD_OPTIONS_TOKEN`, `OPTION_SNAPSHOT_REPO` and `OPTION_SNAPSHOT_GH_TOKEN`. `tests/test_option_snapshots.py::test_the_three_secrets_appear_only_in_that_step` pins those secrets to the collector step today; PR 1 changes it to name exactly two steps (collector and derive) and to keep every other step free of them. Both are workflow changes for the owner's approval.

## Backfill: only if proven equivalent

**Phase 0 probe** (the owner runs it; counts and contract IDs only, no prices printed). It must establish, on at least 5 sessions that overlap collected chains (so collection must run for a week first) and 5 older sessions:

1. **Row identity and dating.** Which field of a historical record names the observation session (the JSON:API `id` or a date field), and how it relates to `tradetime`, `bid_date` and `ask_date`. The backfill preserves the wrapper `id`, which the collector discards today.
2. **Quoted but untraded contracts.** Whether a contract with a two-sided quote but no trade on the session is returned; a `tradetime` filter can omit it.
3. **Equivalence on overlap sessions.** For the same session from both endpoints: the same contract set within the method's expiry and strike neighbourhoods, the same bid/ask and their sessions, the same eligible brackets, and derived outputs within 0.25 vol points.

If any of the three fails, the backfill does not run, and history accrues from collection only. **OWNER DECISION 2:** the card then launches with current readings, and the percentile shows the date it becomes available ("Percentile from <date>: needs 378 of the last 504 sessions; has n"), the date being the session on which n would reach 378 if every session from now on is eligible. No vendor-method history is used under `pc-v1`.

**If it runs.** For each session:

1. Discover the expiries listed on that session (not by projecting today's calendar), then request expiry by expiry, type by type, partitioned by strike so no query reaches EODHD's 10,000-row offset cap; verify each partition's terminal page and de-duplicate by `id`.
2. Start from a strike neighbourhood around spot and **widen** strikes and expiries until each `pc-v1` point (ATM, 25-delta put, 25-delta call at 30, 91 and 182 days, and the protection put) has a valid bracket after screening, or a documented limit is reached (strikes 50% to 150% of spot; expiries 7 to 250 days).
3. Archive the rows as `SPY-options-bf-<session>-aNN` assets with a manifest recording the queries, partitions, terminal-page evidence and coverage. The `Store` learns this asset pattern; backfill assets never overwrite or mix with collected chains.

A later method may need data a backfill never fetched; any method cutover is gated on a check that the archive covers that method's inputs for the sessions it restates.

**Quota.** Phase 0 measures requests and runtime per usable session before any estimate is trusted (rev 1's 9,000 requests is a guess). The backfill keeps its own request counter in its progress manifest across restarts, stops for the day at 2,500 requests (25,000 calls, a quarter of the window) so the collector's at most 200 requests and the Finder keep headroom, stops on 429 or 402, and commits progress per session.

## Method pc-v1: the exact math

Calendar days count from the chain's session to expiry; τ = days / 365 (ACT/365). Expiries under 7 days are never used.

**Step 1, screen quotes** as in Inputs.

**Step 2, forward per expiry** with the Finder's `calibrate_all`: the dividend schedule and curve above, de-Americanized put-call parity on up to 3 strikes nearest the dividend-adjusted forward (`PAIRS_PER_EXPIRY`), each pair's legs screened. `pc-v1` accepts an expiry's forward only when the carry source is `market`, **at least 2 pairs solved**, and the pair forwards' range is at most 0.05% of spot. Otherwise the expiry is a final null with the reason ("fewer than 2 parity pairs", "parity forwards disagree by more than 5 bp", "solver outside its validated domain"). The residual yield the Finder reports is stored.

**Step 3, implied vol per contract.** Out-of-the-money contracts only: puts with K < F, calls with K ≥ F. Each mid is inverted with `iv_american` on the dividend-exact lattice, or `iv_european` where the library proves early exercise cannot matter; a solver failure drops that contract with its reason. Delta is the **undiscounted forward Black-76 delta** at that vol (not the Finder's carry-adjusted `european_delta`):

    d1 = (ln(F/K) + σ²τ/2) / (σ√τ),   Δcall = N(d1),   Δput = N(d1) − 1

**Step 4, points on each expiry.**

- **25-delta put / call.** Order the expiry's surviving OTM puts (calls) by strike. Deltas must be strictly monotone in strike across the bracket and its neighbours; otherwise the point is a final null ("non-monotone deltas"). A contract whose delta equals the target within 1e-9 is used directly. Else take the adjacent pair whose deltas straddle −0.25 (+0.25) and interpolate vol linearly in delta. The two strikes may be at most 2% of F apart.
- **ATM.** A strike equal to F within 1e-9 × F is used directly. Else the nearest surviving put below F and call at or above F, at most 1% of F apart, interpolated linearly in ln(K/F) at 0.
- No point is extrapolated. A missing bracket is a final null with its reason.

**Step 5, constant maturity** at T* = 30, 91 and 182 days. An expiry exactly on T* with the point is used alone. Else the nearest expiry on each side with the point, each within ±15 days of T* for 30, ±30 for 91 and ±60 for 182, and total variance w = σ²τ interpolated linearly in τ:

    w* = w1 + (w2 − w1)(τ* − τ1)/(τ2 − τ1),   σ* = √(w*/τ*)

If w2 < w1 (decreasing total variance), the tenor point is a final null with a "calendar arbitrage" diagnostic. Every point stores its bracket expiries, contracts, strikes, deltas, vols and weights.

**Skew sign.** Skew = 25-delta put vol − 25-delta call vol, in vol points: positive when puts are richer, the usual state of equity index options.

**The protection put.** Eligible: expiry 23 to 37 calendar days out, |Δ| between 0.20 and 0.30, passing the screen and the 10% spread. Choose the expiry nearest 30 days (tie: the later), then the delta nearest −0.25 (tie: the tighter relative spread, then the lower contract ID). It is a real quote at the session's close, so it traces to one stored row. **OWNER DECISION 3: publish the actual quote.** Stored and shown: contract, expiry and days, strike, delta, vol, the closing **bid and ask** (original quote values), the spread width in dollars and as % of mid, the mid, and the mid as % of spot. None eligible: "not available: no 23–37-day put between 20 and 30 delta with a tight quote."

## The card's numbers

Vols are annualized percentage points throughout the `vol` block (the existing `/technicals.realized_vol.value` stays a fraction; the block says so in its `units` field).

| Card label | Field | Definition (pc-v1) |
| --- | --- | --- |
| Puts vs calls · 1 month out | `skew_25d_1m_pts`, `iv_25d_put_1m`, `iv_25d_call_1m` | 30-calendar-day 25-delta put vol minus call vol |
| What protection costs | `protection` | The put above |
| What options expect vs what happened | `atm_iv_1m` vs `realized_21d` | Labelled "SPY 30-calendar-day ATM implied vol" against "SPY trailing 21-session realized vol (dividend-adjusted closes)", both annualized. This can differ from Overview's S&P 500 realized figure, and the card's source line says so. `realized_20d` stays as an alias of `realized_21d` for the current card; the UI's "last 20 days delivered" becomes "the last 21 sessions' realized vol" |
| 1 month · 3 months · 6 months | `term.1m/3m/6m`, `realized.3m/6m` | ATM vol at 30, 91 and 182 days, each tenor rendered on its own (one null tenor never hides the others); realized over 63 and 126 returns under Advanced |
| Skew · where it sits | `skew_pct_2y`, `skew_pct_n`, `history_from` | Window: the 504 NYSE sessions ending on the chain's session, inclusive. Eligible: same method, skew not null, cross-check not flagged. Percentile = eligible values ≤ today's ÷ eligible count n, today included. Served with "n of 504" only when n ≥ 378; otherwise "Needs 378 of the last 504 sessions; has n." |
| (sentence under skew) | `skew_trend`, `skew_chg_21` | Today's skew minus the eligible value exactly 21 NYSE sessions earlier; null if either is absent. Above +1.0 "rising", below −1.0 "falling", otherwise (±1.0 included) "steady" |
| Advanced | `skew_series`, `provenance` | The two-year daily line with gaps left as gaps; the chain session, asset, method, input dates, counts of rejected rows by reason |

All fields are additive; none is renamed. `/vol` and the S&P `/technicals` block read the same generation-pinned worker result.

## Cross-check against EODHD's own IV

EODHD sends an IV per contract. Same session, same contracts: the contracts in the 30-day ATM and 25-delta brackets (up to 8). Units normalized (Phase 0 confirms EODHD's unit), absolute differences, median. Status: **passed** (median ≤ 3 vol points, at least 4 contracts compared), **flagged** (above 3), **unavailable** (fewer than 4). A flagged session keeps its protection put (a raw quote), withholds its surface-derived fields (skew, ATM, term) with the reason "our surface and EODHD's disagree by X points", and is excluded from the percentile history. The 3-point threshold is provisional: the acceptance run calibrates it before PR 2 opens, and the owner confirms the value.

## Empty, partial and stale states

Freshness is computed when the route answers, against the current last completed NYSE session (`api/calendar`), so a frozen database ages on screen even when the worker's generation is unchanged.

| Situation | What the viewer sees |
| --- | --- |
| Collection disabled, nothing stored | "SPY option collection is switched off." |
| Collector not configured | "SPY option collection is not configured." |
| Enabled, first chain not yet derived | "Collecting SPY option snapshots; the first reading follows the next full refresh." |
| Newest usable reading is the last completed session | All values, stamped "SPY chain, close of <session>" |
| Newest usable reading 1 to 3 sessions old | All values labelled historical: "as of <session> close", plus why, from `option_vol_status`: "the <date> chain was partial", "collection stopped after 4 attempts", "the <date> reading was withheld by the cross-check" |
| More than 3 sessions old | Values withheld: "The SPY chain has not updated since <session>", with the same why |
| A field is a final null for that session | That stat alone reads "not available" with its reason; the others show |
| Percentile below its floor | As in the table above |

The card stays for the S&P 500 only; a stock's Technicals page keeps its "not available for this instrument" state.

## Storage and lineage

Raw chains stay in the private archive (about 10,000 rows a session would roughly double the public 30 MB database within a year). Public tables:

| Table | Key | Holds |
| --- | --- | --- |
| `option_vol_daily` | session, method | spot (value, provider, date), curve points used, dividend schedule reference, realized windows and their closes' dates, the card fields, the protection put, cross-check status and numbers, source (`eodhd-contracts` or `eodhd-eod-backfill`), asset name and SHA-256, rejected-row counts by reason, `computed_at` |
| `option_vol_expiry` | session, method, expiry | days, rate, discount factor, forward, pairs solved, pair-forward range, residual yield, dividends owed, quotes kept |
| `option_vol_point` | session, method, tenor or expiry, point | value or null, null reason, final or retryable, bracket expiries, contracts, strikes, deltas, vols, weights |
| `option_vol_status` | run | newest session attempted, outcome, last usable session |
| `spy_dividends` | ex-date, amount | EODHD's raw dividend rows with declaration, record and pay dates |

A method change gets a new method name; rows are never edited in place. The API reads one method, named in code.

## Tests and verification

Committed test data is invented (`.claude/rules/test-data.md`). Real-session evidence goes to the project's private files, with summary statistics in the PR.

**Independent pricing check (`tests/test_option_vol.py`).** A synthetic chain priced by an independent American pricer (QuantLib, already used by the options bench tests) with a discrete dividend 1 day and 20 days ahead, a known sloped smile and separate put and call term structures. Tolerances fixed before any run: forward within 1e-4 × spot, each wing and ATM within 0.10 vol points, skew sign right, variance interpolation exact to 1e-9, protection put ID exact. A second chain with no dividend input, and one with the schedule dropped, must show the difference the dividend makes (rev 1's review reproduced 99.8277 vs 99.7855).

**Edges.** Mixed-date chain, a stale ask on one contract, an unparseable stamp, an early-close session; exact strike and delta hits; non-monotone deltas; widely separated brackets at each gap limit; decreasing total variance; a missing wing; 377 vs 378 eligible sessions; a missing 21st-prior session; exactly ±1.0 trend; a richer-puts chain giving positive skew; atomic write (a failure mid-session leaves nothing); retryable vs final nulls; determinism of every numeric column on two runs (`computed_at` excluded).

**Pipeline.** Derive against a fake archive: checksum refusal, both asset patterns, newest-first ordering, the 40 cap, status outcomes, one count line with no prices, exit 0 on every end. Backfill against a fake endpoint: partition splitting before the offset cap, terminal-page checks, `id` de-duplication, widening until brackets exist, the daily cap and restart.

**API and web.** Every state above on both routes, including a frozen database across a session close; §12.7 and §12.13 both updated; `tests/desk_contract.py`, `web/src/data/schema.ts`, `types.ts`, fixtures (invented values), the e2e Desk spec, Build Notes, `scope.ts`, the README line; the prototype leaves `prototypes/` and the registry together.

**Real-data acceptance before PR 2 opens.** At least 10 collected sessions, the live/backfill overlap sessions (if backfilled), one stressed session (a day the VIX closed above 30) and one session with a missing wing: every point recomputed from archived rows by an independent script, the cross-check distribution used to set its threshold, and one session hand-checked end to end. VIX is shown as context only, with no pass/fail bound (it is an SPX variance strip, not SPY ATM vol).

## Owner decisions

| # | Decision | Status |
| --- | --- | --- |
| Approval | The plan, its method and thresholds | Open |
| 1 | Realized series | **Decided 2026-12-07:** SPY on both sides, dividend-adjusted closes (in the stored data SPY and ^GSPC realized differed by over 1 point in 33 of 798 windows since Q4 2023, by the review's count) |
| 2 | If Phase 0 cannot prove historical equivalence | **Decided 2026-12-07:** launch with current readings, the percentile accrues and shows when it becomes available; no vendor-method history |
| 3 | Publish the protection put's bid and ask | **Decided 2026-12-07:** publish bid, ask, strike, expiry, delta and spread width |
| Then | `OPTION_SNAPSHOT_ENABLED` to `true`; the derive step and credential-test change; the backfill run; merges; the Render deploy after a full refresh has written the tables | Each separately |

## Effort, sequencing and risks

| Phase | Work | Effort | Gate |
| --- | --- | --- | --- |
| 0. Probe | Probe script; collect a week of chains first for the overlap sessions | 1 day of work, 1 to 2 weeks elapsed | Equivalence proven; otherwise launch without backfill (owner decision 2) |
| 1. PR 1, data | Inputs, method, five tables, archive reader, derive step, status, backfill script, validation, tests | 6 to 8 days | Review, workflow approval, merge |
| 2. Backfill and catch-up | Only if proven | Measured in Phase 0 | 378 eligible sessions for the percentile (the card itself launches before) |
| 3. PR 2, serving | Worker item, both routes, contract and spec, card, docs, acceptance | 4 to 5 days | Acceptance, review, merge, Render deploy |

Risks: sparse 6-month quotes leave that tenor null on some days (shown as not available); the lattice cost of up to 40 sessions a run is measured in PR 1 against the 10-minute step timeout, and the cap lowered if needed; quota contention pauses the backfill, never the collector.

## Review findings and where they are answered

| Finding | Answered in |
| --- | --- |
| 01 P0 mixed-date quotes | Inputs (option quotes), Tests (edges) |
| 02 P0 dividends and forward | Inputs (dividends), Method step 2, Tests (independent pricing check) |
| 03 P1 historical dating | Backfill, Phase 0 |
| 04 P1 backfill universe | Backfill, "If it runs" |
| 05 P1 spot, curve, provenance | Inputs (spot, curve), Storage |
| 06 P1 protection put, spreads | Method (protection put), Inputs (spread) |
| 07 P1 IV cross-check | Cross-check |
| 08 P1 states | States, Collection flow step 2 |
| 09 P1 reader, lineage, retries | Collection flow step 3, Storage |
| 10 P1 implied vs realized | Inputs (realized), Card numbers |
| 11 P1 acceptance | Tests |
| 12 P2 percentile, trend, fallback | Card numbers, Backfill |
| 13 P2 quota, throughput, workflow | Backfill (quota), Collection flow |
| 14 P2 interpolation, spec | Method steps 4 and 5, Tests (API and web) |
| 15 P3 conventions | Method step 3 (delta), skew sign, Card numbers (same pinned result) |

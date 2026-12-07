# Plan: protection-cost card on Desk › Technicals

Status: **proposed, awaiting the owner's approval** (written 2026-12-07). Nothing here is built. Method name: `pc-v1`.

## Summary

The card "What protection costs right now" is empty because no SPY option data has ever been collected: the daily collector exists on `main` but its switch, `OPTION_SNAPSHOT_ENABLED`, is off (the 2026-12-06 full refresh logged `held ... detail=disabled`). The API therefore answers the card's `vol` block with "needs stored SPY option snapshots and a versioned skew method", and the page prints that reason.

The plan has four parts:

1. **Collect.** Turn the existing collector on, so one full SPY chain a session lands in the private archive from then on.
2. **Derive.** A new step turns each stored chain into a small set of numbers under a named method (`pc-v1`), written to two new database tables keyed by session and method.
3. **Backfill.** Pull SPY history back to Q4 2023 from EODHD's historical options endpoint, so the two-year skew percentile works on day one instead of two years after collection starts.
4. **Serve.** A worker item reads the tables and fills the `/technicals` `vol` block; the card's live layout, which is already built, shows it.

Owner approvals: the method and its thresholds, one new step in `refresh-data.yml`, setting `OPTION_SNAPSHOT_ENABLED` to `true`, the backfill's use of the shared EODHD options quota, and the Render deploy at the end. The owner's 2026-12-07 decision to set licensing aside for this site is what allows the derived numbers into the public database; the raw chains stay in the private archive because of their size.

Effort: about 8 to 10 working days of build, split into two PRs, plus 3 to 4 days of quota-paced backfill running in the background. The serving PR touches `TechnicalsPage.tsx`, so it starts after PR 87 merges.

## What exists today

| Piece | Where | State on 2026-12-07 |
| --- | --- | --- |
| Live card layout | `web/src/screens/desk/technicals/TechnicalsPage.tsx` `VolCard` | Built. Reads `skew_25d_1m_pts`, `skew_pct_2y`, `skew_trend`, `atm_iv_1m`, `realized_20d`, `term.1m/3m/6m`, `source`, `history_from`. Prints the served reason today. |
| Field shape | `docs/desk/DESK_FRAME3_SPEC.md` §12.13 "Vol" | Recorded as deferred; `realized_20d` still "needs its method specified". |
| Awaiting reason | `api/desk_envelope.py` `VOL_REASON` | Served for `/technicals` `vol` and `GET /vol`. |
| Daily chain collector | `src/market_data/option_snapshots.py`, step in `refresh-data.yml` (full mode) | Merged dormant 2026-11-05 (`1a433a6`). Writes every SPY contract's raw EODHD row, gzip JSON lines plus a manifest with session, checksum and completeness, to monthly releases in the private archive repository. At most 200 requests a run. Switch off. |
| Option maths | `src/desk/options_math.py`, `src/desk/options_finder.py` | The Options Finder's accepted Tier 1 library: Treasury `Curve` from DGS3MO/DGS2/DGS5, Black-76, European and American implied-vol solvers, de-Americanized put-call parity forward (`pair_forward_gen`). |
| Realized volatility | `src/analytics/technicals.realized_vol` | Shared: sample s.d. of 21 daily log returns × √252, used by Overview's VIX tile. |
| Prototype card | `web/src/screens/desk/prototypes/ProtectionCard.tsx`, `proto-protection.json` | Hidden since 2026-11-16 (`shown: false`). Shows the target design: put and call vols, strike and cost, implied against realized at 1, 3 and 6 months, a two-year skew line. |

EODHD's options add-on serves the current chain at `/mp/unicornbay/options/contracts` and history at `/mp/unicornbay/options/eod`, with coverage from Q4 2023, bid, ask, IV, Greeks and open interest per contract. Each request costs 10 of the 100,000 marketplace calls in a rolling 24 hours, shared with the Options lens and the Finder. Whether historical records carry bid and ask for every session is not yet proven; Phase 0 of the build checks it ([EODHD options guide](https://eodhd.com/financial-academy/stocks-data-analysis-examples/options-data-api-guide), read 2026-12-07).

## Data source, storage and refresh cadence

EODHD stays the only source: the existing collector for each new session, its historical endpoint for the backfill, and the stored ^GSPC closes and Treasury yields already in the database.

**Daily flow, inside the full refresh:**

1. The collector (unchanged) stores the last completed session's full SPY chain in the private archive. EODHD publishes a session's chain after midnight UTC, so the first full refresh of the next morning picks it up; later runs that day cost nothing (`already_stored`).
2. A new derive step, `python -m src.market_data.option_vol`, reads every archived complete session that has no row for the current method, at most 40 a run, computes the numbers below, and writes them to the database before `validate_db.py` runs.
3. The refresh publishes the database as today; the API worker rebuilds the `vol` item with each generation.

One reading a session, dated by the chain's own session (the Finder's `chain_session` rule), never by the run date. Intraday and news-only runs do nothing here.

**Storage.** Raw chains stay in the private archive (about 10,000 rows a session; adding them would roughly double the public 30 MB database within a year). The database gets two small tables:

| Table | Key | Holds |
| --- | --- | --- |
| `option_vol_expiry` | session, method, expiry | per expiry used: calendar days, forward, rate and discount factor, ATM vol, 25-delta put and call vols and the strikes either side, quote counts kept and dropped |
| `option_vol_daily` | session, method | spot (stored SPY close), the 30/91/182-day values, skew, the protection put (contract, expiry, strike, bid, ask, mid, delta, vol), median gap to EODHD's own IV, source (`eodhd-contracts` or `eodhd-eod-backfill`), snapshot reference (asset name and SHA-256), computed-at |

A method change gets a new method name (`pc-v2`) and the derive step restates every archived session under it; rows are never edited in place. The API reads one method, named in code.

**Backfill.** A one-off script, `python -m src.market_data.option_vol_backfill`, walks sessions from Q4 2023 to the day before collection began. For each session it requests only what the method uses: the six expiries bracketing 30, 91 and 182 days, strikes from 70% to 120% of spot. That is about 6 to 12 requests a session, roughly 9,000 requests (90,000 marketplace calls) for three years, paced at 3,000 requests a day so the Finder keeps headroom. Raw backfill rows go to the private archive as their own assets (`SPY-options-backfill-<session>`), never mixed with collected chains, and their derived rows carry `source = eodhd-eod-backfill`. The owner runs it, either on the owner's own machine with the two tokens in the shell (no workflow change; recommended) or through a manual-only workflow.

## Method pc-v1: the exact math

Every number is computed from stored bid and ask quotes with the Finder's accepted Tier 1 library, imported, not copied. EODHD's own IV is stored only as a cross-check. Calendar days count from the chain's session to expiry; τ = days / 365.

**Step 1, keep usable quotes.** A contract counts when bid > 0, ask ≥ bid, and ask − bid ≤ max($0.10, 50% of mid). Mid = (bid + ask) / 2. Expiries under 7 days are never used.

**Step 2, forward and rate per expiry.** The discount factor comes from the stored Treasury curve on the session date (`options_math.Curve`, DGS3MO/DGS2/DGS5). The forward F is the median of the de-Americanized put-call parity forwards (`pair_forward_gen`) over the three strikes nearest spot that have both legs usable. Parity absorbs dividends, so no dividend forecast is needed.

**Step 3, implied vol per contract.** Out-of-the-money contracts only: puts with K < F, calls with K ≥ F. Each mid is inverted with the Tier 1 American solver (`iv_american`; the European solver where the library proves early exercise cannot matter). Delta is the forward Black-76 delta at that vol:

    d1 = (ln(F/K) + σ²τ/2) / (σ√τ),   Δcall = N(d1),   Δput = N(d1) − 1

**Step 4, the three points on each expiry.** 25-delta put vol: linear interpolation of vol in delta between the two usable puts whose deltas bracket −0.25. 25-delta call vol: the same at +0.25. ATM vol: linear interpolation of vol in ln(K/F) at 0, between the nearest usable put below F and call at or above it. No point is extrapolated: without a bracket the value is null for that expiry, with the reason recorded.

**Step 5, constant maturity.** For a target T* of 30, 91 or 182 days, take the listed expiries just before and just after T* that have the point, and interpolate total variance w = σ²τ linearly in τ:

    w* = w1 + (w2 − w1)(τ* − τ1)/(τ2 − τ1),   σ* = √(w*/τ*)

An expiry exactly on T* is used alone. No extrapolation past the listed expiries.

**The card's numbers:**

| Card label | Field | Definition (pc-v1) |
| --- | --- | --- |
| Puts vs calls · 1 month out | `skew_25d_1m_pts`, plus `iv_25d_put_1m`, `iv_25d_call_1m` | 30-day 25-delta put vol minus 30-day 25-delta call vol, in vol points |
| What protection costs | `protection` | The listed put on the expiry nearest 30 days (ties: the later one) whose delta is nearest −0.25: contract, expiry, strike, bid, ask, mid, mid as % of spot, delta, vol. A real quote, so it traces to one stored row |
| What options expect vs what happened | `atm_iv_1m` vs `realized_20d` | 30-day ATM vol against `realized_vol` of the stored ^GSPC closes, 21 log returns ending on the chain's session (the Overview VIX tile's definition, so the two pages agree) |
| 1 month · 3 months · 6 months | `term.1m/3m/6m`, plus `realized.3m/6m` | ATM vol at 30, 91 and 182 days; realized over 63 and 126 returns for the side-by-side under Advanced |
| Skew · where it sits | `skew_pct_2y`, `history_from` | Share of this method's stored daily skew values in the 504 sessions ending on the chain's session that are at or below today's. Served only when at least 378 of the 504 have a value |
| (sentence under skew) | `skew_trend` | Today's skew minus the value 21 sessions earlier: "rising" above +1.0 pts, "falling" below −1.0, "steady" otherwise, with the change in points |
| Advanced | `skew_series` | The two-year daily skew line, and the chain provenance (session, snapshot asset, method) |

All fields are additive to §12.13's shape; none is renamed. The thresholds in Step 1, the 378-session coverage rule and the ±1.0 trend band are proposals for the owner's approval with this plan.

## Empty, partial and stale states

| Situation | What the viewer sees |
| --- | --- |
| No derived row yet (collector off, or first run pending) | The card with the reason "Collecting SPY option snapshots; the first reading follows the next full refresh." |
| Newest reading is the last completed NYSE session | All values, stamped "SPY chain, close of &lt;session&gt;" |
| Newest reading is 1 to 3 sessions old | All values with their own date and an amber "as of &lt;session&gt;" stamp |
| More than 3 sessions old | Values withheld; reason "The SPY chain has not updated since &lt;session&gt;." |
| A point is null for that session (no bracketing expiry, too few usable quotes) | That stat alone reads "not available" with the recorded reason; the others show |
| Fewer than 378 of 504 sessions stored | Percentile withheld: "Needs two years of daily readings; history from &lt;month year&gt;, &lt;n&gt; sessions." Skew, trend and the line still show |
| Collected session only partial in the archive | Not derived; the next run retries, as the collector already does |
| Our ATM vol differs from EODHD's own by more than 3 vol points (median) | Session stored but flagged; the API skips flagged sessions, so the card shows the last clean one under the stale rules above, and `validate_db.py` prints a warning without blocking the rest of the refresh |

The card stays for the S&P 500 only; a stock's Technicals page keeps its "not available for this instrument" state.

## Tests and verification

Every test chain is invented (`.claude/rules/test-data.md`); real chains are only read from the archive, never committed.

**Method, `tests/test_option_vol.py`:**

- Round trip: a chain generated from a known smile, rate and forward recovers the 25-delta vols, ATM vol and term to within 0.05 vol points, and the forward to 1e-6 of spot.
- Variance interpolation matches the closed form; an expiry exactly on 30 days is used alone; no bracket gives null with its reason, never an extrapolated value.
- Quote filter: zero bids, crossed and over-wide quotes are dropped and counted.
- Protection put: nearest-30-day expiry and nearest −0.25 delta, with the tie rules.
- Percentile, coverage rule and trend words at their edges (377 vs 378 sessions; ±1.0 pts).
- Restatement: a new method name writes new rows and leaves the old ones byte-identical.
- Determinism: the same snapshot gives byte-identical rows on two runs.

**Pipeline:** the derive step against a fake archive (the collector's existing `Store` protocol): picks up only complete, unprocessed sessions, honours the 40-a-run cap, prints one count line with no prices, exits 0 on every failure like the collector. The backfill against a fake endpoint: pacing, the daily request cap, resume after a stop, and assets that never overwrite collected chains.

**API:** the worker item and `/technicals` `vol` block in every state from the table above, including flagged sessions and the stale boundaries, through `desk_envelope.answer`. `tests/desk_contract.py` and §12.13 move the block from deferred to served.

**Web:** `TechnicalsPage.test.tsx` for the live card's new fields and states; the e2e Desk spec's not-served assertion becomes a served one; Build Notes, `scope.ts` and the README's "three Desk cards" line updated; the prototype leaves `prototypes/` and the registry together, as `.claude/rules/desk.md` requires.

**Real-data acceptance, before the serving PR opens:**

1. Derive the first 10 collected sessions and 20 backfilled ones spread over three years, and publish a table: our 30-day ATM vol against VIX on the same dates (they should sit within a few points; VIX is SPX, ours is SPY), and our IVs against EODHD's own.
2. Hand-check one session end to end from its archived rows: forward, the two 25-delta brackets, the variance interpolation, the protection put's quote.
3. `make test-api PY=python3` full suite, `make test-web` and `make build-web`, judged against `origin/main` in the same environment.

## Owner approvals

| # | Item | When |
| --- | --- | --- |
| 1 | Set the Actions variable `OPTION_SNAPSHOT_ENABLED` to `true`. Uses about 100 requests (1,000 of the 100,000 daily marketplace calls) | Any time; history accrues from then |
| 2 | Method pc-v1 and its thresholds: quote filter, 7-day floor, 378-of-504 coverage, ±1.0 pt trend band, 3-session stale limit, 3-point cross-check flag | With this plan |
| 3 | One new step in `refresh-data.yml` after the collector: the derive step, full mode only, the same archive secrets, `continue-on-error`, 10-minute timeout | PR 1 |
| 4 | Backfill quota: about 90,000 marketplace calls over 3 to 4 days at 3,000 requests a day, shared with the Finder | After PR 1 merges |
| 5 | New fields in the `/technicals` `vol` block and `GET /vol` (additive; no existing field changes) | PR 2 |
| 6 | Merge each PR | After review |
| 7 | Render deploy of the merged API commit, after a full refresh has written the tables | After PR 2 merges |

No new secret, purchase or provider contact is needed: the derive step reuses `OPTION_SNAPSHOT_REPO` and `OPTION_SNAPSHOT_GH_TOKEN`, and the backfill reuses `EODHD_OPTIONS_TOKEN`. Nothing changes in the `Dockerfile`, `deploy/` or `web/vercel.json`.

## Effort, sequencing and risks

Two PRs. PR 1 touches no web file, so it can start before PR 87 merges; PR 2 starts from `main` after PR 87 merges.

| Phase | Work | Effort | Gate to the next |
| --- | --- | --- | --- |
| 0. Probe | Script that asks EODHD's historical endpoint for 5 sample SPY sessions across 2023 to 2026 and prints counts only: rows, expiries, share with bid and ask, IV and delta present. The owner runs it (a cloud session has no EODHD key) | 0.5 day | Counts show usable bid and ask; otherwise the backfill falls back (below) |
| 1. PR 1, data | `src/market_data/option_vol.py` (pc-v1), the two tables, the derive step, the backfill script, `validate_db.py` checks, tests | 4 to 5 days | Review approved, workflow approval, merge |
| 2. Backfill | Run it; derive catches up 40 sessions a refresh | 3 to 4 days elapsed | 504 sessions with values |
| 3. PR 2, serving | Worker item, `vol` block and `GET /vol`, contract and spec, the live card's extra fields and stamps, Build Notes, prototype removal, tests | 3 to 4 days | Real-data acceptance table, review, merge, Render deploy |

**Risks and fallbacks:**

- **Historical records lack bid and ask.** Fallback: backfill from EODHD's own IV and delta (stored data, but their method, labelled `source = eodhd-iv` under its own method name), or show the percentile only once collected history reaches two years. The owner's call if the probe fails.
- **Wide quotes in the 6-month tenor.** The quote filter can leave the 182-day bracket empty on some days; the stat then reads "not available" for that session rather than a guess.
- **Quota contention.** The backfill pauses on a 429 or 402 and resumes the next day; the Finder keeps at least 70% of the daily calls.
- **American-option solver time.** About 6 expiries × 60 strikes a session; the 40-session catch-up cap keeps a refresh step under its 10-minute timeout. PR 1 measures it.
- **SPY vs S&P.** Implied is SPY, realized is ^GSPC. The difference is dividends and tracking, well under a vol point; the card's source line names both.

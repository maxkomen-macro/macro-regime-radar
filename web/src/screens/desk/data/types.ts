/**
 * The Desk v2 API contract (docs/desk/DESK_FRAME3_SPEC.md §12), one type per
 * response. Field names and nesting are the spec's; nothing here is invented.
 * A field the screens need that §12 lacks is added to the spec first, under
 * §12.13 "PROPOSED", and marked `PROPOSED` on its line here, so session B
 * builds the same shape.
 *
 * Fractions stay fractions (0.12 is 12%); the `_pts` and `_bp` fields are
 * already in points or basis points. Dates are ISO days ("2026-09-22") or
 * months ("2026-05") at the series' own frequency.
 *
 * Honest about what can be missing (Codex R-01, R-10): every served
 * statistic is `number | null`, and every block a panel reads on its own is
 * optional, so the compiler makes each page check a value is finite before
 * it formats it and a block is present before it reads it. A null keeps its
 * label and prints "Awaiting refresh"; a table cell prints "—" (§12.13).
 * `data/api.ts` checks the top-level shape at the response boundary.
 */

import type { Unavailable } from "./envelope";

/** §1.5's three verdicts, and §12.2's "insufficient" for fewer than 10 events. */
export type Verdict = "reliable" | "suggestive" | "no_edge" | "insufficient";

/** What the client keeps of the §12.0 envelope beside a ready answer's data
 * (`data/api.ts` `readAnswer`): its dates and engine, and the reasons of the
 * blocks served awaiting, by path ("tiles.vol", "without_condition"). */
export interface Envelope {
  as_of: string;
  generation_id: string;
  engine_version?: string;
  /** Blocks the answer serves awaiting (§1.0.2), by their §12.0 path; absent blocks with no entry did not arrive. */
  _blocks?: Record<string, Unavailable>;
}

/** §12.0 (v2 §15): an interpretive sentence the server writes for a card.
 * `label` is the boxed read's lead ("Read", "Read for the desk") or null for
 * an inline sentence; `tone: "warning"` draws the amber-bordered box (§1.4);
 * `rule` names the contract rule that produced it, and a read without one is
 * not served. No rule exists on Monday, so no read is served. */
export interface Read {
  label: string | null;
  text: string;
  tone: "normal" | "warning";
  rule: string;
}

/** §12 errors: `{ "error": string }` with a 4xx/5xx status. */
export interface DeskErrorBody {
  /** The served `error.code` (or a bare `{error}` body's string). */
  error: string;
  message?: string;
  missing?: string[];
  words?: string[];
}

// ── §12.4 /ledger ─────────────────────────────────────────────────────────

export interface LedgerRow {
  slug: string;
  label: string;
  group: "spx" | "cross";
  /** §12.5: false for a row whose study cannot run (not stored, or RSI); it keeps its label and prints `unavailable.reason`. */
  available?: boolean;
  unavailable?: Unavailable | null;
  /** The row's own latest evaluable session, and whether that is not the comparison session (§12.5, v3 §3). */
  evaluated_on?: string | null;
  stale?: boolean;
  last_fired: string | null;
  /** h = 20 (§12.5). */
  horizon?: number | null;
  /** Completed outcomes at h = 20 (§12.5). */
  n: number | null;
  up_pct: number | null;
  median: number | null;
  /** The unit `median` is served in, and how it displays (§1.9, §12.5); absent, the median prints "—". */
  target_unit?: TargetUnit | null;
  display_unit?: DisplayUnit | null;
  /** The study's own baseline at h = 20 (§4.1: every Ledger row carries its own; there is no universal normal month). */
  baseline_median?: number | null;
  /** 100 × (median − baseline_median) in log percentage points, or the native difference in bp (§1.9, v3 §6). */
  vs_normal?: number | null;
  /** Absent when the server sent a verdict the Desk does not know (the pill prints "—"). */
  verdict?: Verdict;
  /** Absent when not served, null when not evaluable (§12.5): either way the row claims neither firing nor quiet. */
  firing_now?: boolean | null;
  firing_day?: number | null;
  /** PROPOSED (§12.13): first session of the signal's sample, for "since 1990" / "since 2000". */
  sample_start: string | null;
  /** PROPOSED (§12.13): a short name for lists ("golden cross", "RSI < 30"). */
  short?: string;
}

export interface LedgerResponse extends Envelope {
  /** The rule every row's verdict follows (§12.5). */
  verdict_rule?: string | null;
  comparison_session?: string | null;
  prev_session?: string | null;
  /** Rows whose study completed (Too few counts as scored), and the rest of the twelve (v4 B-02). */
  scored_n?: number | null;
  unavailable_n?: number | null;
  /** Every Ledger number is at h = 20 (§12.5, v4 B-01). */
  horizon?: number | null;
  signals?: LedgerRow[];
}

// Positions (§9, §12.13) are kept in this browser: their record is in
// screens/desk/positions/store.ts; `GET /positions` is a deferred stub.

// ── §12.11 /pipeline ──────────────────────────────────────────────────────

/** §12.9: one series, from the registry and its consumers. */
export interface PipelineSeries {
  label: string;
  id: string;
  /** The Desk registry key; null for a series the Desk does not read. */
  key: string | null;
  /** The inventory's declaration, kept for compatibility; the page shows `policy` and `stored` (D2). */
  provider: string;
  /** D2: the writer's intended fallback rule for this series ("EODHD first, Yahoo fallback"). */
  policy: string;
  /** D2: who supplied the stored observations the Desk reads; null when none is stored. */
  stored: PipelineStored | null;
  freq: "daily" | "weekly" | "monthly";
  /** The first and last stored observation; null when nothing is stored. */
  first: string | null;
  last: string | null;
  feeds: string[];
  status: FreshState;
  note: string | null;
}

/** §12.9 (D2): one provider's share of a series' stored rows. */
export interface PipelineProvider {
  /** The stored code: fred, yfinance, eodhd (an unknown code as stored). */
  code: string;
  /** In words: FRED, Yahoo, EODHD. */
  name: string;
  rows: number;
  first: string;
  last: string;
}

/** §12.9 (D2): the providers of the stored rows. More than one entry is mixed-source coverage. */
export interface PipelineStored {
  /** row_provider: each row's own provider column; table_writer: a raw_series row, named by the series' one writer
   * (FRED, or the Federal Reserve Board for the excess bond premium). */
  basis: "row_provider" | "table_writer";
  rows: number;
  /** The provider of the newest stored row, in words. */
  latest: string;
  providers: PipelineProvider[];
}

export interface PipelineGroup {
  name: string;
  /** The worst of its series. */
  status: FreshState;
  series: PipelineSeries[];
}

export interface PipelineResponse extends Envelope {
  last_refresh_utc: string | null;
  validation: "pass" | "fail" | null;
  groups?: PipelineGroup[];
}

// ── §12.17 /instruments (desk/usability) ──────────────────────────────────

/** An instrument this store prices from its own daily closes: the list the Desk's search falls back to. */
export interface Instrument {
  symbol: string;
  name: string;
  kind: "etf" | "index";
  first: string;
  last: string;
  source: string;
}

export interface InstrumentsResponse extends Envelope {
  instruments?: Instrument[];
  /** Codex R-08: an instrument whose stored rows could not be read, and why; the rest stand. */
  excluded?: { symbol: string; reason: string }[];
}

// ── §12.1 /overview ───────────────────────────────────────────────────────

/** §12.1: what changed between the two XNYS sessions (B-05); only signals evaluated on `comparison_session` appear. */
export interface SinceLastClose {
  comparison_session?: string | null;
  prev_session?: string | null;
  new_fires?: { slug: string; label: string; short?: string }[];
  still_firing?: { slug: string; label: string; short?: string; firing_day: number | null }[];
  vol_change_pts: number | null;
  /** Null or absent when not served: the line says nothing about the regime. */
  regime_changed?: boolean | null;
  regime_from: string | null;
  regime_to: string | null;
  /** When the full refresh last ran the Desk store (fix/freshness 3d: the Data Pipeline's last refresh). */
  refreshed_at_utc: string | null;
  /** fix/freshness 3d: the Desk series behind with the oldest observation, null when every one is current. */
  oldest_behind?: { series: string; observation_date: string | null; state: "stale" | "missing"; reason: string } | null;
}

/** A regime row as served (§12.1, §12.6): the newest stored regimes row (`print`, "YYYY-MM"), the label
 * the Dashboard shows (fix/freshness 3a, D2), its trends, the run of equal labels ending there, and the
 * classifier's odds for that label (null for Recession Risk: the Desk never shows its recession odds). */
export interface RegimeRow {
  label: string;
  print?: string;
  growth?: string;
  inflation?: string;
  months_in: number | null;
  since?: string;
  odds?: number | null;
  freq?: string;
  source?: string;
}

/** The recession model's score (§12.6): a fraction for `probability_month`, from inputs through
 * `inputs_through` (the newest input month); the band by the served `band_edges` (10 / 40 for the revised model,
 * 20 / 40 on an older API). */
export type RecessionBand = "low" | "elevated" | "high_risk";
export interface RecessionScore {
  score: number | null;
  probability_month?: string;
  inputs_through?: string;
  /** Whether the all-FRED version serves (the premium missing, broken or late), and why; an older API omits both. */
  fallback?: boolean | null;
  fallback_reason?: string | null;
  band?: RecessionBand;
  band_edges?: [number, number] | null;
  freq?: string;
  source?: string;
}

/** §12.1: VIX against the S&P's 21-day realized volatility, in VIX points, on one session. */
export interface VolGap {
  date: string;
  vix: number | null;
  realized_21d: number | null;
  gap_pts: number | null;
  window?: Window;
}

export interface OverviewTiles {
  regime?: RegimeRow;
  /** `feature_months`: each input's month (the revised model reads its inputs at different lags; an older API omits it). */
  recession?: RecessionScore & { feature_months?: Record<string, string> };
  /** §12.1: the S&P against its 50- and 200-day averages; `unavailable` when either average is null. */
  trend?: {
    state: TrendState;
    above_50: boolean | null;
    above_200: boolean | null;
    state_since: string | null;
    cross: { kind: "golden" | "death"; date: string } | null;
    /** The session the state is read at, dating the tile's badge. */
    date: string;
    freq?: string;
    source?: string;
  };
  /** §12.1: the VIX level and its day, its band word, and its gap to the S&P's 21-day realized volatility (desk/fill-compute). */
  vol?: {
    vix: number | null;
    date: string;
    freq?: string;
    source?: string;
    /** calm < 15 ≤ subdued < 25 ≤ stressed, the home page's VIX words (§12.1). */
    band?: "calm" | "subdued" | "stressed" | null;
    band_edges?: [number, number] | null;
    /** On the latest session where both exist; null when none has. */
    gap?: VolGap | null;
  };
}

export interface OverviewResponse extends Envelope {
  since_last_close?: SinceLastClose;
  tiles?: OverviewTiles;
  active_signals?: LedgerRow[];
  /** §12.1 (v4 B-06): the worst contributor's state, and each Desk series through its freshness policy. */
  data_status?: DataStatus;
}

export type TrendState = "above_both" | "below_both" | "mixed" | "unavailable";
export type FreshState = "current" | "stale" | "missing";

export interface DataContributor {
  series: string;
  observation_date: string | null;
  expected_observation_date: string | null;
  state: FreshState;
  reason: string;
}

export interface DataStatus {
  state: FreshState;
  contributors: DataContributor[];
}

// ── §12.7 /technicals ─────────────────────────────────────────────────────

/** §12.7: a chart point; the averages are nullable per point. */
export interface PricePoint {
  date: string;
  close: number | null;
  ma50: number | null;
  ma200: number | null;
}

export interface Window {
  start: string;
  end: string;
  n: number;
}

/** §12.7: one RSI zone's last session. */
export interface RsiVisit {
  date: string;
  rsi: number | null;
  after_20d: number | null;
  after_20d_to: string | null;
  /** Codex R-08: the 20-session window complete, not complete yet, or missing a stored close. */
  after_20d_status?: ReturnStatus | null;
}

/** §12.7: one session of the MACD chart; each value null where the MACD is undefined. */
export interface MacdPoint {
  date: string;
  macd: number | null;
  signal: number | null;
  hist: number | null;
}

/** §12.7 (desk/fill-compute): MACD(12, 26, 9) on its own session, its last crossover and the 6M chart. */
export interface Macd {
  date: string;
  macd: number | null;
  signal: number | null;
  hist: number | null;
  last_cross: { date: string; kind: "above" | "below" } | null;
  params?: { fast: number | null; slow: number | null; signal: number | null };
  series?: MacdPoint[];
}

/** §12.7: one calendar month over the stored history; avg and pct_up are fractions, null with no complete year. */
export interface SeasonRow {
  month: number | null;
  label: string;
  n: number | null;
  avg: number | null;
  pct_up: number | null;
  first_year: number | null;
  last_year: number | null;
}

/** §12.7 (desk/fill-compute): the S&P's seasonality by calendar month; `window` is in months ("1990-02"). */
export interface Seasonality {
  rows: SeasonRow[];
  window?: { start: string; end: string; n: number };
  freq?: string;
  source?: string;
}

/** §12.7: every field describes the registry series `spx` (^GSPC). */
/** desk/usability §14.2: the relative-strength line against the S&P 500, rebased to 100 at a range's first point. */
export interface RsPoint {
  date: string;
  rs: number | null;
  rs_ma50: number | null;
}

export interface TechnicalsResponse extends Envelope {
  /** desk/usability §14.2: the instrument ("^GSPC" for the S&P 500), its name, and whether its signals are scored. */
  symbol?: string;
  name?: string;
  scored?: boolean;
  /** From the high of the last 252 sessions (a fraction, ≤ 0). */
  /** Codex R-01: `complete` only when all 252 sessions of the year hold a valid close; `window.n` says how many did. */
  drawdown?: { value: number | null; peak: { date: string; close: number | null } | null; window?: Window; complete: boolean | null } | null;
  /** The annualized standard deviation of 21 daily log returns (a fraction). */
  realized_vol?: { value: number | null; window?: Window; annualization?: number } | null;
  /** Against the stored S&P 500; null for the S&P itself. */
  rs?: {
    benchmark?: string;
    date?: string;
    value: number | null;
    ma50: number | null;
    vs_ma50: number | null;
    chg_3m: number | null;
    chg_3m_dates?: { from: string; to: string } | null;
    series?: { "6m"?: RsPoint[]; "1y"?: RsPoint[]; "3y"?: RsPoint[] };
  } | null;
  price: number | null;
  /** The session the price and the averages are dated to. */
  date?: string;
  freq?: string;
  source?: string;
  chg_1d: number | null;
  chg_1d_dates?: { from: string; to: string };
  ret_1y: number | null;
  ret_1y_dates?: { from: string; to: string };
  ma50: number | null;
  ma200: number | null;
  ma50_window?: Window;
  ma200_window?: Window;
  /** Price against each average, as fractions (0.021 = 2.1% above). */
  vs_ma50: number | null;
  vs_ma200: number | null;
  trend?: { state: TrendState; state_since: string | null };
  /** The spx-20d-2sigma study's z on its `evaluated_on`. */
  move_20d_sigma: number | null;
  move_20d_date?: string | null;
  /** §12.7: Wilder's RSI(14) on its own session (a gap in the closes leaves the last one before it), and on the session before. */
  rsi?: number | null;
  rsi_date?: string | null;
  rsi_prev?: number | null;
  rsi_prev_date?: string | null;
  /** §12.7: the last session strictly above 70 / below 30, its RSI, and the S&P's simple return over the next 20 sessions (null until they have passed). */
  rsi_last_above_70?: RsiVisit | null;
  rsi_last_below_30?: RsiVisit | null;
  /** §12.7: MACD(12, 26, 9); null when no session has one. */
  macd?: Macd | null;
  /** §12.7: each calendar month's average return and share of years up; null when no month is complete. */
  seasonality?: Seasonality | null;
  cross: {
    kind: "golden" | "death";
    date: string;
  } | null;
  /** The Ledger rows the Technicals signals list reads, in this order (v2 §13). */
  signals_allowlist?: string[];
  /** Codex R-03: a stock's provider bars dated after the last completed session, dropped before any figure. */
  excluded_bars?: { n: number; after: string } | null;
  unadjusted_bars?: { n: number } | null;
  series?: { "6m"?: PricePoint[]; "1y"?: PricePoint[]; "3y"?: PricePoint[] };
  /** §12.7: block envelopes, awaiting on Monday (the unwrapped data, once ready, is the deferred shape of §12.13). */
  vol?: VolResponse;
  sectors?: SectorsResponse;
}

// ── §12.2 /study ──────────────────────────────────────────────────────────

export type Move = "up2s" | "down2s" | "cross_above" | "cross_below" | "rsi_above_70" | "rsi_below_30";

/** The six slots (§4, §12.2): `while` is none | spx_below_50 | regime:<name>; `window` is 5 | 20 | 60, null for a cross. */
export interface Question {
  shock: string;
  window: number | null;
  move: Move;
  while: string;
  target: string;
  horizon: number;
}

/** The unit every target move is served in, native (§1.9, §12.2): a log
 * return or log change (0.031 displays as +3.1%, 100 × native, "log return,
 * ×100"), or basis points (25 is +25 bp). */
export type TargetUnit = "log_return" | "log_change" | "bp";

/** How a target move displays (§1.9): `percent` for the two log units, `bp` for bp. */
export type DisplayUnit = "percent" | "bp";

/** The question as a study serves it: the six slots, and its target's unit
 * and display unit (§12.2). Absent, every target move says Awaiting refresh;
 * the page never guesses a unit from the key. The target's name is its
 * `series[]` label (`targetLabel`). */
export interface ServedQuestion extends Question {
  target_unit?: TargetUnit;
  display_unit?: DisplayUnit;
}

export interface StudyHorizon {
  h: number;
  label: string;
  up_pct: number | null;
  up_n?: number | null;
  /** The outcomes complete at this horizon (§12.2, C-03): the one denominator of `up_pct`, the median, the extrema and "12 of N". */
  n?: number | null;
  median: number | null;
  baseline_median: number | null;
  /** PROPOSED (§12.13): the share of ordinary stretches of this length that ended up (the Client view's "vs 62% in an ordinary month"). */
  baseline_up_pct?: number | null;
  /** The interval on Δ = median − baseline_median, native (§1.9); null under five blocks. */
  ci_lo: number | null;
  ci_hi: number | null;
  /** P1d (INTERVALS_SPEC §4): the 80% and 95% ranges on Δ of the same resampled medians, display only (the verdicts
   * stay at 90%). Absent on an answer from before them; null with no 90% interval, or alone when not finite. */
  ci80_lo?: number | null;
  ci80_hi?: number | null;
  ci95_lo?: number | null;
  ci95_hi?: number | null;
  /** The resampling behind the interval (§12.2): overlap blocks, the share of resampled medians adverse, draws and method. */
  n_blocks?: number | null;
  adverse_share?: number | null;
  draws?: number | null;
  method?: "enumeration" | "monte_carlo" | null;
  /** The engine's note in §12.2's words (S-07), e.g. "fewer than five independent blocks"; null with none. */
  reason?: string | null;
  verdict?: Verdict;
  /** Events at this horizon whose window is not complete yet, and the baseline's observations (§12.2). */
  n_incomplete?: number | null;
  baseline_n?: number | null;
  /** Min and max over the `n` completed outcomes, with their event and entry sessions (§12.2). */
  worst?: Extreme | null;
  best?: Extreme | null;
}

export interface Extreme {
  value: number | null;
  event_date: string;
  entry_date: string | null;
}

export interface StudyResponse extends Envelope {
  inputs_hash: string;
  served_from_cache: boolean;
  elapsed_ms: number | null;
  slug: string | null;
  /** The catalog's label and short name (§12.3). */
  label?: string;
  short?: string;
  question: ServedQuestion;
  /** The study's size: retained events in the evaluable sample, the same at every horizon (§12.2, C-03). */
  matched_n?: number | null;
  /** The horizon the verdict, headline, why, counts and empty state are for (§1.5, v4 B-01). */
  selected_horizon?: number | null;
  /** The latest input's first observation, and the evaluable sample (§12.2). */
  data_start?: string | null;
  sample_start: string | null;
  sample_end?: string | null;
  first_event?: string | null;
  /** §12.2 firing state, on `evaluated_on`; null when not evaluable. A stale study is never firing today (v3 §3). */
  firing_now: boolean | null;
  firing_day?: number | null;
  evaluated_on?: string | null;
  comparison_session?: string | null;
  /** §12.2 (S-10): the XNYS session before `comparison_session`, as §12.1. */
  prev_session?: string | null;
  stale?: boolean;
  /** Codex R-03: the inputs (registry keys) whose newest validated observation is behind their own tolerance. */
  stale_inputs?: string[];
  last_event: string | null;
  /** The selected horizon's verdict (§1.5, B-01). Absent when not served or not known: the verdict box says Awaiting refresh. */
  verdict?: Verdict;
  /** The rule every verdict here follows, and its fixed level (§1.5): "v1" at 0.90. */
  verdict_rule?: string | null;
  verdict_confidence?: number | null;
  /** "<verdict label> at <horizon label>: " + the verdict's §1.5 definition (§12.2). */
  headline: string;
  why: string;
  horizons?: StudyHorizon[];
  /** At h = 20 (§12.2); `up_pct` and `median` null under ten events (MIN_REGIME_N). */
  by_regime?: { h?: number | null; regime: string; n: number | null; up_pct: number | null; median: number | null }[];
  /** Events whose K−2 month has no stored regimes row (§4 rail); they are counted here and never listed (S-06). */
  unlabeled_n?: number | null;
  /** §12.2 (S-05, S-06): `entry_date` null when the entry session is after the stored data; `regime` absent only when it could not be read. */
  last_events?: { event_date: string; entry_date: string | null; regime?: RegimeLabel; value_20: number | null }[];
  /** §12.2: a block envelope, awaiting on Monday (C-01); its shape once defined is §12.13's. */
  without_condition?: unknown;
  provenance?: { entry_rule: string; cooldown: number | null; seed?: number | null; engine_version?: string; series_start?: Record<string, string> };
  warnings?: string[];
  /** Served iff the selected horizon has fewer than ten completed outcomes (§1.7, §12.2). */
  empty_state?: { horizon?: number | null; sentence: string; fixes: string[] } | null;
  /** PROPOSED (§12.13): the 12 series every slot lists, key and label. */
  /** §12.2: every series the slots list, with the roles and moves the catalog allows it. */
  series?: { key: string; label: string; roles?: string[]; ops?: string[]; unit?: string }[];
  /** The Client view's question and paragraph, in plain words, at h = 20 (§12.2). */
  client?: { horizon?: number | null; headline: string; summary: string } | null;
}

/** §12.3 /study/catalog: the fifteen studies every slot and chip is drawn from. */
export interface CatalogStudy {
  slug: string;
  label: string;
  short: string;
  /** §12.3 (item 14): the Client view's title in plain words, no σ and no engine terms. */
  client_label?: string | null;
  available: boolean;
  unavailable: Unavailable | null;
  /** The five non-horizon slots; null for a definition with no question (none since desk/fill-compute). */
  question: { shock: string; window: number | null; move: Move; while: string; target: string } | null;
  allowed_horizons: number[];
}

export interface StudyCatalogResponse extends Envelope {
  studies?: CatalogStudy[];
  /** Codex R-05: the builder's series, the same list /study serves, independent of any one study. */
  series?: { key: string; label: string; roles?: string[]; ops?: string[]; unit?: string }[];
}

/** A regime label; a listed event always carries one (§12.2, §12.4, S-06). */
export type RegimeLabel = "Goldilocks" | "Overheating" | "Stagflation" | "Recession Risk";

/** §12.4 /study/events: every retained event, newest first; CSV with `Accept: text/csv`. */
export interface StudyEvent {
  event_date: string;
  /** Null when the entry session is after the stored data (S-05). */
  entry_date: string | null;
  regime?: RegimeLabel;
  exit_5?: string | null;
  value_5?: number | null;
  complete_5?: boolean;
  exit_10?: string | null;
  value_10?: number | null;
  complete_10?: boolean;
  exit_20?: string | null;
  value_20?: number | null;
  complete_20?: boolean;
  exit_60?: string | null;
  value_60?: number | null;
  complete_60?: boolean;
}

export interface StudyEventsResponse extends Envelope {
  slug: string | null;
  events?: StudyEvent[];
}

// ── §12.5 /regime ─────────────────────────────────────────────────────────

/** §12.6: the next print of one series and the move that would flip its axis. */
/** §12.6: an upcoming print, read from the newest stored row (`upcoming_from`). Codex R-05: `release_date` is the
 * release of `reference_month` itself, `released` whether it is out; R-06: `other` is the other axis the flip assumes. */
export interface NextPrint {
  release_date: string | null;
  released?: boolean | null;
  reference_month: string;
  series: string;
  threshold_mom: number | null;
  operator: "<=" | ">";
  flips_to: string | null;
  first_effective_month: string;
  /** desk/fill-compute: the axis on the row the card reads from (the newest stored row WHERE WE ARE shows). */
  from_direction?: "rising" | "falling" | null;
  /** When the series has already printed `reference_month`: that print's m/m change and the axis it gave the next row. */
  printed_mom?: number | null;
  printed_direction?: "rising" | "falling" | null;
  other?: { axis: string; series: string; reference_month: string; direction: "rising" | "falling"; status: "published" | "assumed" } | null;
  freq?: string;
  source?: string;
}

/** Codex R-05: one print that made a published row: its own month, its m/m change, the axis it gave and the one before. */
export interface PublishedPrint {
  reference_month: string;
  series?: string;
  mom: number | null;
  direction: "rising" | "falling" | null;
  from_direction: "rising" | "falling" | null;
}

/** Codex R-05: a stored row after the one the page shows, already published, with the prints that made it. */
export interface PublishedRow {
  month: string;
  label: string;
  first_effective_month: string;
  cpi?: PublishedPrint | null;
  indpro?: PublishedPrint | null;
}

/** §12.6 (Codex R-01, R-04): one regime's stored labels, and over the months they governed (two after each stamp) the
 * S&P's complete months (`spx_n`), those not over yet or missing a close, and the VIX's stored sessions of the sessions due. */
export interface RegimeStat {
  regime: string;
  months: number | null;
  spx_n?: number | null;
  spx_pending?: number | null;
  spx_missing?: number | null;
  spx_median_mo: number | null;
  spx_mean_mo: number | null;
  up_pct: number | null;
  vix_avg: number | null;
  vix_days?: number | null;
  vix_sessions?: number | null;
}

/** §12.6 (Codex R-08): a return with its window complete, not complete yet, or missing a stored close. */
export type ReturnStatus = "complete" | "pending" | "missing";

/** §12.6 (Codex R-01): a change dated by the month it took effect, the stamp two months before. */
export interface RegimeChange {
  effective_month: string;
  stamp_month?: string | null;
  from: string;
  to: string;
  from_month?: string | null;
  /** The S&P's simple return over `effective_month`, the first month the new label governed. */
  spx_1m: number | null;
  spx_1m_status?: ReturnStatus | null;
}

export interface RegimeResponse extends Envelope {
  /** The newest stored row (fix/freshness 3a, D2), and `latest_print`, the same month. */
  current?: Partial<RegimeRow> & {
    latest_print?: string;
    /** desk/fill-compute: the home page's classifier on the newest row, its dominant label and odds (null for Recession Risk), and whether it is this label. */
    classifier?: { month: string; label: string; odds: number | null; agrees: boolean } | null;
  };
  /** The last 60 stored rows, with how they are to be read (§12.6). */
  history?: { month: string; regime: string }[];
  history_note?: string;
  history_freq?: string;
  history_source?: string;
  recession?: RecessionScore & {
    feature_months?: Record<string, string>;
    year_ago?: { score: number | null; probability_month: string } | null;
    peak?: { score: number | null; probability_month: string; window?: string } | null;
    training?: { start: string; end: string } | null;
    methodology?: string;
  };
  /** §12.6 (desk/fill-compute): every stored row as stamped, with its own month of the S&P (simple returns) and the VIX. */
  stats?: {
    rows: RegimeStat[];
    window?: { start: string; end: string; n: number };
    governed?: { start: string; end: string; n: number };
    lag_months?: number | null;
    totals?: { months: number | null; spx_n: number | null; spx_pending: number | null; spx_missing: number | null; vix_days: number | null; vix_sessions: number | null };
    vix_coverage?: { stored: boolean; first: string | null; last: string | null; off_session_dropped: number | null; invalid: number | null };
    freq?: string;
    source?: string;
  };
  /** §12.6 (desk/fill-compute; Codex R-05): `basis` is the row `current` shows (the newest stored row); `published`, the stored rows after it;
   * the upcoming prints read from `upcoming_from`, the newest row, each against its own month and release. */
  next_prints?: {
    basis?: { month: string; label: string } | null;
    published?: PublishedRow[];
    upcoming_from?: { month: string; label: string } | null;
    cpi?: NextPrint | null;
    indpro?: NextPrint | null;
  };
  /** §12.6 (desk/fill-compute): the last five changes, newest first, and how many there are. */
  changes?: { rows: RegimeChange[]; n?: number | null; window?: { start: string; end: string; n: number }; lag_months?: number | null; freq?: string; source?: string };
  /** PROPOSED (§12.13): the cards' sentences (`stats`, `changes`). */
  reads?: { stats?: Read; changes?: Read };
}

// ── §12.6 /macro ──────────────────────────────────────────────────────────

export interface CurvePoint {
  "3m": number | null;
  "2y": number | null;
  "5y": number | null;
  "10y": number | null;
  "30y": number | null;
  /** §12.8 (S-24): the latest date on which every stored tenor has a value, or null when none (then each tenor is its own newest). */
  date: string | null;
  /** Each tenor's date; null for a tenor not stored. */
  dates?: Record<string, string | null>;
}

/** §12.8: a served value with its own date. */
export interface DatedValue {
  value: number | null;
  date: string;
  freq?: string;
  source?: string;
}

// ── Desk P1b (docs/desk/CORRELATION_VIEWS.md): correlation windows and correlation by regime ──

/** One horizon of the stock–bond block (the block's own fields at that horizon). */
export interface StockBondHorizon {
  horizon: number;
  noise_band: number | null;
  today: number | null;
  today_date: string | null;
  today_reason: string | null;
  year_ago: number | null;
  year_ago_date: string | null;
  flipped: string | null;
  flipped_on: string | null;
  flipped_to: "positive" | "negative" | null;
  series: { date: string; corr: number | null }[];
  window: Window;
  line_window: Window;
}

/** One horizon of one "What moves with the S&P" row. */
export interface PairHorizon {
  horizon: number;
  noise_band: number | null;
  corr: number | null;
  window: Window | null;
  reason: string | null;
}

/** One regime of a row's correlation by regime (§4). */
export interface RegimeCorrStat {
  regime: string;
  corr: number | null;
  n: number | null;
  first: string | null;
  last: string | null;
  reason: string | null;
  spells: number | null;
  largest_spell_share: number | null;
}

/** §4: a row's correlation with SPY pooled within each regime of the revised history. */
export interface ByRegime {
  regime_history: string;
  rule: string;
  lag_months: number | null;
  as_known: null;
  as_known_reason: string | null;
  min_n: number | null;
  current: string | null;
  /** The month of the row `current` comes from (YYYY-MM), two months before the end session's. */
  current_row?: string | null;
  sample: { start: string; end: string } | null;
  unlabeled_n: number | null;
  incomplete_n: number | null;
  regimes: RegimeCorrStat[];
  all: Omit<RegimeCorrStat, "regime" | "spells" | "largest_spell_share"> | null;
  reason: string | null;
}

export interface CorrelationRow {
  asset: string;
  symbol?: string;
  quantity?: string;
  transform?: string;
  corr: number | null;
  /** The newest session both series hold a value: the window's end. */
  date?: string | null;
  window?: Window | null;
  /** Why `corr` is null, else null. */
  reason?: string | null;
  /** Desk P1b: the row at 20, 60 and 120 daily returns to `date`; null when the row has no session to end on. */
  by_horizon?: Record<string, PairHorizon | null> | null;
  /** Desk P1b: the correlation with SPY by regime of the revised regime history; null as `by_horizon`. */
  by_regime?: ByRegime | null;
}

/** One pair the matrix lead names. */
export interface MatrixPair {
  a: string;
  b: string;
  corr: number;
}

/**
 * §12.8 `matrix` (desk/matrix): `values[i][j]` is Pearson's r of assets i and j
 * over the 60 daily returns of `window`, null for an asset in `no_data` (with
 * its reason). `lead` is the served sentence (rule matrix-lead-v1) and the
 * numbers it states.
 */
export interface MatrixBlock {
  assets: string[];
  labels?: string[];
  no_data?: { symbol: string; reason: string | null }[];
  values: (number | null)[][];
  /** Codex R-02: the requested return dates (60), apart from `window.n`, the return dates the window holds. */
  horizon?: number | null;
  window?: Window | null;
  /** Codex R-02: the returns each asset holds in the window, in `assets` order; null when not stored. */
  coverage?: (number | null)[];
  lead?: { text: string | null; rule?: string; hedging?: boolean | null; spy_tlt?: number | null; highest?: MatrixPair | null; lowest?: MatrixPair | null } | null;
  quantity?: string;
  transform?: string;
  unit?: string;
  date?: string;
  freq?: string;
  source?: string;
  providers?: string[];
  /** Desk P1b: the horizons served (20, 60, 120). */
  horizons?: number[];
  /** Desk P1b: the grid at each horizon, to the same session; "60" repeats the block's own grid. */
  by_horizon?: Record<string, MatrixHorizon | null> | null;
}

/** Desk P1b: the matrix at one horizon. */
export type MatrixHorizon = Pick<MatrixBlock, "values" | "no_data" | "window" | "coverage" | "lead"> & { horizon: number; noise_band: number | null };

export interface MacroResponse extends Envelope {
  curve?: { today: CurvePoint; month_ago: CurvePoint; "2s10s_bp": number | null; "2s10s_chg_bp": number | null; "10y_chg_bp": number | null; freq?: string; source?: string };
  /** §12.8 (desk/fill-etf): SPY's daily log returns against TLT's, 60 return dates, every pair complete. */
  stock_bond?: {
    today: number | null;
    today_date?: string | null;
    /** Why `today` is null ("fewer than 60 complete daily return pairs …"). */
    today_reason?: string | null;
    year_ago: number | null;
    year_ago_date?: string | null;
    /** The month of the newest change of sign; null when the served history has none. */
    flipped: string | null;
    flipped_on?: string | null;
    flipped_to?: "positive" | "negative" | null;
    series: { date: string; corr: number | null }[];
    window?: Window;
    line_window?: Window;
    stock?: { etf: string; name: string };
    bond?: { etf: string; name: string };
    transform?: string;
    date?: string;
    providers?: string[];
    /** Desk P1b: the horizons served (20, 60, 120). */
    horizons?: number[];
    /** Desk P1b: the block's fields at each horizon; "60" repeats the block's own. */
    by_horizon?: Record<string, StockBondHorizon | null> | null;
  };
  /** §12.8: HY and IG as dated observations; the three-year figures over `rank_window`, null with a `reason` when coverage is short. */
  credit?: {
    hy: DatedValue | null;
    ig: DatedValue | null;
    hy_pct_3y: number | null;
    hy_range_3y: [number | null, number | null] | null;
    rank_window?: { start: string; end: string; n: number; expected_n: number | null; valid_n: number | null; missing_n: number | null; first_obs: string | null; last_obs: string | null };
    reason?: string | null;
    band?: "tight" | "normal" | "wide" | null;
    band_edges: [number, number] | null;
    series: { date: string; hy: number | null }[];
    line_window?: Window;
    peak_12m: { date: string; hy: number | null } | null;
  };
  /** §12.8 (desk/fill-etf): each asset against SPY over 60 daily returns to its own `date`, declaring its symbol, quantity and transform. */
  correlations?: CorrelationRow[];
  /** §12.8 (desk/matrix): every pair of the twelve assets over one 60-date window. */
  matrix?: MatrixBlock;
  /** §12.0: the cards' served reads (none on Monday). */
  reads?: { curve?: Read; front_end?: Read; stock_bond?: Read; credit?: Read; correlations?: Read };
}

// ── §12.9 /vol ────────────────────────────────────────────────────────────

export interface VolResponse extends Envelope {
  source: string;
  skew_25d_1m_pts: number | null;
  skew_pct_2y: number | null;
  skew_trend: string;
  atm_iv_1m: number | null;
  realized_20d: number | null;
  term: { "1m": number | null; "3m": number | null; "6m": number | null } | null;
  history_from: string;
  /** §12.13: "with each value's date", keyed by the value's field. */
  dates?: Record<string, string>;
}

// ── §12.14 /sectors (desk/fill-etf) ───────────────────────────────────────

export interface SectorRow {
  etf: string;
  name: string;
  /** A four-letter name for the bars and dots ("Tech", "Stpl"). */
  short?: string;
  /** The pattern rule's group; null for XLC and XLRE, which it leaves out. */
  group?: "cyclical" | "defensive" | null;
  /** 60-session log return less SPY's (a log fraction; §1.9 prints it ×100 as a log-return percentage). */
  rel_ret: number | null;
  /** The ETF's own 60-session log return. */
  ret?: number | null;
  /** Its first stored close. */
  first?: string | null;
  /** Why `rel_ret` is null ("no close on …: its history starts …"), else null. */
  reason?: string | null;
}

/** One average's breadth: how many of the sector ETFs close above it, of how many it can be read for (§12.14). */
export interface AboveAverage {
  n: number | null;
  of: number | null;
  compared_on: string | null;
  /** The session slots the average reads. */
  window?: Window;
  /** Each sector ETF the average can be read for: above (true) or not (false). */
  by_etf?: Record<string, boolean>;
  /** The ones it cannot be read for, with why ("no close on …: its history starts …"). */
  not_available?: { etf: string; reason: string }[];
}

export interface SectorBreadth {
  compared_on?: string;
  /** How many sector ETFs breadth is measured over (11). */
  of_total?: number;
  above_50: AboveAverage;
  above_200: AboveAverage;
  /** RSP's 60-session log return less SPY's; null with `eqw_vs_cap_reason`. */
  eqw_vs_cap_3m: number | null;
  eqw_vs_cap_reason?: string | null;
  eqw_vs_cap_series?: RelPoint[];
  eqw_vs_cap_line_window?: Window | null;
  /** IWM's 60-session log return less SPY's. */
  small_vs_large_3m?: number | null;
  small_vs_large_reason?: string | null;
  small_vs_large_series?: RelPoint[];
  small_vs_large_line_window?: Window | null;
  relative_window?: Window;
  date?: string;
  providers?: string[];
}

/** `sector-pattern-v1` (§12.14): the cyclical group's mean `rel_ret` less the defensive group's, and its word by a ±`band` rule. */
export interface SectorPattern {
  rule: string;
  band: number;
  cyclicals: string[];
  defensives: string[];
  word: "cyclical" | "defensive" | "mixed" | null;
  spread: number | null;
  reason: string | null;
}

export interface RelPoint {
  date: string;
  rel: number | null;
}

export interface SectorsResponse extends Envelope {
  window_months: number | null;
  /** The 60 XNYS sessions the returns span. */
  window?: Window;
  compared_on?: string;
  unit?: string;
  band?: number;
  benchmark?: { etf: string; name: string; ret: number | null };
  leadership?: SectorRow[];
  /** How many sectors the ranking holds: those with a return over the window (Codex R-01). */
  ranked_n?: number;
  /** The sectors without one, each with why; the ranking is only among the others. */
  missing?: { etf: string; name: string; reason: string }[];
  pattern?: SectorPattern;
  date?: string;
  freq?: string;
  source?: string;
  /** The providers of the rows read, in words ("Yahoo", "EODHD"). */
  providers?: string[];
  /** §12.14's breadth block (desk/fill-etf): of the eleven sector ETFs, never stocks. */
  breadth?: SectorBreadth;
}

// Basket & Hedge (§10) is unavailable: no page reads `/basket/:id`, `/basket/price` or `/hedge`,
// deferred stubs whose shapes, when built, are §12.13's.

// ── §12.15 /basket/price (desk/books) ─────────────────────────────────────

export type BasketMethod = "hold" | "monthly";
/** desk/cap-weight: the legs' own weights (`target`), or market value at the start from stored share counts (`cap`). */
export type BasketWeighting = "target" | "cap";

/** §12.15 (desk/cap-weight): where a cap-weighted basket's weights came from; null for typed weights. */
export interface CapWeights {
  /** The counts' provider in words ("Yahoo"), for the label. */
  provider: string;
  source: string;
  /** The oldest read among the basket's names (the New York date the full refresh read it). */
  as_of: string;
  /** The session the market values are taken on: the basket's start. */
  start: string;
  legs: { symbol: string; shares_outstanding: number | null; as_of: string; close_start: number | null; value_start: number | null; weight_start: number | null }[];
}

/** §12.18 (desk/cap-weight): the share counts the full refresh stores for the preset baskets' names. */
export interface BasketSharesResponse extends Envelope {
  provider?: string;
  source?: string;
  /** The oldest read among the stored counts. */
  counts_as_of?: string;
  counts?: { symbol: string; shares_outstanding: number | null; as_of: string; source: string }[];
  excluded?: { symbol: string; reason: string }[];
}

/** A basket leg priced: weights and returns are fractions; dollars are USD. */
export interface BasketLegPriced {
  symbol: string;
  target_weight: number | null;
  weight_now: number | null;
  first_close: string | null;
  price_end: number | null;
  return: number | null;
  /** The leg's share of the index's return since the start (the legs add up to `total_return`). */
  contribution: number | null;
  /** The leg's target share of the notional, in dollars. */
  dollars: number | null;
  /** 20-session average of unadjusted close × volume. */
  adv_usd: number | null;
  adv_window: Window | null;
  /** How many of the trailing 20 XNYS sessions have no dollar volume (Codex R-05); `adv_usd` is null unless 0. */
  adv_missing?: number | null;
  /** Days to trade `dollars` at 20% of `adv_usd`. */
  days_to_trade: number | null;
}

/** §12.15: a chart point of the basket index, with its RSI and drawdown. */
export interface BasketPoint extends PricePoint {
  rsi: number | null;
  drawdown: number | null;
}

/** §12.15: the basket and the benchmarks rebased to 100 on the range's base date, and basket ÷ benchmark (100 there). */
export interface ComparePoint {
  date: string;
  basket: number | null;
  qqq: number | null;
  spy: number | null;
  rs_qqq: number | null;
  rs_qqq_ma50: number | null;
  rs_spy: number | null;
  rs_spy_ma50: number | null;
}

export interface BasketBenchmark {
  symbol: string;
  label: string;
  price: number | null;
  date: string;
  /** The benchmark's own return over the basket's one-year dates. */
  ret_1y: number | null;
  beta_1y: number | null;
  corr_1y: number | null;
  window_1y?: { start: string | null; end: string | null; n: number | null };
  reason_1y: string | null;
  beta_60d: number | null;
  corr_60d: number | null;
  window_60d?: { start: string | null; end: string | null; n: number | null };
  reason_60d: string | null;
}

/** §12.15: the basket index's technicals, the shared function /technicals reads, with RSI, drawdown and realized vol. */
export interface BasketIndex {
  price: number | null;
  date: string;
  chg_1d: number | null;
  chg_1d_dates?: { from: string; to: string };
  ret_1y: number | null;
  ret_1y_dates?: { from: string; to: string };
  ma50: number | null;
  ma200: number | null;
  ma50_window?: Window;
  ma200_window?: Window;
  vs_ma50: number | null;
  vs_ma200: number | null;
  trend?: { state: TrendState; state_since: string | null };
  cross: { kind: "golden" | "death"; date: string } | null;
  crosses?: { kind: "golden" | "death"; date: string }[];
  series?: { "6m"?: BasketPoint[]; "1y"?: BasketPoint[] };
  rsi: number | null;
  rsi_date: string | null;
  drawdown?: { now: number | null; peak_date: string; peak: number | null; max: number | null; max_date: string; max_peak_date: string; since: string };
  realized_vol_21d: number | null;
  realized_vol_window: Window | null;
}

export interface BasketPriceResponse extends Envelope {
  method?: BasketMethod;
  /** desk/cap-weight: how the basket is weighted, and for a cap-weighted one where the weights came from. */
  weighting?: BasketWeighting;
  cap_weights?: CapWeights | null;
  notional: number | null;
  /** Where the closes came from ("EODHD"), for the badge; `source` says it in full. */
  provider?: string;
  source?: string;
  freq?: string;
  prices_as_of?: string;
  history_from?: string;
  /** Base 100: the first session every name has a close. */
  start?: string;
  /** The names whose first close is the start. */
  start_binding?: string[];
  /** True when the start is a later first close than another name's (a listing); false when every history starts there. */
  start_is_first_close?: boolean;
  /** Why the start is where it is (Codex R-03): a later first close, the start of every history, or a gap (a name had no close on the session before). */
  start_kind?: "first_close" | "history" | "gap";
  /** For a gap: the session before the start that `start_binding` had no close on. */
  start_gap_session?: string | null;
  end?: string;
  sessions: number | null;
  missing_sessions?: string[];
  rebalances: number | null;
  total_return: number | null;
  /** Closes the answer left out, by symbol, with why (Codex R-07: a bar without an adjusted close is never priced). */
  excluded?: { symbol: string; n: number | null; reason?: string }[];
  legs?: BasketLegPriced[];
  concentration?: { top3_share: number | null; top3: string[]; effective_n: number | null; avg_pairwise_corr: number | null; corr_window: Window | null };
  /** `basket_days` and `binding` are null, with `reason`, when any name in `missing` has no ADV (Codex R-04). */
  liquidity?: { participation: number | null; adv_sessions: number | null; basket_days: number | null; binding: string | null; missing?: string[]; reason?: string | null };
  index?: BasketIndex;
  benchmarks?: { qqq?: BasketBenchmark; spy?: BasketBenchmark };
  compare?: { "6m"?: { base_date: string | null; points: ComparePoint[] }; "1y"?: { base_date: string | null; points: ComparePoint[] } };
}

// ── §12.16 /basket/hedge (desk/books) ─────────────────────────────────────

export interface HedgeEtf {
  symbol: string;
  label: string;
  rank: number;
  /** The window the hedge ratio, dollars and volatilities come from: one year, or 60 days for a young basket. */
  basis: "1y" | "60d" | null;
  r2_1y: number | null;
  r2_60d: number | null;
  beta_1y: number | null;
  beta_60d: number | null;
  /** Dollars of the ETF to short per dollar of basket (beta). */
  hedge_ratio: number | null;
  short_usd: number | null;
  basket_vol: number | null;
  residual_vol: number | null;
  vol_reduction: number | null;
  window_1y?: { start: string | null; end: string | null; n: number | null };
  window_60d?: { start: string | null; end: string | null; n: number | null };
  reason: string | null;
}

export interface StressRow {
  shock: "QQQ" | "SPY";
  move: number | null;
  /** The one window every beta of this row is fitted on, ending at the basket's last session (Codex R-01). */
  window: { start: string | null; end: string | null; n: number | null } | null;
  reason: string | null;
  basket_beta: number | null;
  basket_move: number | null;
  unhedged_usd: number | null;
  hedge: string | null;
  /** The ETF table's hedge ratio for `hedge`, held as the table recommends it (Codex R-15). */
  hedge_ratio: number | null;
  /** The dollars of `hedge` the stress assumes short: the table's `short_usd`. */
  short_usd: number | null;
  hedge_beta: number | null;
  hedge_move: number | null;
  hedge_usd: number | null;
  hedged_usd: number | null;
  hedged_move: number | null;
}

export interface BasketHedgeResponse extends Envelope {
  method?: BasketMethod;
  weighting?: BasketWeighting;
  cap_weights?: CapWeights | null;
  notional: number | null;
  provider?: string;
  source?: string;
  prices_as_of?: string;
  start?: string;
  ranked_by?: "r2_1y" | "r2_60d";
  excluded?: { symbol: string; n: number | null; reason?: string }[];
  etfs?: HedgeEtf[];
  top: string | null;
  stress?: StressRow[];
}

// ── /options/finder (the Options Finder; api/desk_options.py, engine method finder-2) ──

export type OptionView = "up" | "down";
export type OptionKind = "call" | "put";
export type OptionFill = "ask" | "mid";
export type OptionLens = "payoff" | "forgiving" | "time";
export type OptionModel = "black76-escrowed" | "american-bbsr-escrowed" | "intrinsic";
export type CarrySource = "market" | "dividends only" | "none" | "outside domain";

/** The request, as the page writes it into its address (every value as typed; the server judges them). */
export interface OptionsFinderParams {
  symbol: string;
  view: OptionView;
  target: string;
  by: string;
  budget: string;
  min_oi?: string;
  max_spread?: string;
  fill?: OptionFill;
  scan_months?: string;
  commission?: string;
  [key: string]: string | undefined;
}

/** Dollars on your date if the stock is at your target, halfway there, and unchanged at the session close. */
export interface ScenarioPnl {
  target: number | null;
  half: number | null;
  flat: number | null;
}

export interface OptionRow {
  contract: string;
  type: OptionKind;
  exp: string;
  strike: number;
  /** Days the contract lives past your date (0: it expires on it). */
  days_past_date: number;
  bid: number;
  ask: number;
  mid: number;
  /** The price per share the cost is built on: the ask, or the mid when the visitor chose it. */
  fill: number;
  commission: number | null;
  quote_ts: string | null;
  oi: number | null;
  /** The volatility solved from the mid by the Finder's own pricer. */
  iv: number;
  delta: number | null;
  delta_note: string | null;
  theta_dollars_day: number | null;
  spread_pct: number | null;
  n: number;
  cost: number;
  unused: number | null;
  max_loss: number;
  breakeven_expiry: number | null;
  breakeven_on_date: number | null;
  breakeven_on_date_note: string | null;
  pnl: ScenarioPnl;
  /** True when the contract lives past your date, so its value on the date is modelled, not intrinsic. */
  modelled: boolean;
  iv_minus_10: ScenarioPnl | null;
  iv_plus_10: ScenarioPnl | null;
  /** Market-implied (risk-neutral) chance of finishing past the breakeven at expiry; not a forecast. */
  rn_prob_breakeven: number | null;
  model: { session: OptionModel; on_date: OptionModel | Partial<Record<keyof ScenarioPnl, OptionModel>> };
  model_inputs: { rate_session: number | null; rate_on_date: number | null; q: number | null; pv_dividends: number | null; forward: number | null; sigma: number | null; t_years: number | null };
  european_value: number | null;
  /** `premium` is a number, or the words "below $x" when a proved bound stood in for the lattice. */
  early_exercise: { premium: number | string; flag: "yes" | "no" | "within the pricer's tolerance of a cent" };
  event_ids: { before_date: string[]; before_expiry: string[]; uncertain: string[] };
  flags: string[];
  carry_source: CarrySource;
  /** The provider's own figures, shown beside ours for comparison only. */
  provider: { iv: number | null; delta: number | null; theta: number | null };
}

export interface OptionEvent {
  id: string;
  kind: "earnings" | "macro" | "dividend";
  name: string;
  date: string;
  timing: "bmo" | "amc" | "dmh" | "unknown" | "exact" | "cum_close";
  at: string | null;
  source: string;
  placement: string;
  amount?: number | null;
  label?: "projected, not declared" | "declared";
}

export interface OptionCarry {
  exp: string;
  forward: number | null;
  q: number | null;
  pv_market: number | null;
  pv_schedule: number | null;
  difference: number | null;
  pairs: number | null;
  source: CarrySource;
  words: string;
  atm_vol: number | null;
}

/** Tier 2's answer on one pick's session context (api/desk_options.py with OPTIONS_TIER2_CHECK on; docs/desk/OPTIONS_TIER2_CHECK.md). */
export interface EngineCheckTier2 {
  route: string;
  price_status: string;
  value: number | null;
  estimate: number | null;
  reason: string | null;
  delta_status: string;
  delta: number | null;
  delta_estimate: number | null;
  delta_reason: string | null;
}

export interface EngineCheckPick {
  contract: string;
  lenses: string[];
  status: "checked" | "not checked";
  reason: string | null;
  tier1: { value: number | null; delta: number | null };
  tier2: EngineCheckTier2 | null;
  difference: number | null;
  allowed: number | null;
  agree: boolean | null;
  delta_difference: number | null;
  delta_allowed: number | null;
  delta_agree: boolean | null;
}

/** The Tier 2 accuracy check on the picks: a comparison only; every number the page shows stays Tier 1's. */
export interface EngineCheck {
  engine?: string;
  version?: string;
  role?: string;
  work?: { used: number | null; limit: number | null; elapsed_ms?: number | null };
  picks: EngineCheckPick[];
  error?: string | null;
}

export interface OptionsFinderResponse extends Envelope {
  symbol?: string;
  inputs?: {
    view: OptionView;
    type: OptionKind;
    target: number | null;
    by: string;
    budget: number | null;
    min_oi: number | null;
    max_spread: number | null;
    fill: OptionFill;
    scan_months: number | null;
    commission: number | null;
    implied_move_pct: number | null;
    half_price: number | null;
  };
  universe?: {
    window: { type: OptionKind; exp_from: string; exp_to: string; strike_from: number | null; strike_to: number | null };
    seen: number | null;
    passed: number | null;
    /** Contracts each screen removed, by screen. */
    dropped: Record<string, number | null>;
    ranked_out: number | null;
    ranked_out_words: string | null;
    truncated: boolean;
  };
  picks?: Partial<Record<OptionLens, string | null>>;
  lens_reasons?: { time?: string | null };
  empty?: string | null;
  /** Ordered by the payoff lens; the page re-sorts by a lens or a column. */
  rows?: OptionRow[];
  curve?: { prices: number[]; marks: { close: number | null; half: number | null; target: number | null }; pnl: Record<string, (number | null)[]> };
  rates?: { points: { series: string; date: string; yield_pct: number | null; zero_rate: number | null }[]; rule: string };
  carry?: OptionCarry[];
  dividends?: { ex_date: string; cum_session: string; amount: number | null; period: string | null; label: "projected, not declared" | "declared" }[];
  events?: OptionEvent[];
  coverage?: string[];
  /** "known" only when the earnings coverage is complete through the scan's last expiry (design A-3); "reconciled"
   * when that coverage is the earnings cache's, reconciled with Finnhub's fiscal quarters (design EC section 6). */
  earnings_status?: "known" | "reconciled" | "unknown" | "not_checked";
  earnings_moves?: { event_id: string; date: string; move_sd_pct: number | null; expiries: string[] | null; reason: string | null }[];
  /** Served when the quotes are one session behind the newest completed session. */
  stale?: string | null;
  /** Present only with the API's OPTIONS_TIER2_CHECK switch on. */
  engine_check?: EngineCheck;
  work?: { used: number | null; limit: number | null };
  method?: { version: string; tolerances: Record<string, unknown>; lattice: { n_min: number | null; k_min: number | null }; notes: string[] };
  scan?: {
    truncated: boolean;
    complete_through: string | null;
    requested_through: string;
    requests: number | null;
    queried: { type: OptionKind; exp_from: string; exp_to: string; strike_from: number | null; strike_to: number | null };
  };
  /** What the answer was priced from: the quotes' session, their newest stamp, the session close and the curve. */
  market_as_of?: {
    chain_session: string | null;
    latest_quote: string | null;
    underlying_close: number | null;
    underlying_close_date: string;
    curve: { series: string; date: string; value: number | null }[];
  };
  provider?: string;
  sources?: string[];
}

// ── §12.19 /basket/study (desk P1a) ─────────────────────────────────────────

/** §12.19: the basket's index as the study read it, the page's rule over EODHD's daily closes since 1995. */
export interface BasketStudyIndex {
  provider: string;
  source: string;
  /** The first date the closes were asked from. */
  requested_from: string;
  /** Each name's first close in that history. */
  first_close: Record<string, string>;
  /** The completed New York session the closes were asked through, and each name's newest close as served. */
  session: string;
  last_close: Record<string, string>;
  method: "hold" | "monthly";
  weighting: BasketWeighting;
  /** The rebalancing rule in words. */
  rule: string;
  /** The first session every name has a close, why it is there (as §12.15), and the index's last session. */
  start: string;
  start_kind: "first_close" | "history" | "gap";
  start_binding: string[];
  end: string;
  sessions: number | null;
  /** Sessions inside the span on which some name lacks a close (a count). */
  missing_sessions: number | null;
  /** Each name's bars dated off the XNYS calendar, left out before the index is formed. */
  off_session: Record<string, number | null>;
  /** A monthly basket's rebalances held before a month-end some name had no close on. */
  moved_rebalances: string[];
  excluded: { symbol: string; n: number | null; reason: string }[];
  cap_weights: CapWeights | null;
}

/** §12.19: the engine's answer for the one question, in §12.2's shape where it applies. */
export interface BasketStudyRun {
  slug: string;
  label: string;
  selected_horizon: number | null;
  matched_n: number | null;
  data_start: string | null;
  sample_start: string | null;
  sample_end: string | null;
  first_event: string | null;
  last_event: string | null;
  verdict?: Verdict;
  verdict_rule: string;
  verdict_confidence: number | null;
  headline: string;
  why: string;
  horizons: StudyHorizon[];
  by_regime: { h: number | null; regime: string; n: number | null; up_pct: number | null; median: number | null }[];
  /** P-1: the by-regime rows read the regimes table's revised history. */
  regime_history: string;
  unlabeled_n: number | null;
  last_events: { event_date: string; entry_date: string | null; regime?: RegimeLabel; value_20: number | null }[];
  provenance: { entry_rule: string; cooldown: number | null; seed: number | null; engine_version: string; as_of_cutoff: string | null; regimes_last: string | null; calendar: string };
  warnings: string[];
  empty_state: { horizon: number | null; sentence: string; fixes: string[] } | null;
  inputs_hash: string;
}

/** §12.19 GET /basket/study: the basket and the question, its index, and the study, or why it was not run. */
export interface BasketStudyResponse extends Envelope {
  basket: { legs: { symbol: string; weight: number | null }[]; method: "hold" | "monthly"; weighting: BasketWeighting };
  question: { shock: string; window: number | null; move: "down2s" | "up2s"; while: string; target: string; horizon: number; target_unit?: TargetUnit; display_unit?: DisplayUnit };
  index: BasketStudyIndex;
  study: BasketStudyRun | null;
  /** Why the study was not run (too little history for the question, or the engine's refusal), with the index's start. */
  not_run: string | null;
  /** The hindsight and revised-regime sentences, then a late close or a moved rebalance when they apply. */
  caveats: string[];
  elapsed_ms: number | null;
}

// ── §12.20 /positioning (Desk P4; docs/desk/POSITIONING_SPEC.md) ────────────

export type CotMarketKey = "spx" | "ust10y" | "usd" | "gold" | "wti";

/** A stored CFTC report the reader set aside, and why (its date may be the fault). */
export interface CotSetAside {
  as_of: string;
  reason: string;
}

/** §12.20: one category of traders in a market's newest readable report, in contracts. */
export interface CotCategory {
  category: string;
  label: string;
  long: number;
  short: number;
  spread: number | null;
  net: number;
  net_pct_oi: number | null;
}

/** §12.20: one market's newest readable CFTC report, its lead (speculative) category's figures and dates. */
export interface CotMarket {
  key: CotMarketKey;
  label: string;
  contract_code: string;
  market_name: string;
  report: "tff" | "disaggregated";
  report_title: string;
  category: "leveraged_funds" | "managed_money";
  category_label: string;
  /** The date the CFTC states the positions as of (usually a Tuesday). */
  as_of: string;
  /** The release from the CFTC's published schedule; null with why when the schedule does not date it. */
  released: string | null;
  release_delayed: boolean | null;
  release_basis: "cftc_schedule" | null;
  release_note: string;
  first_stored_at: string;
  stored_at: string;
  long: number;
  short: number;
  spread: number | null;
  net: number;
  open_interest: number;
  /** Net as percent of open interest (100 × net / open interest). */
  net_pct_oi: number | null;
  change_1w: { from: string; net: number; net_pct_oi: number | null } | null;
  change_reason: string | null;
  /** Where net_pct_oi sits among the market's reports in the three years to this one; null with why. */
  range_3y: { percentile: number; n: number; from: string; to: string; min_pct_oi: number; min_on: string; max_pct_oi: number; max_on: string } | null;
  range_reason: string | null;
  categories: CotCategory[];
  history_from: string;
  reports: number;
  excluded: CotSetAside[];
  series: { as_of: string; net: number; net_pct_oi: number | null }[];
}

/** §12.20 `futures`: the CFTC's weekly Commitments of Traders, futures only, for five macro markets. */
export interface PositioningFutures {
  provider: "CFTC";
  source: string;
  credit: string;
  lag_note: string;
  range_years: number;
  range_min_reports: number;
  markets: CotMarket[];
  missing: { key: CotMarketKey; label: string; excluded: CotSetAside[]; reason: string }[];
  revisions_stored: number;
}

/** §12.20 `holdings`: SEC Form 13F holder concentration for basket names, one quarter. */
export interface PositioningHoldings {
  provider: "SEC";
  source: string;
  credit: string;
  lag_note: string;
  /** The quarter end the holdings are as of. */
  period: string;
  previous_period: string | null;
  previous_reason: string | null;
  /** 45 days after the period, or the next business day when that is a weekend or federal holiday. */
  deadline: string;
  /** The last filing date the data sets read cover. */
  filings_through: string;
  newest_filing: string | null;
  data_sets: string[];
  ftd_files: string[];
  filers: number;
  filings: number;
  restatements: number;
  new_holdings: number;
  revised_names: number;
  computed_at: string;
  large_filers_n: number;
  top_positions_n: number;
  top_holders_n: number;
  /** The names the request asked for (`names=`), in its order. */
  names: {
    /** The canonical ticker the server read (BRK.B). */
    symbol: string;
    /** The spelling the request asked by (BRK-B): the card finds its leg's row by it (null from a server without it). */
    requested: string | null;
    issuer: string;
    holders: number;
    holders_prev: number | null;
    holders_change: number | null;
    shares: number;
    /** A fraction of the 13F-reported shares. */
    top10_share: number;
    large_filers_top10: number;
  }[];
  excluded: { symbol: string; requested: string | null; reason: string }[];
}

/** §12.20 GET /positioning: two lagged public disclosures, each a block (one can await while the other serves). */
export interface PositioningResponse extends Envelope {
  /** Absent when the block is served awaiting: its reason is under `_blocks.futures`. */
  futures?: PositioningFutures;
  holdings?: PositioningHoldings;
}

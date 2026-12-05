/**
 * Hero copy, the summary strip and the shared display helpers for the
 * Recession screen (redesign Phase 7, checklist 07 C.1 rules 1 to 8 and the
 * B.2 strip table). Pure: no hooks, no state; the one React call is
 * `createElement` for the lede's Jargon affordance (rule 3).
 *
 * One number, one truth: every probability, label, coefficient and
 * divergence figure is a served field of /api/recession/probability or its
 * formatted value. The band words come from `recession_label` (classified
 * server-side, src/analytics/recession.py) and are never derived from the
 * number here; `labelTone` maps the served word to a tone and returns
 * `reference` for anything else (G20). The only arithmetic in this module is
 * the difference between two served monthly points at the display's 0.1
 * resolution, the count of consecutive rises at that resolution, and slices
 * of served series by count or by date.
 *
 * `BANDS`, `usrecBands`, `TENOR_ORDER` and `FEATURE_LABELS` moved here from
 * RecessionScreen.tsx so the gauge, the panels and the tests read one source.
 */

import { Fragment, createElement, type ReactNode } from "react";
import type { DatedValue, RecessionFeature, RecessionMetrics } from "../../api/types";
import { fmtBps, fmtBpsLevel, fmtMonYr, fmtProb, fmtSigned } from "../../lib/format";
import Jargon from "../shared/Jargon";
import type { StatusTone } from "../shared/SummaryCard";
import type { TabHeroPillTone } from "../shared/TabHero";
import type { FreshLabel } from "../shared/fresh-state";
import type { ChartBand } from "../dashboard/LineChart";
import { DASH } from "../dashboard/hero-copy";
import { recessionVintage, vintageOf as vintageFor } from "../shared/recession-vintage";

export type LabelTone = "clear" | "watch" | "alert" | "reference";

export interface RecessionHeroCopy {
  headline: string;
  pill: string;
  pillTone: TabHeroPillTone;
  glow: string;
  subhead: string;
  lede: ReactNode;
  /** The lede's sentence past the visible three, behind Details (G4), or null. */
  ledeMore: string | null;
  /** Plain-text form of the whole lede paragraph (visible part plus `ledeMore`). */
  ledeText: string;
  note: string;
  footnote: string[];
}

export interface StripSummary {
  tone: StatusTone;
  title: string;
  detail: string;
}

/* ── constants moved from RecessionScreen.tsx ─────────────────────────── */

/** The band edges an API that predates the model revision classifies on (recession.py `_classify_prob`, 20 / 40).
 * The revised API serves its own edges (`band_edges`, [10, 40]); every surface reads `bandEdges(m)`. */
export const LEGACY_BAND_EDGES: readonly [number, number] = [20, 40];

/** The served band edges in percent, or the older API's 20 / 40 when the response carries none (or carries edges
 * that are not two increasing percents inside 0 to 100). Never derived from the number. */
export function bandEdges(m: Pick<RecessionMetrics, "band_edges"> | null | undefined): readonly [number, number] {
  const e = m?.band_edges;
  if (Array.isArray(e) && e.length === 2 && e.every((v) => typeof v === "number" && Number.isFinite(v)) && e[0] >= 1 && e[0] < e[1] && e[1] < 100) {
    return [e[0], e[1]];
  }
  return LEGACY_BAND_EDGES;
}

export type GaugeBand = { to: number; color: string; word: string };

/** The gauge's three bands on the given edges, with the band colour and word (B.1.1). */
export function bandsFor(edges: readonly [number, number]): GaugeBand[] {
  return [
    { to: edges[0], color: "var(--mint)", word: "LOW" },
    { to: edges[1], color: "var(--amber)", word: "ELEVATED" },
    { to: 100, color: "var(--neg)", word: "HIGH RISK" },
  ];
}

/** The older API's bands (20 / 40). */
export const BANDS: GaugeBand[] = bandsFor(LEGACY_BAND_EDGES);

/** Glow behind the hero's right column (C.1 rule 6): mint for Low Risk,
 * amber for Elevated and High Risk (mockup recession.html:169), gray for the
 * loading and unavailable heroes and for any other label. */
export const RECESSION_GLOW = {
  mint: "rgba(38,220,160,.07)",
  amber: "rgba(245,181,46,.06)",
  gray: "rgba(200,210,220,.05)",
} as const;

export const TENOR_ORDER = ["1M", "3M", "6M", "1Y", "2Y", "5Y", "10Y", "30Y"];

/** The fifth input's name (Iteration 1 E2): recession.py computes it as the
 * 10-year minus the 5-year inflation breakeven (T10YIE − T5YIE) because the
 * Conference Board leading index (USSLIND) stopped publishing in February
 * 2020; the old name "Leading-indicator proxy" described the series it
 * replaced, not the one it reads. */
export const BREAKEVEN_LABEL = "10Y − 5Y breakeven spread";

/** Feature key → display label, in the served `model_features` vocabulary. */
export const FEATURE_LABELS: Record<string, string> = {
  yield_curve: "Yield curve (2s10s)",
  unemployment: "Unemployment rate",
  hy_spread: "HY credit spread",
  indpro_yoy: "Industrial production YoY",
  lei_proxy: BREAKEVEN_LABEL,
};

/** Contiguous USREC==1 runs → shaded chart bands. */
export function usrecBands(series: DatedValue[]): ChartBand[] {
  const bands: ChartBand[] = [];
  let open: string | null = null;
  for (const p of series) {
    if (p.value >= 0.5 && open == null) open = p.date;
    if (p.value < 0.5 && open != null) {
      bands.push({ from: open, to: p.date });
      open = null;
    }
  }
  if (open != null && series.length) bands.push({ from: open, to: series[series.length - 1].date });
  return bands;
}

/* ── series helpers ───────────────────────────────────────────────────── */

const todayIsoDate = (): string => new Date().toISOString().slice(0, 10);

/** The value at the display's own 0.1 resolution. */
const tenths = (v: number): number => Math.round(v * 10);

/** The point the h1 speaks for: the largest i whose value is the served
 * `recession_prob` (the server serialises the same float twice); else the
 * largest i dated on or before `todayIso` (the server's own rule; the last
 * served point can be the partial current month); else the last point; -1
 * for an empty series. */
export function headlineIndex(series: DatedValue[], prob: number | null, todayIso?: string): number {
  if (!series.length) return -1;
  if (prob != null) {
    for (let i = series.length - 1; i >= 0; i--) if (series[i].value === prob) return i;
  }
  const today = todayIso ?? todayIsoDate();
  for (let i = series.length - 1; i >= 0; i--) if (series[i].date.slice(0, 10) <= today) return i;
  return series.length - 1;
}

/** `series[i - back]`, or null when fewer than `back + 1` points precede and include i. */
export function priorPoint(series: DatedValue[], i: number, back = 3): DatedValue | null {
  if (i < 0 || i - back < 0) return null;
  return series[i - back] ?? null;
}

/** Consecutive month-over-month rises ending at i, compared at 0.1
 * resolution so a rise the page would not print does not count. */
export function riseStreak(series: DatedValue[], i: number): number {
  let n = 0;
  for (let j = Math.min(i, series.length - 1); j > 0; j--) {
    if (tenths(series[j].value) > tenths(series[j - 1].value)) n++;
    else break;
  }
  return n;
}

/** The three-month change in points at 0.1 resolution (subhead, row 2, strip):
 * null when no prior point exists. Rounded once so the sign word and the
 * printed figure can never disagree. */
export function deltaPoints(series: DatedValue[], i: number, back = 3): { prior: DatedValue; delta: number } | null {
  const prior = priorPoint(series, i, back);
  if (!prior) return null;
  return { prior, delta: (tenths(series[i].value) - tenths(prior.value)) / 10 };
}

/** `series.slice(-n)`. */
export function lastMonths(series: DatedValue[], n: number): DatedValue[] {
  return series.slice(-n);
}

/** null → every point; else the points dated on or after the last point's
 * date shifted back n years (measured from the last served point, never the
 * wall clock). */
export function lastYears(series: DatedValue[], n: number | null): DatedValue[] {
  if (n == null || !series.length) return series;
  const last = series[series.length - 1].date;
  const cutoff = `${Number(last.slice(0, 4)) - n}${last.slice(4)}`;
  return series.filter((p) => p.date >= cutoff);
}

/* ── the served label's tone ──────────────────────────────────────────── */

/** "Low Risk" clear · "Elevated" watch · "High Risk" alert · anything else
 * reference. Never from the number. */
export function labelTone(label: string): LabelTone {
  switch (label) {
    case "Low Risk":
      return "clear";
    case "Elevated":
      return "watch";
    case "High Risk":
      return "alert";
    default:
      return "reference";
  }
}

/** clear mint · watch amber · alert amber (G1: the TabHero pill union has no
 * red; the word carries "High Risk") · else gray. */
export function pillToneFor(label: string): TabHeroPillTone {
  const tone = labelTone(label);
  if (tone === "clear") return "mint";
  if (tone === "watch" || tone === "alert") return "amber";
  return "gray";
}

/** The colour token for a tone on the surfaces that may use red (gauge arc,
 * summary row, scenario result); the TabHero pill goes through pillToneFor. */
export function toneColor(tone: LabelTone): string | undefined {
  switch (tone) {
    case "clear":
      return "var(--mint)";
    case "watch":
      return "var(--amber)";
    case "alert":
      return "var(--neg)";
    default:
      return undefined;
  }
}

/** "under 20%" · "20 to 40%" · "40% and above" (on the given edges, 20 / 40 by default) · "" for any other word. */
export function bandRange(label: string, edges: readonly [number, number] = LEGACY_BAND_EDGES): string {
  switch (labelTone(label)) {
    case "clear":
      return `under ${edges[0]}%`;
    case "watch":
      return `${edges[0]} to ${edges[1]}%`;
    case "alert":
      return `${edges[1]}% and above`;
    default:
      return "";
  }
}

/** "Low Risk under 10%, Elevated 10 to 40%, High Risk 40% and above", on the given edges. */
export function bandSentence(edges: readonly [number, number]): string {
  return `Low Risk under ${edges[0]}%, Elevated ${edges[0]} to ${edges[1]}%, High Risk ${edges[1]}% and above`;
}

/* ── the revised model's served description ───────────────────────────── */

/** The served features of the revised model, or null on an API that predates it (or serves none). */
export function servedFeatures(m: Pick<RecessionMetrics, "model"> | null | undefined): RecessionFeature[] | null {
  const f = m?.model?.features;
  return Array.isArray(f) && f.length ? f : null;
}

/** The served feature with this key, or null. */
export function servedFeature(m: Pick<RecessionMetrics, "model"> | null | undefined, key: string): RecessionFeature | null {
  return servedFeatures(m)?.find((f) => f.key === key) ?? null;
}

/** A served label inside a sentence: the first letter lowered unless the word is an acronym or starts with a
 * digit ("Excess bond premium" → "excess bond premium", "10y−3m Treasury spread" unchanged). */
export function inSentence(label: string): string {
  return /^[A-Z][a-z]/.test(label) ? label[0].toLowerCase() + label.slice(1) : label;
}

/** "YYYY-MM" or "YYYY-MM-DD" → "Jan 2027"; null for anything else. */
export function monthOf(ym: string | null | undefined): string | null {
  return typeof ym === "string" && /^\d{4}-\d{2}/.test(ym) ? fmtMonYr(`${ym.slice(0, 7)}-01`) : null;
}

/** "N months" with the number in words up to twelve. */
const SMALL = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"];
export function monthsWord(n: number): string {
  const w = Number.isInteger(n) && n >= 0 && n < SMALL.length ? SMALL[n] : String(n);
  return `${w} month${n === 1 ? "" : "s"}`;
}

/** "the 10y−3m Treasury spread 12 months earlier and the excess bond premium 3 months earlier" from the served
 * features (each with its own lag), or null without them. */
export function featureLagWords(m: Pick<RecessionMetrics, "model">): string | null {
  const f = servedFeatures(m);
  if (!f) return null;
  const parts = f.map((x) => `the ${inSentence(x.label)} ${monthsWord(x.lag_months)} earlier`);
  return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
}

/** "10y−3m Treasury spread from Jan 2026, excess bond premium from Oct 2026": the month of each scored input, or
 * null when a month is missing. */
export function inputMonthWords(m: Pick<RecessionMetrics, "model">): string | null {
  const f = servedFeatures(m);
  if (!f) return null;
  const parts = f.map((x) => (monthOf(x.month) ? `${inSentence(x.label)} from ${monthOf(x.month)}` : null));
  return parts.every(Boolean) ? parts.join(", ") : null;
}

/** The stored series the served model reads (its features' `series_ids`), or null on an older API. */
export function servedInputIds(m: Pick<RecessionMetrics, "model"> | null | undefined): string[] | null {
  const f = servedFeatures(m);
  if (!f) return null;
  return [...new Set(f.flatMap((x) => x.series_ids ?? []))];
}

/* ── features ─────────────────────────────────────────────────────────── */

/** The served feature's label, else the FEATURE_LABELS label; an unknown key prints with underscores as spaces. */
export function featureLabel(name: string, m?: Pick<RecessionMetrics, "model"> | null): string {
  return servedFeature(m, name)?.label ?? FEATURE_LABELS[name] ?? name.replace(/_/g, " ");
}

/** A served input in its unit: "+0.56 pp", "−0.27 pp" (two decimals, a true minus sign); the dash when null. */
export function fmtFeatureValue(v: number | null | undefined, unit: string): string {
  if (v == null || !Number.isFinite(v)) return DASH;
  const s = `${v > 0 ? "+" : v < 0 ? "\u2212" : ""}${Math.abs(v).toFixed(2)}`;
  return unit ? `${s} ${unit}` : s;
}

/** The current reading of one feature as the cards print it; the dash
 * placeholder when the served input is null. */
export function featureCurrent(name: string, m: RecessionMetrics): string {
  const served = servedFeature(m, name);
  if (served) return fmtFeatureValue(served.value, served.unit);
  const c = m.current_inputs ?? {};
  switch (name) {
    case "yield_curve": {
      const s = m.yield_curve_spread;
      return s != null ? fmtBps(s) : DASH;
    }
    case "unemployment":
      return c.unrate != null ? `${c.unrate.toFixed(1)}%` : DASH;
    case "hy_spread":
      return c.hy_oas != null ? fmtBpsLevel(c.hy_oas) : DASH;
    case "indpro_yoy":
      return c.indpro_yoy != null ? `${c.indpro_yoy.toFixed(1)}%` : DASH;
    case "lei_proxy":
      return c.lei != null ? `${c.lei.toFixed(2)}pp` : DASH;
    default:
      return DASH;
  }
}

/* ── hero copy (C.1) ──────────────────────────────────────────────────── */

const LEDE_HEAD = "The ";
const LEDE_TERM = "logistic model";
/** Codex R-13: the training sample's recession share from the served metadata (`training_recession_months` of
 * `training_n`, "7%" on 2026-10-01), or null when the response does not carry it. */
export function trainingShare(m: RecessionMetrics): string | null {
  const n = m.training_n;
  const k = m.training_recession_months;
  if (n == null || k == null || !(n > 0) || !(k >= 0) || k > n) return null;
  const pct = (k / n) * 100;
  return pct > 0 && pct < 0.5 ? "under 1%" : `${Math.round(pct)}%`;
}

/** Codex R-27: the 2008 peak of the served probability history (its maximum dated in 2008 and that month), or
 * null when the history holds no 2008 point. No number is typed here. */
export function peak2008(series: readonly DatedValue[] | null | undefined): { value: number; date: string } | null {
  let best: { value: number; date: string } | null = null;
  for (const p of series ?? []) {
    if (!String(p.date).startsWith("2008-") || !Number.isFinite(p.value)) continue;
    if (best == null || p.value > best.value) best = { value: p.value, date: p.date };
  }
  return best;
}

function ledeMid(share: string | null): string {
  const sample = share ? `recession months are ${share} of its training months, and it` : "it";
  return ` scores each month's recession odds from inputs three months old; ${sample} is class-balanced, so scores are not calibrated probabilities. Elevated starts at 20%, High Risk at 40%. `;
}
const LEDE_TAIL = " This is the recession model's own score, not the classifier's Recession Risk odds (the Regime context row).";

/** The divergence clause (X4, verbatim): the served label, then whether the
 * two readings agree, by the server's ±20 materiality band. `more` is the
 * material case's second sentence, which sits behind the lede's Details
 * (G4, Iteration 1 step 5: the visible lede is three sentences by
 * construction; the Transparency panel states the same ±20 rule). */
function divergenceParts(m: RecessionMetrics): { head: string; more: string | null } {
  const material = m.divergence_score != null && Math.abs(m.divergence_score) > 20;
  return {
    head: `${m.divergence_label}: credit pricing and the regime classifier's Recession Risk odds ${material ? "disagree" : "tell one story"}.`,
    more: material ? "The divergence is material and requires judgment." : null,
  };
}

/** The three-month change clause shared by both subheads: ", up 1.2 points in three months." or the plain end. */
function changeClause(change: { delta: number } | null, plainEnd: string): string {
  if (!change) return plainEnd;
  if (change.delta > 0) return `, up ${change.delta.toFixed(1)} points in three months.`;
  if (change.delta < 0) return `, down ${Math.abs(change.delta).toFixed(1)} points in three months.`;
  return ", unchanged over three months.";
}

const REVISED_TAIL = " This is the recession model's own probability, not the classifier's Recession Risk odds (the Regime context row).";

/** The hero for the revised model (served `model`): a probability of recession in the target month, read from each
 * input at its own lag, fitted unweighted, with the served band edges and the long-run rate. Every month, lag,
 * label, share and edge is served; nothing is typed here. */
function revisedHeroCopy(m: RecessionMetrics, features: RecessionFeature[]): RecessionHeroCopy {
  const prob = m.recession_prob ?? 0;
  const label = m.recession_label;
  const series = m.recession_prob_series ?? [];
  const i = headlineIndex(series, m.recession_prob, "9999-12-31");
  const tone = labelTone(label);
  const edges = bandEdges(m);
  const info = m.model as NonNullable<RecessionMetrics["model"]>;

  const headline = fmtProb(prob, "percent", 1);
  const target = monthOf(m.probability_month) ?? (i >= 0 ? monthOf(series[i].date) : null);
  const head = target ? `Odds of a US recession in ${target}` : "Odds of a US recession";
  const subhead = `${head}${changeClause(i >= 0 ? deltaPoints(series, i, 3) : null, ".")}`;

  const lags = featureLagWords(m) ?? `${features.length} inputs`;
  const since = monthOf(info.sample_start);
  const fit = info.weighting === "none" ? `fitted unweighted to NBER recessions${since ? ` since ${since}` : ""}, so its output is a probability` : `fitted to NBER recessions${since ? ` since ${since}` : ""}`;
  const mid = ` reads ${lags}, ${fit}. ${bandSentence(edges)}. `;
  const div = divergenceParts(m);
  const divergence = div.more ? `${div.head.slice(0, -1)}. ${div.more}` : div.head;
  const ledeText = `${LEDE_HEAD}${LEDE_TERM}${mid}${divergence}${REVISED_TAIL}`;
  const lede = createElement(Fragment, null, LEDE_HEAD, createElement(Jargon, { term: "recession model" }, LEDE_TERM), mid, div.head, REVISED_TAIL);

  const range = bandRange(label, edges);
  const share = trainingShare(m);
  const peak = peak2008(series);
  const peakClause = peak ? `, and 2008 peaked at ${fmtProb(peak.value, "percent", 1)} in ${fmtMonYr(peak.date)}` : "";
  const base = share ? `; the US was in recession in ${share} of its training months${since ? ` since ${since}` : ""}` : "";
  const fallback = info.fallback ? `${info.fallback_reason ?? "The all-FRED version of the model is serving."} ` : "";
  const note = `${fallback}Sits in the ${label} band${range ? ` (${range})` : ""}${base}${peakClause}.`;

  const footnote = [`Logistic model on ${features.length} input${features.length === 1 ? "" : "s"}: ${features.map((f) => f.label).join(" and ")}`];
  const months = inputMonthWords(m);
  if (months) footnote.push(`${target ? `For ${target} · ` : ""}${months}`);
  else {
    const vintage = recessionVintage(vintageFor(m));
    if (vintage) footnote.push(vintage);
  }

  const pillTone = pillToneFor(label);
  const glow = tone === "clear" ? RECESSION_GLOW.mint : tone === "watch" || tone === "alert" ? RECESSION_GLOW.amber : RECESSION_GLOW.gray;
  return { headline, pill: label, pillTone, glow, subhead, lede, ledeMore: div.more, ledeText, note, footnote };
}

export function heroCopy(m: RecessionMetrics): RecessionHeroCopy {
  const features = servedFeatures(m);
  if (features) return revisedHeroCopy(m, features);
  const prob = m.recession_prob ?? 0;
  const label = m.recession_label;
  const series = m.recession_prob_series ?? [];
  const i = headlineIndex(series, m.recession_prob);
  const tone = labelTone(label);

  // Rule 1: the headline is the served probability, the pill the served word.
  // A4: a probability prints through fmtProb (outside 0–100: the dash).
  const headline = fmtProb(prob, "percent", 1);

  // Rule 2: the three-month change at 0.1 resolution, or the NBER sentence.
  const change = i >= 0 ? deltaPoints(series, i, 3) : null;
  // fix/site-audit D6: the month the headline score is for, never "this month" (on 2026-10-07 the score was
  // September's); the footnote adds the month its inputs come from, the app's one vocabulary.
  const scoredMonth = m.probability_month ?? (i >= 0 ? series[i].date : null);
  const head = scoredMonth ? `Recession odds scored for ${fmtMonYr(scoredMonth)}` : "Recession odds";
  let subhead: string;
  if (!change) subhead = scoredMonth ? `${head}, from inputs three months old.` : `${head}, scored from inputs three months old.`;
  else if (change.delta > 0) subhead = `${head}, up ${change.delta.toFixed(1)} points in three months.`;
  else if (change.delta < 0) subhead = `${head}, down ${Math.abs(change.delta).toFixed(1)} points in three months.`;
  else subhead = `${head}, unchanged over three months.`;

  // Rule 3: X4 with its three edits; the Jargon affordance on "logistic model".
  // G4: the visible lede is the model sentence, the divergence word and the
  // own-probability pointer (three sentences); the material case's second
  // sentence is `ledeMore`. `ledeText` stays the whole paragraph.
  const div = divergenceParts(m);
  const divergence = div.more ? `${div.head.slice(0, -1)}. ${div.more}` : div.head;
  const share = trainingShare(m);
  const mid = ledeMid(share);
  const ledeText = `${LEDE_HEAD}${LEDE_TERM}${mid}${divergence}${LEDE_TAIL}`;
  const lede = createElement(
    Fragment,
    null,
    LEDE_HEAD,
    createElement(Jargon, { term: "recession model" }, LEDE_TERM),
    mid,
    div.head,
    LEDE_TAIL,
  );
  const ledeMore = div.more;

  // Rule 4: the band and its range, without the number (the h1 carries it).
  const range = bandRange(label);
  // Codex R-27: the 2008 peak from the served history, or no clause at all.
  const peak = peak2008(series);
  const peakClause = peak ? `, and 2008 peaked at ${fmtProb(peak.value, "percent", 1)} in ${fmtMonYr(peak.date)}` : "";
  const note = share
    ? `Sits in the ${label} band${range ? ` (${range})` : ""}; recession months are ${share} of the training months (class-balanced, so not a calibrated probability)${peakClause}.`
    : `Sits in the ${label} band${range ? ` (${range})` : ""}; the model is class-balanced, so this is not a calibrated probability${peakClause}.`;

  // Rule 5.
  const footnote = [`Logistic model on ${m.model_features.length} FRED inputs, lagged 3 months`];
  const vintage = recessionVintage({ probability_month: scoredMonth, inputs_through: m.inputs_through });
  if (vintage) footnote.push(vintage);

  // Rule 6.
  const pillTone = pillToneFor(label);
  const glow = tone === "clear" ? RECESSION_GLOW.mint : tone === "watch" || tone === "alert" ? RECESSION_GLOW.amber : RECESSION_GLOW.gray;

  return { headline, pill: label, pillTone, glow, subhead, lede, ledeMore, ledeText, note, footnote };
}

/* ── input freshness (Iteration 1 step 6, E3) ─────────────────────────── */

/** The model's daily inputs (the curve, the HY spread, the two breakevens)
 * and its monthly ones, as /api/freshness `series[]` ids. Together they are
 * fresh-state.ts RECESSION_INPUT_IDS; USSLIND is not among them. */
export const RECESSION_DAILY_IDS: readonly string[] = ["DGS10", "DGS2", "BAMLH0A0HYM2", "T10YIE", "T5YIE"];
export const RECESSION_MONTHLY_IDS: readonly string[] = ["UNRATE", "INDPRO"];

export interface InputsThrough {
  /** "Daily Sep 17 · monthly Aug 2026 print", or one word when both agree. */
  text: string;
  daily: FreshLabel;
  monthly: FreshLabel;
  stale: boolean;
  /** Every input's word, for the title. */
  title: string;
}

const wordOf = (l: FreshLabel): string => (l.muted ? `${l.word} ${l.muted}` : l.word);

/** The "Latest data" words (D6; was "Inputs through") from the server's per-series states (E3): the
 * weakest daily input and the weakest monthly input, each a §5 word. */
export function inputsThrough(group: (ids: readonly string[]) => FreshLabel, m?: Pick<RecessionMetrics, "model"> | null): InputsThrough {
  // The revised model's inputs are monthly series (GS10, TB3MS, the Board's EBP): one word for all of them.
  const served = servedInputIds(m);
  if (served && served.length) {
    const all = group(served);
    return { text: wordOf(all), daily: all, monthly: all, stale: all.stale, title: all.reason ?? "" };
  }
  const daily = group(RECESSION_DAILY_IDS);
  const monthly = group(RECESSION_MONTHLY_IDS);
  const a = wordOf(daily);
  const b = wordOf(monthly);
  return {
    text: a === b ? a : `Daily ${a} · monthly ${b}`,
    daily,
    monthly,
    stale: daily.stale || monthly.stale,
    title: [daily.reason, monthly.reason].filter(Boolean).join(" "),
  };
}

/* ── the summary strip (B.2 table, rule 8) ────────────────────────────── */

/** Amber at this many consecutive rises at 0.1 resolution (G3: the mockup's
 * "three straight rises"; two would over-alarm on monthly noise). */
export const RISE_STREAK_WATCH = 3;

export function stripSummary(m: RecessionMetrics | undefined, q: { isLoading: boolean; isError: boolean; snapshot?: boolean }): StripSummary {
  if (!m) {
    // CP4: a snapshot session says the model is not in it, and why.
    if (q.isError && q.snapshot) return { tone: "gray", title: "Model not in this snapshot", detail: "Computed live on the server" };
    return q.isError
      ? { tone: "gray", title: "Recession model unavailable", detail: "The data service did not answer" }
      : { tone: "gray", title: "Reading the recession model…", detail: "Opens the model inputs" };
  }
  const series = m.recession_prob_series ?? [];
  const i = headlineIndex(series, m.recession_prob);
  if (i < 0) return { tone: "gray", title: "Recession model unavailable", detail: "The data service did not answer" };
  const streak = riseStreak(series, i);
  if (streak >= RISE_STREAK_WATCH) {
    const base = series[i - streak];
    return {
      tone: "amber",
      title: `Watch · ${streak} straight rises`,
      // G4 (Iteration 1 step 5): one line at 390 px; the title says the
      // probability rose each month.
      detail: `Since ${fmtMonYr(base.date)} · ${fmtProb(base.value, "percent", 1)} → ${fmtProb(series[i].value, "percent", 1)}`,
    };
  }
  const change = deltaPoints(series, i, 3);
  if (!change) return { tone: "mint", title: "No consecutive rises", detail: "Fewer than four months on file" };
  // The two end months name the 3-month window (G4: one line at 390 px).
  return {
    tone: "mint",
    title: "No consecutive rises",
    detail: `${fmtSigned(change.delta, 1)} pts · ${fmtMonYr(change.prior.date)} → ${fmtMonYr(series[i].date)}`,
  };
}

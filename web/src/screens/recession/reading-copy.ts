/**
 * "How to read this score" (the #reading panel): what the Recession page's
 * number is, which months the headline and the sliders each read, and how
 * small the training sample is. Copy only: every month, count and share comes
 * from a served field of /api/recession/probability, and nothing here changes
 * a number or what one means. Each tile is two visible sentences (G4) and,
 * where it helps, a third behind Details.
 *
 * The findings it states (2026-12-01 investigation, read-only, on the
 * published database): the fit is class-balanced, so its average in-sample
 * score sits far above the share of months in recession; the headline scores
 * inputs three months older than the newest readings the sliders start from;
 * the sample holds the 2008–09 and 2020 recessions only; unemployment alone
 * barely correlates with recession months, and 2009–14 (high unemployment after
 * the recession ended) accounts for much of its negative coefficient: dropping
 * those months roughly halves it (−2.55 to −1.16 per σ on the 2026-12-01
 * database) but keeps the sign (post-merge review of PR 79).
 * The two sign sentences print only while the served coefficient has that sign.
 */

import type { RecessionMetrics } from "../../api/types";
import { fmtMonYr } from "../../lib/format";
import { trainingShare } from "./recession-copy";

export interface ReadingTile {
  id: "score" | "months" | "sample";
  title: string;
  /** The two visible sentences. */
  text: string;
  /** The sentence(s) behind Details, or null. */
  more: string | null;
}

const NUMBER_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];

/** "2026-08" or "2026-08-01" → "Aug 2026"; null for anything else. */
function monthWord(ym: string | null | undefined): string | null {
  if (!ym || !/^\d{4}-\d{2}/.test(ym)) return null;
  return fmtMonYr(ym.length === 7 ? `${ym}-01` : ym);
}

/** "2008–09" for a run that crosses a year, "2020" for one inside a year. */
function episodeYears(e: { start: string; end: string }): string {
  const a = e.start.slice(0, 4);
  const b = e.end.slice(0, 4);
  return a === b ? a : `${a}–${b.slice(2)}`;
}

/** The month all of `keys` share in `current_input_months`, or null when one is missing or they differ. */
function sharedMonth(months: Record<string, string> | null | undefined, keys: readonly string[]): string | null {
  if (!months) return null;
  const words = keys.map((k) => monthWord(months[k]));
  return words.every((w) => w && w === words[0]) ? words[0] : null;
}

/** "market data from Nov 2026 and economic data from Oct 2026", or null without the served months. */
export function newestReadings(m: Pick<RecessionMetrics, "current_input_months">): string | null {
  const market = sharedMonth(m.current_input_months, ["yield_curve", "hy_spread", "lei_proxy"]);
  const economic = sharedMonth(m.current_input_months, ["unemployment", "indpro_yoy"]);
  if (market && economic) return market === economic ? `all from ${market}` : `market data from ${market} and economic data from ${economic}`;
  return null;
}

function scoreTile(m: RecessionMetrics): ReadingTile {
  const share = trainingShare(m);
  const lift = share
    ? `The model is fitted with class balancing, which weights the rare recession months up and lifts its readings: across its training months the score averages far above the ${share} of months that were recessions.`
    : "The model is fitted with class balancing, which weights the rare recession months up and lifts its readings well above how often recessions actually happen.";
  return {
    id: "score",
    title: "A model score, not a calibrated probability",
    text: `${lift} Read it as relative risk against the model's own history, not as the chance of a recession.`,
    more: "The Low Risk, Elevated and High Risk bands (20% and 40%) are drawn on this score, so the model's history also reaches Elevated in months that were not recessions.",
  };
}

function monthsTile(m: RecessionMetrics): ReadingTile {
  const scored = monthWord(m.probability_month);
  const from = monthWord(m.inputs_through);
  const newest = newestReadings(m);
  const head =
    scored && from
      ? `The headline is the score for ${scored}, built from ${from} inputs: every input is lagged three months.`
      : "The headline scores inputs lagged three months.";
  const sliders = `The Sensitivity sliders start from the newest readings${newest ? ` (${newest})` : ""}, so the two figures can differ, mostly because the inputs have moved since${from ? ` ${from}` : " then"}.`;
  return {
    id: "months",
    title: "Which months it reads",
    text: `${head} ${sliders}`,
    more: "Neither figure is an error: the sliders show how the same fitted model scores the newest readings, rounded to each slider's step and range, a hypothetical rather than a forecast of the headline.",
  };
}

function sampleTile(m: RecessionMetrics): ReadingTile {
  const w = m.training_window;
  const eps = m.training_recessions ?? [];
  const n = m.training_n ?? m.n_training_samples;
  const k = m.training_recession_months;
  const count = eps.length < NUMBER_WORDS.length ? NUMBER_WORDS[eps.length] : String(eps.length);
  const start = monthWord(w?.start);
  const end = monthWord(w?.end);
  const first =
    start && end && n && k != null && eps.length
      ? `Trained on ${start} to ${end}: ${n} months, ${k} of them in recession, from ${count} recession${eps.length === 1 ? "" : "s"} (${eps.map(episodeYears).join(", ")}).`
      : n
        ? `Trained on ${n} months of NBER-dated history.`
        : "Trained on NBER-dated recession history.";
  const signs: string[] = [];
  const coefs = m.feature_coefficients ?? {};
  if ((coefs.unemployment ?? 0) < 0) {
    signs.push(
      "Unemployment's negative sign is a feature of this fit, not an economic finding: on its own, unemployment shows almost no correlation with recession months in this sample, and 2009–14, when it stayed high after the recession had ended, accounts for much of the sign's size (without those years it weakens but stays negative).",
    );
  }
  if ((coefs.yield_curve ?? 0) > 0) {
    signs.push("The yield curve's positive sign (a steeper curve raising the score) runs against the usual inverted-curve signal and is not robust: it turns negative in fits that measure unemployment as a change rather than a level.");
  }
  // The served feature count, so a revision that changes the inputs changes the words with it.
  const nf = m.model_features?.length ?? 0;
  const inputs = nf > 1 ? `${nf < NUMBER_WORDS.length ? NUMBER_WORDS[nf] : nf} inputs` : "inputs";
  return {
    id: "sample",
    title: "A small sample",
    text: `${first} With so few episodes and no out-of-sample test, single coefficients are unstable, so read the ${inputs} together.`,
    more: signs.length ? signs.join(" ") : null,
  };
}

/** The three tiles, in reading order. */
export function readingTiles(m: RecessionMetrics): ReadingTile[] {
  return [scoreTile(m), monthsTile(m), sampleTile(m)];
}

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
import { fmtMonYr, fmtProb } from "../../lib/format";
import { bandEdges, bandSentence, inSentence, monthOf, monthsWord, servedFeatures, trainingShare } from "./recession-copy";

export interface ReadingTile {
  id: "score" | "months" | "sample" | "benchmark";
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

/* ── the revised model (served `model`): a probability, each input at its own lag, the NY Fed benchmark ── */

function revisedScoreTile(m: RecessionMetrics, info: NonNullable<RecessionMetrics["model"]>): ReadingTile {
  const since = monthOf(info.sample_start);
  const target = monthOf(m.probability_month);
  const share = trainingShare(m);
  const unweighted = info.weighting === "none";
  const first = unweighted
    ? `Fitted unweighted to NBER recessions${since ? ` since ${since}` : ""}, so the number is the model's probability that the US is in recession${target ? ` in ${target}` : " in the scored month"}.`
    : `Fitted to NBER recessions${since ? ` since ${since}` : ""}.`;
  const second = share ? ` Across those months the US was in recession ${share} of the time, the long-run rate to read it against.` : "";
  const heldout = info.heldout
    ? ` In a retrospective cross-validation on today's stored data (one recession held out at a time), the fit ranks months with an AUC of ${info.heldout.auc.toFixed(2)} (1 is perfect, 0.5 a coin toss). That is not a real-time track record: the stored history includes later revisions, so real-time accuracy may be lower, and a recession unlike the past ones can still be missed.`
    : "";
  return {
    id: "score",
    title: unweighted ? `A probability, fit to recessions${since ? ` since ${since.slice(-4)}` : ""}` : "What the number is",
    text: `${first}${second}`,
    more: `The bands (${bandSentence(bandEdges(m))}) are drawn on this probability.${heldout}`,
  };
}

function revisedMonthsTile(m: RecessionMetrics, features: NonNullable<ReturnType<typeof servedFeatures>>): ReadingTile {
  const target = monthOf(m.probability_month);
  const reads = features.map((f) => `the ${inSentence(f.label)}${monthOf(f.month) ? ` in ${monthOf(f.month)}` : ""} (${monthsWord(f.lag_months)} before)`);
  const list = reads.length > 1 ? `${reads.slice(0, -1).join(", ")} and ${reads[reads.length - 1]}` : reads[0];
  return {
    id: "months",
    title: "Which months it reads",
    text: `The headline is the probability for ${target ?? "the scored month"}, read from ${list}. The Sensitivity sliders start from those same inputs, so untouched they equal the headline.`,
    more: (m.probability_month ?? "") > new Date().toISOString().slice(0, 7)
      ? "The scored month is ahead of today because each input leads recessions by its own lag: the newest month of the shortest-lag input sets the latest month the model can score."
      : "Each input leads recessions by its own lag, so the newest month of the shortest-lag input sets the latest month the model can score; with the inputs stored now, that month is not ahead of today.",
  };
}

function revisedSampleTile(m: RecessionMetrics): ReadingTile {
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
  const few = eps.length ? `${count[0].toUpperCase()}${count.slice(1)} episodes are still few` : "Recessions are few";
  return {
    id: "sample",
    title: "A small sample",
    text: `${first} ${few}: one recession unlike these can move the fit, and a shock with no warning in the curve or credit markets would be missed.`,
    more: null,
  };
}

function benchmarkTile(m: RecessionMetrics, b: NonNullable<RecessionMetrics["benchmark"]>, features: NonNullable<ReturnType<typeof servedFeatures>>): ReadingTile {
  const month = monthOf(b.target_month);
  // Verifier F3: "the same month" and "the same Treasury spread" only when the served fields say so.
  const sameMonth = b.target_month != null && m.probability_month != null && b.target_month.slice(0, 7) === m.probability_month.slice(0, 7);
  const sharesCurve = features.some((f) => f.key === "curve_3m");
  const others = features.filter((f) => f.key !== "curve_3m").map((f) => inSentence(f.label));
  // Outside review (2026-12-04): the gap is never put down to the extra input alone. The estimator (this model's
  // logistic fit against the NY Fed's probit) and the fit sample differ too.
  const since = monthOf(m.model?.sample_start);
  const adds = others.length ? `this model adds the ${others.join(" and the ")}` : "this model reads its own inputs";
  const why = sameMonth && sharesCurve
    ? ` Both read the same Treasury spread for the same month. The gap reflects three differences together: ${adds}; it is a logistic regression fitted here${since ? ` on months since ${since}` : ""}; and the NY Fed's is a probit with its own published coefficients, fitted on its own sample.`
    : "";
  const against = sameMonth ? `against this model's ${fmtProb(m.recession_prob, "percent", 1)}.` : `beside this model's ${fmtProb(m.recession_prob, "percent", 1)} for ${monthOf(m.probability_month) ?? "its own month"}.`;
  return {
    id: "benchmark",
    title: b.name,
    text: `${fmtProb(b.probability, "percent", 1)} for ${month ?? "its stated month"}, ${against}${why}`,
    more: b.method,
  };
}

/** The tiles, in reading order: the revised model's four when the API serves it (the fourth only with a served
 * benchmark), else the older three. */
export function readingTiles(m: RecessionMetrics): ReadingTile[] {
  const features = servedFeatures(m);
  if (features && m.model) {
    const tiles = [revisedScoreTile(m, m.model), revisedMonthsTile(m, features), revisedSampleTile(m)];
    if (m.benchmark && Number.isFinite(m.benchmark.probability)) tiles.push(benchmarkTile(m, m.benchmark, features));
    return tiles;
  }
  return [scoreTile(m), monthsTile(m), sampleTile(m)];
}

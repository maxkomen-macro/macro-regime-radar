/**
 * The #reading tiles' words (reading-copy.ts): every month, count and share is a served field, the fallbacks
 * print no invented figure, and the sign sentences follow the served coefficients.
 */
import { describe, expect, it } from "vitest";
import type { RecessionMetrics } from "../../api/types";
import { newestReadings, readingTiles } from "./reading-copy";

const SERVED = {
  recession_prob: 10.1,
  recession_label: "Low Risk",
  n_training_samples: 283,
  training_window: { start: "2003-04", end: "2026-11" },
  training_n: 283,
  training_recession_months: 20,
  training_recessions: [
    { start: "2008-01", end: "2009-06" },
    { start: "2020-03", end: "2020-04" },
  ],
  probability_month: "2026-11",
  inputs_through: "2026-08",
  current_input_months: { yield_curve: "2026-11", hy_spread: "2026-11", lei_proxy: "2026-11", unemployment: "2026-10", indpro_yoy: "2026-10" },
  feature_coefficients: { yield_curve: 0.65, unemployment: -2.55, hy_spread: 2.6, indpro_yoy: 0.0, lei_proxy: -0.5 },
  model_features: ["yield_curve", "unemployment", "hy_spread", "indpro_yoy", "lei_proxy"],
} as unknown as RecessionMetrics;

const tile = (m: RecessionMetrics, id: string) => readingTiles(m).find((t) => t.id === id)!;

describe("readingTiles", () => {
  it("names the headline's scored month, its input month and the newest readings from the served fields", () => {
    const t = tile(SERVED, "months");
    expect(t.text).toBe(
      "The headline is the score for Nov 2026, built from Aug 2026 inputs: every input is lagged three months. The Sensitivity sliders start from the newest readings (market data from Nov 2026 and economic data from Oct 2026), so the two figures can differ, mostly because the inputs have moved since Aug 2026.",
    );
  });

  it("falls back to words with no month when the served months are missing", () => {
    const m = { ...SERVED, probability_month: null, inputs_through: null, current_input_months: null } as RecessionMetrics;
    expect(tile(m, "months").text).toBe(
      "The headline scores inputs lagged three months. The Sensitivity sliders start from the newest readings, so the two figures can differ, mostly because the inputs have moved since then.",
    );
  });

  it("states the score is class-balanced with the served recession share, and without it no share", () => {
    expect(tile(SERVED, "score").text).toContain("the 7% of months that were recessions");
    expect(tile(SERVED, "score").title).toBe("A model score, not a calibrated probability");
    const bare = { ...SERVED, training_recession_months: null } as RecessionMetrics;
    expect(tile(bare, "score").text).not.toMatch(/\d/);
  });

  it("counts the served recessions and prints the sign sentences only for the served signs", () => {
    const s = tile(SERVED, "sample");
    expect(s.text).toContain("Trained on Apr 2003 to Nov 2026: 283 months, 20 of them in recession, from two recessions (2008–09, 2020).");
    expect(s.more).toContain("Unemployment's negative sign is a feature of this fit, not an economic finding");
    expect(s.more).toContain("without those years it weakens but stays negative");
    expect(s.more).toContain("turns negative in fits that measure unemployment as a change rather than a level");
    expect(s.more).toContain("The yield curve's positive sign");
    const flipped = { ...SERVED, feature_coefficients: { ...SERVED.feature_coefficients, unemployment: 0.3, yield_curve: -0.4 } } as RecessionMetrics;
    expect(tile(flipped, "sample").more).toBeNull();
    const three = { ...SERVED, training_recessions: [...SERVED.training_recessions!, { start: "2001-03", end: "2001-11" }] } as RecessionMetrics;
    expect(tile(three, "sample").text).toContain("from three recessions (2008–09, 2020, 2001)");
    expect(s.text).toContain("so read the five inputs together.");
    const two = { ...SERVED, model_features: ["yield_curve", "hy_spread"] } as RecessionMetrics;
    expect(tile(two, "sample").text).toContain("so read the two inputs together.");
  });

  it("never claims the sliders reproduce the headline exactly: the Details name the rounding to each slider's step", () => {
    const t = tile(SERVED, "months");
    expect(t.text).not.toMatch(/\bdiffer when\b|\bmatch\b|\bequal\b|\bsame score\b/);
    expect(t.more).toContain("rounded to each slider's step and range");
  });

  it("the yield-curve sentence stands on its own when unemployment's sign is not negative", () => {
    const curveOnly = { ...SERVED, feature_coefficients: { ...SERVED.feature_coefficients, unemployment: 0.3 } } as RecessionMetrics;
    const more = tile(curveOnly, "sample").more as string;
    expect(more.startsWith("The yield curve's positive sign")).toBe(true);
    expect(more).not.toMatch(/same reason/);
  });

  it("prints no training year or count the response did not serve", () => {
    const bare = { ...SERVED, training_window: null, training_n: null, n_training_samples: null, training_recessions: null } as unknown as RecessionMetrics;
    const first = tile(bare, "sample").text.split(". ")[0];
    expect(first).toBe("Trained on NBER-dated recession history");
    expect(tile(bare, "sample").text).not.toMatch(/\d/);
    const countOnly = { ...SERVED, training_window: null } as RecessionMetrics;
    expect(tile(countOnly, "sample").text.startsWith("Trained on 283 months of NBER-dated history.")).toBe(true);
    expect(tile(countOnly, "sample").text).not.toMatch(/20\d\d/);
  });

  it("keeps every visible text to two sentences (G4)", () => {
    for (const t of readingTiles(SERVED)) expect(t.text.split(/(?<=\.)\s+(?=[A-Z])/).length, t.id).toBe(2);
  });
});

describe("newestReadings", () => {
  it("reads one month per group, or null when a group disagrees", () => {
    expect(newestReadings(SERVED)).toBe("market data from Nov 2026 and economic data from Oct 2026");
    expect(newestReadings({ current_input_months: { ...SERVED.current_input_months!, hy_spread: "2026-10" } })).toBeNull();
    expect(newestReadings({ current_input_months: null })).toBeNull();
  });
});

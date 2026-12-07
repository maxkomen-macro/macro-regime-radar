/**
 * The Recession page against the revised API (plan v2, approved 2026-12-02): the screen follows the served model
 * description (`model.features`, `band_edges`, `benchmark`) instead of assuming five inputs and 20 / 40 bands, and
 * keeps its older wording against an API that serves none of them (RecessionScreen.test.tsx covers that path).
 *
 * Fixtures are invented: monthly points from Feb 2025 to Jan 2027 (the target month is ahead of the frozen clock,
 * Wednesday Dec 2 2026, as the revised model's always is), two features with made-up values and coefficients, and a
 * benchmark series on the same months. No figure here is a real reading.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import RecessionScreen from "./RecessionScreen";
import type { DatedValue, Freshness, RecessionMetrics, RecessionScenarioRequest, RecessionScenarioResult, Regime, SeriesState } from "../../api/types";
import { renderWithProviders, stubFetch } from "../../test/utils";
import { bandEdges, bandRange, featureLabel, fmtFeatureValue, heroCopy, inputMonthWords } from "./recession-copy";
import { readingTiles } from "./reading-copy";
import { benchmarkOn, firstAhead } from "./ProbabilityHistory";
import { currentInputs, sameFit, scenarioFit } from "./SensitivityPanel";
import { RecessionBandLegend, revisedRecessionWords, trainingWords } from "../methodology/MethodologyScreen";

const NOW = new Date("2026-12-02T15:00:00Z");
const ROUTE = "/app/recession";

function monthEnds(from: string, to: string): string[] {
  const [fy, fm] = from.split("-").map(Number);
  const [ty, tm] = to.split("-").map(Number);
  const out: string[] = [];
  for (let idx = fy * 12 + (fm - 1); idx <= ty * 12 + (tm - 1); idx++) {
    const y = Math.floor(idx / 12);
    const m = (idx % 12) + 1;
    const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
    out.push(`${y}-${String(m).padStart(2, "0")}-${String(last).padStart(2, "0")}`);
  }
  return out;
}

const DATES = monthEnds("2025-02", "2027-01");
/** Filler at 3.0 to 3.9, the headline 4.2 last (Jan 2027), 6.0 three months before it. */
const probSeries = (): DatedValue[] =>
  DATES.map((date, i) => ({ date, value: date === "2027-01-31" ? 4.2 : date === "2026-10-31" ? 6.0 : 3 + (i % 4) * 0.3 }));
const benchSeries = (): DatedValue[] => DATES.map((date, i) => ({ date, value: date === "2027-01-31" ? 18.7 : 20 + (i % 3) }));

function revised(over: Partial<RecessionMetrics> = {}): RecessionMetrics {
  return {
    probability_source: "recession_model",
    recession_prob: 4.2,
    recession_label: "Low Risk",
    recession_color: "#2ecc71",
    yield_curve_spread: 60,
    yield_curve_pct_rank: 50,
    inversion_duration_months: 0,
    is_inverted: false,
    divergence_score: 5,
    divergence_label: "Aligned",
    divergence_color: "#2ecc71",
    recession_prob_series: probSeries(),
    yield_curve_series: [{ date: "2026-11-01", value: 0.6 }],
    usrec_series: DATES.filter((d) => d <= "2026-10-31").map((date) => ({ date, value: 0 })),
    n_training_samples: 643,
    training_window: { start: "1973-04", end: "2026-10" },
    training_n: 643,
    training_recession_months: 74,
    training_recessions: [
      { start: "1973-12", end: "1975-03" },
      { start: "1980-02", end: "1980-07" },
      { start: "1981-08", end: "1982-11" },
      { start: "1990-08", end: "1991-03" },
      { start: "2001-04", end: "2001-11" },
      { start: "2008-01", end: "2009-06" },
      { start: "2020-03", end: "2020-04" },
    ],
    model_features: ["curve_3m", "ebp"],
    feature_coefficients: { curve_3m: -1.42, ebp: 1.15 },
    data_as_of: "2026-11-01",
    curve_shape: {},
    current_inputs: { curve_3m: 0.56, ebp: -0.265 },
    probability_month: "2027-01",
    inputs_through: "2026-10",
    band_edges: [10, 40],
    model: {
      id: "curve_ebp",
      name: "10y−3m spread and excess bond premium",
      fallback: false,
      fallback_reason: null,
      weighting: "none",
      base_rate: 11.5,
      sample_start: "1973-04",
      heldout: { auc: 0.9, brier: 0.069, method: "Each recession hidden in turn, with 24 months either side, and the months between refitted in five-year blocks." },
      features: [
        {
          key: "curve_3m",
          label: "10y−3m Treasury spread",
          lag_months: 12,
          unit: "pp",
          value: 0.56,
          month: "2026-01",
          coefficient: -1.42,
          source: "FRED GS10 − TB3MS",
          series_ids: ["GS10", "TB3MS"],
          slider: { min: -3, max: 4, step: 0.05 },
        },
        {
          key: "ebp",
          label: "Excess bond premium",
          lag_months: 3,
          unit: "pp",
          value: -0.265,
          month: "2026-10",
          coefficient: 1.15,
          source: "Federal Reserve Board",
          series_ids: ["EBP"],
          slider: { min: -1.5, max: 3, step: 0.05 },
        },
      ],
    },
    benchmark: {
      name: "NY Fed yield-curve method",
      probability: 18.7,
      target_month: "2027-01",
      method: "A probit on the same 10y−3m spread 12 months earlier, with the NY Fed's published coefficients.",
      series: benchSeries(),
    },
    ...over,
  };
}

const REGIME: Regime = { date: "2026-10-01", label: "Goldilocks", confidence: 0.5, growth_trend: 0.2, inflation_trend: -0.5, prob_goldilocks: 0.64, prob_overheating: 0.004, prob_stagflation: 0.005, prob_recession: 0.35 };
const st = (id: string, as_of: string): SeriesState => ({ id, label: id, kind: "fred", cadence: "monthly", as_of, state: "close", delay_min: null, cycles_behind: 0, stale: false, discontinued: false, reason: `${id} reason.` });
const freshness = (): Freshness => ({
  regimes_date: "2026-10-01",
  signals_date: "2026-11-01",
  market_daily_date: "2026-12-01",
  market_intraday_ts: null,
  news_published_at: null,
  raw_series_date: "2026-11-01",
  generated_at: "2026-12-02T15:00:00Z",
  series: [st("GS10", "2026-11-01"), st("TB3MS", "2026-11-01"), st("EBP", "2026-10-01")],
});
const posted: RecessionScenarioRequest[] = [];
const RESULT: RecessionScenarioResult = { probability: 4.2, label: "Low Risk", color: "#2ecc71", baseline_prob: 4.2, delta_pp: 0 };

function render(m: () => RecessionMetrics = () => revised()) {
  stubFetch({
    "/api/recession/probability": () => m(),
    "/api/recession/scenario": (_u: URL, init?: RequestInit) => {
      posted.push(JSON.parse(String(init?.body)));
      return RESULT;
    },
    "/api/regime/latest": () => REGIME,
    "/api/freshness": () => freshness(),
  });
  return renderWithProviders(
    <main id="main-content">
      <RecessionScreen />
    </main>,
    { route: ROUTE },
  );
}

function text(el: Element | null | undefined): string {
  if (!el) return "";
  const walk = (n: Node): string => {
    if (n.nodeType === Node.TEXT_NODE) return n.textContent ?? "";
    if (n.nodeType !== Node.ELEMENT_NODE) return "";
    const e = n as Element;
    if (e.hasAttribute("hidden")) return "";
    return [...e.childNodes].map(walk).join("");
  };
  return walk(el).replace(/\s+/g, " ").trim();
}
/** Every word on the page, hidden subtrees (Details, tooltips) included. */
const allText = () => (document.querySelector("main")?.textContent ?? "").replace(/\s+/g, " ");
const byId = (id: string) => document.getElementById(id) as HTMLElement;
const awaitHero = () => screen.findByRole("heading", { level: 1, name: "4.2%" });

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  window.history.replaceState(null, "", ROUTE);
  posted.length = 0;
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("Recession page against the revised API", () => {
  it("names the target month, the served bands and the fallback-free model in the hero", async () => {
    render();
    await awaitHero();
    const hero = byId("recession-hero");
    expect(text(hero)).toContain("Odds of a US recession in Jan 2027, down 1.8 points in three months.");
    expect(text(hero)).toContain("Low Risk under 10%, Elevated 10 to 40%, High Risk 40% and above");
    expect(text(hero)).toContain("Sits in the Low Risk band (under 10%); the US was in recession in 12% of its training months since Apr 1973.");
    expect(hero.querySelector("[title^='The recession model']")?.getAttribute("title")).toBe(
      "The recession model's own band: Low Risk under 10%, Elevated 10 to 40%, High Risk 40% and above",
    );
    const ticks = [...hero.querySelectorAll("svg text[data-role='tick']")].map((t) => t.textContent);
    expect(ticks).toEqual(["0", "10", "40", "100"]);
  });

  it("draws one input card and one slider per served feature, seeded with the scored inputs, and posts them by key", async () => {
    render();
    await awaitHero();
    const cards = [...byId("model").querySelectorAll("article")];
    expect(cards.map((a) => a.getAttribute("data-feature"))).toEqual(["curve_3m", "ebp"]);
    expect(text(cards[0])).toContain("+0.56 pp");
    expect(text(cards[0])).toContain("twelve months before the scored month · Jan 2026");
    expect(text(cards[1])).toContain("−0.27 pp");
    expect(text(cards[1])).toContain("three months before the scored month · Oct 2026");
    expect(byId("model").querySelector(".mrr-rec-inputs")?.getAttribute("data-count")).toBe("2");

    const ranges = [...byId("sensitivity").querySelectorAll("input[type='range']")];
    expect(ranges).toHaveLength(2);
    // Untouched, the posted inputs are the scored month's own, unrounded, so the result is the headline.
    await waitFor(() => expect(posted.length).toBeGreaterThan(0));
    expect(posted[0]).toEqual({ inputs: { curve_3m: 0.56, ebp: -0.265 } });
    expect(text(byId("sensitivity"))).toContain("Move the model's two inputs and watch 4.2% respond.");
    expect(text(byId("sensitivity"))).toContain("The scored month's own inputs under the fitted coefficients, so untouched this equals the headline.");
  });

  it("shows the NY Fed benchmark in the summary, the reading card and the chart", async () => {
    render();
    await awaitHero();
    const summary = byId("recession-summary");
    expect(text(summary)).toContain("NY Fed method");
    expect(text(summary)).toContain("18.7% · Jan 2027");
    const reading = byId("reading");
    expect(reading.querySelector(".mrr-rec-reading")?.getAttribute("data-tiles")).toBe("4");
    expect(text(reading.querySelector("[data-reading='benchmark']"))).toContain(
      "18.7% for Jan 2027, against this model's 4.2%. Both read the same Treasury spread for the same month. The gap reflects three differences together: this model adds the excess bond premium; it is a logistic regression fitted here on months since Apr 1973; and the NY Fed's is a probit with its own published coefficients, fitted on its own sample.",
    );
    // Two plotted lines (model and benchmark) and the dotted rule where the months ahead begin (Dec 2026).
    const chart = byId("recession-hero").querySelector(".mrr-rec-history") as HTMLElement;
    expect(chart.querySelectorAll("svg path[stroke-dasharray='4 3']")).toHaveLength(1);
    expect(chart.querySelector("svg line[data-role='vmarker']")).not.toBeNull();
    expect(text(chart)).toContain("months right of the dotted rule are still ahead");
    expect(text(chart)).toContain("dashed rules the 10/40 band edges, the grey dashed line the NY Fed yield-curve method");
    // The model line spans 3 to 6 and the benchmark 18.7 to 22: the chart pools both, so it draws the 10% rule, and
    // the key names it (Codex S-04).
    expect(text(chart.querySelector("[data-role='rule-key']"))).toContain("10%");
  });

  it("claims a shared spread and month for the benchmark only when the served fields say so (verifier F3)", async () => {
    render(() => revised({ benchmark: { ...revised().benchmark!, target_month: "2026-12" } }));
    await awaitHero();
    const tile = text(byId("reading").querySelector("[data-reading='benchmark']"));
    expect(tile).toContain("18.7% for Dec 2026, beside this model's 4.2% for Jan 2027.");
    expect(tile).not.toContain("same month");
  });

  it("keeps old-model sentences off the revised page: no untraced feature-test claim, no five-input training line (verifier F4, F5)", async () => {
    render(() => revised({ training_window: null, training_n: 0 }));
    await awaitHero();
    expect(text(byId("transparency"))).not.toMatch(/Unemployment and industrial production were tested/);
    expect(trainingWords({ ...revised(), training_window: null, training_n: 0 })).toBe("");
  });

  it("Methodology: the band legend reads the served edges, and the benchmark's month is claimed only when it matches (Codex S-07, S-08)", async () => {
    expect(revisedRecessionWords(revised())).toContain("is shown beside it for the same month.");
    const other = revisedRecessionWords(revised({ benchmark: { ...revised().benchmark!, target_month: "2026-12" } }));
    expect(other).toContain("is shown beside it for Dec 2026.");
    expect(other).not.toContain("same month");
    renderWithProviders(<RecessionBandLegend edges={bandEdges(revised())} />);
    expect(document.body.textContent).toContain("< 10%");
    expect(document.body.textContent).toContain("10–40%");
    expect(document.body.textContent).toContain("≥ 40%");
  });

  it("says unweighted in the disclosure only when the served model is (verifier F2)", async () => {
    render(() => revised({ model: { ...revised().model!, weighting: "balanced" } }));
    await awaitHero();
    expect(document.body.textContent).toContain("fitted on NBER-dated months");
    expect(document.body.textContent).not.toContain("unweighted on NBER-dated months");
  });

  it("drops the benchmark everywhere when the API serves none", async () => {
    render(() => revised({ benchmark: null }));
    await awaitHero();
    expect(text(byId("recession-summary"))).not.toContain("NY Fed");
    expect(byId("reading").querySelector("[data-reading='benchmark']")).toBeNull();
    expect(byId("reading").querySelector(".mrr-rec-reading")?.getAttribute("data-tiles")).toBe("3");
    expect(byId("recession-hero").querySelectorAll(".mrr-rec-history svg path[stroke-dasharray='4 3']")).toHaveLength(0);
  });

  it("says when the all-FRED fallback is serving, and leaves out the EBP revision note", async () => {
    const base = revised();
    const features = [
      base.model!.features[0],
      { ...base.model!.features[1], key: "baa_10y", label: "Baa corporate − 10-year Treasury spread", value: 1.62, source: "FRED BAA − GS10", series_ids: ["BAA", "GS10"] },
    ];
    const reason = "The Fed Board's excess bond premium file last covered Jun 2026, so the all-FRED version (Baa spread in its place) is serving.";
    render(() => revised({ model: { ...base.model!, id: "curve_baa", fallback: true, fallback_reason: reason, features }, model_features: ["curve_3m", "baa_10y"], feature_coefficients: { curve_3m: -1.3, baa_10y: 0.9 } }));
    await awaitHero();
    expect(text(byId("recession-hero"))).toContain(reason);
    expect(text(byId("transparency"))).toContain(reason);
    expect(allText()).not.toContain("revises its whole history");
    expect(allText()).not.toContain("excess bond premium's history");
  });

  it("drops inputs written for another model when the served model switches, and posts the new model's own (Codex S-01)", async () => {
    const base = revised();
    const baa = { ...base.model!.features[1], key: "baa_10y", label: "Baa corporate − 10-year Treasury spread", value: 1.62, source: "FRED BAA − GS10", series_ids: ["BAA", "GS10"] };
    let current = base;
    const { client } = render(() => current);
    await awaitHero();
    const ranges = () => [...byId("sensitivity").querySelectorAll<HTMLInputElement>("input[type='range']")];
    fireEvent.change(ranges()[1], { target: { value: "0.5" } });
    await waitFor(() => expect(posted.some((b) => "inputs" in b && b.inputs.ebp === 0.5)).toBe(true));
    current = revised({ model: { ...base.model!, id: "curve_baa", fallback: true, fallback_reason: "Fallback serving.", features: [base.model!.features[0], baa] }, model_features: ["curve_3m", "baa_10y"], feature_coefficients: { curve_3m: -1.3, baa_10y: 0.9 } });
    posted.length = 0;
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(text(byId("sensitivity"))).toContain("Baa corporate"));
    // The invalidation may refetch the old scenario once before the screen moves on; the panel then seeds from the
    // new model's own inputs, with no slider left undefined.
    await waitFor(() => expect(posted[posted.length - 1]).toEqual({ inputs: { curve_3m: 0.56, baa_10y: 1.62 } }));
    expect(text(byId("sensitivity"))).toContain("seeded from the inputs for Jan 2027");
    expect(text(byId("sensitivity"))).not.toMatch(/undefined|NaN/);
    expect(ranges()).toHaveLength(2);
  });

  it("keeps the exact scored input when a number field is focused and left unchanged (Codex S-02)", async () => {
    render();
    await awaitHero();
    const fields = [...byId("sensitivity").querySelectorAll<HTMLInputElement>("input[type='number']")];
    expect(fields).toHaveLength(2);
    fireEvent.focus(fields[1]);
    fireEvent.blur(fields[1]);
    expect(text(byId("sensitivity"))).toContain("seeded from the inputs for Jan 2027");
    await waitFor(() => expect(posted.length).toBeGreaterThan(0));
    for (const b of posted) expect(b).toEqual({ inputs: { curve_3m: 0.56, ebp: -0.265 } });
  });

  it("takes a typed value as typed, even the seed's own rounding (Codex S-05)", async () => {
    render();
    await awaitHero();
    const field = () => [...byId("sensitivity").querySelectorAll<HTMLInputElement>("input[type='number']")][1];
    // Enter without typing keeps the exact seed too.
    fireEvent.focus(field());
    fireEvent.keyDown(field(), { key: "Enter" });
    await waitFor(() => expect(posted.length).toBeGreaterThan(0));
    for (const b of posted) expect(b).toEqual({ inputs: { curve_3m: 0.56, ebp: -0.265 } });
    // Typing -0.27, the seed's two-place display, is an edit: it posts -0.27 and the panel reads as modified.
    // (A user retypes the field: React sees a change only when the text differs, so clear it first.)
    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: "" } });
    fireEvent.change(field(), { target: { value: "-0.27" } });
    fireEvent.blur(field());
    await waitFor(() => expect(posted.at(-1)).toEqual({ inputs: { curve_3m: 0.56, ebp: -0.27 } }));
    expect(text(byId("sensitivity"))).toContain("modified by you");
  });

  it("never shows a scenario scored against an older fit beside a refitted headline (Codex S-09)", async () => {
    // The server scores against its own generation and reports that generation's headline as baseline_prob.
    let served = 4.2;
    let current = revised();
    stubFetch({
      "/api/recession/probability": () => current,
      "/api/recession/scenario": (_u: URL, init?: RequestInit) => {
        posted.push(JSON.parse(String(init?.body)));
        return { probability: served, label: "Low Risk", color: "#2ecc71", baseline_prob: served, delta_pp: 0 };
      },
      "/api/regime/latest": () => REGIME,
      "/api/freshness": () => freshness(),
    });
    const { client } = renderWithProviders(
      <main id="main-content">
        <RecessionScreen />
      </main>,
      { route: ROUTE },
    );
    await awaitHero();
    const figure = () => text(document.querySelector("[data-figure='scenario']"));
    await waitFor(() => expect(figure()).toContain("4.2%"));
    const first = posted.length;
    // A refit with unchanged inputs: only the headline query refreshes, so the scenario's inputs are identical.
    served = 7.8;
    current = revised({ recession_prob: 7.8 });
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["recession", "probability"] });
    });
    await screen.findByRole("heading", { level: 1, name: "7.8%" });
    expect(figure()).not.toContain("4.2%");
    await waitFor(() => expect(figure()).toContain("7.8%"));
    expect(posted.length).toBeGreaterThan(first);
    expect(posted.at(-1)).toEqual(posted[first - 1]);
  });

  it("holds back a scenario whose baseline is not the headline on screen (Codex S-09)", async () => {
    stubFetch({
      "/api/recession/probability": () => revised(),
      "/api/recession/scenario": () => ({ probability: 7.8, label: "Low Risk", color: "#2ecc71", baseline_prob: 7.8, delta_pp: 0 }),
      "/api/regime/latest": () => REGIME,
      "/api/freshness": () => freshness(),
    });
    renderWithProviders(
      <main id="main-content">
        <RecessionScreen />
      </main>,
      { route: ROUTE },
    );
    await awaitHero();
    const figure = () => text(document.querySelector("[data-figure='scenario']"));
    await waitFor(() => expect(document.querySelector("[data-figure='scenario']")).not.toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 300));
    });
    expect(figure()).not.toContain("7.8%");
    expect(figure()).not.toMatch(/Nothing on file|not available/);
  });

  it("shows a scenario only when it carries the headline's fit id (outside review, 2026-12-04)", async () => {
    let fit = "fit-other";
    stubFetch({
      "/api/recession/probability": () => revised({ model: { ...revised().model!, fit_id: "fit-served" } }),
      // The same baseline as the headline: only the fit id tells the two fits apart.
      "/api/recession/scenario": () => ({ probability: 6.1, label: "Low Risk", color: "#2ecc71", baseline_prob: 4.2, delta_pp: 1.9, fit_id: fit }),
      "/api/regime/latest": () => REGIME,
      "/api/freshness": () => freshness(),
    });
    const { client } = renderWithProviders(
      <main id="main-content">
        <RecessionScreen />
      </main>,
      { route: ROUTE },
    );
    await awaitHero();
    const figure = () => text(document.querySelector("[data-figure='scenario']"));
    await waitFor(() => expect(document.querySelector("[data-figure='scenario']")).not.toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 300));
    });
    expect(figure()).not.toContain("6.1%");
    fit = "fit-served";
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["recession", "scenario"] });
    });
    await waitFor(() => expect(figure()).toContain("6.1%"));
  });

  it("holds back a same-fit scenario scored against another headline (outside review, 2026-12-07)", async () => {
    // A revised premium month past the training sample moves the headline (4.2 to 5.2 here) under one fit id.
    let baseline = 4.2;
    stubFetch({
      "/api/recession/probability": () => revised({ recession_prob: 5.2, model: { ...revised().model!, fit_id: "fit-served" } }),
      "/api/recession/scenario": () => ({ probability: 6.1, label: "Low Risk", color: "#2ecc71", baseline_prob: baseline, delta_pp: 6.1 - baseline, fit_id: "fit-served" }),
      "/api/regime/latest": () => REGIME,
      "/api/freshness": () => freshness(),
    });
    const { client } = renderWithProviders(
      <main id="main-content">
        <RecessionScreen />
      </main>,
      { route: ROUTE },
    );
    await screen.findByRole("heading", { level: 1, name: "5.2%" });
    const figure = () => text(document.querySelector("[data-figure='scenario']"));
    await waitFor(() => expect(document.querySelector("[data-figure='scenario']")).not.toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 300));
    });
    expect(figure()).not.toContain("6.1%");
    baseline = 5.2;
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["recession", "scenario"] });
    });
    await waitFor(() => expect(figure()).toContain("6.1%"));
  });

  it("never shows a scenario without a baseline from an API that predates fit ids (outside review, 2026-12-04)", async () => {
    stubFetch({
      "/api/recession/probability": () => revised(),
      "/api/recession/scenario": () => ({ probability: 6.1, label: "Low Risk", color: "#2ecc71", baseline_prob: null, delta_pp: null }),
      "/api/regime/latest": () => REGIME,
      "/api/freshness": () => freshness(),
    });
    renderWithProviders(
      <main id="main-content">
        <RecessionScreen />
      </main>,
      { route: ROUTE },
    );
    await awaitHero();
    await waitFor(() => expect(document.querySelector("[data-figure='scenario']")).not.toBeNull());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 300));
    });
    expect(text(document.querySelector("[data-figure='scenario']"))).not.toContain("6.1%");
  });

  it("prints none of the older model's claims", async () => {
    render();
    await awaitHero();
    const words = allText();
    for (const banned of ["class-balanced", "not a calibrated probability", "five inputs", "Elevated starts at 20%", "20 to 40%", "lagged three months", "inputs three months old", "The model reads the daily FRED 2Y and 10Y series only"]) {
      expect(words, banned).not.toContain(banned);
    }
  });
});

describe("revised copy helpers", () => {
  const m = revised();
  it("reads the served band edges and falls back to 20 / 40 without them", () => {
    expect(bandEdges(m)).toEqual([10, 40]);
    expect(bandEdges({ band_edges: null })).toEqual([20, 40]);
    expect(bandEdges({ band_edges: [40, 10] })).toEqual([20, 40]);
    expect(bandRange("Elevated", bandEdges(m))).toBe("10 to 40%");
    expect(bandRange("Elevated")).toBe("20 to 40%");
  });

  it("labels and formats served features", () => {
    expect(featureLabel("ebp", m)).toBe("Excess bond premium");
    expect(featureLabel("ebp")).toBe("ebp");
    expect(fmtFeatureValue(-0.265, "pp")).toBe("−0.27 pp");
    expect(fmtFeatureValue(null, "pp")).toBe("—");
    expect(inputMonthWords(m)).toBe("10y−3m Treasury spread from Jan 2026, excess bond premium from Oct 2026");
  });

  it("builds the hero footnote from the served features and months", () => {
    expect(heroCopy(m).footnote).toEqual(["Logistic model on 2 inputs: 10y−3m Treasury spread and Excess bond premium", "For Jan 2027 · 10y−3m Treasury spread from Jan 2026, excess bond premium from Oct 2026"]);
  });

  it("writes the four reading tiles from served fields", () => {
    const tiles = readingTiles(m);
    expect(tiles.map((t) => t.id)).toEqual(["score", "months", "sample", "benchmark"]);
    expect(tiles[0].title).toBe("A probability, fit to recessions since 1973");
    expect(tiles[0].more).toContain("an AUC of 0.90");
    // Outside review (2026-12-04): a retrospective cross-validation, never called a real-time record.
    expect(tiles[0].more).toContain("retrospective cross-validation on today's stored data");
    expect(tiles[0].more).toContain("not a real-time track record");
    expect(tiles[1].text).toBe(
      "The headline is the probability for Jan 2027, read from the 10y−3m Treasury spread in Jan 2026 (twelve months before) and the excess bond premium in Oct 2026 (three months before). The Sensitivity sliders start from those same inputs, so untouched they equal the headline.",
    );
    expect(tiles[2].text).toContain("from seven recessions (1973–75, 1980, 1981–82, 1990–91, 2001, 2008–09, 2020)");
  });

  it("says the scored month is ahead of today only when it is (Codex S-03)", () => {
    expect(readingTiles(m)[1].more).toContain("is ahead of today");
    const past = readingTiles(revised({ probability_month: "2026-10" }))[1].more;
    expect(past).not.toContain("is ahead of today");
    expect(past).toContain("not ahead of today");
  });

  it("aligns the benchmark to the plotted months and finds the first month ahead", () => {
    const plotted = m.recession_prob_series;
    expect(benchmarkOn(plotted, m)?.length).toBe(plotted.length);
    expect(benchmarkOn(plotted, { benchmark: { ...m.benchmark!, series: benchSeries().slice(1) } })).toBeNull();
    expect(firstAhead(plotted, "2026-12")).toBe("2027-01-31");
    expect(firstAhead(plotted, "2027-01")).toBeNull();
  });
});

describe("which fit a scenario belongs to (outside review, 2026-12-04)", () => {
  const served = { recession_prob: 4.2, model: { ...revised().model!, fit_id: "abc" } };
  it("matches on the fit id and the headline when the API serves an id", () => {
    expect(sameFit({ baseline_prob: 4.2, fit_id: "abc" }, served)).toBe(true);
    // Outside review (2026-12-07): a revised input month moves the headline under the same fit.
    expect(sameFit({ baseline_prob: 5.2, fit_id: "abc" }, served)).toBe(false);
    expect(sameFit({ baseline_prob: null, fit_id: "abc" }, served)).toBe(false);
    expect(sameFit({ baseline_prob: 4.2, fit_id: "xyz" }, served)).toBe(false);
    expect(sameFit({ baseline_prob: 4.2 }, served)).toBe(false);                     // one side without an id
    expect(sameFit({ baseline_prob: 4.2, fit_id: "abc" }, { recession_prob: 4.2, model: revised().model })).toBe(false);
  });
  it("needs a baseline equal to the headline from an API without fit ids", () => {
    const old = { recession_prob: 4.2, model: revised().model };
    expect(sameFit({ baseline_prob: 4.2 }, old)).toBe(true);
    expect(sameFit({ baseline_prob: 7.8 }, old)).toBe(false);
    expect(sameFit({ baseline_prob: null }, old)).toBe(false);
    expect(sameFit(undefined, old)).toBe(false);
  });
  it("keys the scenario query on the fit id when served", () => {
    expect(scenarioFit(revised({ model: { ...revised().model!, fit_id: "abc" } }))).toBe("fit:abc|4.2");
    // the same fit under a revised headline is another key, so the cached answer is not reused
    expect(scenarioFit(revised({ recession_prob: 5.2, model: { ...revised().model!, fit_id: "abc" } }))).toBe("fit:abc|5.2");
    expect(scenarioFit(revised())).toBe("2027-01|4.2");
  });
  it("drops inputs written for another feature set, even while a debounce still holds them", () => {
    expect(currentInputs({ inputs: { curve_3m: 0.5, ebp: 0.1 } }, "curve_3m,ebp")).toEqual({ inputs: { curve_3m: 0.5, ebp: 0.1 } });
    expect(currentInputs({ inputs: { curve_3m: 0.5, ebp: 0.1 } }, "baa_10y,curve_3m")).toBeNull();
    expect(currentInputs(null, "curve_3m,ebp")).toBeNull();
  });
});

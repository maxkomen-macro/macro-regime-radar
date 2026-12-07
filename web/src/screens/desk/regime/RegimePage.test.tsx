/**
 * Regime (DESK_FRAME3_SPEC §5) against the §12.5 fixture: the label and its
 * five-year strip, the recession model labeled as the one fitted thing, the
 * regime table with the current row marked, the next two prints spelled from
 * their served thresholds, the last five changes, and Awaiting refresh with
 * the labels kept when /regime fails.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import DeskShell from "../DeskShell";
import regime from "../../../fixtures/desk/regime.json";
import { renderWithProviders } from "../../../test/utils";
import { deskError, stubDesk } from "../../../test/desk";
import { TAGGED_LINE, oddsWords, flipTone, flipWords, meantNote, mom, momSigned, otherWords, printedWords, publishedPrintWords, publishedTail, REGIMES, returnWords, runs, trendTone } from "./RegimePage";

type Over = Record<string, unknown>;
/** The fixture with some blocks replaced (or removed with `undefined`). */
function served(over: Over) {
  const out: Over = { ...regime };
  for (const [k, v] of Object.entries(over)) {
    if (v === undefined) delete out[k];
    else out[k] = v;
  }
  return out;
}

/** The pre-revision recession block (five inputs, all three months back, bands at 20 / 40, trained from 2003):
 *  the fixture serves the revised model since plan v2, and the older API's shape keeps its own coverage here. */
const LEGACY_REC = {
  ...regime.recession,
  band: "low",
  band_edges: [0.2, 0.4],
  feature_months: { yield_curve: "2026-05", unemployment: "2026-05", hy_spread: "2026-05", indpro_yoy: "2026-05", lei_proxy: "2026-05" },
  training: { start: "2003-04", end: "2026-09" },
};
const legacyServed = () => served({ recession: LEGACY_REC });

function renderTab() {
  return renderWithProviders(
    <Routes>
      <Route path="/desk/:page?" element={<DeskShell />} />
    </Routes>,
    { route: "/desk/regime" },
  );
}

const realFetch = globalThis.fetch;
beforeEach(() => {
  stubDesk();
});
afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("Regime words", () => {
  it("Codex R-04, R-08: the table's note names what is not in it, and each return status has its own words", () => {
    const t = { months: 10, spx_n: 7, spx_pending: 1, spx_missing: 2, vix_days: 150, vix_sessions: 152 };
    const lines = meantNote({ rows: [], lag_months: 2, totals: t, vix_coverage: { stored: true, first: null, last: null, off_session_dropped: 1, invalid: 0 } });
    expect(lines?.slice(1)).toEqual([
      "S&P: 7 complete months of 10 labels; 1 month not over yet; 2 months missing a month-end close.",
      "VIX: 150 of 152 sessions stored; 1 stored row set aside as off-session or invalid.",
    ]);
    expect(meantNote({ rows: [] })).toBeNull();
    // Codex R-09, the repro: a Feb 2026 Goldilocks label governs April; the VIX stored on Apr 15 and 16 only.
    const r09 = meantNote({ rows: [], lag_months: 2, totals: { months: 1, spx_n: 1, spx_pending: 0, spx_missing: 0, vix_days: 2, vix_sessions: 21 }, vix_coverage: { stored: true, first: "2026-04-15", last: "2026-04-16", off_session_dropped: 0, invalid: 0 } });
    expect(r09?.[2]).toBe("VIX: 2 of 21 sessions stored.");
    expect([returnWords("pending"), returnWords("missing")]).toEqual(["month not over", "a month-end close is missing"]);
  });
  it("groups the monthly history into runs", () => {
    const r = runs(regime.history);
    // The stored rows (the audit's store): five years of Overheating and Stagflation turns, then the July Goldilocks row and August's Overheating.
    expect(r[0]).toMatchObject({ regime: "Overheating", from: "2021-08" });
    expect(r.slice(-2)).toEqual([expect.objectContaining({ regime: "Goldilocks", from: "2026-07", to: "2026-07", months: 1 }), expect.objectContaining({ regime: "Overheating", from: "2026-08", to: "2026-08", months: 1 })]);
    // Codex R-25 (§12.6, S-14): the missing 2025-10 row ends the Stagflation run and is a gap of its own.
    const gap = r.findIndex((x) => x.regime === null);
    expect(r[gap]).toEqual({ regime: null, from: "2025-10", to: "2025-10", months: 1 });
    expect([r[gap - 1], r[gap + 1]]).toEqual([expect.objectContaining({ regime: "Stagflation", to: "2025-09" }), expect.objectContaining({ regime: "Stagflation", from: "2025-11" })]);
    expect(r).toHaveLength(27);
    expect(r.reduce((a, x) => a + x.months, 0)).toBe(regime.history.length + 1);
  });

  it("a run never bridges a missing month, even of the same regime (Codex R-25)", () => {
    expect(runs([{ month: "2025-08", regime: "Goldilocks" }, { month: "2025-09", regime: "Goldilocks" }, { month: "2025-12", regime: "Goldilocks" }])).toEqual([
      { regime: "Goldilocks", from: "2025-08", to: "2025-09", months: 2 },
      { regime: null, from: "2025-10", to: "2025-11", months: 2 },
      { regime: "Goldilocks", from: "2025-12", to: "2025-12", months: 1 },
    ]);
  });
  it("spells the flip from the served threshold and operator, never a typed one (§5)", () => {
    const p = { threshold_mom: -0.0039, operator: "<=" as const, flips_to: "Goldilocks", first_effective_month: "2026-11" };
    expect(flipWords("cpi", p)).toBe("a print ≤ −0.39% m/m flips inflation to falling → Goldilocks. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
    expect(flipWords("indpro", { ...p, threshold_mom: -0.0002, flips_to: "Stagflation" })).toBe("a print ≤ −0.02% m/m flips growth to falling → Stagflation. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
  });
  it("Codex R-05: published rows and upcoming prints apart, each print against its own month", () => {
    // fix/freshness 3a (D2): the API's answer on the audit's store now reads from the newest row, the August Overheating
    // row, so nothing after it is published and the upcoming prints are September's, read from that same row.
    const np = regime.next_prints;
    expect(np.basis).toEqual({ month: "2026-08", label: "Overheating" });
    expect(np.upcoming_from).toEqual({ month: "2026-08", label: "Overheating" });
    expect(np.published).toEqual([]);
    // A published row still reads against its own month (the August row as the K−2 page served it, before D2).
    const aug = {
      month: "2026-08", label: "Overheating", first_effective_month: "2026-10",
      cpi: { reference_month: "2026-08", series: "CPIAUCSL", mom: 0.003960181843858157, direction: "rising", from_direction: "falling" },
      indpro: { reference_month: "2026-08", series: "INDPRO", mom: 0.00022126169630087844, direction: "rising", from_direction: "rising" },
    };
    expect(publishedPrintWords("cpi", aug.cpi as never)).toBe("the Aug 2026 CPI print (+0.40% m/m) flipped inflation to rising");
    expect(publishedPrintWords("indpro", aug.indpro as never)).toBe("the Aug 2026 INDPRO print (+0.02% m/m) kept growth rising");
    expect(publishedTail(aug as never)).toBe(
      " (event studies tag sessions with it from Oct 2026): the Aug 2026 CPI print (+0.40% m/m) flipped inflation to rising; the Aug 2026 INDPRO print (+0.02% m/m) kept growth rising.",
    );
    expect(np.cpi.reference_month).toBe("2026-09");
    expect(flipWords("cpi", np.cpi as never)).toBe("a print ≤ −0.39% m/m flips inflation to falling → Goldilocks. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
    expect([momSigned(-0.0012), momSigned(0.00396)]).toEqual(["−0.12%", "+0.40%"]);
    // A series that has already printed the upcoming month (the row waits on the other): said as printed.
    const printed = { printed_mom: 0.00396, printed_direction: "rising" as const, from_direction: "falling" as const, reference_month: "2026-09" };
    expect(printedWords("cpi", printed)).toBe("the Sep 2026 print (+0.40% m/m) flipped inflation to rising.");
    expect(printedWords("cpi", { ...printed, printed_mom: null })).toBeNull();
  });
  it("Codex R-06: the other axis a flip reads is said as published, or as an assumption", () => {
    const other = { axis: "growth", series: "INDPRO", reference_month: "2026-09", direction: "rising" as const, status: "assumed" as const };
    expect(otherWords({ other })).toBe("Assumes growth stays rising; the Sep 2026 INDPRO print is not out yet.");
    expect(otherWords({ other: { ...other, direction: "falling", status: "published" } })).toBe("The Sep 2026 INDPRO print has growth falling.");
    expect(otherWords({ other: null })).toBeNull();
  });
  it("`>` flips a falling axis to rising (v3 §9.3)", () => {
    const p = { threshold_mom: 0.004, operator: ">" as const, flips_to: "Overheating", first_effective_month: "2026-11" };
    expect(flipWords("cpi", p)).toBe("a print > 0.4% m/m flips inflation to rising → Overheating. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
    expect(flipWords("indpro", { ...p, threshold_mom: -0.001, flips_to: "Goldilocks" })).toBe("a print > −0.1% m/m flips growth to rising → Goldilocks. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
  });
  it("prints the served precision, and nothing without a threshold; a flip not evaluable names no regime", () => {
    const p = { threshold_mom: 0.0015, operator: "<=" as const, flips_to: "Goldilocks", first_effective_month: "2026-11" };
    expect(flipWords("cpi", p)).toBe("a print ≤ 0.15% m/m flips inflation to falling → Goldilocks. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
    expect(flipWords("cpi", { ...p, threshold_mom: null })).toBeNull();
    // Codex R-12: the regime shown changes when the print publishes; first_effective_month is only the tagging month.
    expect(flipWords("cpi", p)).toContain("The regime shown updates once both CPI and industrial production for the month are stored");
    expect(flipWords("cpi", { ...p, first_effective_month: null } as never)).toBe("a print ≤ 0.15% m/m flips inflation to falling → Goldilocks. The regime shown updates once both CPI and industrial production for the month are stored.");
    expect(flipWords("cpi", { ...p, flips_to: null })).toBe("a print ≤ 0.15% m/m flips inflation to falling. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026.");
    expect([mom(0.00003), mom(0.002), mom(0)]).toEqual(["0.003", "0.2", "0"]);
  });
  it("colors by §1.3's jobs: red is only for down numbers", () => {
    expect(flipTone("Goldilocks")).toBe("green");
    expect(flipTone("Stagflation")).toBe("amber");
    expect(flipTone("Recession Risk")).toBeUndefined();
    expect(trendTone("growth", "falling")).toBe("red");
    // §1.3: green only ever means up, Reliable, firing or current; a falling inflation trend is down.
    expect(trendTone("inflation", "falling")).toBe("red");
    expect(trendTone("inflation", null)).toBeUndefined();
  });
});

describe("Regime tab", () => {
  it("where we are: the label, the lede, three stats, the strip, the rule", async () => {
    renderTab();
    const card = await screen.findByRole("region", { name: "Where we are rule-based · newest data" });
    await waitFor(() => expect(card).toHaveTextContent("Overheating"));
    // fix/freshness 3a (D2): the newest stored row (Aug, Overheating), the label and month the Dashboard shows.
    // §5's lede, "<Nth> month in this regime" (desk/fill-compute), in its first month too (Jul was Goldilocks).
    expect(card).toHaveTextContent("Growth rising and inflation rising. First month in this regime.");
    expect(card).not.toHaveTextContent("in a row");
    expect(card).not.toHaveTextContent("two-month lag");
    // The label's odds on that row, said as what they are.
    expect(card.querySelector(".rg-classifier")).toHaveTextContent(
      "Overheating odds 42% on the Aug 2026 data: a strength score from the two trends, not a fitted probability.",
    );
    // §1.3's exception (v2 D-36) and §5: the label in its regime's color.
    expect(card.querySelector(".rg-big")).toHaveAttribute("data-tone", "amber");
    expect(card).toHaveTextContent(/In this regime\s*1 mo\s*since the August reading/);
    expect(card.querySelector(".rg-latest")?.textContent).toBe("Aug 2026 data");
    const strip = within(card).getByRole("img", { name: /Regime by month from Aug 2021 to Aug 2026/ });
    const segs = [...strip.querySelectorAll("span")];
    expect(segs).toHaveLength(27);
    expect(segs.slice(-2).map((x) => x.getAttribute("data-tone"))).toEqual(["green", "amber"]);
    // 61 calendar months from Aug 2021 to Aug 2026, Oct 2025 an empty slot of its own (Codex R-25).
    expect(segs[segs.length - 1].style.width).toBe(`${(1 / 61) * 100}%`);
    const gap = strip.querySelector("[data-gap]")!;
    expect([gap.getAttribute("title"), (gap as HTMLElement).style.width]).toEqual(["Oct 2025: no stored regimes row", `${(1 / 61) * 100}%`]);
    expect(strip.getAttribute("aria-label")).toContain("Stagflation Sep 2025 to Sep 2025; no stored row for Oct 2025; Stagflation Nov 2025 to");
    // §5: the served note under the strip.
    expect(card).toHaveTextContent("labels as stored; revisions are not replayed.");
    // Each January from 2022 to 2025, then today (§5): the strip's own last year is today's.
    expect(card.querySelector(".rg-strip-years")?.textContent).toBe("2022202320242025today");
    expect(card).toHaveTextContent("How it's decided: two signs");
  });
  it("recession: the model's score, its band, the month it is for, the gauge, the three stats and what it is (§5)", async () => {
    stubDesk({ "/api/desk/regime": legacyServed });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    // fix/freshness 3b: one decimal, the value the app prints for the same served score.
    await waitFor(() => expect(card).toHaveTextContent("11.6%"));
    expect(card.querySelector(".rg-rec-line")?.textContent).toBe("11.6%Low.");
    // A month keeps its year on the same line.
    expect(card.querySelector(".rg-rec-for")?.textContent).toBe("Scored for Aug\u00a02026 · inputs from May\u00a02026");
    const gauge = within(card).getByRole("img", { name: "Recession score 11.6%, low" });
    expect(gauge.textContent).toBe("LowElevatedHigh risk · above 40%");
    expect([...gauge.querySelectorAll(".dk-gauge-track > span[data-tone]")].map((x) => (x as HTMLElement).style.width)).toEqual(["20%", "20%", "60%"]);
    expect(card).toHaveTextContent(/Inputs from\s*May/);
    expect(card).toHaveTextContent(/A year ago\s*17.2%\s*Aug 2025/);
    // The engine's full-precision peak, 0.95497…, prints 95.5% (§12.0: full precision; one rounding rule in the kit).
    expect(card).toHaveTextContent(/Peak since 2015\s*95.5%\s*Jun 2020/);
    expect(card).toHaveTextContent("What it is: a fitted model — five monthly indicators against NBER recession dates, trained Apr 2003 to Sep 2026; historical scores are in-sample.");
    expect(card.textContent).not.toMatch(/one-in-|over the next year|since 1970|Peak last cycle|Watch/);
  });
  it("the revised model (plan v2): two inputs each at its own lag, read from the served months, on the 10 / 40 bands", async () => {
    const revised = { ...regime.recession, score: 0.042, band: "low", band_edges: [0.1, 0.4], probability_month: "2027-01", inputs_through: "2026-10", feature_months: { curve_3m: "2026-01", ebp: "2026-10" }, training: { start: "1973-04", end: "2026-09" } };
    stubDesk({ "/api/desk/regime": () => served({ recession: revised }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector(".rg-rec-line")?.textContent).toBe("4.2%Low."));
    expect(card).toHaveTextContent("logistic model, two monthly inputs, each at its own lag");
    expect(card.querySelector(".rg-rec-for")?.textContent).toBe("Scored for Jan\u00a02027 · inputs through Oct\u00a02026");
    expect(card).toHaveTextContent(/Inputs through\s*Oct\s*read three and twelve months back/);
    expect(card).toHaveTextContent("What it is: a fitted model — two monthly indicators against NBER recession dates, trained Apr 1973 to Sep 2026; historical scores are in-sample.");
    const gauge = within(card).getByRole("img", { name: "Recession score 4.2%, low" });
    expect([...gauge.querySelectorAll(".dk-gauge-track > span[data-tone]")].map((x) => Number(parseFloat((x as HTMLElement).style.width).toFixed(6)))).toEqual([10, 30, 60]);
    expect(card.textContent).not.toMatch(/five|lagged three months|three-month lag/);
  });
  it("names the all-FRED version and prints its served reason when it serves (outside review, 2026-12-04)", async () => {
    const reason = "The Board's excess bond premium file last covered Jun 2026, more than 3 months before Oct 2026, so the all-FRED version (the Baa−10y spread in its place) is serving.";
    const fallback = { ...regime.recession, fallback: true, fallback_reason: reason, feature_months: { curve_3m: "2025-08", baa_10y: "2026-05" } };
    stubDesk({ "/api/desk/regime": () => served({ recession: fallback }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector("[data-fallback]")?.textContent).toBe(reason));
  });
  it("prints no fallback line while the premium model serves", async () => {
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector(".rg-rec-line")?.textContent).toBe("11.6%Elevated."));
    expect(card.querySelector("[data-fallback]")).toBeNull();
  });
  it("the fixture's revised block: the served band on the 10 / 40 edges, inputs through the newest served month (plan v2)", async () => {
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector(".rg-rec-line")?.textContent).toBe("11.6%Elevated."));
    expect(card.querySelector(".rg-rec-for")?.textContent).toBe("Scored for Aug\u00a02026 · inputs through May\u00a02026");
    expect(card).toHaveTextContent("logistic model, two monthly inputs, each at its own lag");
    const gauge = within(card).getByRole("img", { name: "Recession score 11.6%, elevated" });
    expect([...gauge.querySelectorAll(".dk-gauge-track > span[data-tone]")].map((x) => Number(parseFloat((x as HTMLElement).style.width).toFixed(6)))).toEqual([10, 30, 60]);
    expect(card).toHaveTextContent("trained Apr 1973 to Sep 2026");
  });
  it("Elevated is §5's word; without a served training span the box says nothing about one; without a served month, no line", async () => {
    stubDesk({ "/api/desk/regime": () => served({ current: { ...regime.current, print: undefined }, recession: { ...LEGACY_REC, band: "elevated", score: 0.27, training: null } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector(".rg-rec-line")?.textContent).toBe("27.0%Elevated."));
    expect(card).toHaveTextContent("What it is: a fitted model — five monthly indicators against NBER recession dates; historical scores are in-sample.");
    expect(screen.getByRole("region", { name: /Where we are/ }).querySelector(".rg-latest")).toBeNull();
  });
  it("a year ago served null prints a dash, not Awaiting refresh; each band word is §5's", async () => {
    stubDesk({ "/api/desk/regime": () => served({ recession: { ...regime.recession, year_ago: null, band: "high_risk", score: 0.46 } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    await waitFor(() => expect(card.querySelector(".rg-rec-line")?.textContent).toBe("46.0%High risk."));
    expect(card).toHaveTextContent(/A year ago\s*—/);
    expect(card).not.toHaveTextContent(/A year ago\s*Awaiting refresh/);
  });
  it("what each regime has meant (desk/fill-compute): months, the S&P's median and mean month, up, the VIX, the current row marked", async () => {
    renderTab();
    const card = await screen.findByRole("region", { name: /What each regime has meant/ });
    await waitFor(() => expect(within(card).getAllByRole("row")).toHaveLength(5));
    expect(within(card).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Regime", "Months", "S&P n", "S&P median", "S&P mean", "Up", "VIX avg", "VIX days"]);
    const cur = within(card).getAllByRole("row").find((r) => r.getAttribute("aria-current") === "true");
    // fix/freshness 3a (D2): the current row is the newest stored row's label, Overheating; its numbers are the API's on the
    // audit's store, each label over the month it governed (Codex R-01): 213 labels, 212 complete months, the VIX on 4463 sessions.
    expect(cur?.textContent).toBe("Overheating213212+1.3%+1.0%63%19.74463");
    expect(within(card).getAllByRole("row")[1].textContent).toBe("Goldilocks2726+1.2%+0.6%65%16.9539");
    expect(card).toHaveTextContent("since 1996 · measured from when each regime was known, 363 stored labels");
    // Codex R-04, R-07: the return sample and the VIX coverage apart from the label count, and what is not in them.
    const note = [...card.querySelectorAll(".rg-meant-note p")].map((p) => p.textContent);
    // fix/freshness 3a (D2): the one line where events are tagged.
    expect(TAGGED_LINE).toBe("Events are tagged with the label known at the time: a month's print governs two months later.");
    expect(note).toEqual([
      TAGGED_LINE,
      "S&P: 361 complete months of 363 labels; 2 months not over yet.",
      "VIX: 7568 of 7568 sessions stored; 2 stored rows set aside as off-session or invalid.",
    ]);
    // No read is served (§1.4), and no stock–bond column: no bond price series is stored (§6).
    expect(card).not.toHaveTextContent(/Read for the desk|Stock–bond|not yet defined/);
  });
  it("before the store's first full refresh stores ^VIX, the S&P columns are served and the VIX column is a dash", async () => {
    const rows = regime.stats.rows.map((r) => ({ ...r, vix_avg: null, vix_days: 0, vix_sessions: 0 }));
    const stats = { ...regime.stats, rows, totals: { ...regime.stats.totals, vix_days: 0, vix_sessions: 0 }, vix_coverage: { stored: false, first: null, last: null, off_session_dropped: 0, invalid: 0 } };
    stubDesk({ "/api/desk/regime": () => served({ stats }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /What each regime has meant/ });
    await waitFor(() => expect(within(card).getAllByRole("row")).toHaveLength(5));
    expect(within(card).getAllByRole("row")[1].textContent).toBe("Goldilocks2726+1.2%+0.6%65%—0");
    expect(card).toHaveTextContent("VIX: not stored yet; the next full refresh stores it.");
    expect(card).not.toHaveTextContent("Awaiting refresh");
  });
  it("what would change it: the next prints, and the last five changes with the S&P the month after each", async () => {
    renderTab();
    const card = await screen.findByRole("region", { name: /What would change it/ });
    await waitFor(() => expect(card).toHaveTextContent("Oct 14"));
    // §5 (desk/fill-compute): read from the row WHERE WE ARE shows, the newest, August Overheating row (fix/freshness 3a,
    // D2), and the card says which. Nothing after it is published; the upcoming prints are September's, each with its
    // own release (the CPI's on Oct 14).
    expect(card.querySelector(".rg-from")).toHaveTextContent("from the Aug 2026 data · Overheating");
    expect(card.querySelector(".rg-next-row")).toBeNull();
    expect(card).not.toHaveTextContent("Already published");
    expect(card).toHaveTextContent(
      /Next CPI\s*Oct 14\s*Sep 2026 print · a print ≤ −0\.39% m\/m flips inflation to falling → Goldilocks\. The regime shown updates once both CPI and industrial production for the month are stored; event studies tag sessions with it from Nov 2026\. Assumes growth stays rising; the Sep 2026 INDPRO print is not out yet\./,
    );
    // §5: the calendar has no INDPRO release, so its date says so.
    expect(card).toHaveTextContent(/Next INDPRO\s*—\s*release date unavailable · Sep 2026 print · a print ≤ −0\.02% m\/m flips growth to falling → Stagflation/);
    expect(card).not.toHaveTextContent("Already printed");
    // The API's answer on the audit's store (Q9): August's month after is September, not over yet.
    // Codex R-01: each change dated by the month it took effect (its stamp two months before), with the S&P over that month.
    expect(within(card).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Oct 2026Goldilocks → Overheating · from Aug datamonth not over",
      "Sep 2026Overheating → Goldilocks · from Jul datamonth not over",
      "Mar 2026Stagflation → Overheating · from Jan data−5.1%",
      "Nov 2025Overheating → Stagflation · from Sep data+0.1%",
      "Aug 2025Stagflation → Overheating · from Jun data+1.9%",
    ]);
    expect(card).toHaveTextContent("Last five of 123 regime changes · S&P over the month each took effect");
  });
  it("Codex R-05: a release that is out but not stored yet says so, beside its own month", async () => {
    stubDesk({ "/api/desk/regime": () => served({ next_prints: { ...regime.next_prints, cpi: { ...regime.next_prints.cpi, released: true } } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /What would change it/ });
    await waitFor(() => expect(card).toHaveTextContent(/Next CPI\s*Oct 14\s*Sep 2026 print, released, not stored yet · a print ≤ −0\.39% m\/m/));
  });
  it("Codex R-08: a window not complete yet and a missing historical close each say their own reason", async () => {
    const rows = regime.changes.rows.map((c, i) => (i === 2 ? { ...c, spx_1m: null, spx_1m_status: "missing" } : c));
    stubDesk({ "/api/desk/regime": () => served({ changes: { ...regime.changes, rows } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /What would change it/ });
    await waitFor(() => expect(within(card).getAllByRole("listitem")).toHaveLength(5));
    const items = within(card).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("month not over");
    expect(items[2]).toHaveTextContent("a month-end close is missing");
    expect(items[2]).not.toHaveTextContent("month not over");
    expect(items[2].querySelector("[data-status]")?.getAttribute("data-status")).toBe("missing");
  });
  it("the bands follow band_edges, and a missing band word is left out", async () => {
    stubDesk({ "/api/desk/regime": () => served({ recession: { ...regime.recession, band: null, band_edges: [0.3, 0.6] } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /Recession score/ });
    const gauge = await within(card).findByRole("img", { name: "Recession score 11.6%" });
    expect(gauge.textContent).toBe("LowElevatedHigh risk · above 60%");
    expect(card.querySelector(".rg-rec-line")?.textContent).toBe("11.6%");
  });

  it("a different current regime moves the marked row", async () => {
    stubDesk({ "/api/desk/regime": () => ({ ...regime, current: { ...regime.current, label: "Overheating" } }) });
    renderTab();
    const card = await screen.findByRole("region", { name: /What each regime has meant/ });
    await waitFor(() => expect(within(card).getAllByRole("row").find((r) => r.getAttribute("aria-current") === "true")?.textContent).toContain("Overheating"));
  });

  it("while loading, every card is busy and none says Awaiting refresh (D14)", async () => {
    stubDesk({ "/api/desk/regime": () => new Promise(() => {}) });
    renderTab();
    const cards = await screen.findAllByRole("region");
    await waitFor(() => expect(cards.filter((c) => c.getAttribute("aria-busy") === "true")).toHaveLength(4));
    expect(document.querySelector(".rg")?.textContent).not.toContain("Awaiting refresh");
  });

  it("each absent block keeps its labels and says Awaiting refresh (G-1)", async () => {
    stubDesk({ "/api/desk/regime": () => served({ current: undefined, recession: undefined, stats: undefined, next_prints: undefined, changes: undefined, history: [] }) });
    renderTab();
    const where = await screen.findByRole("region", { name: /Where we are/ });
    await waitFor(() => expect(where).toHaveTextContent(/Growth\s*Awaiting refresh/));
    expect(where).toHaveTextContent(/Inflation\s*Awaiting refresh/);
    expect(where).toHaveTextContent(/Last five years\s*Awaiting refresh/);
    const rec = screen.getByRole("region", { name: /Recession score/ });
    expect(rec).toHaveTextContent(/Inputs from\s*Awaiting refresh/);
    expect(rec).toHaveTextContent(/Peak since 2015\s*Awaiting refresh/);
    const meant = screen.getByRole("region", { name: /What each regime has meant/ });
    expect(meant).toHaveTextContent(/S&P mean/);
    expect(meant).toHaveTextContent("Awaiting refresh");
    const change = screen.getByRole("region", { name: /What would change it/ });
    expect(change).toHaveTextContent(/Next CPI\s*Awaiting refresh/);
    expect(change).toHaveTextContent(/Next INDPRO\s*Awaiting refresh/);
    expect(change).toHaveTextContent(/S&P over the month each took effect\s*Awaiting refresh/);
  });

  it("null trends and a null probability: no broken sentence, the stats say Awaiting refresh", async () => {
    stubDesk({ "/api/desk/regime": () => served({ current: { ...regime.current, growth: null, inflation: null }, recession: { ...LEGACY_REC, score: null } }) });
    renderTab();
    const where = await screen.findByRole("region", { name: /Where we are/ });
    await waitFor(() => expect(where).toHaveTextContent(/Growth\s*Awaiting refresh/));
    expect(where).not.toHaveTextContent("Growth and inflation");
    expect(where).toHaveTextContent("Goldilocks");
    const rec = screen.getByRole("region", { name: /Recession score/ });
    expect(rec).toHaveTextContent("Awaiting refresh · the recession score");
    expect(rec).toHaveTextContent(/Inputs from\s*May/);
    // The flip is spelled from the served operator, so it stands without today's trends (§12.6).
    const change = screen.getByRole("region", { name: /What would change it/ });
    expect(change).toHaveTextContent(/Next CPI\s*Oct 14/);
  });

  it("a served current without its label says so", async () => {
    stubDesk({ "/api/desk/regime": () => served({ current: { ...regime.current, label: null } }) });
    renderTab();
    const where = await screen.findByRole("region", { name: /Where we are/ });
    await waitFor(() => expect(where).toHaveTextContent("Awaiting refresh · the regime label"));
    expect(where).toHaveTextContent("Growth rising and inflation rising.");
  });

  it("a failed /regime keeps the stat labels and the method boxes, prints no number", async () => {
    stubDesk({ "/api/desk/regime": deskError(503, "warming") });
    renderTab();
    const card = await screen.findByRole("region", { name: /Where we are/ });
    await waitFor(() => expect(card).toHaveTextContent("Couldn't load · Retry"));
    expect(card).toHaveTextContent("Growth");
    expect(card).not.toHaveTextContent("Overheating");
    expect(screen.getByRole("region", { name: /Recession score/ })).not.toHaveTextContent("11.6%");
    expect(screen.getByRole("region", { name: /What would change it/ })).toHaveTextContent(/Next CPI\s*—/);
    expect(screen.getByRole("main")).not.toHaveTextContent("Awaiting refresh");
    expect(screen.getByRole("region", { name: /What each regime has meant/ })).toHaveTextContent(/Regime\s*Months/);
  });
});

describe("blocks served awaiting inside a ready answer (§12.6, §1.0.2)", () => {
  it("stats and changes served awaiting keep their labels and print the reason once; the next prints stand beside the changes' reason", async () => {
    const off = { status: "awaiting", data: null, unavailable: { reason: "Awaiting refresh: this could not be computed from the current data.", until: null } };
    stubDesk({ "/api/desk/regime": () => ({ ...regime, stats: off, changes: off }) });
    renderTab();
    const reason = "Awaiting refresh: this could not be computed from the current data.";
    await waitFor(() => expect(screen.getByRole("region", { name: /^What each regime has meant/ })).toHaveTextContent(reason));
    const meant = screen.getByRole("region", { name: /^What each regime has meant/ });
    for (const l of ["Regime", "Months", "S&P median", "S&P mean", "Up", "VIX avg"]) expect(meant).toHaveTextContent(new RegExp(l.replace("&", "&"), "i"));
    expect(within(meant).getAllByText(reason)).toHaveLength(1);
    expect(within(meant).getByTestId("dk-live")).toHaveTextContent("Awaiting refresh");
    expect(within(meant).queryByTestId("dk-advanced")).toBeNull();
    const change = screen.getByRole("region", { name: /^What would change it/ });
    expect(change).toHaveTextContent("Oct 14");
    expect(within(change).getAllByText(reason)).toHaveLength(1);
  });
});

/** The four regimes by their two axes (src/regime.py's table, mirrored in api/desk_items_macro.REGIME_TABLE). */
const AXES: Record<string, { growth: "rising" | "falling"; inflation: "rising" | "falling" }> = {
  Goldilocks: { growth: "rising", inflation: "falling" },
  Overheating: { growth: "rising", inflation: "rising" },
  Stagflation: { growth: "falling", inflation: "rising" },
  "Recession Risk": { growth: "falling", inflation: "falling" },
};
const regimeOf = (growth: string, inflation: string) => Object.entries(AXES).find(([, a]) => a.growth === growth && a.inflation === inflation)![0];
const flip = (d: string) => (d === "rising" ? "falling" : "rising");

describe("both cards read one label (desk/fill-compute): the flip text matches WHERE WE ARE for every regime", () => {
  for (const label of REGIMES) {
    it(`${label}`, async () => {
      const a = AXES[label];
      // The server's rule (api/desk_items_macro.next_print): from the basis row's own axis, `<=` flips rising to falling
      // and `>` falling to rising; flips_to holds the other axis at the basis row's sign.
      const next = (axis: "growth" | "inflation", sid: string) => ({
        release_date: axis === "inflation" ? "2026-10-14" : null, reference_month: "2026-08", series: sid, threshold_mom: 0.001,
        operator: a[axis] === "rising" ? "<=" : ">", flips_to: axis === "inflation" ? regimeOf(a.growth, flip(a.inflation)) : regimeOf(flip(a.growth), a.inflation),
        first_effective_month: "2026-10", from_direction: a[axis], printed_mom: null, printed_direction: null, freq: "monthly", source: sid,
        other: { axis: axis === "inflation" ? "growth" : "inflation", series: axis === "inflation" ? "INDPRO" : "CPIAUCSL", reference_month: "2026-08", direction: axis === "inflation" ? a.growth : a.inflation, status: "assumed" },
      });
      stubDesk({
        "/api/desk/regime": () => ({
          ...regime,
          current: { ...regime.current, label, growth: a.growth, inflation: a.inflation, print: "2026-07", latest_print: "2026-07" },
          next_prints: { basis: { month: "2026-07", label }, published: [], upcoming_from: { month: "2026-07", label }, cpi: next("inflation", "CPIAUCSL"), indpro: next("growth", "INDPRO") },
        }),
      });
      renderTab();
      const where = await screen.findByRole("region", { name: /Where we are/ });
      await waitFor(() => expect(where.querySelector(".rg-big")).toHaveTextContent(label));
      const card = screen.getByRole("region", { name: /What would change it/ });
      expect(card.querySelector(".rg-from")).toHaveTextContent(`from the Jul 2026 data · ${label}`);
      expect(card).toHaveTextContent(`flips inflation to ${flip(a.inflation)} → ${regimeOf(a.growth, flip(a.inflation))}`);
      expect(card).toHaveTextContent(`flips growth to ${flip(a.growth)} → ${regimeOf(flip(a.growth), a.inflation)}`);
      // Never a flip to the state the label already has.
      expect(card).not.toHaveTextContent(`flips inflation to ${a.inflation}`);
      expect(card).not.toHaveTextContent(`flips growth to ${a.growth}`);
    });
  }
});

describe("the odds line (fix/freshness 3a, D2; was the classifier line, desk/fill-compute)", () => {
  const cur = { ...regime.current };
  it("names the label's odds on the newest row and says what they are, never the other word", () => {
    const words = oddsWords(cur as never)!;
    expect(words).toBe("Overheating odds 42% on the Aug 2026 data: a strength score from the two trends, not a fitted probability.");
    expect(words).not.toMatch(/\bmodels?\b/i);
    // Served odds missing: the classifier's reading on the same row and label stands in; another row's never does.
    expect(oddsWords({ ...cur, odds: null } as never)).toBe(words);
    expect(oddsWords({ ...cur, odds: null, classifier: { ...cur.classifier!, month: "2026-07" } } as never)).toBeNull();
  });
  it("leaves the odds out when the label is Recession Risk (served null)", () => {
    const rr = { ...cur, label: "Recession Risk", odds: null, classifier: { month: "2026-08", label: "Recession Risk", odds: null, agrees: true } };
    expect(oddsWords(rr as never)).toBeNull();
    expect(oddsWords({ ...cur, odds: null, classifier: null } as never)).toBeNull();
  });
});

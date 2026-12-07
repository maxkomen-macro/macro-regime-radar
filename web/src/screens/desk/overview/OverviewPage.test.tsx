/**
 * Overview (DESK_FRAME3_SPEC §2) against the §12.1 fixture: every number on
 * the tab is a served field, formatted; the words are fixed spellings of
 * served values; with no /overview every tile keeps its label and says
 * "Awaiting refresh" (§1.7).
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import DeskShell from "../DeskShell";
import overview from "../../../fixtures/desk/overview.json";
import type { OverviewResponse } from "../data/types";
import { renderWithProviders } from "../../../test/utils";
import { deskError, stubDesk } from "../../../test/desk";
import { activeSignalsWords, monthsBetween, recessionLag, recessionWords, regimeSub, sinceItems, trendSub, trendWords } from "./OverviewPage";
import { GLOSSARY } from "../kit/glossary";
import { writtenId } from "../kit/Term";
import positions from "../../../fixtures/desk/positions.json";
import { FIXTURE_META } from "../../../fixtures/desk";
import { awaitingEnvelope } from "../data/envelope";
import { POSITIONS_KEY, type PositionRecord } from "../positions/store";

const RECORDS = (positions as { positions: PositionRecord[] }).positions;

const fixture = overview as unknown as OverviewResponse;

/** The pre-revision recession tile (bands at 20 / 40, no per-input months): the fixture serves the revised model
 *  since plan v2, and the older API's shape keeps its own coverage here. */
const LEGACY_REC = { ...fixture.tiles!.recession!, band: "low", band_edges: [0.2, 0.4], feature_months: undefined } as NonNullable<NonNullable<OverviewResponse["tiles"]>["recession"]>;
const legacyOverview = () => ({ ...overview, tiles: { ...overview.tiles, recession: LEGACY_REC } });

function renderOverview() {
  return renderWithProviders(
    <Routes>
      <Route path="/desk/:page?" element={<DeskShell />} />
    </Routes>,
    { route: "/desk/overview" },
  );
}

const realFetch = globalThis.fetch;
beforeEach(() => {
  localStorage.removeItem(POSITIONS_KEY);
  stubDesk();
});
afterEach(() => {
  globalThis.fetch = realFetch;
  localStorage.removeItem(POSITIONS_KEY);
});

describe("Overview words", () => {
  it("spells the since-last-close items in the spec's order", () => {
    // The audit's snapshot: nothing firing; the VIX (^VIX, desk/fill-compute) closes on both sessions, so its change
    // is served (15.18 on Sep 23 against 14.21 on Sep 22); the August row both days. fix/freshness 3d: the refresh
    // time is the full refresh's last run on the Desk store (15:52 UTC), not the laggard series' advance (05:07).
    // desk/pdf-polish item 2b: each phrase starts with a capital; the regime and the refresh are one item, the
    // owner's, and the time is New York's (15:52 UTC on Sep 24 is 11:52 AM EDT).
    expect(sinceItems(fixture.since_last_close!).map((i) => `${i.text}${i.tag ? ` ${i.tag}` : ""}`)).toEqual(["Vol up 1.0 pts", "Regime unchanged (Data refreshed 11:52 AM ET)"]);
    const still = { slug: "2s10s-2sigma-steepening", label: "2s10s +2σ steepening", short: "2s10s steepening", firing_day: 10 };
    expect(sinceItems({ ...fixture.since_last_close!, still_firing: [still], vol_change_pts: 0.8 }).map((i) => i.text)).toEqual(["2s10s steepening still firing, day 10", "Vol up 0.8 pts", "Regime unchanged (Data refreshed 11:52 AM ET)"]);
    expect(sinceItems({ ...fixture.since_last_close!, regime_changed: true, regime_from: "Goldilocks", regime_to: "Overheating", vol_change_pts: -1.2 }).map((i) => i.text)).toContain("Regime changed → Overheating (Data refreshed 11:52 AM ET)");
    expect(sinceItems({ ...fixture.since_last_close!, vol_change_pts: -1.2 }).find((i) => i.key === "vol")?.text).toBe("Vol down 1.2 pts");
    // Either part not served is left out: the refresh alone, or the regime alone.
    expect(sinceItems({ ...fixture.since_last_close!, regime_changed: null }).at(-1)).toEqual({ key: "refresh", text: "Data refreshed 11:52 AM ET" });
    expect(sinceItems({ ...fixture.since_last_close!, refreshed_at_utc: null }).at(-1)).toEqual({ key: "regime", text: "Regime unchanged" });
    // fix/freshness 3d: a Desk series the refresh left behind is named apart from the refresh time; none, nothing.
    const behind = { series: "DGS10", observation_date: "2026-09-22", state: "stale" as const, reason: "10Y Treasury observed 2026-09-22." };
    expect(sinceItems({ ...fixture.since_last_close!, oldest_behind: behind }).slice(-2).map((i) => i.text)).toEqual(["Regime unchanged (Data refreshed 11:52 AM ET)", "DGS10 behind, through Sep 22"]);
    expect(sinceItems({ ...fixture.since_last_close!, oldest_behind: { ...behind, observation_date: null, state: "missing" } }).at(-1)?.text).toBe("DGS10 not stored");
    expect(sinceItems(fixture.since_last_close!).some((i) => i.key === "behind")).toBe(false);
    // §2: each new fire with (new); its served short name.
    expect(sinceItems({ ...fixture.since_last_close!, new_fires: [{ slug: "golden-cross", label: "S&P golden cross", short: "golden cross" }] })[0]).toEqual({ key: "new-golden-cross", text: "Golden cross fired", tag: "(new)" });
  });

  it("the regime tile says only the two directions; the recession tile its band and the month its inputs come from (desk/pdf-polish 2c, 2d)", () => {
    const r = fixture.tiles!.regime!;
    expect(regimeSub(r)).toBe("Growth rising, inflation rising");
    expect(regimeSub({ ...r, growth: undefined })).toBe("");
    const rec = LEGACY_REC;
    // The fixture's score is August's, from May's inputs (the model's three-row shift, src/analytics/recession.py).
    expect(recessionWords(rec)).toBe("Low · scored for Aug\u00a02026 · inputs from May\u00a02026");
    // Plan v2: the fixture now serves the revised model, its band on the 10 / 40 edges and its inputs each at its own lag.
    expect(recessionWords(fixture.tiles!.recession!)).toBe("Elevated · scored for Aug\u00a02026 · inputs through May\u00a02026");
    expect(recessionLag(fixture.tiles!.recession!)).toBe("The recession model reads each input at its own lag, three and twelve months earlier, so August's score uses readings up to May.");
    expect(recessionLag(rec)).toBe("The recession model reads data from three months earlier, so August's score uses May's readings.");
    // The owner's example, read from the served months: September's score from June's readings.
    expect(recessionLag({ ...rec, probability_month: "2026-09", inputs_through: "2026-06" })).toBe("The recession model reads data from three months earlier, so September's score uses June's readings.");
    // Across a year, and with a month not served: no sentence is typed.
    expect(recessionLag({ ...rec, probability_month: "2027-01", inputs_through: "2026-10" })).toBe("The recession model reads data from three months earlier, so January's score uses October's readings.");
    expect(recessionLag({ ...rec, inputs_through: undefined })).toBeNull();
    // Plan v2: the revised model reads each input at its own lag, so the hover names both and the vintage says "through".
    const revised = { ...rec, probability_month: "2027-01", inputs_through: "2026-10", feature_months: { curve_3m: "2026-01", ebp: "2026-10" } };
    expect(recessionLag(revised)).toBe("The recession model reads each input at its own lag, three and twelve months earlier, so January's score uses readings up to October.");
    expect(recessionWords(revised)).toBe("Low · scored for Jan\u00a02027 · inputs through Oct\u00a02026");
    // Outside review (2026-12-04): the tile names the all-FRED version when it serves.
    expect(recessionWords({ ...revised, fallback: true, fallback_reason: "Why." })).toBe("Low · scored for Jan\u00a02027 · inputs through Oct\u00a02026 · all-FRED version");
    // The older model's five months are one month: its sentence is unchanged.
    expect(recessionLag({ ...rec, feature_months: { yield_curve: "2026-05", hy_spread: "2026-05" } })).toBe("The recession model reads data from three months earlier, so August's score uses May's readings.");
    // D6: the served half of the vintage; the band alone with neither month.
    expect(recessionWords({ ...rec, inputs_through: undefined })).toBe("Low · scored for Aug\u00a02026");
    expect(recessionWords({ ...rec, inputs_through: undefined, probability_month: undefined })).toBe("Low");
    expect(monthsBetween("2026-06", "2026-09")).toBe(3);
    expect(monthsBetween("2025-11-01", "2026-02")).toBe(3);
    expect(monthsBetween(null, "2026-02")).toBeNull();
  });

  it("Codex R-01: the Active signals date is the data's, never the staging date", () => {
    // The fixture was staged on Sep 24 (as_of); its studies read data through Sep 23, the two RSI rows through Sep 21.
    expect(fixture.as_of).toBe("2026-09-24");
    expect(activeSignalsWords(fixture)).toBe("backtested through Sep 21");
    const rows = fixture.active_signals!.map((r) => ({ ...r, evaluated_on: "2026-09-23" }));
    expect(activeSignalsWords({ ...fixture, active_signals: rows })).toBe("backtested through Sep 23");
    // A row without a date does not decide it.
    expect(activeSignalsWords({ ...fixture, active_signals: [{ ...rows[0], evaluated_on: null }, rows[1]] })).toBe("backtested through Sep 23");
    // No dated row: the S&P's newest stored close, said as the data's date; without one, nothing.
    expect(activeSignalsWords({ ...fixture, active_signals: [] })).toBe("data through Sep 23");
    expect(activeSignalsWords({ ...fixture, active_signals: [], tiles: { ...fixture.tiles!, trend: undefined } })).toBe("");
    expect(activeSignalsWords(undefined)).toBe("");
  });

  it("names the trend from the served state, and its sub-line from state_since and the last cross (§2)", () => {
    // Codex R-24: the fixture's averages read null across the missing Sep 22 close, as Monday serves them.
    const t = fixture.tiles!.trend!;
    expect([trendWords(t), trendSub(t)]).toEqual(["Unavailable", "since Sep 22, 2026 · last cross golden, Jul 1, 2025"]);
    expect(trendWords({ ...t, state: "above_both", above_50: true, above_200: true })).toBe("Above 50 & 200");
    expect(trendWords({ ...t, state: "below_both" })).toBe("Below 50 & 200");
    expect(trendWords({ ...t, state: "mixed", above_50: false, above_200: true })).toBe("Above 200, below 50");
    expect(trendWords({ ...t, state: "unavailable", above_50: null, above_200: null })).toBe("Unavailable");
    expect(trendSub({ ...t, state_since: "2026-09-17" })).toBe("since Sep 17, 2026 · last cross golden, Jul 1, 2025");
    expect(trendSub({ ...t, state_since: null, cross: null })).toBe("");
  });

});

describe("Overview tab", () => {
  it("prints the since-last-close line and the four tiles from /overview", async () => {
    stubDesk({ "/api/desk/overview": legacyOverview });
    renderOverview();
    // desk/pdf-polish 2a: no line under the title.
    expect(await screen.findByRole("heading", { level: 1, name: "Overview" })).toBeInTheDocument();
    expect(document.querySelector(".dk-title-sub")).toBeNull();
    const since = await screen.findByTestId("ov-since");
    await waitFor(() => expect(since).toHaveTextContent("Regime unchanged (Data refreshed 11:52 AM ET)"));
    // §12.1 (B-05): the two sessions compared, by their dates.
    expect(within(since).getByText("Since last close")).toHaveAttribute("title", "the Sep 23 close against Sep 22");
    expect(since).not.toHaveTextContent(/Dollar|firing/);
    expect(since.textContent).not.toContain("UTC");
    const regime = screen.getByRole("region", { name: "Regime" });
    // fix/freshness 3a (D2): the newest stored row, the Dashboard's label and month (Overheating, August 2026).
    expect(regime).toHaveTextContent("Live · Aug 2026 data");
    expect(regime).toHaveTextContent("Overheating");
    // §1.3's exception (v2 D-36): the regime carries its color, Overheating amber.
    expect(regime.querySelector(".ov-tile-value")).toHaveAttribute("data-tone", "amber");
    // desk/pdf-polish 2c: the label, then only the two directions.
    expect(regime.querySelector(".ov-tile-sub")?.textContent).toBe("Growth rising, inflation rising");
    expect(regime).not.toHaveTextContent(/odds|rule-based/);
    expect(regime).not.toHaveTextContent("two-month lag");
    const rec = screen.getByRole("region", { name: "Recession · logistic model" });
    // fix/freshness 3b: one decimal, the value the app prints.
    expect(rec).toHaveTextContent("11.6%");
    // desk/pdf-polish 2d, fix/site-audit D6: "<band> · scored for <probability_month> · inputs from <inputs_through>",
    // the app's one vocabulary, the vintage carrying the model's lag on hover.
    expect(rec).toHaveTextContent("Low · scored for Aug 2026 · inputs from May 2026");
    const based = within(rec).getByText(/scored for Aug/);
    expect(based).toHaveClass("dk-term");
    expect(based).toHaveAttribute("tabindex", "0");
    expect(based.getAttribute("data-def")).toBe("The recession model reads data from three months earlier, so August's score uses May's readings.");
    expect(based.getAttribute("aria-describedby")).toBe(writtenId(based.getAttribute("data-def")!));
    expect(rec).not.toHaveTextContent("one-in-eight");
    const trend = screen.getByRole("region", { name: "S&P 500 · trend" });
    // fix/freshness 3c: the trend reads daily closes, so its badge is the close's date, never Live.
    expect(trend).toHaveTextContent("Close · Sep 23");
    expect(trend).not.toHaveTextContent("Live");
    // §12.7 (Codex R-24): both averages null across the missing Sep 22 close, so the state is unavailable.
    expect(trend).toHaveTextContent("Unavailable");
    // §2: "since <state_since> · last cross <golden|death>, <date>".
    expect(trend).toHaveTextContent("since Sep 22, 2026 · last cross golden, Jul 1, 2025");
    const vol = screen.getByRole("region", { name: "Vol · VIX" });
    // fix/freshness 3c: no live quote in this test, so the newest stored close, labeled as one, in the tape's two decimals.
    expect(vol).toHaveTextContent("Close · Sep 23");
    expect(vol).toHaveTextContent("15.18");
    // §2 (desk/fill-compute): the level, its day and its band (^VIX in asset_prices, as the S&P, so dated Sep 23);
    // the gap to the S&P's 21-day realized volatility recomputed against the VIX shown (15.18 − 10.47), the realized
    // figure's session named (the fixture's store has no Sep 22 S&P close, so no window ends on Sep 22 or 23).
    // desk/pdf-polish 2e: no band word.
    expect(vol).toHaveTextContent("VIX 15.18 · Sep 23");
    expect(vol).not.toHaveTextContent(/subdued|calm|stressed/);
    expect(vol).toHaveTextContent("4.7 pts above 21-day realized (10.5), realized to Sep 21");
    expect(vol).not.toHaveTextContent(/not specified|protection costs/);
  });

  it("a row whose h = 20 study has fewer than ten completed outcomes carries the dashed Too few pill (§1.5)", async () => {
    stubDesk({ "/api/desk/overview": () => ({ ...overview, active_signals: overview.active_signals.map((r, i) => (i === 1 ? { ...r, verdict: "insufficient", n: 6 } : r)) }) });
    renderOverview();
    const card = await screen.findByRole("region", { name: /Active signals/ });
    await waitFor(() => expect(within(card).getAllByRole("listitem")).toHaveLength(5));
    const pill = within(within(card).getAllByRole("listitem")[1]).getByText("Too few");
    expect(pill).toHaveClass("dk-pill");
    expect(pill).toHaveAttribute("data-verdict", "insufficient");
  });

  it("a bp row's median and vs normal read in bp, with no log tooltip (§1.9)", async () => {
    stubDesk({ "/api/desk/overview": () => ({ ...overview, active_signals: overview.active_signals.map((r, i) => (i === 0 ? { ...r, median: 12.5, baseline_median: 6.5, vs_normal: 6, target_unit: "bp", display_unit: "bp" } : r)) }) });
    renderOverview();
    const card = await screen.findByRole("region", { name: /Active signals/ });
    await waitFor(() => expect(within(card).getAllByRole("listitem")).toHaveLength(5));
    const row = within(card).getAllByRole("listitem")[0];
    expect(row.textContent?.replace(/\s+/g, " ")).toContain("20-day median +12.5 bp (+6 bp vs normal)");
    expect(row.querySelector('[title="log return, ×100"]')).toBeNull();
    // Codex R-05: "vs normal" says what the difference is, then what normal is.
    const term = [...row.querySelectorAll(".dk-term")].find((t) => t.textContent === "vs normal");
    expect(term?.getAttribute("data-def")).toBe(`${GLOSSARY.vsnormal.text}\n${GLOSSARY.baseline.text}`);
  });

  it("lists the active signals as served, each with its sentence and verdict", async () => {
    renderOverview();
    const card = await screen.findByRole("region", { name: /Active signals/ });
    await waitFor(() => expect(within(card).getAllByRole("listitem")).toHaveLength(5));
    const rows = within(card).getAllByRole("listitem");
    // §12.1: nothing firing, so the five latest last fires, newest first.
    expect(rows.map((r) => r.querySelector("b")?.textContent)).toEqual(["S&P 5-day move over 2σ", "VIX spike +2σ, 5 days", "RSI above 70", "S&P 20-day move over 2σ", "RSI below 30"]);
    expect(rows[0]).toHaveTextContent("last fired Aug 4, 2026");
    // desk/pdf-polish 2f, Codex R-01: the title, and the data's date as its small text (the earliest session the rows
    // were evaluated on, Sep 21), never the generation's staging date (Sep 24); each row keeps its own start year.
    expect(card.querySelector(".dk-card-title")?.textContent).toBe("Active signalsbacktested through Sep 21");
    expect(card).not.toHaveTextContent(/what fired|engine as of/);
    expect(rows[0].textContent?.replace(/\s+/g, " ")).toContain("Fired 78× since 1996 · S&P up 63% of the time · 20-day median +1.7% (+0.4 pts vs normal)");
    expect(within(rows[0]).getByText("No edge")).toBeInTheDocument();
    // desk/fill-compute: the RSI rows are scored, and their last fires are among the five latest.
    expect(rows[2].textContent?.replace(/\s+/g, " ")).toContain("Fired 89× since 1996 · S&P up 63% of the time · 20-day median +1.4% (+0.1 pts vs normal)");
    expect(within(rows[2]).getByText("No edge")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Suggestive")).toBeInTheDocument();
    expect(rows[4].textContent?.replace(/\s+/g, " ")).toContain("20-day median +2.8% (+1.5 pts vs normal)");
    expect(within(card).getByRole("link", { name: "Full Signal Ledger →" })).toHaveAttribute("href", "/desk/signal-ledger");
    // The four §1.5 definitions (B-13), word for word.
    const defs = [...card.querySelectorAll(".dk-defs > div")].map((d) => [...d.children].map((c) => c.textContent?.trim()).join(" "));
    expect(defs).toEqual([
      "Reliable — at least ten overlap blocks, with the engine's 90% interval and adverse-share requirements met; zero counts as adverse.",
      "Suggestive — 10+ completed outcomes; excess medians lean the same way at 5, 10 and 20 sessions, but not all Reliable criteria are met.",
      "No edge — at least ten completed outcomes at this horizon, without Reliable evidence or a consistent nonzero excess-median sign across 5, 10 and 20 sessions.",
      "Too few — fewer than ten completed outcomes at this horizon.",
    ]);
  });

  it("reads the monitored positions from this browser, least room first, manual last, in their units (§2, §9)", async () => {
    const [ndx, curve] = [RECORDS.find((p) => p.id === "ndx-vs-spx")!, RECORDS.find((p) => p.id === "2s10s-steepener")!];
    // Entries on the real levels: the S&P 81 points over its 50-day of 134 at entry (60%), 2s10s 10 bp over its level of 35 (29%).
    const spx = { ...curve, id: "spx-long", instrument: "S&P 500", size_nav: 0.03, wrong_if: { id: "below_50d", label: "closes below its 50-day (7,625)" }, subject: { kind: "instrument", id: "spx" }, entry_value: 7759.22, original_room: 134.38, trigger: { series: "spx", operator: "below", threshold: 7624.84, policy: "frozen", observed_on: "2026-09-02" } };
    localStorage.setItem(POSITIONS_KEY, JSON.stringify([ndx, spx, { ...curve, entry_value: 50, original_room: 35 }]));
    renderOverview();
    const card = await screen.findByRole("region", { name: /Monitored/ });
    await waitFor(() => expect(card).toHaveTextContent("29% room"));
    const rows = within(card).getAllByTestId("dk-mon-row");
    expect(rows.map((r) => r.getAttribute("data-id"))).toEqual(["2s10s-steepener", "spx-long", "ndx-vs-spx"]);
    // A name cut with an ellipsis stays readable whole in its title.
    expect(rows.map((r) => r.querySelector(".dk-mon-name")?.getAttribute("title"))).toEqual(["Long 2s10s", "Long S&P 500", "Long NDX vs SPX"]);
    expect(rows[0].textContent?.replace(/\s+/g, " ")).toContain("Long 2s10s2% leg29% room · 10 bp to level");
    expect(rows[1].textContent?.replace(/\s+/g, " ")).toContain("Long S&P 5003% NAV60% room · 1.1% to level");
    expect(rows[2].textContent?.replace(/\s+/g, " ")).toContain("Long NDX vs SPX4% NAVmanual");
    expect(within(rows[0]).getByText(/29% room/).closest(".dk-mon-room")).toHaveAttribute("data-tone", "amber");
    expect(within(rows[1]).getByText(/60% room/).closest(".dk-mon-room")).toHaveAttribute("data-tone", "green");
    // desk/pdf-polish 7: the row's figures carry their definitions; the button names them for a screen reader.
    // A spread's size is its reference leg, said as such (DV01_SPEC.md §7); a single position's size stays a share of NAV.
    expect(within(rows[0]).getByText("2% leg").getAttribute("data-term")).toBe("nav-ref-leg");
    expect(document.getElementById("dk-def-nav-ref-leg")?.textContent).toMatch(/longer-maturity \(reference\) leg as a share of NAV, not the spread's total/);
    expect(within(rows[1]).getByText("3% NAV").getAttribute("data-term")).toBe("nav");
    expect(rows[1].querySelector(".dk-mon-row")).toHaveAttribute("aria-describedby", "dk-def-nav dk-def-col-room dk-def-col-to-level");
    expect(within(rows[0]).getByText("29% room").getAttribute("data-term")).toBe("col-room");
    expect(within(rows[0]).getByText("10 bp to level").getAttribute("data-term")).toBe("col-to-level");
    expect(rows[0].querySelector(".dk-mon-row")).toHaveAttribute("aria-describedby", "dk-def-nav-ref-leg dk-def-col-room dk-def-col-to-level");
    // Inside the row's button a term is no Tab stop of its own: the row is.
    expect(within(rows[0]).getByText("29% room")).not.toHaveAttribute("tabindex");
    expect(rows[2].querySelector(".dk-mon-bar")?.children).toHaveLength(0);
    expect(card).toHaveTextContent("Sorted by room left · same scale for every trade · size as % of NAV · click a row for the gate text");
    // desk/pdf-polish 2g: the title and its small text.
    expect(card.querySelector(".dk-card-title")?.textContent).toBe("Monitoredyour positions vs. their exit levels");
    expect(within(card).getByRole("link", { name: "Act on this → Position Monitor" })).toHaveAttribute("href", "/desk/position-monitor");
  });

  it("the monitored rows stay live from the browser when /overview is awaiting (§1.0), and say so when there are none", async () => {
    localStorage.setItem(POSITIONS_KEY, JSON.stringify(RECORDS));
    stubDesk({ "/api/desk/overview": () => awaitingEnvelope({ reason: "generation warming", until: null }, FIXTURE_META) });
    const first = renderOverview();
    const card = await screen.findByRole("region", { name: /Monitored/ });
    await waitFor(() => expect(within(card).getAllByTestId("dk-mon-row")).toHaveLength(3));
    first.unmount();
    localStorage.removeItem(POSITIONS_KEY);
    stubDesk();
    renderOverview();
    expect(await screen.findByText(/No positions are monitored in this browser\./)).toBeInTheDocument();
    // fix/freshness 6: empty, the card is one compact line with its link, not a tall panel with a button.
    const empty = screen.getByRole("region", { name: /Monitored/ });
    expect(empty).toHaveAttribute("data-empty");
    expect(within(empty).getByRole("link", { name: "Add one in Position Monitor →" })).toHaveAttribute("href", "/desk/position-monitor");
    expect(within(empty).queryByRole("link", { name: "Act on this → Position Monitor" })).toBeNull();
    expect(empty.querySelectorAll("p")).toHaveLength(1);
  });

  it("with no /overview every tile keeps its label and says Couldn't load · Retry, no number (§14.12)", async () => {
    stubDesk({ "/api/desk/overview": deskError(503, "generation warming") });
    renderOverview();
    const regime = await screen.findByRole("region", { name: "Regime" });
    await waitFor(() => expect(regime).toHaveTextContent("Couldn't load · Retry"));
    for (const name of ["Regime", "Recession · logistic model", "S&P 500 · trend", "Vol · VIX"]) {
      const tile = screen.getByRole("region", { name });
      expect(tile).toHaveTextContent("Couldn't load · Retry");
      expect(tile).not.toHaveTextContent("Awaiting refresh");
      expect((tile.textContent ?? "").replace(name, "")).not.toMatch(/\d/);
    }
    expect(screen.getByTestId("ov-since")).toHaveTextContent("Couldn't load · Retry");
    expect(screen.queryByText("Overheating")).toBeNull();
  });
});

describe("blocks served awaiting inside a ready answer (§12.1, §1.0.2)", () => {
  const off = (reason: string) => ({ status: "awaiting", data: null, unavailable: { reason, until: null } });
  it("a tile keeps its label, says Not yet served and prints its reason; the since line prints its reason; the rest stands", async () => {
    stubDesk({ "/api/desk/overview": () => ({ ...overview, tiles: { ...overview.tiles, vol: off("realized-volatility method not specified.") }, since_last_close: off("no previous generation to compare.") }) });
    renderOverview();
    await waitFor(() => expect(screen.getByRole("region", { name: "Vol · VIX" })).toHaveTextContent("realized-volatility method not specified."));
    const vol = screen.getByRole("region", { name: "Vol · VIX" });
    expect(within(vol).getByTestId("dk-live")).toHaveTextContent("Not yet served");
    expect(vol).not.toHaveTextContent("15.2");
    expect(screen.getByTestId("ov-since")).toHaveTextContent("Since last close");
    expect(screen.getByTestId("ov-since")).toHaveTextContent("no previous generation to compare.");
    expect(screen.getByTestId("ov-since")).not.toHaveTextContent("Awaiting refresh");
    expect(screen.getByRole("region", { name: "Regime" })).toHaveTextContent("Overheating");
  });

  it("a block the server could not compute badges ○ Awaiting refresh and prints its reason; the sidebar says so too (§1.7, S-27)", async () => {
    const reason = "Awaiting refresh: this could not be computed from the current data.";
    stubDesk({ "/api/desk/overview": () => ({ ...overview, tiles: { ...overview.tiles, regime: off(reason), vol: off("realized-volatility method not specified.") } }) });
    renderOverview();
    const regime = await screen.findByRole("region", { name: "Regime" });
    await waitFor(() => expect(regime).toHaveTextContent(reason));
    expect(within(regime).getByTestId("dk-live")).toHaveTextContent(/^Awaiting refresh$/);
    expect(within(screen.getByRole("region", { name: "Vol · VIX" })).getByTestId("dk-live")).toHaveTextContent(/^Not yet served$/);
    expect(screen.getByTestId("dk-today")).toHaveTextContent("Regime awaiting refresh");
    expect(screen.getByTestId("dk-today")).not.toHaveTextContent("not yet served");
  });
});

describe("the VIX's gap to realized (desk/fill-compute; fix/freshness 3c: against the VIX shown)", () => {
  it("says above or below, the realized figure, and the realized figure's session only when it is not the VIX's", async () => {
    const { gapWords } = await import("./OverviewPage");
    const v = { gapPts: 14.21 - 16.4, realized: 16.4, realizedDate: "2026-09-22", date: "2026-09-22" };
    expect(gapWords(v)).toBe("2.2 pts below 21-day realized (16.4)");
    expect(gapWords({ ...v, gapPts: 4.4, realizedDate: "2026-09-21" })).toBe("4.4 pts above 21-day realized (16.4), realized to Sep 21");
    expect(gapWords({ ...v, gapPts: null, realized: null })).toBe("No session has both the VIX and 21 S&P returns stored.");
  });
});

describe("the VIX the tile shows (fix/freshness 3c)", () => {
  const vol = { vix: 15.18, date: "2026-09-23", band: "subdued" as const, band_edges: [15, 25] as [number, number], gap: { date: "2026-09-21", vix: 14.87, realized_21d: 10.47, gap_pts: 4.4 } };
  it("reads the live quote store the Markets tape reads: the tape's number and stamp, the band and the gap against it", async () => {
    const { vixShown } = await import("../../shared/vix-shown");
    const { asOfCell } = await import("../../markets/tape");
    // The relay's VIX is a 15-minute-delayed REST row (api/stream.py), 21:15 UTC on Sep 30.
    const q = { s: "VIX", p: 16.42, dc: -1.2, dd: -0.2, t: Date.UTC(2026, 8, 30, 21, 15), delayed: true, src: "rest" as const };
    const v = vixShown(vol, q)!;
    expect([v.source, v.text, v.live]).toEqual(["quote", "16.42", false]);
    expect(v.stamp).toBe(asOfCell(q).text);
    expect(v.stamp).toBe("Sep 30, 17:15 ET · 15m");
    expect(v.date).toBe("2026-09-30");
    expect(v.band).toBe("subdued");
    expect(v.gapPts).toBeCloseTo(16.42 - 10.47, 10);
  });
  it("without a quote, the newest stored close, labeled Close · <date>", async () => {
    const { vixShown } = await import("../../shared/vix-shown");
    const v = vixShown(vol, undefined)!;
    expect([v.source, v.text, v.stamp, v.live, v.band]).toEqual(["close", "15.18", "Close · Sep 23", false, "subdued"]);
    expect(v.gapPts).toBeCloseTo(15.18 - 10.47, 10);
    expect(vixShown(undefined, undefined)).toBeNull();
    expect(vixShown({ ...vol, vix: null }, undefined)).toBeNull();
  });
});

describe("Start here (§14.7)", () => {
  it("four numbered links, Overview → Basket & Hedge → Technicals → Event Study, one short phrase each", async () => {
    stubDesk();
    renderWithProviders(
      <Routes>
        <Route path="/desk/:page?" element={<DeskShell />} />
      </Routes>,
      { route: "/desk/overview" },
    );
    const strip = await screen.findByRole("navigation", { name: "Start here" });
    const links = within(strip).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(["1 Overview · read the market", "2 Basket & Hedge · build the exposure", "3 Technicals · check the trend", "4 Event Study · test the idea"]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/desk/overview", "/desk/basket-hedge", "/desk/technicals", "/desk/event-study"]);
    expect(links[0]).toHaveAttribute("aria-current", "page");
  });
});

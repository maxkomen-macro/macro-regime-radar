/**
 * Site audit 2026-12-01 #10, owner's review of PR 87: the Transition outlook rows' label width is responsive.
 * Below 768 px (useBreakpoint's isNarrow) the rows keep main's fixed 112 px label track exactly; from 768 px the label
 * track is up to 148 px (the longest label, "stays Recession Risk", whole) while the bar keeps at least 32 px and
 * the 44 px value track is kept, so the percentage never leaves its row. jsdom has no layout, so this pins the grid
 * the rows are given; e2e/regime-lab.spec.ts measures the drawn rows at 320 to 1440 px, 860 and 861 with the sidebar open included.
 * Fixtures are invented (Sep 2026).
 */
import { describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import OverviewTab from "./OverviewTab";
import type { Regime, RegimeDuration, TransitionOutlook } from "../../api/types";
import { renderWithProviders, stubFetch } from "../../test/utils";

// The breakpoint hook memoizes matchMedia lists per module; drive it directly (the RegimeRibbon.test.tsx idiom).
const bpState = { bp: "wide", isMobile: false, isTablet: false, isNarrow: false, shellCompact: false };
vi.mock("../../lib/useBreakpoint", () => ({ useBreakpoint: () => bpState }));

function mockViewport(bp: "mobile" | "tablet" | "desktop" | "wide") {
  bpState.bp = bp;
  bpState.isMobile = bp === "mobile";
  bpState.isTablet = bp === "tablet";
  bpState.isNarrow = bp === "mobile" || bp === "tablet";
  bpState.shellCompact = bp !== "wide";
}

const REGIME: Regime = {
  date: "2026-09-01",
  label: "Overheating",
  confidence: 0.47,
  growth_trend: 0.31,
  inflation_trend: 0.42,
  prob_goldilocks: 0.2,
  prob_overheating: 0.58,
  prob_stagflation: 0.12,
  prob_recession: 0.1,
};
const DURATION: RegimeDuration = {
  current_regime: "Overheating",
  days_in_regime: 183,
  months_in_regime: 6,
  historical_avg_months: 14.3,
  percentile_duration: 38,
  progress_pct: 42,
  status: "Early",
  status_color: "#2ecc71",
  risk_indicators: { momentum: 58, valuation: 71, sentiment: 23 },
};
const tr = (to: Regime["label"], probability: number) => ({ to, probability, color: "#95a5a6" });
const TRANSITIONS: TransitionOutlook = {
  current_regime: "Overheating",
  stay_probability_3m: 70,
  transitions_3m: [tr("Recession Risk", 15), tr("Stagflation", 10), tr("Goldilocks", 5)],
  transitions_6m: [tr("Recession Risk", 22), tr("Stagflation", 14), tr("Goldilocks", 8)],
  narrative_3m: "Overheating has held for three months in 70% of past cases.",
  narrative_6m: "Over six months the hold rate falls as spells age.",
  highest_risk_transition: "Recession Risk",
  highest_risk_prob: 15,
  highest_risk_color: "#95a5a6",
  stay_probability_6m: 56,
  highest_risk_6m_transition: "Recession Risk",
  highest_risk_6m_prob: 22,
  highest_risk_6m_color: "#95a5a6",
};

async function oddsRows(): Promise<HTMLElement[]> {
  stubFetch({
    "/api/regime/latest": () => REGIME,
    "/api/regime/history": () => [REGIME],
    "/api/regime/duration": () => DURATION,
    "/api/regime/transitions": () => TRANSITIONS,
  });
  renderWithProviders(<OverviewTab />, { route: "/app/regime-lab" });
  await waitFor(() => expect(document.getElementById("transitions")?.textContent).toContain("stays Overheating"));
  return [...document.getElementById("transitions")!.querySelectorAll<HTMLElement>(".mrr-meter-row")];
}

describe("Transition outlook rows: a responsive label width (owner's review of PR 87)", () => {
  it("from 768 px: the label track is up to 148 px, the bar keeps at least 32 px, the 44 px value track stays", async () => {
    mockViewport("desktop");
    const rows = await oddsRows();
    expect(rows).toHaveLength(8); // two horizons, the stay row and three paths each
    for (const r of rows) expect(r.style.gridTemplateColumns).toBe("minmax(0, 148px) minmax(32px, 1fr) 44px");
  });

  it.each(["mobile", "tablet"] as const)("below 768 px (%s): main's fixed 112 px label track, unchanged", async (bp) => {
    mockViewport(bp);
    const rows = await oddsRows();
    expect(rows).toHaveLength(8);
    for (const r of rows) expect(r.style.gridTemplateColumns).toBe("112px minmax(0,1fr) 44px");
  });
});

import { describe, expect, it } from "vitest";
import type { DailyBar, SectorMove, SectorMoves } from "../../api/types";
import { sectorBoard } from "./sector-board";

/** Invented closes: no real market data. */
const move = (symbol: string, name: string, ret_1d: number | null, over: Partial<SectorMove> = {}): SectorMove => ({
  symbol,
  name,
  date: ret_1d == null ? null : "2026-09-18",
  close: ret_1d == null ? null : 100 * (1 + ret_1d / 100),
  providers: ["Yahoo"],
  ret_1d,
  prev_date: "2026-09-17",
  prev_close: 100,
  ret_1w: ret_1d == null ? null : ret_1d * 2,
  week_date: "2026-09-11",
  week_close: ret_1d == null ? null : 100 * (1 + ret_1d / 100) / (1 + (ret_1d * 2) / 100),
  reason_1d: ret_1d == null ? "no close stored for 2026-09-18" : null,
  reason_1w: ret_1d == null ? "no close stored for 2026-09-18" : null,
  ...over,
});
const FRESH = { sector_moves: { id: "sector_moves", label: "Sector ETF closes (stored)", kind: "market", cadence: "daily", as_of: "2026-09-18", state: "close", delay_min: null, cycles_behind: 0, stale: false, discontinued: false, reason: "The sector moves are read on the 2026-09-18 close, the last completed session." } } as const;
const MOVES: SectorMoves = {
  as_of: "2026-09-18",
  source: "asset_prices",
  providers: ["Yahoo"],
  sectors: [move("XLB", "Materials", 0.5), move("XLC", "Communications", null), move("XLE", "Energy", -1.2), move("XLF", "Financials", 0.5), move("XLK", "Technology", 2.1)],
  freshness: FRESH,
};
const bar = (symbol: string, ret_1d: number): DailyBar => ({ symbol, date: "2026-09-18", open: 1, high: 1, low: 1, close: 1, volume: 1, vwap: 1, ret_1d, ret_1w: 0.3, ret_1m: null });
const BARS = new Map(["XLF", "XLE", "XLI", "XLK"].map((s, i) => [s, [bar(s, i - 1)]]));

describe("sectorBoard", () => {
  it("serves the eleven-sector answer ranked best first, nulls last, ties by ticker, dated and stamped by its session", () => {
    const b = sectorBoard(MOVES, BARS, "2026-09-17");
    expect(b.set).toBe("eleven");
    expect(b.date).toBe("2026-09-18");
    expect(b.freshness).toBe(FRESH);
    expect(b.tiles.map((t) => t.symbol)).toEqual(["XLK", "XLB", "XLF", "XLE", "XLC"]);
    expect(b.tiles[0]).toMatchObject({ ret: 2.1, week: 4.2, reason: null, weekReason: null });
    expect(b.tiles[4]).toMatchObject({ ret: null, week: null, reason: "no close stored for 2026-09-18", weekReason: "no close stored for 2026-09-18" });
    expect(b.tiles[4].trace).toBe("1D: no move (no close stored for 2026-09-18)\n1W: no move (no close stored for 2026-09-18)\nProvider: Yahoo");
  });

  it("review F3: each served tile traces each horizon to its own two stored closes, and names the provider", () => {
    const t = sectorBoard(MOVES, BARS, null).tiles.find((x) => x.symbol === "XLE");
    expect(t?.trace).toBe(
      "1D: XLE 98.80 at the Sep 18, 2026 close vs 100.00 at the Sep 17, 2026 close\n" +
        "1W: XLE 98.80 at the Sep 18, 2026 close vs 101.23 at the Sep 11, 2026 close\n" +
        "Provider: Yahoo",
    );
  });

  it("review F3: a horizon without a move traces its own reason, the other its closes", () => {
    const only = { ...MOVES, sectors: [move("XLE", "Energy", -1.2, { ret_1w: null, week_close: null, reason_1w: "no close stored for 2026-09-11" })] };
    const t = sectorBoard(only, BARS, null).tiles[0];
    expect(t).toMatchObject({ ret: -1.2, week: null, reason: null, weekReason: "no close stored for 2026-09-11" });
    expect(t.trace).toBe("1D: XLE 98.80 at the Sep 18, 2026 close vs 100.00 at the Sep 17, 2026 close\n1W: no move (no close stored for 2026-09-11)\nProvider: Yahoo");
  });

  it("review F1: an answer with weekly moves and no one-day move is still the eleven, never the tape's four", () => {
    const weekOnly: SectorMoves = {
      ...MOVES,
      sectors: MOVES.sectors.map((s) => ({ ...s, ret_1d: null, prev_close: null, reason_1d: "no close stored for 2026-09-17" })),
    };
    const b = sectorBoard(weekOnly, BARS, "2026-09-17");
    expect(b.set).toBe("eleven");
    expect(b.date).toBe("2026-09-18");
    expect(b.tiles.every((t) => t.ret == null)).toBe(true);
    expect(b.tiles.map((t) => t.symbol)).toEqual(["XLB", "XLC", "XLE", "XLF", "XLK"]); // no one-day move: ticker order
    expect(b.tiles.find((t) => t.symbol === "XLK")).toMatchObject({ week: 4.2, reason: "no close stored for 2026-09-17", weekReason: null });
  });

  it("review F6: a flat sector (0%) ranks as a move, between the ups and the downs", () => {
    const flat = { ...MOVES, sectors: [...MOVES.sectors, move("XLU", "Utilities", 0)] };
    expect(sectorBoard(flat, BARS, null).tiles.map((t) => [t.symbol, t.ret])).toEqual([
      ["XLK", 2.1],
      ["XLB", 0.5],
      ["XLF", 0.5],
      ["XLU", 0],
      ["XLE", -1.2],
      ["XLC", null],
    ]);
  });

  it("falls back to the tape's four in their fixed order when the answer is missing, undated or has no move on either horizon", () => {
    for (const moves of [undefined, { ...MOVES, as_of: null }, { ...MOVES, sectors: [move("XLB", "Materials", null)] }]) {
      const b = sectorBoard(moves, BARS, "2026-09-17");
      expect(b.set).toBe("four");
      expect(b.date).toBe("2026-09-17");
      expect(b.freshness).toBeNull();
      expect(b.tiles.map((t) => [t.symbol, t.ret])).toEqual([["XLF", -1], ["XLE", 0], ["XLI", 1], ["XLK", 2]]);
      expect(b.tiles.every((t) => t.trace == null && t.reason == null && t.weekReason == null && t.week === 0.3)).toBe(true);
    }
  });
});

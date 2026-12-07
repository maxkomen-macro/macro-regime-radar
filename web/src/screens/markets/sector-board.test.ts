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
  week_close: 99,
  reason: ret_1d == null ? "no close stored for 2026-09-18" : null,
  ...over,
});
const MOVES: SectorMoves = {
  as_of: "2026-09-18",
  source: "asset_prices",
  providers: ["Yahoo"],
  sectors: [move("XLB", "Materials", 0.5), move("XLC", "Communications", null), move("XLE", "Energy", -1.2), move("XLF", "Financials", 0.5), move("XLK", "Technology", 2.1)],
};
const bar = (symbol: string, ret_1d: number): DailyBar => ({ symbol, date: "2026-09-18", open: 1, high: 1, low: 1, close: 1, volume: 1, vwap: 1, ret_1d, ret_1w: 0.3, ret_1m: null });
const BARS = new Map(["XLF", "XLE", "XLI", "XLK"].map((s, i) => [s, [bar(s, i - 1)]]));

describe("sectorBoard", () => {
  it("serves the eleven-sector answer ranked best first, nulls last, ties by ticker, dated by its session", () => {
    const b = sectorBoard(MOVES, BARS, "2026-09-17");
    expect(b.set).toBe("eleven");
    expect(b.date).toBe("2026-09-18");
    expect(b.tiles.map((t) => t.symbol)).toEqual(["XLK", "XLB", "XLF", "XLE", "XLC"]);
    expect(b.tiles[0]).toMatchObject({ ret: 2.1, week: 4.2, reason: null });
    expect(b.tiles[4]).toMatchObject({ ret: null, trace: null, reason: "no close stored for 2026-09-18" });
  });

  it("each served tile names the two stored closes it reads and their provider", () => {
    const t = sectorBoard(MOVES, BARS, null).tiles.find((x) => x.symbol === "XLE");
    expect(t?.trace).toBe("XLE 98.80 at the Sep 18, 2026 close vs 100.00 at the Sep 17, 2026 close · provider: Yahoo");
  });

  it("falls back to the tape's four in their fixed order when the answer is missing, undated or has no move", () => {
    for (const moves of [undefined, { ...MOVES, as_of: null }, { ...MOVES, sectors: [move("XLB", "Materials", null)] }]) {
      const b = sectorBoard(moves, BARS, "2026-09-17");
      expect(b.set).toBe("four");
      expect(b.date).toBe("2026-09-17");
      expect(b.tiles.map((t) => [t.symbol, t.ret])).toEqual([["XLF", -1], ["XLE", 0], ["XLI", 1], ["XLK", 2]]);
      expect(b.tiles.every((t) => t.trace == null && t.reason == null && t.week === 0.3)).toBe(true);
    }
  });
});

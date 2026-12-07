/**
 * Which sector ETFs the Markets screen reads (sector heatmap, hero word and
 * pill, the summary's "Sectors · 1d" row). Pure: no React, unit-tested.
 *
 * Served: the eleven SPDR sector ETFs from /api/sectors (worker item
 * `sector_moves`, asset_prices), all on that answer's one session, ranked best
 * first by the one-day move (nulls last, ties by ticker). Each tile carries the
 * two stored closes its move reads, so the number can be traced.
 *
 * Not served (an API that predates the route answers 404, or the read failed,
 * or nothing on it has a move): the four sector ETFs the daily tape stores in
 * market_daily (XLF, XLE, XLI, XLK), in their fixed order, exactly as before.
 */

import type { DailyBar, SectorMoves } from "../../api/types";
import { fmtDate } from "../../lib/format";
import { SECTORS } from "./tape";

export interface SectorTile {
  symbol: string;
  name: string;
  /** One-day move, percent; null when the store cannot give it. */
  ret: number | null;
  /** One-week move, percent; null when not served. */
  week: number | null;
  /** Where the number comes from: the two stored closes and their dates (eleven only). */
  trace: string | null;
  /** Why the move is null (eleven only). */
  reason: string | null;
}

export interface SectorBoard {
  /** "eleven": /api/sectors served; "four": the daily tape's four. */
  set: "eleven" | "four";
  tiles: SectorTile[];
  /** The close the one-day moves are read on; null when unknown. */
  date: string | null;
}

const px = (v: number) => (v >= 1_000 ? v.toLocaleString("en-US", { maximumFractionDigits: 2 }) : v.toFixed(2));

export function sectorBoard(
  moves: SectorMoves | undefined,
  barsBySymbol: ReadonlyMap<string, DailyBar[]>,
  marketDailyDate: string | null,
): SectorBoard {
  if (moves && moves.as_of && moves.sectors.some((s) => s.ret_1d != null)) {
    const tiles: SectorTile[] = moves.sectors.map((s) => ({
      symbol: s.symbol,
      name: s.name,
      ret: s.ret_1d,
      week: s.ret_1w,
      trace:
        s.ret_1d != null && s.close != null && s.prev_close != null && s.date && s.prev_date
          ? `${s.symbol} ${px(s.close)} at the ${fmtDate(s.date)} close vs ${px(s.prev_close)} at the ${fmtDate(s.prev_date)} close` +
            (s.providers.length ? ` · provider: ${s.providers.join(", ")}` : "")
          : null,
      reason: s.ret_1d == null ? s.reason : null,
    }));
    tiles.sort((a, b) => {
      if (a.ret == null || b.ret == null) return a.ret == null && b.ret == null ? a.symbol.localeCompare(b.symbol) : a.ret == null ? 1 : -1;
      return b.ret - a.ret || a.symbol.localeCompare(b.symbol);
    });
    return { set: "eleven", tiles, date: moves.as_of };
  }
  const tiles = SECTORS.map(({ symbol, name }) => {
    const bars = barsBySymbol.get(symbol);
    const last = bars?.length ? bars[bars.length - 1] : undefined;
    return { symbol, name, ret: last?.ret_1d ?? null, week: last?.ret_1w ?? null, trace: null, reason: null };
  });
  return { set: "four", tiles, date: marketDailyDate };
}

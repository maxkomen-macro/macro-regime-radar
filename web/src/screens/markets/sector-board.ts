/**
 * Which sector ETFs the Markets screen reads (sector heatmap, hero word and
 * pill, the summary's "Sectors · 1d" row). Pure: no React, unit-tested.
 *
 * Served: the eleven SPDR sector ETFs from /api/sectors (worker item
 * `sector_moves`, asset_prices), all on that answer's one session, ranked best
 * first by the one-day move (nulls last, ties by ticker). The eleven are used
 * whenever any of them has a move on either horizon (review F1: a weekly-only
 * answer is still the eleven; the hero and summary read only the one-day
 * moves it has). Each tile carries, per horizon, the two stored closes its
 * move reads or the reason it has none (review F3), so every number on it can
 * be traced.
 *
 * Not served (an API that predates the route answers 404, the read failed,
 * the last refetch failed (review F5: the caller passes undefined), or
 * nothing on it has a move): the four sector ETFs the daily tape stores in
 * market_daily (XLF, XLE, XLI, XLK), in their fixed order, exactly as before.
 */

import type { DailyBar, SectorMove, SectorMoves } from "../../api/types";
import { fmtDate } from "../../lib/format";
import type { FreshnessBlock } from "../shared/useFreshReport";
import { SECTORS } from "./tape";

export interface SectorTile {
  symbol: string;
  name: string;
  /** One-day move, percent; null when the store cannot give it. */
  ret: number | null;
  /** One-week move, percent; null when not served. */
  week: number | null;
  /** Where each shown number comes from, one line per horizon: the two
   * stored closes and their dates, or why that horizon has no move (eleven only). */
  trace: string | null;
  /** Why the one-day move is null (eleven only). */
  reason: string | null;
  /** Why the one-week move is null (eleven only). */
  weekReason: string | null;
}

export interface SectorBoard {
  /** "eleven": /api/sectors served; "four": the daily tape's four. */
  set: "eleven" | "four";
  tiles: SectorTile[];
  /** The close the moves are read on; null when unknown. */
  date: string | null;
  /** The eleven's freshness block, judged on `date` (state id `sector_moves`); null for the four. */
  freshness: FreshnessBlock | null;
}

/** The freshness state id /api/sectors serves (api/main.py SECTOR_STATE_ID). */
export const SECTOR_STATE_ID = "sector_moves";

const px = (v: number) => (v >= 1_000 ? v.toLocaleString("en-US", { maximumFractionDigits: 2 }) : v.toFixed(2));

/** One horizon's trace line: the two closes it reads, or its reason. */
function horizonLine(
  label: "1D" | "1W",
  s: SectorMove,
  ret: number | null,
  fromClose: number | null,
  fromDate: string | null,
  reason: string | null,
): string | null {
  if (ret != null && s.close != null && fromClose != null && s.date && fromDate) {
    return `${label}: ${s.symbol} ${px(s.close)} at the ${fmtDate(s.date)} close vs ${px(fromClose)} at the ${fmtDate(fromDate)} close`;
  }
  return reason ? `${label}: no move (${reason})` : null;
}

export function sectorTrace(s: SectorMove): string | null {
  const lines = [
    horizonLine("1D", s, s.ret_1d, s.prev_close, s.prev_date, s.reason_1d),
    horizonLine("1W", s, s.ret_1w, s.week_close, s.week_date, s.reason_1w),
  ].filter((l): l is string => l != null);
  if (!lines.length) return null;
  if (s.providers.length) lines.push(`Provider: ${s.providers.join(", ")}`);
  return lines.join("\n");
}

export function sectorBoard(
  moves: SectorMoves | undefined,
  barsBySymbol: ReadonlyMap<string, DailyBar[]>,
  marketDailyDate: string | null,
): SectorBoard {
  if (moves && moves.as_of && moves.sectors.some((s) => s.ret_1d != null || s.ret_1w != null)) {
    const tiles: SectorTile[] = moves.sectors.map((s) => ({
      symbol: s.symbol,
      name: s.name,
      ret: s.ret_1d,
      week: s.ret_1w,
      trace: sectorTrace(s),
      reason: s.ret_1d == null ? s.reason_1d : null,
      weekReason: s.ret_1w == null ? s.reason_1w : null,
    }));
    tiles.sort((a, b) => {
      if (a.ret == null || b.ret == null) return a.ret == null && b.ret == null ? a.symbol.localeCompare(b.symbol) : a.ret == null ? 1 : -1;
      return b.ret - a.ret || a.symbol.localeCompare(b.symbol);
    });
    return { set: "eleven", tiles, date: moves.as_of, freshness: (moves.freshness as FreshnessBlock | null | undefined) ?? null };
  }
  const tiles = SECTORS.map(({ symbol, name }) => {
    const bars = barsBySymbol.get(symbol);
    const last = bars?.length ? bars[bars.length - 1] : undefined;
    return { symbol, name, ret: last?.ret_1d ?? null, week: last?.ret_1w ?? null, trace: null, reason: null, weekReason: null };
  });
  return { set: "four", tiles, date: marketDailyDate, freshness: null };
}

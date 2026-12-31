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
 *
 * One source per set (re-check F1a, F4b, N1): everything the screen says
 * about the sectors (hero word, pill and basis, the summary's Sectors · 1d
 * row, the heatmap, and their stamps) reads this board and nothing else. The
 * eleven are dated and stamped by /api/sectors' own answer (`boardStamp`),
 * never by the tape's state or the global freshness report; each tile carries
 * the date of the close its one-day move reads (`date`), so a line that names
 * two tiles names their own closes.
 */

import type { DailyBar, SectorMove, SectorMoves } from "../../api/types";
import { fmtDate } from "../../lib/format";
import { freshLabel, monDD, stampLabel, type FreshLabel } from "../shared/fresh-state";
import { awaitingLabel, isAwaitingBlock, type FreshnessBlock, type FreshReport } from "../shared/useFreshReport";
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
  /** The close the one-day move is read on (the eleven: the board's session;
   * the four: that ETF's newest stored bar); null without a move. */
  date: string | null;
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
      date: s.ret_1d != null ? s.date : null,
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
    const ret = last?.ret_1d ?? null;
    return { symbol, name, ret, week: last?.ret_1w ?? null, trace: null, reason: null, weekReason: null, date: ret != null ? (last?.date ?? null) : null };
  });
  // Re-check N1: the four are dated by their own closes (null, "the latest
  // stored close", when they differ), never by the tape's newest bar of any symbol.
  const served = tiles.filter((t) => t.ret != null);
  return { set: "four", tiles, date: served.length ? sharedDate(served) : marketDailyDate, freshness: null };
}

/** The stamp every sector value prints (re-check F4b). The eleven: the
 * answer's own state, which wins over the global report (a seeded snapshot
 * or a failed /api/freshness never dates a live board); an awaiting block
 * says the state could not be judged; no state served names the board's
 * close and says it was not judged. The four: the tape's market_daily state. */
export function boardStamp(board: SectorBoard, report: FreshReport): FreshLabel {
  if (board.set === "four") return report.series("market_daily");
  const block = board.freshness;
  if (isAwaitingBlock(block)) return awaitingLabel(block);
  const own = block?.[SECTOR_STATE_ID];
  if (own) return freshLabel(own);
  const day = monDD(board.date);
  return stampLabel(day ? `Close · ${day}` : null, "The sector moves are read on this stored close; the server did not judge its freshness.");
}

/** The close a line naming these tiles reads (re-check N1): their shared
 * date, or null when they were read on different closes. */
export function sharedDate(tiles: readonly Pick<SectorTile, "date">[]): string | null {
  const d = tiles[0]?.date ?? null;
  return d && tiles.every((t) => t.date === d) ? d : null;
}

/**
 * Sector heatmap panel (redesign Phase 5, checklist 05 B.5; eleven sectors
 * since the sector_moves item). With /api/sectors served it shows the eleven
 * SPDR sector ETFs ranked best to worst by the one-day move on one stored
 * session, each tile titled with the two stored closes it reads; on an API
 * that predates that route it shows the four sector ETFs the daily tape stores,
 * as before (sector-board.ts decides). The tint rule is the app's three-step
 * rule (plain below 1%, one rung from 1%, two from 2%) on the new hues; the
 * label wrapper's innerText stays "XLF · Financials" (label parity, C.3). No
 * hooks but the freshness report: the screen passes the board.
 */

import type { CSSProperties } from "react";
import { Card, SectionHeader } from "../../components";
import { fmtDate, fmtSignedPct } from "../../lib/format";
import { Caption, MISSING, StateNote, monoNoteStyle } from "../shared/screen-ui";
import { MetaWithStamp, SRC, Stamp } from "../shared/Stamp";
import { useFreshReport } from "../shared/useFreshReport";
import { SECTOR_STATE_ID, type SectorBoard } from "./sector-board";

interface Props {
  board: SectorBoard;
  /** The stored-close request's state (CP4): with no sector close on hand
   * the panel says whether the closes failed to load or none are stored. */
  status?: "ready" | "loading" | "error";
}

const POS = "40,209,124";
const NEG = "240,80,63";

/** Tint by magnitude: mag 1 the light rung, mag 2 the strong rung, 0 plain. */
function tint(ret: number | null): CSSProperties | undefined {
  if (ret == null) return undefined;
  const mag = Math.abs(ret) >= 2 ? 2 : Math.abs(ret) >= 1 ? 1 : 0;
  if (!mag) return undefined;
  const base = ret >= 0 ? POS : NEG;
  return mag === 2
    ? { background: `linear-gradient(180deg, rgba(${base},.20), rgba(${base},.11))`, borderColor: `rgba(${base},.32)` }
    : { background: `linear-gradient(180deg, rgba(${base},.10), rgba(${base},.055))`, borderColor: `rgba(${base},.22)` };
}

// The header's as-of is the stamp's state for the session the board reads
// (A1; review F4): for the eleven, the state /api/sectors judges on its own
// as_of (never the asset_prices table's newest row); market_daily for the four.
export default function SectorHeatmap({ board, status = "ready" }: Props) {
  const eleven = board.set === "eleven";
  const anyClose = board.tiles.some((t) => t.ret != null || t.week != null);
  const anyDay = board.tiles.some((t) => t.ret != null);
  const report = useFreshReport();
  const stamp = eleven ? report.series(SECTOR_STATE_ID, board.freshness) : report.series("market_daily");
  return (
    <Card as="section" variant="panel" id="sector-heatmap" style={{ minWidth: 0 }}>
      <SectionHeader
        layout="panel"
        title="Sector heatmap"
        description="One-day moves from stored closes"
        right={<MetaWithStamp meta="daily closes" stamp={<Stamp source={SRC.closes} label={stamp} />} />}
      />
      {/* Homogeneous tiles: auto-fit reflows them (2-up at 375) with no width
          conditional at all. */}
      <div
        style={{
          display: "grid",
          // The eleven: at most six across (six and five, never nine and two).
          gridTemplateColumns: eleven
            ? "repeat(auto-fit,minmax(max(132px,calc((100% - 5 * var(--gap-tile)) / 6)),1fr))"
            : "repeat(auto-fit,minmax(120px,1fr))",
          gap: "var(--gap-tile)",
        }}
      >
        {board.tiles.map(({ symbol, name, ret, week, trace, reason, weekReason }) => {
          return (
            <Card
              key={symbol}
              variant="tile"
              padding={eleven ? "12px 14px" : "14px 16px"}
              style={{ minWidth: 0, ...tint(ret) }}
              title={trace ?? reason ?? undefined}
              data-symbol={symbol}
            >
              {/* One uppercase-styled line (the harvester keys on the transform);
                  the parts read in their own case. Inline children keep the
                  wrapper's innerText at "XLF · Financials". */}
              <div style={{ textTransform: "uppercase", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                <b style={{ font: "500 15px var(--font-ui)", color: "var(--text)", textTransform: "none" }}>{symbol}</b>
                <span className="desc" style={{ fontSize: 13, color: "var(--text-2)", textTransform: "none" }}>
                  {" "}· {name}
                </span>
              </div>
              <div
                style={{
                  fontFamily: "var(--font-ui)",
                  fontWeight: 500,
                  fontSize: eleven ? 22 : 26,
                  fontVariantNumeric: "tabular-nums",
                  letterSpacing: "-.01em",
                  lineHeight: 1.1,
                  marginTop: 10,
                  color: ret == null ? "var(--text-3)" : ret >= 0 ? "var(--pos)" : "var(--neg)",
                }}
              >
                {ret == null ? "—" : fmtSignedPct(ret)}
              </div>
              {week != null ? <div style={{ ...monoNoteStyle, marginTop: 2 }}>1W {fmtSignedPct(week, 1)}</div> : null}
              {ret == null && reason ? (
                <div style={{ ...monoNoteStyle, marginTop: 2, whiteSpace: "normal" }}>{reason}</div>
              ) : null}
              {/* Review F2: the week's own reason, when it differs from the day's. */}
              {week == null && weekReason && weekReason !== (ret == null ? reason : null) ? (
                <div style={{ ...monoNoteStyle, marginTop: 2, whiteSpace: "normal" }}>1W: {weekReason}</div>
              ) : null}
            </Card>
          );
        })}
      </div>
      {!anyClose && status !== "loading" ? (
        <div style={{ marginTop: 10 }}>
          {status === "error" ? <StateNote error missing={MISSING.closes} /> : <StateNote>No stored sector closes on file yet.</StateNote>}
        </div>
      ) : null}
      {eleven ? (
        <Caption>
          The eleven SPDR sector ETFs,{" "}
          {anyDay ? "best to worst by the one-day move" : "in ticker order (no one-day move can be read)"} at the{" "}
          {board.date ? fmtDate(board.date) : "latest stored"} close, from stored adjusted closes; tint steps at ±1% and
          ±2%. Hover a tile for the two closes each move reads. Sector ETFs are not on the live stream; this block moves
          once a day.
        </Caption>
      ) : (
        <Caption>
          One-day sector moves from stored closes; tint steps at ±1% and ±2%. Sector ETFs are not on the live stream; this
          block moves once a day.
        </Caption>
      )}
    </Card>
  );
}

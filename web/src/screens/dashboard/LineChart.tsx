/**
 * Minimal multi-series line chart — hand-rolled SVG in the Sparkline's idiom
 * (1.5px stroke, 10% area on single-series, no gridlines) plus the two things
 * a real chart needs: min/max/last labels in mono and a dashed zero line when
 * the range crosses zero. Deliberately dependency-free for the v1 draft; the
 * handoff suggests Recharts/visx for interactive charts — an owner decision,
 * logged in the overnight report.
 */

import { useId } from "react";

import { useBreakpoint } from "../../lib/useBreakpoint";
import { fmtDate, fmtMonYr } from "../../lib/format";

export interface ChartSeries {
  label: string;
  color: string;
  points: { x: string; y: number }[];
  /** SVG stroke-dasharray for a reference series (e.g. a benchmark drawn beside the main line). */
  dash?: string;
}

/** Shaded x-interval (e.g. NBER recession windows). Dates clamp to the
 * plotted domain; bands wholly outside it are skipped. */
export interface ChartBand {
  from: string;
  to: string;
}

interface Props {
  series: ChartSeries[];
  height?: number;
  yFmt?: (v: number) => string;
  caption?: string;
  bands?: ChartBand[];
  /** Dashed horizontal reference rules (e.g. the 20/40 recession bands). */
  hlines?: { y: number; label?: string }[];
  /** Print each series' last value in the legend (default true). Turn off
   * when a hero number 100px away already states "current" — two currents
   * on one screen is the app's documented failure mode. */
  showLast?: boolean;
  /** A dashed vertical rule at the first plotted point dated on or after `x` (index-mapped on series[0], like the
   * bands), e.g. where months still ahead begin. Skipped when no point qualifies or it is the first point. */
  vmarker?: { x: string };
}

const PAD_X = 6;
const PAD_Y = 8;

export default function LineChart({ series, height = 170, yFmt = (v) => v.toFixed(2), caption, bands, hlines, showLast = true, vmarker }: Props) {
  const uid = useId();
  // The svg is width:100%, so the viewBox width sets the scale factor for
  // everything authored in user units — in-svg text most of all. A 720-unit
  // box in a ~300px phone card renders at ~0.4x (8px labels → 3px, illegible)
  // and squashes the plot to a sliver. Halving the box under 768px puts the
  // scale back near 1:1. Plain render-time derivation: no effect, no ref, no
  // memo — a breakpoint flip is just a re-render with new numbers.
  const { isNarrow } = useBreakpoint();
  const W = isNarrow ? 360 : 720;
  const all = series.flatMap((s) => s.points.map((p) => p.y)).filter((y) => Number.isFinite(y));
  if (!all.length) {
    return (
      <div style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-caption)", color: "var(--text-muted)" }}>
        No datapoints in the window.
      </div>
    );
  }
  const yMin = Math.min(...all);
  const yMax = Math.max(...all);
  const span = yMax - yMin || 1;
  const innerH = height - PAD_Y * 2;
  const innerW = W - PAD_X * 2;

  const toXY = (pts: { x: string; y: number }[]) =>
    pts.map((p, i) => {
      const x = PAD_X + (pts.length > 1 ? (i / (pts.length - 1)) * innerW : innerW / 2);
      const y = PAD_Y + (1 - (p.y - yMin) / span) * innerH;
      return [x, y] as const;
    });

  const zeroY =
    yMin < 0 && yMax > 0 ? PAD_Y + (1 - (0 - yMin) / span) * innerH : null;

  const first = series[0]?.points[0]?.x ?? "";
  const last = series[0]?.points[series[0].points.length - 1]?.x ?? "";

  return (
    <div>
      {/* Legend + last values */}
      <div
        style={{
          display: "flex",
          gap: 14,
          flexWrap: "wrap",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-micro)",
          letterSpacing: "var(--ls-micro)",
          marginBottom: 6,
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {series.map((s) => {
          const lastP = s.points[s.points.length - 1];
          return (
            <span key={s.label} style={{ color: s.color }}>
              {s.label.toUpperCase()}
              {showLast ? ` ${lastP ? yFmt(lastP.y) : "—"}` : ""}
            </span>
          );
        })}
        <span style={{ marginLeft: "auto", color: "var(--text-muted)" }}>
          {first ? fmtDate(first) : "—"} → {last ? fmtDate(last) : "—"}
        </span>
      </div>

      <div style={{ position: "relative" }}>
      {/* Reference-line labels are HTML, positioned by the line's share of
          the plot height, so they render at 11px at every card width instead
          of scaling with the viewBox; anchored left, clear of the line's tail. */}
      {hlines?.map((h) => {
        if (h.y < yMin || h.y > yMax || !h.label) return null;
        const hy = PAD_Y + (1 - (h.y - yMin) / span) * innerH;
        return (
          <span
            key={`${uid}-hl-${h.y}`}
            aria-hidden="true"
            style={{
              position: "absolute",
              left: 8,
              top: `${(hy / height) * 100}%`,
              transform: "translateY(-100%)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-micro)",
              letterSpacing: "var(--ls-micro)",
              color: "var(--text-muted)",
              background: "var(--surface)",
              padding: "0 3px",
              lineHeight: 1.3,
              pointerEvents: "none",
            }}
          >
            {h.label}
          </span>
        );
      })}
      <svg
        viewBox={`0 0 ${W} ${height}`}
        style={{ display: "block", width: "100%", height: "auto" }}
        role="img"
        aria-label={caption ?? series.map((s) => s.label).join(", ")}
      >
        {/* Bands paint behind everything: x is index-mapped on series[0]'s
            date domain, so band edges snap to the nearest plotted points. */}
        {bands?.map((b, bi) => {
          const pts = series[0]?.points ?? [];
          if (pts.length < 2) return null;
          let i0 = pts.findIndex((p) => p.x >= b.from);
          let i1 = pts.length - 1 - [...pts].reverse().findIndex((p) => p.x <= b.to);
          if (i0 === -1 || i1 < 0 || i1 >= pts.length || i1 < i0) return null;
          const x0 = PAD_X + (i0 / (pts.length - 1)) * innerW;
          const x1 = PAD_X + (i1 / (pts.length - 1)) * innerW;
          return (
            <g key={`${uid}-band-${bi}`}>
              <rect
                x={x0}
                y={PAD_Y}
                width={Math.max(x1 - x0, 2)}
                height={innerH}
                // Visible against the card surface — faint@12% was a ~2% RGB
                // delta while two captions narrate "the shaded bands" (audit).
                fill="var(--line-strong)"
                opacity="0.28"
              />
              <line
                x1={x0}
                x2={x0}
                y1={PAD_Y}
                y2={PAD_Y + innerH}
                stroke="var(--line-strong)"
                strokeWidth="0.5"
                opacity="0.6"
              />
            </g>
          );
        })}
        {zeroY != null && (
          <line
            x1={PAD_X}
            x2={W - PAD_X}
            y1={zeroY}
            y2={zeroY}
            stroke="var(--line-strong)"
            strokeWidth="1"
            strokeDasharray="3 4"
            vectorEffect="non-scaling-stroke"
          />
        )}
        {hlines?.map((h) => {
          if (h.y < yMin || h.y > yMax) return null;
          const hy = PAD_Y + (1 - (h.y - yMin) / span) * innerH;
          return (
            <g key={`${uid}-h-${h.y}`}>
              <line
                x1={PAD_X}
                x2={W - PAD_X}
                y1={hy}
                y2={hy}
                stroke="var(--line-strong)"
                strokeWidth="1"
                strokeDasharray="2 5"
                vectorEffect="non-scaling-stroke"
              />
            </g>
          );
        })}
        {(() => {
          if (!vmarker) return null;
          const pts = series[0]?.points ?? [];
          const i = pts.findIndex((p) => p.x >= vmarker.x);
          if (pts.length < 2 || i <= 0) return null;
          const x = PAD_X + (i / (pts.length - 1)) * innerW;
          return (
            <line
              data-role="vmarker"
              x1={x}
              x2={x}
              y1={PAD_Y}
              y2={PAD_Y + innerH}
              stroke="var(--line-strong)"
              strokeWidth="1"
              strokeDasharray="3 3"
              vectorEffect="non-scaling-stroke"
            />
          );
        })()}
        {series.map((s, si) => {
          const pts = toXY(s.points);
          if (pts.length < 2) return null;
          const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join(" ");
          const area = `${d} L${(W - PAD_X).toFixed(1)} ${height - PAD_Y} L${PAD_X} ${height - PAD_Y} Z`;
          return (
            <g key={`${uid}-${si}`}>
              {series.length === 1 && <path d={area} fill={s.color} opacity="0.1" />}
              <path
                d={d}
                fill="none"
                stroke={s.color}
                strokeWidth="1.5"
                strokeDasharray={s.dash}
                strokeLinejoin="round"
                strokeLinecap="round"
                vectorEffect="non-scaling-stroke"
              />
            </g>
          );
        })}
      </svg>
      </div>

      {/* x-axis dates (quarter marks) so crossover timing is readable */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-micro)",
          letterSpacing: "var(--ls-micro)",
          color: "var(--text-muted)",
          marginTop: 4,
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {(() => {
          const pts = series[0]?.points ?? [];
          if (pts.length < 2) return null;
          const idx = [0, Math.round((pts.length - 1) / 3), Math.round(((pts.length - 1) * 2) / 3), pts.length - 1];
          return [...new Set(idx)].map((i) => <span key={i}>{fmtMonYr(pts[i].x)}</span>);
        })()}
      </div>
      {/* y-range in mono under the plot */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-micro)",
          letterSpacing: "var(--ls-micro)",
          color: "var(--text-muted)",
          marginTop: 2,
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {(() => {
          // With multiple series, say WHOSE floor and ceiling these are —
          // an unattributed pooled min/max under a two-series chart reads as
          // one series' range (critique 2026-08-07).
          const owner = (v: number) =>
            series.length > 1
              ? `${series.find((s) => s.points.some((p) => p.y === v))?.label ?? ""} `
              : "";
          return (
            <>
              <span>
                {owner(yMin)}low {yFmt(yMin)}
              </span>
              {zeroY != null && <span>0 = dashed line</span>}
              <span>
                {owner(yMax)}high {yFmt(yMax)}
              </span>
            </>
          );
        })()}
      </div>
    </div>
  );
}

/**
 * The hero chart under the gauge (redesign Phase 7, checklist 07 B.1.2): the
 * model's monthly recession odds (each month scored from inputs three months old; the revised model reads each input
 * at its own lag, draws the NY Fed benchmark as a grey dashed line and marks the months still ahead) on `LineChart`
 * behind a mono 24M / Full history `Segmented`, with the NBER recessions shaded and the served band
 * edges as dashed rules (drawn only when they fall inside the plotted range,
 * so a quiet 24-month window shows the mockup's plain line and Full history
 * always shows both), named in a key row above the plot, never on it (G1). The window is local state: no hash, no storage. The
 * toggle only swaps the points array; nothing is re-derived. `showLast` is
 * off because the h1 above is the one current number.
 */

import { useState } from "react";
import { Segmented } from "../../components";
import type { RecessionMetrics } from "../../api/types";
import { fmtMonYr, fmtProb } from "../../lib/format";
import { Metric } from "../shared/Stamp";
import LineChart from "../dashboard/LineChart";
import { DASH } from "../dashboard/hero-copy";
import Disclosure from "../shared/Disclosure";
import Jargon from "../shared/Jargon";
import { Caption, monoNoteStyle } from "../shared/screen-ui";
import { bandEdges, lastMonths, servedFeature, servedFeatures, usrecBands } from "./recession-copy";

type HistoryWindow = "24m" | "full";

const WINDOW_OPTIONS = [
  { id: "24m", label: "24M" },
  { id: "full", label: "Full history" },
];

/** The dashed rules on the served band edges (20 / 40 on an older API). */
function rulesFor(edges: readonly [number, number]) {
  return [
    { y: edges[0], label: `${edges[0]}% Elevated` },
    { y: edges[1], label: `${edges[1]}% High Risk` },
  ];
}

const BENCHMARK_COLOR = "var(--text-3)";

/** The current calendar month, "YYYY-MM" (the browser's clock: only where the "ahead" rule falls). */
const thisMonth = (): string => new Date().toISOString().slice(0, 7);

/** The first plotted date in a month after `month`, or null (every month is past or current). */
export function firstAhead(points: readonly { date: string }[], month: string = thisMonth()): string | null {
  return points.find((p) => p.date.slice(0, 7) > month)?.date ?? null;
}

/** The benchmark on the plotted months, or null unless it covers every one of them (the chart maps points by
 * index, so a partial line would sit on the wrong months). */
export function benchmarkOn(plotted: readonly { date: string }[], m: Pick<RecessionMetrics, "benchmark">): { x: string; y: number }[] | null {
  const s = m.benchmark?.series;
  if (!s?.length || !plotted.length) return null;
  const byDate = new Map(s.map((p) => [p.date.slice(0, 7), p.value]));
  const pts = plotted.map((p) => ({ x: p.date, y: byDate.get(p.date.slice(0, 7)) }));
  return pts.every((p) => typeof p.y === "number" && Number.isFinite(p.y)) ? (pts as { x: string; y: number }[]) : null;
}

export default function ProbabilityHistory({ m }: { m: RecessionMetrics }): JSX.Element {
  const [win, setWin] = useState<HistoryWindow>("24m");
  const series = m.recession_prob_series ?? [];
  const plotted = win === "24m" ? lastMonths(series, 24) : series;
  const revised = servedFeatures(m) != null;
  const edges = bandEdges(m);
  const RULES = rulesFor(edges);
  const bench = revised ? benchmarkOn(plotted, m) : null;
  const ahead = revised ? firstAhead(plotted) : null;
  const prob = m.recession_prob ?? 0;
  const tail = series.length ? series[series.length - 1] : null;
  // fix/freshness 3b: the served tail is the headline (B7 dates both by one rule). The sentence that says so
  // prints only when they match at the printed precision; a tail that does not match is not explained away.
  const tailIsHeadline = tail != null && m.recession_prob != null && fmtProb(tail.value, "percent", 1) === fmtProb(m.recession_prob, "percent", 1);
  // LineChart draws a rule only when it falls inside the plotted range; the
  // key names exactly the rules on the plot. The words sit in this key row,
  // off the svg (Iteration 1 G1: drawn over the plot they overlapped it).
  // LineChart pools every series into one y range, so the benchmark line counts too (Codex S-04).
  const ys = [...plotted.map((p) => p.value), ...(bench ?? []).map((p) => p.y)].filter((v) => Number.isFinite(v));
  const drawn = ys.length ? RULES.filter((r) => r.y >= Math.min(...ys) && r.y <= Math.max(...ys)) : [];

  return (
    <div className="mrr-rec-history" style={{ width: "100%", minWidth: 0 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", margin: "2px 0 6px" }}>
        <span data-role="rule-key" style={{ display: "inline-flex", flexWrap: "wrap", gap: 12, ...monoNoteStyle, marginTop: 0 }}>
          {drawn.map((r) => (
            <span key={r.y} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <i aria-hidden="true" style={{ display: "inline-block", width: 16, borderTop: "1px dashed var(--line-strong)" }} />
              {r.label}
            </span>
          ))}
        </span>
        <Segmented mono label="History window" options={WINDOW_OPTIONS} value={win} onChange={(id) => setWin(id as HistoryWindow)} />
      </div>
      <LineChart
        series={[
          { label: revised ? "Recession probability" : "Recession odds", color: "var(--amber)", points: plotted.map((p) => ({ x: p.date, y: p.value })) },
          ...(bench && m.benchmark ? [{ label: m.benchmark.name, color: BENCHMARK_COLOR, points: bench, dash: "4 3" }] : []),
        ]}
        vmarker={ahead ? { x: ahead } : undefined}
        height={win === "24m" ? 90 : 150}
        yFmt={(v) => `${v.toFixed(0)}%`}
        bands={usrecBands(m.usrec_series ?? [])}
        hlines={RULES.map(({ y }) => ({ y }))}
        showLast={false}
        caption={revised ? "Model recession probability history with NBER recessions shaded" : "Model recession odds history with NBER recessions shaded"}
      />
      {/* fix/freshness 3b: the plotted tail is the headline, the same served
          float dated the same way (B7), so the third sentence says so instead
          of calling them different numbers. The lag sentence sits behind Details. */}
      <Caption mono copyMax={3}>
        {revised ? (
          <>
            The model&apos;s probability of recession in each month, monthly since {plotted[0] ? fmtMonYr(plotted[0].date) : DASH}
            {ahead ? "; months right of the dotted rule are still ahead" : ""}. Shaded bands are actual <Jargon term="NBER">NBER</Jargon> recessions, dashed
            rules the {edges[0]}/{edges[1]} band edges{bench && m.benchmark ? `, the grey dashed line the ${m.benchmark.name}` : ""}.
          </>
        ) : (
          <>
            The model&apos;s recession odds for each month, scored from inputs three months old, monthly since {plotted[0] ? fmtMonYr(plotted[0].date) : DASH}. Shaded bands are actual{" "}
            <Jargon term="NBER">NBER</Jargon> recessions, dashed rules the {edges[0]}/{edges[1]} band edges.
          </>
        )}
        {tailIsHeadline && tail ? (
          <>
            {" "}The line ends at the headline,{" "}
            <Metric id="recession-prob" value={m.recession_prob}>
              {fmtProb(prob, "percent", 1)}
            </Metric>
            , the score for {fmtMonYr(tail.date)}.
          </>
        ) : null}
      </Caption>
      <Disclosure variant="quiet" title="Details" style={{ marginTop: 2 }}>
        <Caption mono style={{ marginTop: 0 }}>
          {revised && servedFeature(m, "ebp") == null
            ? "Each input is read at its own lag; fitted and scored on the same history (in-sample), so the line is a fit, not a record of past forecasts."
            : revised
            ? "Each input is read at its own lag; fitted and scored on the same history (in-sample), so the line is a fit, not a record of past forecasts. The Fed Board revises the excess bond premium's history each month, so past points can shift a little."
            : "Inputs lagged three months; fitted and scored on the same history (in-sample), so the line is a fit, not a record of past forecasts."}
        </Caption>
      </Disclosure>
    </div>
  );
}

/**
 * Methodology — the reference page behind the persistent header link (locked
 * IA: not a tab). Regime definitions, live signal thresholds, the closed
 * status vocabularies and meaning ramps, model notes, and data provenance.
 * Signal thresholds render from /api/signals/latest so this page can never
 * drift from the server truth it documents.
 *
 * 2026-09-05 (executive pass): reads as model documentation, not a wall of
 * definitions. A "how to read this product" path opens, a contents rail
 * (sticky at desk width) names the sections, each section says whether it
 * documents statistical output or reference content, sources are cited with
 * links, every section links back to the module it explains, and the page
 * closes with what the model can and cannot claim.
 *
 * 2026-09-15 (redesign Phase 10, checklist 10 C #7): a UI-face h1
 * "Methodology" (matching document.title) opens the page above the contents
 * nav in both layouts, so the route has one h1 like every tab; every
 * SectionHeader keeps its level. The regime swatches read the --r-* tokens.
 *
 * Iteration 1 (Y2, Y3, G1, G2): each Contents entry is a card (`.mrr-meth-toc`
 * in app.css: border, hover and focus states, pointer), same links, same
 * order; "How to read this product" spans its row like every section below
 * it, the prose and the reading order side by side where the row is wide
 * enough; the section headers wrap their meta under the title instead of
 * running into it (1024 px); the Models and Ramps cards flow in two balanced
 * columns (`.mrr-meth-cols`), each card sized to its own content, where a
 * two-by-two grid stretched a short card to its row partner's height.
 */

import { Link } from "react-router-dom";
import { Card, SectionHeader, Tag } from "../../components";
import { useRecessionProbability, useSignalsLatest } from "../../api/queries";
import type { RecessionMetrics } from "../../api/types";
import { fmtMonYr } from "../../lib/format";
import { useBreakpoint } from "../../lib/useBreakpoint";
import Disclosure from "../shared/Disclosure";
import ScrollTable from "../shared/ScrollTable";
import { Caption, StateNote, eyebrowStyle, mono, useHashScroll } from "../shared/screen-ui";
import { SIGNAL_INPUT_IDS, referenceLabel } from "../shared/fresh-state";
import { Stamp } from "../shared/Stamp";
import { CBOE_CREDIT, FRED_API_NOTICE, FRED_API_TERMS_STATEMENT, FRED_API_TERMS_URL, FRED_SOURCE_CREDITS, ICE_CREDIT } from "../shared/DataNotice";
import { useFreshReport } from "../shared/useFreshReport";
import { bandEdges, featureLagWords, servedFeatures } from "../recession/recession-copy";

/** A1: the methodology's figures are fixed model rules and thresholds, not
 * data; their stamp says so ("Model rules · Reference"). */
/** The stamp sits on its own line under a section header (outside the
 * header's meta, whose text the label-parity baseline keys on). */
const STAMP_UNDER_HEAD = { marginTop: -8, marginBottom: 10 } as const;
const RULES_LABEL = referenceLabel("Fixed model rules and thresholds from the model configuration; reference content with no publication cadence.");

export const REGIME_DEFS: { name: string; color: string; def: string }[] = [
  { name: "Goldilocks", color: "var(--r-goldilocks)", def: "Industrial production rising while the CPI level falls over the last three monthly readings: the equity-friendly quadrant." },
  { name: "Overheating", color: "var(--r-overheating)", def: "Industrial production and the CPI level both rising over the last three monthly readings: real assets lead, duration suffers." },
  { name: "Stagflation", color: "var(--r-stagflation)", def: "The CPI level rising while industrial production falls: the hardest tape; cash and commodities defend." },
  { name: "Recession Risk", color: "var(--r-recession)", def: "Industrial production and the CPI level both falling over the last three monthly readings: quality bonds and defensives lead." },
];

const SIGNAL_NAMES: Record<string, string> = {
  yield_curve_inversion: "Curve inversion",
  unemployment_spike: "Unemployment spike",
  cpi_hot: "Inflation pressure",
  cpi_cold: "Disinflation",
  vix_spike: "VIX spike",
};

const SIGNAL_UNITS: Record<string, string> = {
  yield_curve_inversion: "%",
  unemployment_spike: "pp",
  cpi_hot: "% YoY",
  cpi_cold: "% YoY",
  vix_spike: "",
};

const CONTENTS: { id: string; label: string; kind: "read" | "data" | "model" | "reference" | "limits" }[] = [
  { id: "how-to-read", label: "How to read this product", kind: "read" },
  { id: "regimes", label: "The four regimes", kind: "model" },
  { id: "signals", label: "Monitored signals", kind: "model" },
  { id: "models", label: "Models and scenarios", kind: "model" },
  { id: "backtests", label: "Backtests and evidence", kind: "model" },
  { id: "ramps", label: "Meaning ramps and vocabularies", kind: "reference" },
  { id: "data", label: "Data and sources", kind: "data" },
  { id: "standard", label: "What is standard and what is built here", kind: "reference" },
  { id: "limits", label: "What the model can and cannot claim", kind: "limits" },
];

const KIND_WORD: Record<string, string> = {
  read: "Orientation",
  data: "Data",
  model: "Statistical output",
  reference: "Reference",
  limits: "Limits",
};

function ProvenanceTag({ kind }: { kind: "statistical" | "reference" | "data" }) {
  return (
    <Tag tone={kind === "statistical" ? "accent" : kind === "data" ? "neutral" : "warn"} size="sm">
      {kind === "statistical" ? "Statistical output" : kind === "data" ? "Data source" : "Reference content"}
    </Tag>
  );
}

function LegendRow({ swatch, label, detail, labelW = 96 }: { swatch: string; label: string; detail: string; labelW?: number }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: `14px ${labelW}px minmax(0,1fr)`, gap: 10, alignItems: "baseline" }}>
      <span style={{ width: 10, height: 10, borderRadius: "var(--r-xs)", background: swatch, display: "inline-block", alignSelf: "center" }} />
      <span style={{ ...mono, fontSize: "var(--fs-meta)", color: "var(--text-2)" }}>{label}</span>
      <span style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-caption)", color: "var(--text-muted)", lineHeight: 1.5 }}>{detail}</span>
    </div>
  );
}

/** The freshness legend's label column: its words are stamps ("Close · Sep
 * 18", "Snapshot · as of"), wider than the ramps' thresholds. */
const FRESH_LABEL_W = 124;

/* The meta wraps under the title when the two do not fit one line (G1 at
   1024 px, where the rail leaves the sections a 536px column). */
const headWrap: React.CSSProperties = { flexWrap: "wrap", rowGap: 4 };

const prose: React.CSSProperties = {
  fontFamily: "var(--font-ui)",
  fontSize: "var(--fs-body)",
  lineHeight: "var(--lh-body)",
  color: "var(--text-2)",
  margin: 0,
  maxWidth: "var(--maxw-prose)",
  textWrap: "pretty",
};

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const NUMBER_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];

/** "2003-04" → "April 2003". */
function monthLongYear(ym: string): string {
  const [y, m] = ym.split("-").map(Number);
  return y && m ? `${MONTH_NAMES[m - 1]} ${y}` : ym;
}

/** One recession as its years: "2008–09", or "2020" within one year. */
function episodeYears(e: { start: string; end: string }): string {
  const a = e.start.slice(0, 4);
  const b = e.end.slice(0, 4);
  return a === b ? a : `${a}–${b.slice(2)}`;
}

/** fix/freshness 4: the recession model's training sample in words, from the served metadata (the numbers move as
 * data arrive, so none is typed here): "Trained on April 2003 to September 2026 (n = 281 months), with 20 recession
 * months across two recessions (2008–09, 2020)." */
export function trainingWords(m: RecessionMetrics | undefined): string {
  const w = m?.training_window;
  // Verifier F5: the five-input sentence describes the older model only; the revised one says nothing without metadata.
  if (!w || !m?.training_n) return m?.model?.features?.length ? "" : "Trained on the months where all five inputs exist (from April 2003, when the breakevens begin).";
  const eps = m.training_recessions ?? [];
  const count = eps.length < NUMBER_WORDS.length ? NUMBER_WORDS[eps.length] : String(eps.length);
  const recs = m.training_recession_months != null ? `, with ${m.training_recession_months} recession months across ${count} recession${eps.length === 1 ? "" : "s"}${eps.length ? ` (${eps.map(episodeYears).join(", ")})` : ""}` : "";
  return `Trained on ${monthLongYear(w.start)} to ${monthLongYear(w.end)} (n = ${m.training_n} months)${recs}.`;
}

/** Codex R-13: how many recessions the model's sample holds, from the served episodes; without the metadata only
 * the claim that needs none. */
export function recessionSampleWords(m: RecessionMetrics | undefined): string {
  const eps = m?.training_recessions;
  const heldout = m?.model?.heldout;
  if (!eps || !m?.training_n) return heldout ? "The recession model's sample of recessions is small." : "The recession model has no out-of-sample test.";
  const count = eps.length < NUMBER_WORDS.length ? NUMBER_WORDS[eps.length] : String(eps.length);
  // The revised model serves its held-out record (one recession hidden at a time): say so instead of "no test".
  if (heldout) return `The recession model has ${count} recession${eps.length === 1 ? "" : "s"} in its sample; its retrospective cross-validation hides one at a time on today's stored data (not a real-time track record), so one unlike them can still be missed.`;
  return `The recession model has ${count} recession${eps.length === 1 ? "" : "s"} in its sample and no out-of-sample test.`;
}

/** The revised model's card text from the served description (inputs, lags, sources, weighting, sample), or null
 * on an API that predates it. */
export function revisedRecessionWords(m: RecessionMetrics | undefined): string | null {
  const f = servedFeatures(m);
  const info = m?.model;
  if (!f || !info) return null;
  const lags = featureLagWords(m as RecessionMetrics) ?? "";
  const sources = [...new Set(f.map((x) => x.source))].join("; ");
  const weighting = info.weighting === "none" ? "fitted unweighted, so its output is a probability" : "fitted on NBER recession months";
  const edges = bandEdges(m);
  const fallback = info.fallback ? ` ${info.fallback_reason ?? "The all-FRED version of the model is serving."}` : "";
  // Codex S-08: "for the same month" only when the served months agree.
  const b = m?.benchmark;
  const sameMonth = b?.target_month != null && m?.probability_month != null && b.target_month.slice(0, 7) === m.probability_month.slice(0, 7);
  const bench = b ? ` The ${b.name} is shown beside it${sameMonth ? " for the same month" : b.target_month ? ` for ${fmtMonYr(b.target_month.slice(0, 7))}` : ""}.` : "";
  return `A logistic regression on NBER recession months: the probability that the US is in recession in a month, from ${lags}, ${weighting} (sources: ${sources}). Bands: Low under ${edges[0]}%, Elevated ${edges[0]} to ${edges[1]}%, High ${edges[1]}% and above.${bench}${fallback}`;
}

/** Codex S-07: the recession-odds legend on the served band edges (10 / 40 for the revised model, 20 / 40 on an
 * older API, `bandEdges`). */
export function RecessionBandLegend({ edges }: { edges: readonly [number, number] }) {
  return (
    <>
      <LegendRow swatch="var(--pos)" label={`< ${edges[0]}%`} detail="Low Risk" />
      <LegendRow swatch="var(--warn-hot)" label={`${edges[0]}–${edges[1]}%`} detail="Elevated" />
      <LegendRow swatch="var(--neg)" label={`≥ ${edges[1]}%`} detail="High Risk: gauge arc, badge, and this legend share one palette" />
    </>
  );
}

function ModuleLink({ to, children }: { to: string; children: React.ReactNode }) {
  return (
    <Link to={to} style={{ ...mono, fontSize: "var(--fs-meta)", letterSpacing: "var(--ls-micro)", color: "var(--link)" }}>
      {children}
    </Link>
  );
}

export default function MethodologyScreen() {
  const signals = useSignalsLatest();
  const recession = useRecessionProbability();
  const recEdges = bandEdges(recession.data);
  const report = useFreshReport();
  const { isNarrow, bp, shellCompact } = useBreakpoint();
  const twoUp = isNarrow ? "minmax(0,1fr)" : "repeat(2,minmax(0,1fr))";
  const rail = bp === "wide";
  useHashScroll(signals.data);

  // Y3: every entry is a card link (`.mrr-meth-toc` in app.css carries the
  // surface, the hover and focus states and the pointer); a column of cards
  // on the rail, a wrapping row of them above the sections otherwise.
  const contents = (
    <nav aria-label="Methodology contents" className="mrr-meth-toc" data-rail={rail ? "true" : "false"} style={rail ? { position: "sticky", top: 16 } : undefined}>
      <div style={{ ...eyebrowStyle, marginBottom: 8 }}>Contents</div>
      <ol>
        {CONTENTS.map((c) => (
          <li key={c.id}>
            <a href={`#${c.id}`}>
              <span className="mrr-meth-toc-label">{c.label}</span>
              {rail ? (
                <span className="mrr-meth-toc-kind" style={{ ...mono, fontSize: "var(--fs-micro)", letterSpacing: "var(--ls-micro)", textTransform: "uppercase" }}>
                  {KIND_WORD[c.kind]}
                </span>
              ) : null}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: rail ? "220px minmax(0,1fr)" : "minmax(0,1fr)",
        gap: rail ? 32 : 16,
        alignItems: "start",
      }}
    >
      {/* The route's one h1, in the UI face at the display rung the tab heroes
          use (58px; 44px below 860 like .mrr-hero), spanning both grid
          columns so it sits above the contents rail and the sections alike. */}
      <h1
        style={{
          gridColumn: "1 / -1",
          margin: "6px 0 2px",
          fontFamily: "var(--font-ui)",
          fontWeight: 500,
          fontSize: shellCompact ? 44 : "var(--fs-display)",
          lineHeight: "var(--lh-display)",
          letterSpacing: "var(--ls-display)",
          color: "var(--text)",
        }}
      >
        Methodology
      </h1>
      {contents}

      <div style={{ display: "grid", gap: 20, minWidth: 0 }}>
        {/* ── How to read ─────────────────────────────────────────────── */}
        <section id="how-to-read">
          <SectionHeader style={headWrap} title="How to read this product" right="Orientation · the reading order every screen follows" />
          {/* Y2: the card spans its row like every section card below it; the
              paragraph keeps its 74ch measure and the reading order sits beside
              it where the row is wide enough (`.mrr-meth-read`, app.css), so
              the row is filled with the card's own content (review P3-9's
              measure is kept inside the card). */}
          <Card>
            <div className="mrr-meth-read">
              {/* The route's lede (G4, Iteration 1 step 5: Methodology has no
                  TabHero, so its opening paragraph carries the marker; three
                  sentences at most). */}
              <p style={prose} data-copy="lede">
                Every screen opens with a desk read: the conclusion, why it matters, what changed, what to watch, and what
                would invalidate the call, with the freshness of the evidence stated in words. Under it sit the five
                monitored signals and the supporting evidence; methodology, formulas and provenance are one click down.
                Read top to bottom: the first line is the claim, everything below is the audit trail.
              </p>
              <ol style={{ ...prose, paddingLeft: 20, margin: 0, display: "grid", gap: 4, alignContent: "start" }}>
                <li>
                  <b style={{ color: "var(--text)" }}>Regime</b>: which of four macro quadrants the classifier calls, with its odds. Header badge, Dashboard, Regime Lab.
                </li>
                <li>
                  <b style={{ color: "var(--text)" }}>Signals</b>: five thresholds watched monthly; Clear, Watch or Triggered. Dashboard.
                </li>
                <li>
                  <b style={{ color: "var(--text)" }}>Evidence</b>: credit spreads, the recession model, the curve, the tape. Credit, Recession, Markets.
                </li>
                <li>
                  <b style={{ color: "var(--text)" }}>Scenarios and history</b>: stress rules, analogues, backtests. Regime Lab, Tools.
                </li>
              </ol>
            </div>
            {/* Acceptance F3: the FRESHNESS_CONTRACT §5 words the screens print,
                two visible sentences (G4); the per-quote and derived dating
                rules sit behind Details on the same card. */}
            <Caption>
              Freshness words state what the server judged for each series, never an age worked out in the browser:
              Live; Delayed 7 min; Close · Sep 18 for a market close; Sep 17 for a daily FRED print, adding · 1 day
              behind when it is late; Aug 2026 print for a monthly one, and Released, awaiting refresh for a monthly print
              out at its scheduled release and not stored yet, until the full refresh's 06:00 UTC deadline; Final value
              for a discontinued series. A stale
              value is marked on the number itself with its date and lag (Sep 04 · 8 days behind), and Stated default,
              As of unknown and Snapshot · as of mark a stated default, a date that cannot be established and a saved
              snapshot.
            </Caption>
            <Disclosure variant="quiet" title="Details" style={{ marginTop: 2 }}>
              <Caption style={{ marginTop: 0 }}>
                A quote&apos;s stamp carries the date of its own tick or stored bar, while a feed&apos;s chip carries the
                feed&apos;s word. A figure built from two series, such as the LBO all-in rate, prints each input&apos;s
                word (Fed funds Aug 2026 print · HY Sep 17), because a single date would be the older input&apos;s month.
              </Caption>
            </Disclosure>
          </Card>
        </section>

        {/* ── Regimes ─────────────────────────────────────────────────── */}
        <section id="regimes">
          <SectionHeader
            style={headWrap}
            title="The four regimes"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="statistical" />
                <span>a sign rule on two slopes, with softmax odds</span>
              </span>
            }
          />
          <div style={{ display: "grid", gridTemplateColumns: twoUp, gap: 12 }}>
            {REGIME_DEFS.map((r) => (
              <Card key={r.name}>
                <span style={{ ...mono, fontSize: "var(--fs-body-s)", fontWeight: 700, color: r.color }}>{r.name}</span>
                <div style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-body-s)", color: "var(--text-2)", lineHeight: 1.55, marginTop: 4 }}>
                  {r.def}
                </div>
              </Card>
            ))}
          </div>
          {/* G4 (Iteration 1 step 5): two visible caption sentences, the third
              behind Details; the module links sit on their own line. */}
          <Caption>
            Monthly: the least-squares slopes of the industrial-production (FRED INDPRO) and CPI (CPIAUCSL) index levels
            over the last three stored rows; their signs pick the quadrant. The odds are a softmax at temperature 0.7 over
            ±|z| scores, each slope z-scored against its full history, so they sum to 100%, the label leads, and nothing is fitted.
          </Caption>
          <Disclosure variant="quiet" title="Details" style={{ marginTop: 2 }}>
            <Caption style={{ marginTop: 0 }}>
              A regime scores +|z| on an axis whose sign it matches and −|z| on one it does not; the odds are a strength
              score, not a fitted probability. Conviction is a separate heuristic and is always labeled. Shares under 1%
              print as &lt;1%, never as a false 0%.
            </Caption>
          </Disclosure>
          <div style={{ marginTop: 2 }}>
            <ModuleLink to="/app/dashboard">Dashboard →</ModuleLink> <ModuleLink to="/app/regime-lab">Regime Lab →</ModuleLink>
          </div>
        </section>

        {/* ── Signals ─────────────────────────────────────────────────── */}
        <section id="signals" style={{ minWidth: 0 }}>
          <SectionHeader
            style={headWrap}
            title="Monitored signals"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="statistical" />
                <span>
                  {signals.data ? `live thresholds · monthly cadence · latest print ${fmtMonYr(signals.data.date)}` : "live thresholds · monthly cadence"}
                </span>
              </span>
            }
          />
          <Stamp block source="FRED" label={report.group(SIGNAL_INPUT_IDS, signals.data?.freshness)} style={STAMP_UNDER_HEAD} />
          <Card style={{ padding: 0 }}>
            <ScrollTable stickyFirst={false} label="Monitored signals">
              <div role="table" aria-label="Monitored signals" style={{ minWidth: 560 }}>
                <div role="row" style={{ display: "grid", gridTemplateColumns: "1.4fr 110px 110px 1fr", gap: 12, padding: "6px 12px", borderBottom: "1px solid var(--line-hair)" }}>
                  {["Signal", "Trigger", "Latest", "Status rule"].map((h, i) => (
                    <span key={h} role="columnheader" style={{ ...mono, fontSize: "var(--fs-micro)", textTransform: "uppercase", letterSpacing: "var(--ls-wide)", color: "var(--text-muted)", textAlign: i === 1 || i === 2 ? "right" : "left" }}>
                      {h}
                    </span>
                  ))}
                </div>
                {signals.data
                  ? signals.data.signals.map((s, i) => (
                      <div key={s.signal_name} role="row" style={{ display: "grid", gridTemplateColumns: "1.4fr 110px 110px 1fr", gap: 12, padding: "8px 12px", background: i % 2 === 1 ? "rgba(255,255,255,.012)" : "transparent", alignItems: "baseline" }}>
                        <span role="cell" style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-body-s)", color: "var(--text-2)" }}>
                          {SIGNAL_NAMES[s.signal_name] ?? s.signal_name.replace(/_/g, " ")}
                        </span>
                        <span role="cell" style={{ ...mono, fontSize: "var(--fs-body-s)", textAlign: "right" }}>
                          {s.direction == null || s.threshold == null
                            ? "—"
                            : `${s.direction === "below" ? "<" : ">"} ${s.threshold}${SIGNAL_UNITS[s.signal_name] ?? ""}`}
                        </span>
                        <span role="cell" style={{ ...mono, fontSize: "var(--fs-body-s)", textAlign: "right", color: "var(--text-muted)" }}>
                          {s.value.toFixed(2)}
                          {SIGNAL_UNITS[s.signal_name] ?? ""}
                        </span>
                        <span role="cell" style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-caption)", color: "var(--text-muted)" }}>
                          {s.status ?? "—"}
                          {s.distance_pct != null ? ` · ${Math.round(s.distance_pct)}% of trigger` : ""}
                        </span>
                      </div>
                    ))
                  : null}
              </div>
            </ScrollTable>
            {signals.data ? null : (
              <div style={{ padding: 12 }}>
                <StateNote loading={signals.isLoading} error={signals.isError} />
              </div>
            )}
            {signals.data && signals.data.signals.length === 0 ? (
              <div style={{ padding: 12 }}>
                <StateNote />
              </div>
            ) : null}
          </Card>
          {/* G4 (Iteration 1 step 5): two visible caption sentences, the third
              behind Details; the module link sits on its own line. */}
          <Caption>
            Trigger values and status arrive live from the API (the same payload the signal cards read); display names
            and units are presentation copy. One status rule for all five: the stored trigger flag owns Triggered;
            Watch starts at 50% threshold proximity; Clear is everything below.
          </Caption>
          <Disclosure variant="quiet" title="Details" style={{ marginTop: 2 }}>
            <Caption style={{ marginTop: 0 }}>
              The weekly derived series on Markets and the live tape carry their own levels for the same metric, by cadence, not by error.
            </Caption>
          </Disclosure>
          <div style={{ marginTop: 2 }}>
            <ModuleLink to="/app/dashboard#signals">Signals on the Dashboard →</ModuleLink>
          </div>
        </section>

        {/* ── Models ──────────────────────────────────────────────────── */}
        <section id="models">
          <SectionHeader
            style={headWrap}
            title="Models and scenarios"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="statistical" />
                <span>what is computed, and from what</span>
              </span>
            }
          />
          <Stamp block source="Model rules" label={RULES_LABEL} style={STAMP_UNDER_HEAD} />
          <div className="mrr-meth-cols">
            <Card>
              <div style={eyebrowStyle}>Recession model</div>
              {revisedRecessionWords(recession.data) ? (
                <p style={{ ...prose, fontSize: "var(--fs-body-s)", marginTop: 6 }}>
                  {revisedRecessionWords(recession.data)} {trainingWords(recession.data)} It is fitted and scored on the same history
                  (in-sample) and refit for every data generation; there is no saved artifact. Its probability is the model&apos;s own,
                  distinct from the classifier&apos;s Recession Risk odds. <ModuleLink to="/app/recession">Recession →</ModuleLink>
                </p>
              ) : (
              <p style={{ ...prose, fontSize: "var(--fs-body-s)", marginTop: 6 }}>
                A class-balanced logistic regression trained on NBER recession months: recession odds for this month,
                scored from inputs three months old. Inputs: the 2s10s curve, unemployment, the high-yield spread,
                industrial-production growth and the 10Y − 5Y breakeven spread (T10YIE − T5YIE), standing in for the
                Philadelphia Fed&apos;s leading index for the US (USSLIND), discontinued after February 2020.{" "}
                {trainingWords(recession.data)} It is fitted and scored on the same history (in-sample), class-balanced, so
                its scores are not calibrated probabilities, and it is refit for every data generation; there is no saved
                artifact. Its score is the model&apos;s own, distinct from the classifier&apos;s Recession Risk odds.{" "}
                <ModuleLink to="/app/recession">Recession →</ModuleLink>
              </p>
              )}
            </Card>
            <Card>
              <div style={eyebrowStyle}>Credit states and transitions</div>
              <p style={{ ...prose, fontSize: "var(--fs-body-s)", marginTop: 6 }}>
                ICE BofA option-adjusted spread indices (FRED BAMLH0A0HYM2, BAMLC0A0CM, and the BB / B / CCC ladders)
                classified into Normal, Strained (IG above 150 bps; stored as Tight), Stressed and Crisis by fixed bps rules; percentiles since 1996; 3- and
                6-month transition matrices counted from monthly states. CCC vs the distress line is CCC OAS as a
                percent of 1,000 bps; above 100% means past the line, not a share of issuers.{" "}
                <ModuleLink to="/app/credit">Credit →</ModuleLink>
              </p>
            </Card>
            <Card>
              <div style={eyebrowStyle}>Scenario builder</div>
              <p style={{ ...prose, fontSize: "var(--fs-body-s)", marginTop: 6 }}>
                Five presets and custom shocks (HY spread, 10Y yield, VIX, S&amp;P 500) shift the stored regime odds
                through a transparent stress rule and renormalize. It sketches direction and rough size; it is not a
                rerun of the classifier and carries no forecast claim.{" "}
                <ModuleLink to="/app/regime-lab#scenarios">Scenarios →</ModuleLink>
              </p>
            </Card>
            <Card>
              <div style={eyebrowStyle}>Allocation and LBO engines</div>
              <p style={{ ...prose, fontSize: "var(--fs-body-s)", marginTop: 6 }}>
                Allocation: ~24 years of monthly returns for ten asset classes, three of them index-spliced before ETF
                inception (SPY from the S&amp;P 500, IWM from the Russell 2000, GLD from gold futures), cut by stored regime months; seven optimizers (long-only, 40% cap) run only when the current regime
                has 24 contiguous months of covariance history. LBO: server-side deal math. Cash for debt service is 60% of
                EBITDA; it pays interest first, scheduled amortization is a floor and the remainder sweeps to debt,
                so a higher rate lowers the IRR. IRR by bisection on NPV; the financing rate defaults to Fed Funds
                plus the HY spread.{" "}
                <ModuleLink to="/app/tools#allocation">Allocation →</ModuleLink>{" "}
                <ModuleLink to="/app/tools#lbo">LBO →</ModuleLink>
              </p>
            </Card>
          </div>
        </section>

        {/* ── Backtests ───────────────────────────────────────────────── */}
        <section id="backtests">
          <SectionHeader
            style={headWrap}
            title="Backtests and evidence"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="statistical" />
                <span>stored empirical analysis</span>
              </span>
            }
          />
          <Stamp block source="Model rules" label={RULES_LABEL} style={STAMP_UNDER_HEAD} />
          <Card>
            <p style={prose}>
              Backtests measure SPY total returns over trading-day horizons (1M = 21 days … 12M = 252 days) after
              each regime began or each signal fired, from the stored monthly classifier history. Total return reads
              split- and dividend-adjusted closes, so each dividend is reinvested in SPY on its ex-dividend date
              (no taxes or trading costs). They are not price returns, which leave dividends out. The backtests table says
              which basis its stored numbers carry. Fragile cells (four
              or fewer samples, or a perfect 100% / 0% hit rate) are flagged in the table; a 50% hit rate is a coin
              flip. Factor returns by regime use long/short ETF proxies for Value, Momentum, Quality, Size and Low
              Volatility, labeled as proxies. Historical analogues score regime match (40), HY-spread percentile
              proximity (25), recession-odds proximity (20) and VIX proximity (15) against seven studied periods: a
              study aid, not a prediction.{" "}
              <ModuleLink to="/app/regime-lab#backtests">Backtests →</ModuleLink>{" "}
              <ModuleLink to="/app/regime-lab#analogues">Analogues →</ModuleLink>
            </p>
          </Card>
        </section>

        {/* ── Ramps ───────────────────────────────────────────────────── */}
        <section id="ramps">
          <SectionHeader
            style={headWrap}
            title="Meaning ramps and vocabularies"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="reference" />
                <span>closed sets · the app never invents synonyms</span>
              </span>
            }
          />
          <Stamp block source="Model rules" label={RULES_LABEL} style={STAMP_UNDER_HEAD} />
          <div className="mrr-meth-cols">
            <Card>
              <div style={eyebrowStyle}>Threshold-proximity gauge</div>
              <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                <LegendRow swatch="var(--pos)" label="< 50%" detail="Clear: comfortable distance from the trigger" />
                <LegendRow swatch="var(--amber)" label="50–75%" detail="Watch: inside striking distance" />
                <LegendRow swatch="var(--warn-hot)" label="75–95%" detail="approaching the trigger" />
                <LegendRow swatch="var(--neg)" label="≥ 95%" detail="at or past it: Triggered comes from the stored flag" />
              </div>
            </Card>
            <Card>
              <div style={eyebrowStyle}>Recession-odds bands</div>
              <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                <RecessionBandLegend edges={recEdges} />
              </div>
            </Card>
            <Card>
              <div style={eyebrowStyle}>Freshness states</div>
              <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                {/* Acceptance F3: the §5 words (fresh-state.ts), each in its tone's ink. */}
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--mint, var(--pos))" label="Live" detail="streaming now, in the NYSE session" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--amber)" label="Delayed 7 min" detail="a quote or stored bar that many minutes old" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-2)" label="Close · Sep 18" detail="the newest stored market close due, as the data provider reported it" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-2)" label="Sep 17" detail="a daily FRED print, with · 1 day behind in muted ink when it is late" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-2)" label="Aug 2026 print" detail="the newest monthly print due" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-2)" label="Released, awaiting refresh" detail="a monthly print out at its scheduled release, not stored yet; stale from 06:00 UTC the next day" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-2)" label="Final value" detail="a series the source no longer publishes, never marked stale" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--warn-hot)" label="Sep 04 · 8 days behind" detail="stale: behind the newest publication due, marked on the number itself" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-muted)" label="Stated default" detail="a stated default, not data" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-muted)" label="As of unknown" detail="the as-of cannot be established; never shown as healthy" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-muted)" label="Snapshot · as of" detail="a saved snapshot, until the live report replaces it" />
                <LegendRow labelW={FRESH_LABEL_W} swatch="var(--text-muted)" label="Reference" detail="static content without a cadence" />
              </div>
            </Card>
            <Card>
              <div style={eyebrowStyle}>Status vocabularies</div>
              <div style={{ display: "grid", gap: 6, marginTop: 8, fontFamily: "var(--font-ui)", fontSize: "var(--fs-caption)", color: "var(--text-muted)", lineHeight: 1.6 }}>
                <span>
                  Signals: <Tag tone="pos" size="sm">Clear</Tag> <Tag tone="warn" size="sm">Watch</Tag>{" "}
                  <Tag tone="neg" size="sm">Triggered</Tag>
                </span>
                <span>Alerts: Informational · Watch · Risk. Market read: Risk-On · Risk-Off · Mixed. Model vs market: Aligned · Diverges.</span>
                <span>Credit states: Normal · Strained · Stressed · Crisis (HY / IG bps ladders on the Credit tab).</span>
                <span>News significance 1–5: ≥ 4.5 critical · ≥ 3.5 high impact · ≥ 2.5 notable · below routine.</span>
              </div>
            </Card>
          </div>
        </section>

        {/* ── Data ────────────────────────────────────────────────────── */}
        <section id="data">
          <SectionHeader
            style={headWrap}
            title="Data and sources"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="data" />
                <span>every feed, its cadence, its citation</span>
              </span>
            }
          />
          <Card>
            <dl style={{ margin: 0, display: "grid", gridTemplateColumns: isNarrow ? "minmax(0,1fr)" : "180px minmax(0,1fr)", gap: "8px 16px" }}>
              {(
                [
                  ["FRED", "https://fred.stlouisfed.org", "Macro series (INDPRO, CPI, unemployment), daily Treasury yields (DGS2, DGS10), ICE BofA OAS indices, breakevens (T5YIE, T10YIE). Refreshed mornings ET; monthly and daily cadences."],
                  ["yfinance", "https://github.com/ranaroussi/yfinance", "The refresh pipeline only: daily candles for the stored ETF universe (all of them from May 27, 2026, plus SPY's history before Feb 27, 2024 and its Mar 12, 2026 bar), 5-minute bars for SPY and QQQ, and the allocation price histories where EODHD does not carry the instrument. The site itself never calls it."],
                  ["Polygon.io", null, "Stored daily candles for the 23-ETF universe dated Feb 27, 2024 to May 26, 2026 (from Feb 18, 2026 for 14 of them; SPY's Mar 12, 2026 bar is yfinance), written by the earlier pipeline and kept as stored. Nothing fetches from it now."],
                  ["EODHD", "https://eodhd.com", "Live tape quotes over WebSocket: crypto and FX around the clock, US equities in session, 15-minute delayed REST fills off-hours. Also every on-demand lookup: search, quotes, candles, splits and dividends, and end-of-day options. The token stays server-side."],
                  ["Finnhub · NewsAPI · RSS", "https://finnhub.io", "Headlines ingested hourly, deduplicated and scored on five dimensions; the top items each cycle receive a Claude regime interpretation and Perplexity-cited research. Finnhub also publishes the single-name fundamentals, which the EODHD plan here does not include."],
                  ["NBER", "https://www.nber.org/research/business-cycle-dating", "Official US recession dates: the recession model's training target and the shaded bands on history charts."],
                  ["Hand-maintained calendar", null, "FOMC, CPI, jobs and GDP dates through December 2026, kept by hand in a CSV; labeled as such wherever it renders."],
                ] as const
              ).map(([name, url, detail]) => (
                <div key={name} style={{ display: "contents" }}>
                  <dt style={{ ...mono, fontSize: "var(--fs-body-s)", color: "var(--text)", fontWeight: 600 }}>
                    {url ? (
                      <a href={url} target="_blank" rel="noreferrer" style={{ color: "var(--text)" }}>
                        {name} ↗
                      </a>
                    ) : (
                      name
                    )}
                  </dt>
                  <dd style={{ margin: 0, fontFamily: "var(--font-ui)", fontSize: "var(--fs-caption)", color: "var(--text-2)", lineHeight: 1.55, maxWidth: "var(--maxw-prose)" }}>
                    {detail}
                  </dd>
                </div>
              ))}
            </dl>
            <Caption>
              Every surface states its own as-of date and falls back to latest-available data with its date instead of
              an empty screen. Regimes and signals are monthly; market bars daily; intraday 5-minute for SPY and QQQ;
              news hourly with a rolling window.
            </Caption>
          </Card>
          <Card style={{ marginTop: 12 }}>
            <div id="notices" style={eyebrowStyle}>
              Notices and credits
            </div>
            <p style={{ ...prose, marginTop: 8 }}>
              {FRED_API_NOTICE} {FRED_API_TERMS_STATEMENT}{" "}
              <a href={FRED_API_TERMS_URL} target="_blank" rel="noreferrer" style={{ color: "var(--link)" }}>
                FRED® API Terms of Use ↗
              </a>
            </p>
            <p style={{ ...prose, marginTop: 10 }}>
              FRED series are retrieved from FRED®, Federal Reserve Bank of St. Louis. Each is credited to its original
              publisher:
            </p>
            <ul style={{ ...prose, marginTop: 6, paddingLeft: 18 }}>
              {FRED_SOURCE_CREDITS.map(([publisher, what]) => (
                <li key={publisher}>
                  <b style={{ color: "var(--text)", fontWeight: 600 }}>Source: {publisher} via FRED®</b>: {what}.
                </li>
              ))}
            </ul>
            <p style={{ ...prose, marginTop: 10 }}>
              {ICE_CREDIT} Reproduction of this data in any form is prohibited except with the prior written permission
              of ICE Data Indices. ICE® is a registered trademark of ICE Data or its affiliates and BofA® is a registered
              trademark of Bank of America Corporation.
            </p>
            <p style={{ ...prose, marginTop: 10 }}>{CBOE_CREDIT}</p>
            <Caption>
              A credit names where data comes from; it does not grant anyone a right to reuse it. Third-party series
              remain subject to their owners&apos; terms.
            </Caption>
          </Card>
        </section>

        {/* ── Standard vs built here (fix/freshness 4) ───────────────────── */}
        <section id="standard">
          <SectionHeader
            style={headWrap}
            title="What is standard and what is built here"
            right={
              <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 8, alignItems: "baseline" }}>
                <ProvenanceTag kind="reference" />
                <span>where each method comes from</span>
              </span>
            }
          />
          <Card>
            <p style={prose}>
              <b style={{ color: "var(--text)" }}>Standard methods.</b> The growth × inflation quadrant is a common frame
              for the macro cycle. A logistic regression on NBER recession dates is a standard recession model. The hedge
              ratios are ordinary least-squares betas, the event study&apos;s intervals come from a block bootstrap, and RSI
              (Wilder, 14 sessions) and MACD (12, 26, 9) follow their usual definitions.
            </p>
            <p style={{ ...prose, marginTop: 10 }}>
              <b style={{ color: "var(--text)" }}>Built here.</b> The regime rule and its odds (the sign rule on
              three-row slopes, the ±|z| softmax at temperature 0.7 and the conviction heuristic); the breakeven-spread
              stand-in for the discontinued leading index; the known-at timing rules that tag each event with the label
              known at the time; the verdict thresholds (Reliable, Suggestive, No edge, Too few); and the data and
              freshness architecture: the stored database shipped as a release asset behind a validation gate, results
              rebuilt per data generation, and per-series freshness words.
            </p>
          </Card>
        </section>

        {/* ── Limits ──────────────────────────────────────────────────── */}
        <section id="limits">
          <SectionHeader style={headWrap} title="What the model can and cannot claim" right="Limits · read before acting on any number" />
          <Card accentBar>
            <p style={prose}>
              <b style={{ color: "var(--text)" }}>It can claim</b> that, on the stored monthly data, the economy sits in
              one of four quadrants with stated odds; that five monitored series stand at a stated distance from fixed
              thresholds; that a logistic model trained on NBER dates scores stated recession odds for a stated month from
              stated inputs;
              that credit spreads sit at a stated percentile of their own history; and that, historically, SPY behaved
              in a stated way after similar readings, with sample sizes shown.
            </p>
            <p style={{ ...prose, marginTop: 10 }}>
              <b style={{ color: "var(--text)" }}>It cannot claim</b> a forecast of returns, the timing of a regime
              change, or causation. Playbooks, analogues and scenario rules are reference content and stress
              sketches, not measured outcomes. Small-sample backtests are anecdotes. Monthly inputs mean the regime
              read can lag the tape by weeks, and the freshness line says exactly how many. The inflation axis tracks
              whether the CPI level rose, not whether inflation accelerated. {recessionSampleWords(recession.data)} Every number here is a
              claim with its date attached; the desk reads state conclusions, and the audit trail underneath is how a
              reader checks them.
            </p>
            <Caption>
              Automated briefing from Macro Regime Radar. Not investment advice.
            </Caption>
          </Card>
        </section>
      </div>
    </div>
  );
}

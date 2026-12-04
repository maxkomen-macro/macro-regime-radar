/**
 * Model transparency, `<section id="transparency">` (redesign Phase 7,
 * checklist 07 B.6): the feature coefficients as DivergingBars (negative
 * mint to the left of the centre tick, positive red to the right, the
 * strongest filling its half), the macro-vs-markets divergence tile (X11,
 * moved here from the old #model row) and the model card. No "Last refit"
 * row (F4: the model trains in-process on every cold call and stores no
 * refit stamp; the inputs' newest data prints as "Latest data").
 *
 * Every coefficient, the divergence score and its label, and the training
 * metadata are served fields; the only arithmetic is the marker position on
 * the ±100 track (`50 + score / 2` percent, the server's sign: positive is
 * "Markets ahead of macro", so it sits to the right, G8).
 */

import { Link } from "react-router-dom";
import { Card, DivergingBar, SectionHeader } from "../../components";
import type { RecessionMetrics } from "../../api/types";
import { fmtSigned } from "../../lib/format";
import { useBreakpoint } from "../../lib/useBreakpoint";
import Disclosure from "../shared/Disclosure";
import Jargon from "../shared/Jargon";
import { Caption, MISSING, StateNote, capStyle, eyebrowStyle, mono } from "../shared/screen-ui";
import { useFreshReport } from "../shared/useFreshReport";
import { BREAKEVEN_LABEL, featureCurrent, featureLabel, inputsThrough, monthOf, monthsWord, servedFeature, servedFeatures } from "./recession-copy";
import { SRC, Stamp } from "../shared/Stamp";
import { recessionVintage, vintageOf } from "../shared/recession-vintage";
import type { RecessionPanelProps } from "./panel-props";

/** The null-value glyph the tile prints (U+2014), never an em-dash aside. */
const DASH = "—";

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

function CoefficientsTile({ m }: { m: RecessionMetrics }): JSX.Element {
  const { isMobile } = useBreakpoint();
  // Sorted by magnitude (RecessionScreen.tsx:144-146 before Phase 7), kept.
  const coefs = Object.entries(m.feature_coefficients).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  // The strongest bar fills its half; an empty or all-zero fit falls back to 1.
  const maxAbs = coefs.reduce((acc, [, c]) => Math.max(acc, Math.abs(c)), 0) || 1;
  return (
    <Card variant="tile" padding="14px 18px 10px" style={{ minWidth: 0 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 12, flexWrap: "wrap" }}>
        <div style={eyebrowStyle}>Feature coefficients · log-odds per σ</div>
        <span style={{ ...capStyle, marginTop: 0 }}>
          <span style={{ color: "var(--mint)" }}>lowers odds</span> · <span style={{ color: "var(--neg)" }}>raises odds</span>
        </span>
      </div>
      <div style={{ display: "grid", gap: 8, marginTop: 10 }}>
        {coefs.map(([name, coef]) => (
          <div
            key={name}
            data-coefficient={name}
            style={{
              display: "grid",
              // Phone keeps all four columns (label, bar, coefficient, current
              // reading) on tracks narrow enough for the ~326px card interior
              // at 375 (RecessionScreen.tsx:611-613 before Phase 7).
              gridTemplateColumns: isMobile ? "minmax(104px,150px) minmax(40px,1fr) 50px 70px" : "160px minmax(0,1fr) 60px 90px",
              gap: 10,
              alignItems: "center",
            }}
          >
            <span style={{ fontFamily: "var(--font-ui)", fontSize: 13, color: "var(--text-2)" }}>{featureLabel(name, m)}</span>
            <DivergingBar value={coef} max={maxAbs} />
            <span style={{ ...mono, fontSize: "var(--fs-body-s)", fontWeight: 600, textAlign: "right", color: coef < 0 ? "var(--mint)" : "var(--neg)" }}>
              {fmtSigned(coef, 2)}
            </span>
            <span style={{ ...mono, fontSize: "var(--fs-meta)", color: "var(--text-3)", textAlign: "right" }}>{featureCurrent(name, m)}</span>
          </div>
        ))}
      </div>
      {/* RecessionScreen.tsx:642-655 before Phase 7, verbatim except the colour
          words, which follow the DivergingBar tokens (G14). */}
      {/* G4: two sentences visible, the third behind Details on the same tile. */}
      {coefs.length > 0 && (
        <>
          <Caption>
            A one-σ rise in {featureLabel(coefs[0][0], m)} {coefs[0][1] >= 0 ? "adds" : "subtracts"}{" "}
            {Math.abs(coefs[0][1]).toFixed(2)} {coefs[0][1] >= 0 ? "to" : "from"} the{" "}
            <Jargon term="log-odds">log-odds</Jargon> of recession: the model&apos;s strongest
            input. Red bars raise recession odds as they rise; mint bars lower them.
          </Caption>
          {/* The sign is a feature of a two-recession fit (2026-12-01 investigation); the
              sentence prints only while the served coefficient is negative. */}
          {(m.feature_coefficients.unemployment ?? 0) < 0 ? (
            <Disclosure variant="quiet" title="Details">
              <Caption style={{ marginTop: 0 }}>
                Unemployment&apos;s negative sign is a feature of this fit, not an economic finding:
                on its own it shows almost no correlation with recession months here, and 2009–14,
                when it stayed high after the recession had ended, accounts for much of its size.
                Read the five together, not one at a time.
              </Caption>
            </Disclosure>
          ) : null}
        </>
      )}
    </Card>
  );
}

function DivergenceTile({ m }: { m: RecessionMetrics }): JSX.Element {
  const { isMobile } = useBreakpoint();
  const score = m.divergence_score;
  const marker = score != null ? clamp(50 + score / 2, 0, 100) : null;
  const markerTitle = score != null ? `${fmtSigned(score, 0)} on ±100` : undefined;
  return (
    <Card
      variant="tile"
      padding="12px 18px"
      style={{ minWidth: 0, display: "grid", gridTemplateColumns: isMobile ? "minmax(0,1fr)" : "150px minmax(0,1fr)", gap: 16, alignItems: "center" }}
    >
      <div>
        <div style={{ ...eyebrowStyle, whiteSpace: "nowrap" }}>Macro vs markets</div>
        <div
          className="num"
          style={{ fontFamily: "var(--font-ui)", fontSize: 30, fontWeight: 500, fontVariantNumeric: "tabular-nums", lineHeight: 1.15, marginTop: 2, color: "var(--text)" }}
        >
          {score != null ? fmtSigned(score, 0) : DASH}
        </div>
        <Caption style={{ marginTop: 2 }}>on a ±100 scale</Caption>
      </div>
      <div style={{ minWidth: 0 }}>
        <div
          aria-hidden="true"
          style={{
            position: "relative",
            height: 10,
            borderRadius: 5,
            background: "linear-gradient(90deg, rgba(88,184,230,.35), var(--track) 40%, var(--track) 60%, rgba(245,181,46,.35))",
          }}
        >
          {/* The ±20 materiality band: ticks at 40% and 60% of the track. */}
          <i style={{ position: "absolute", left: "40%", top: 0, width: 1, height: 10, background: "rgba(255,255,255,.3)" }} />
          <i style={{ position: "absolute", left: "60%", top: 0, width: 1, height: 10, background: "rgba(255,255,255,.3)" }} />
          {marker != null ? (
            <i
              data-marker="divergence"
              title={markerTitle}
              style={{ position: "absolute", left: `${marker}%`, top: -4, width: 3, height: 18, borderRadius: 2, background: "#fff" }}
            />
          ) : null}
        </div>
        <div style={{ ...mono, display: "flex", justifyContent: "space-between", gap: 8, fontSize: 10, color: "var(--text-3)", marginTop: 4 }}>
          <span>Macro more worried</span>
          <span>±20 material</span>
          <span>Markets more worried</span>
        </div>
        {/* X11 caption (RecessionScreen.tsx:313-318 before Phase 7), verbatim. */}
        <Caption>
          <Jargon term="divergence">{m.divergence_label}</Jargon>: credit-market pricing (HY
          percentile) minus the regime classifier&apos;s Recession Risk odds (not this page&apos;s recession probability), on a −100 to +100 scale.
          Beyond ±20 the divergence is material and requires judgment.
        </Caption>
        <Disclosure variant="quiet" title="Details">
          <Caption style={{ marginTop: 0 }}>The number stays neutral; the word carries the verdict.</Caption>
        </Disclosure>
      </div>
    </Card>
  );
}

function ModelCardTile({ m }: { m: RecessionMetrics }): JSX.Element {
  // The payload's block passed like on the screen: an awaiting block overrides
  // a cached report's dates (desk/hardening, Codex R-31).
  const report = useFreshReport();
  const through = inputsThrough((ids) => report.group(ids, m.freshness), m).text;
  const served = servedFeatures(m);
  if (served && m.model) return <ServedModelCard m={m} info={m.model} features={served} through={through} />;
  // The six rows (RecessionScreen.tsx:660-679 before Phase 7), verbatim; no "Last refit" (F4).
  const rows: [string, string][] = [
    ["Estimator", "Logistic regression, class-balanced"],
    ["Training target", "NBER USREC months"],
    ["Training samples", `${m.n_training_samples} months`],
    ["Features", m.model_features.map((f) => featureLabel(f)).join(" · ")],
    ["Look-ahead guard", "All features lagged 3 months"],
    // E3 (Iteration 1 step 6): the inputs' §5 words from series[], the same
    // words the summary's "Latest data" row prints (fix/site-audit D6: the
    // newest stored inputs, not the month the score reads).
    ["Latest data", through],
  ];
  return (
    <Card variant="tile" padding="12px 18px" style={{ minWidth: 0 }}>
      <div style={eyebrowStyle}>Model card</div>
      <dl style={{ display: "grid", gap: 6, margin: "10px 0 0" }}>
        {rows.map(([k, v]) => (
          <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
            <dt style={{ ...mono, fontSize: "var(--fs-meta)", color: "var(--text-3)", whiteSpace: "nowrap" }}>{k}</dt>
            <dd style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-meta)", color: "var(--text-2)", textAlign: "right", margin: 0 }}>{v}</dd>
          </div>
        ))}
      </dl>
      {/* Iteration 1 E2: the fifth input is named for what recession.py
          computes (T10YIE − T5YIE), and the series it stands in for. */}
      <Caption>
        The fifth input is the <Jargon term="LEI">{BREAKEVEN_LABEL}</Jargon> (T10YIE − T5YIE),
        standing in for the Conference Board leading index (USSLIND), which stopped publishing in
        February 2020.
      </Caption>
    </Card>
  );
}

/** The revised model's card: an unweighted logistic regression on the served features, each at its own lag, with
 * the training sample, the held-out record and the source of each input, all served. */
function ServedModelCard({
  m,
  info,
  features,
  through,
}: {
  m: RecessionMetrics;
  info: NonNullable<RecessionMetrics["model"]>;
  features: NonNullable<ReturnType<typeof servedFeatures>>;
  through: string;
}): JSX.Element {
  const since = monthOf(info.sample_start);
  const rows: [string, string][] = [
    ["Estimator", info.weighting === "none" ? "Logistic regression, unweighted" : `Logistic regression, ${info.weighting} weighting`],
    ["Training target", `NBER USREC months${since ? ` since ${since}` : ""}`],
    ["Training samples", `${m.training_n ?? m.n_training_samples} months`],
    ["Features", features.map((f) => `${f.label} (${monthsWord(f.lag_months)} before)`).join(" · ")],
    ["Sources", [...new Set(features.map((f) => f.source))].join(" · ")],
  ];
  // Outside review (2026-12-04): a retrospective cross-validation on today's stored data, not a real-time record.
  if (info.heldout) rows.push(["Cross-validation (retrospective)", `AUC ${info.heldout.auc.toFixed(2)} · Brier ${info.heldout.brier.toFixed(3)}`]);
  rows.push(["Latest data", through]);
  const ebp = servedFeature(m, "ebp");
  return (
    <Card variant="tile" padding="12px 18px" style={{ minWidth: 0 }}>
      <div style={eyebrowStyle}>Model card</div>
      <dl style={{ display: "grid", gap: 6, margin: "10px 0 0" }}>
        {rows.map(([k, v]) => (
          <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
            <dt style={{ ...mono, fontSize: "var(--fs-meta)", color: "var(--text-3)", whiteSpace: "nowrap" }}>{k}</dt>
            <dd style={{ fontFamily: "var(--font-ui)", fontSize: "var(--fs-meta)", color: "var(--text-2)", textAlign: "right", margin: 0 }}>{v}</dd>
          </div>
        ))}
      </dl>
      {info.fallback ? <Caption>{info.fallback_reason ?? "The all-FRED version of the model is serving."}</Caption> : null}
      {ebp ? (
        <Caption>
          The excess bond premium is the Federal Reserve Board&apos;s (Gilchrist and Zakrajšek); the Board revises its whole history each
          month, so past scores can shift a little.
        </Caption>
      ) : null}
      {info.heldout ? (
        <Disclosure variant="quiet" title="Details">
          <Caption style={{ marginTop: 0 }}>{info.heldout.method}</Caption>
        </Disclosure>
      ) : null}
    </Card>
  );
}

export default function TransparencyPanel({ m, status }: RecessionPanelProps): JSX.Element {
  const ready = status === "ready" && m != null;
  return (
    <Card as="section" variant="panel" id="transparency" style={{ minWidth: 0 }}>
      <SectionHeader
        layout="panel"
        title="Model transparency"
        description="Coefficients and training details"
        right="coefficients · training metadata"
        actions={
          <Link className="mrr-link" to="/app/methodology#models">
            Methodology →
          </Link>
        }
      />
      {ready && m ? (
        <div style={{ display: "grid", gap: "var(--gap-tile)" }}>
          <CoefficientsTile m={m} />
          <DivergenceTile m={m} />
          <ModelCardTile m={m} />
          {/* A1: the panel's figures are the fitted model's, dated by its
              input month (a line under the tiles, where the row's stretch
              would otherwise leave blank space, G2). */}
          <Stamp block source={SRC.recession} asOf={recessionVintage(vintageOf(m))} style={{ marginTop: 0 }} />
        </div>
      ) : (
        <Card variant="tile">
          <StateNote loading={status === "loading"} error={status === "error"} missing={MISSING.recession} />
        </Card>
      )}
    </Card>
  );
}

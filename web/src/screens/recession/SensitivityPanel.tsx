/**
 * Sensitivity, `<section id="sensitivity">` (redesign Phase 7, checklist 07
 * B.5; Iteration 1 X3): five SliderRows seeded from the current readings
 * (each with the current-reading tick through `baseline`) render on load with
 * no disclosure to open (decision D2 overrides the locked-IA "collapsed by
 * default" rule). Under them, the result tile always states both figures:
 * the model's own reading (the served headline probability, which the
 * sliders never move) and the scenario the sliders score, in the display
 * face beside its served badge. Reset returns every input to the model's
 * current reading. No "Where the change came from" block (F3: no per-input
 * attribution is served).
 *
 * The screen owns the analyst's inputs; this panel owns `liveDefaults`,
 * `effective`, the 120 ms debounce and the POST (`useRecessionScenario`).
 * Every probability, label and delta is the server's; the result colour
 * follows the served label word, never the number.
 */

import { useEffect, useMemo, type ReactNode } from "react";
import { Card, SectionHeader, Tag } from "../../components";
import { useRecessionScenario } from "../../api/queries";
import type { RecessionFeature, RecessionMetrics, RecessionScenarioInputsRequest, RecessionScenarioLegacyRequest, RecessionScenarioResult } from "../../api/types";
import { fmtMonYr, fmtProb, fmtSigned } from "../../lib/format";
import { useBreakpoint } from "../../lib/useBreakpoint";
import Jargon from "../shared/Jargon";
import { Caption, MISSING, SliderRow, StateNote, capStyle, eyebrowStyle, mono, useDebounced } from "../shared/screen-ui";
import { BREAKEVEN_LABEL, fmtFeatureValue, labelTone, monthOf, monthsWord, servedFeatures, toneColor } from "./recession-copy";
import type { SensitivityPanelProps } from "./panel-props";
import { MetaWithStamp, Metric, SRC, Stamp } from "../shared/Stamp";
import { recessionVintage, vintageOf } from "../shared/recession-vintage";

/** The null-value glyph the result line prints (U+2014), never an em-dash aside. */
const DASH = "—";
export const SCENARIO_CAPTION = "Hypothetical score of these inputs under the fitted coefficients and scaler.";
/** Codex R-14 (round 2): the untouched panel's caption, a hypothetical with no promise about a future headline. */
export const SCENARIO_UNTOUCHED = "Rounded latest-available inputs evaluated under the current fitted coefficients: a hypothetical, not a forecast.";

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const month = (ym: string | undefined) => {
  const [y, m] = (ym ?? "").split("-").map(Number);
  return y && m ? `${MONTHS[m - 1]} ${y}` : null;
};

/** fix/freshness 4: "Latest readings: curve, HY spread and breakevens from Sep 2026, unemployment and industrial
 * production from Aug 2026." from the served current_input_months; null without them. */
export function latestWords(m: Pick<RecessionMetrics, "current_input_months"> | null | undefined): string | null {
  const c = m?.current_input_months;
  if (!c) return null;
  const daily = month(c.yield_curve) && month(c.yield_curve) === month(c.hy_spread) && month(c.hy_spread) === month(c.lei_proxy) ? month(c.yield_curve) : null;
  const monthly = month(c.unemployment) && month(c.unemployment) === month(c.indpro_yoy) ? month(c.unemployment) : null;
  if (daily && monthly) return `Latest readings: curve, HY spread and breakevens from ${daily}, unemployment and industrial production from ${monthly}.`;
  const parts = ([["curve", c.yield_curve], ["HY spread", c.hy_spread], ["breakevens", c.lei_proxy], ["unemployment", c.unemployment], ["industrial production", c.indpro_yoy]] as const)
    .map(([k, v]) => (month(v) ? `${k} ${month(v)}` : null))
    .filter(Boolean);
  return parts.length ? `Latest readings: ${parts.join(", ")}.` : null;
}

/** The fit and headline a scenario is scored against: the served fit's id (`model.fit_id`, outside review
 *  2026-12-04) with the headline's probability, else, from an API that predates the id, the headline's scored month
 *  and probability (Codex S-09). A refit, or a revised input that moves the headline under the same fit, changes it,
 *  so a cached scenario is never reused for another headline (outside review, 2026-12-07). */
export function scenarioFit(m: RecessionMetrics | null | undefined): string | null {
  if (!m) return null;
  const id = m.model?.fit_id;
  return id ? `fit:${id}|${m.recession_prob ?? ""}` : `${m.probability_month ?? ""}|${m.recession_prob ?? ""}`;
}

/** A scenario belongs to the headline on screen when the server's baseline (its generation's own headline) is that
 *  headline and, where either side carries a fit id, both carry the same one. A missing id on one side, or a missing
 *  baseline, is never taken as a match (outside review, 2026-12-04); a same-fit answer against another headline (a
 *  revised input month) is not one either (2026-12-07). */
export function sameFit(
  result: Pick<RecessionScenarioResult, "baseline_prob" | "fit_id"> | null | undefined,
  m: Pick<RecessionMetrics, "recession_prob" | "model"> | null | undefined,
): boolean {
  if (!result || !m) return false;
  const served = m.model?.fit_id ?? null;
  const scored = result.fit_id ?? null;
  if ((served != null || scored != null) && !(served != null && scored === served)) return false;
  return result.baseline_prob != null && m.recession_prob != null && result.baseline_prob === m.recession_prob;
}

/** The inputs to post: only a body that names exactly this model's features, so an edit debounced while the
 *  served model switched (its old keys still in flight) is dropped, never posted (outside review, 2026-12-04). */
export function currentInputs(body: RecessionScenarioInputsRequest | null, keys: string): RecessionScenarioInputsRequest | null {
  return body != null && Object.keys(body.inputs).sort().join(",") === keys ? body : null;
}

/** The result tile (X3): the model's own reading, always stated, over the scenario the sliders score. */
function ResultTile({
  m,
  prob,
  scenario,
  touched,
  headCaption,
  untouchedEyebrow,
  untouchedCaption,
}: {
  m: RecessionMetrics;
  prob: number | null;
  scenario: ReturnType<typeof useRecessionScenario>;
  touched: boolean;
  headCaption: string;
  untouchedEyebrow: string;
  untouchedCaption: string;
}): JSX.Element {
  // Codex S-09: a result scored against another fit than the headline's (a placeholder kept across a refit, or
  // a response from a generation the headline has not reached) is held back until the two agree.
  const result = scenario.data && sameFit(scenario.data, m) ? scenario.data : undefined;
  const otherFit = scenario.data != null && result == null;
  return (
    <Card variant="tile" padding="16px 18px" style={{ minWidth: 0 }} data-role="sensitivity-result">
      {/* X3: the model's own reading, always stated, beside the scenario. */}
      <div
        data-figure="model"
        style={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <div style={{ minWidth: 0 }}>
          <div style={eyebrowStyle}>Model&apos;s own reading · headline</div>
          <div style={{ ...capStyle, marginTop: 2 }}>{headCaption}</div>
        </div>
        <span
          style={{
            display: "inline-flex",
            alignItems: "baseline",
            gap: 10,
          }}
        >
          <span
            className="num"
            style={{
              fontFamily: "var(--font-ui)",
              fontWeight: 500,
              fontSize: 24,
              lineHeight: 1.1,
              fontVariantNumeric: "tabular-nums",
              color: toneColor(labelTone(m.recession_label)) ?? "var(--text)",
            }}
          >
            {prob != null ? (
              <Metric id="recession-prob" value={prob}>
                {fmtProb(prob, "percent", 1)}
              </Metric>
            ) : (
              DASH
            )}
          </span>
          <Tag tone={labelTone(m.recession_label)} size="sm">
            {m.recession_label}
          </Tag>
        </span>
      </div>
      <div
        aria-hidden="true"
        style={{
          borderTop: "0.5px solid var(--line-hair)",
          margin: "12px 0",
        }}
      />
      <div data-figure="scenario">
        <div style={eyebrowStyle}>{touched ? "Your adjusted probability" : untouchedEyebrow}</div>
        {result ? (
          <>
            <div
              style={{
                display: "flex",
                alignItems: "baseline",
                gap: 14,
                marginTop: 8,
              }}
            >
              {/* The display face's one use outside the h1 (spec section 1); the
                colour follows the served label word through the same labelTone
                that paints the hero pill and the summary row, never the number. */}
              <span
                className="num"
                style={{
                  fontFamily: "var(--font-display)",
                  fontWeight: 700,
                  fontSize: 52,
                  lineHeight: 1,
                  color: toneColor(labelTone(result.label)) ?? "var(--text)",
                }}
              >
                {fmtProb(result.probability, "percent", 1)}
              </span>
              <Tag tone={labelTone(result.label)} size="sm">
                {result.label}
              </Tag>
            </div>
            {result.delta_pp != null && (
              <div
                style={{
                  ...mono,
                  fontSize: "var(--fs-body-s)",
                  color: "var(--text-3)",
                  marginTop: 12,
                }}
              >
                {fmtSigned(result.delta_pp, 1)}pp vs the model&apos;s headline{" "}
                {result.baseline_prob != null ? fmtProb(result.baseline_prob, "percent", 1) : `${DASH}%`}
              </div>
            )}
            {/* Codex R-14: a hypothetical score, never a forecast of the headline. Untouched (inputs null: every
                field still equals the seed) the inputs are the rounded latest-available readings. */}
            <Caption>{touched ? SCENARIO_CAPTION : untouchedCaption}</Caption>
          </>
        ) : (
          <div style={{ marginTop: 8 }}>
            {/* isPending covers the first fetch and the 120 ms debounce
              window alike, so the slot never flashes "Nothing on file." */}
            <StateNote live loading={scenario.isPending || otherFit} error={scenario.isError} missing={MISSING.recessionScenario} />
          </div>
        )}
      </div>
    </Card>
  );
}

/** The older API's five-input panel (rounded seeds, the legacy body). */
function LegacySensitivity({ m, status, inputs: anyInputs, onInputsChange }: SensitivityPanelProps): JSX.Element {
  const { isNarrow } = useBreakpoint();
  const inputs: RecessionScenarioLegacyRequest | null = anyInputs && !("inputs" in anyInputs) ? anyInputs : null;

  // liveDefaults (RecessionScreen.tsx:105-124 before Phase 7), verbatim: the
  // seed rounded to each slider's step so the unchanged state is exact.
  const liveDefaults = useMemo<RecessionScenarioLegacyRequest | null>(() => {
    if (!m) return null;
    const c = m.current_inputs;
    if (m.yield_curve_spread == null || c.unrate == null || c.hy_oas == null || c.indpro_yoy == null || c.lei == null) return null;
    return {
      yield_curve_bps: clamp(Math.round(m.yield_curve_spread / 5) * 5, -200, 300),
      unemployment: clamp(Math.round(c.unrate * 10) / 10, 2, 15),
      hy_oas_bps: clamp(Math.round(c.hy_oas / 10) * 10, 100, 2000),
      indpro_yoy: clamp(Math.round(c.indpro_yoy * 2) / 2, -20, 10),
      lei: clamp(Math.round(c.lei * 10) / 10, -5, 5),
    };
  }, [m]);
  const effective = inputs ?? liveDefaults;
  const debounced = useDebounced(effective, 120);
  // X3: the sliders render on load, so the scenario posts on load too.
  const scenario = useRecessionScenario(debounced, scenarioFit(m));

  const ready = status === "ready" && m != null;
  const prob = m?.recession_prob ?? null;

  // One entry point for every slider and typed field. A typed field commits on
  // blur even when its value is unchanged (NumberField), so merely tabbing
  // through the panel must not flip the eyebrows to "modified by you": the
  // analyst's inputs stay null while every field equals the seed, and return
  // to null when a move is undone by hand, so the eyebrows and the reset
  // button read "modified" exactly when a row is changed.
  const update = (patch: Partial<RecessionScenarioLegacyRequest>) => {
    if (!effective) return;
    const next = { ...effective, ...patch };
    const seeded = liveDefaults != null && (Object.keys(next) as (keyof RecessionScenarioLegacyRequest)[]).every((k) => next[k] === liveDefaults[k]);
    onInputsChange(seeded ? null : next);
  };

  let body: ReactNode;
  if (!ready || !m) {
    // B.8: the header plus a state note in place of the sliders until data arrives.
    body = (
      <Card variant="tile">
        <StateNote loading={status === "loading"} error={status === "error"} missing={MISSING.recession} />
      </Card>
    );
  } else if (!effective) {
    body = <StateNote>The model&apos;s current inputs are incomplete in this snapshot; nothing honest to seed the sliders with.</StateNote>;
  } else {
    // The lead line (the pre-Iteration-1 disclosure title, kept as prose).
    const lead =
      prob != null ? `Move the model's five inputs and watch ${fmtProb(prob, "percent", 1)} respond.` : "Move the model's five inputs and watch the model respond.";
    body = (
      <>
        <p
          className="mrr-prose"
          style={{
            ...capStyle,
            maxWidth: "none",
            margin: "0 0 10px",
            color: "var(--text-2)",
          }}
        >
          {lead}
        </p>
        <div className="mrr-rec-sens">
          <Card variant="tile" padding="6px 18px 8px" style={{ minWidth: 0 }}>
            <div style={{ ...eyebrowStyle, margin: "8px 0 4px" }}>Model inputs · {inputs ? "modified by you" : "seeded from current readings"}</div>
            {/* fix/freshness 4: which month each latest reading is from (served current_input_months). */}
            {latestWords(m) ? <div style={{ ...capStyle, marginTop: 0, marginBottom: 6 }}>{latestWords(m)}</div> : null}
            <SliderRow
              label="Yield curve 2s10s"
              valueText={`${effective.yield_curve_bps >= 0 ? "+" : ""}${effective.yield_curve_bps} bps`}
              value={effective.yield_curve_bps}
              min={-200}
              max={300}
              step={5}
              input={{ unit: "bps", dp: 0 }}
              onChange={(v) => update({ yield_curve_bps: v })}
              baseline={liveDefaults?.yield_curve_bps}
              format={(v) => `${v} bps`}
            />
            <SliderRow
              label="Unemployment rate"
              valueText={`${effective.unemployment.toFixed(1)}%`}
              value={effective.unemployment}
              min={2}
              max={15}
              step={0.1}
              input={{ unit: "%", dp: 1 }}
              onChange={(v) => update({ unemployment: v })}
              baseline={liveDefaults?.unemployment}
              format={(v) => `${v}%`}
            />
            <SliderRow
              label="HY credit spread"
              valueText={`${effective.hy_oas_bps} bps`}
              value={effective.hy_oas_bps}
              min={100}
              max={2000}
              step={10}
              input={{ unit: "bps", dp: 0 }}
              onChange={(v) => update({ hy_oas_bps: v })}
              baseline={liveDefaults?.hy_oas_bps}
              format={(v) => `${v} bps`}
            />
            <SliderRow
              label="Industrial production YoY"
              valueText={`${effective.indpro_yoy.toFixed(1)}%`}
              value={effective.indpro_yoy}
              min={-20}
              max={10}
              step={0.5}
              input={{ unit: "%", dp: 1 }}
              onChange={(v) => update({ indpro_yoy: v })}
              baseline={liveDefaults?.indpro_yoy}
              format={(v) => `${v}%`}
            />
            <SliderRow
              label={<Jargon term="LEI">{BREAKEVEN_LABEL}</Jargon>}
              name={BREAKEVEN_LABEL}
              valueText={`${effective.lei.toFixed(1)}pp`}
              value={effective.lei}
              min={-5}
              max={5}
              step={0.1}
              input={{ unit: "pp", dp: 1 }}
              onChange={(v) => update({ lei: v })}
              baseline={liveDefaults?.lei}
              format={(v) => `${v}pp`}
            />
            <div style={{ paddingTop: 10 }}>
              <button
                type="button"
                className="mrr-btn"
                data-touch={isNarrow ? "true" : "false"}
                onClick={() => onInputsChange(null)}
                disabled={!inputs}
                title={inputs ? "Return every input to the model's current reading" : "Inputs already match the current readings"}
              >
                ↻ Reset to current readings
              </button>
            </div>
          </Card>
          <ResultTile
            m={m}
            prob={prob}
            scenario={scenario}
            touched={inputs != null}
            headCaption="Scores 3-month-lagged inputs; the sliders never move it."
            untouchedEyebrow="Scenario at current readings · inputs unchanged"
            untouchedCaption={SCENARIO_UNTOUCHED}
          />
        </div>
      </>
    );
  }

  return (
    <Card as="section" variant="panel" id="sensitivity" style={{ minWidth: 0 }}>
      <SectionHeader
        layout="panel"
        title="Sensitivity"
        description="Move an input and the fitted model rescores live"
        right={
          <MetaWithStamp
            meta="five inputs · the fitted model rescored live"
            stamp={<Stamp source={SRC.recession} asOf={m ? `latest data ${fmtMonYr(m.data_as_of)}` : null} />}
          />
        }
      />
      {body}
    </Card>
  );
}

/** The untouched revised panel's caption: its seeds are the scored month's own inputs, unrounded. */
export const SCENARIO_SERVED_UNTOUCHED = "The scored month's own inputs under the fitted coefficients, so untouched this equals the headline.";

/** The revised model's panel: one slider per served feature, seeded with the exact inputs the headline is scored
 * from (not rounded to the step, so the untouched result is the headline itself), posting `{ inputs }`. */
function ServedSensitivity({ m, status, inputs: anyInputs, onInputsChange, features }: SensitivityPanelProps & { m: RecessionMetrics; features: RecessionFeature[] }): JSX.Element {
  const { isNarrow } = useBreakpoint();
  // The screen keeps the analyst's inputs across generations. Inputs written for another feature set (the served
  // model switched, e.g. to its all-FRED fallback) are not this model's: they are dropped, never posted (Codex S-01).
  const keys = features.map((f) => f.key).sort().join(",");
  const mine = anyInputs != null && "inputs" in anyInputs && Object.keys(anyInputs.inputs).sort().join(",") === keys;
  const inputs: RecessionScenarioInputsRequest | null = mine ? (anyInputs as RecessionScenarioInputsRequest) : null;
  useEffect(() => {
    if (anyInputs != null && !mine) onInputsChange(null);
  }, [anyInputs, mine, onInputsChange]);
  const seed = useMemo<RecessionScenarioInputsRequest | null>(() => {
    if (features.some((f) => f.value == null || !Number.isFinite(f.value))) return null;
    return { inputs: Object.fromEntries(features.map((f) => [f.key, f.value as number])) };
  }, [features]);
  const effective = inputs ?? seed;
  const debounced = useDebounced(effective, 120);
  const scenario = useRecessionScenario(currentInputs(debounced, keys), scenarioFit(m));
  const prob = m.recession_prob ?? null;
  const count = features.length === 2 ? "two" : String(features.length);

  const update = (key: string, v: number) => {
    if (!effective) return;
    // The typed field keeps the exact scored input until the analyst types (`keepUnedited`, Codex S-02, S-05): a
    // focus and blur never replaces it with its two-place display, and a typed value is taken as typed.
    const next = { inputs: { ...effective.inputs, [key]: v } };
    const seeded = seed != null && features.every((f) => next.inputs[f.key] === seed.inputs[f.key]);
    onInputsChange(seeded ? null : next);
  };

  let body: ReactNode;
  if (status !== "ready") {
    body = (
      <Card variant="tile">
        <StateNote loading={status === "loading"} error={status === "error"} missing={MISSING.recession} />
      </Card>
    );
  } else if (!effective) {
    body = <StateNote>The model&apos;s scored inputs are incomplete in this snapshot; nothing honest to seed the sliders with.</StateNote>;
  } else {
    const target = monthOf(m.probability_month);
    body = (
      <>
        <p className="mrr-prose" style={{ ...capStyle, maxWidth: "none", margin: "0 0 10px", color: "var(--text-2)" }}>
          {prob != null ? `Move the model's ${count} inputs and watch ${fmtProb(prob, "percent", 1)} respond.` : `Move the model's ${count} inputs and watch the model respond.`}
        </p>
        <div className="mrr-rec-sens">
          <Card variant="tile" padding="6px 18px 8px" style={{ minWidth: 0 }}>
            <div style={{ ...eyebrowStyle, margin: "8px 0 4px" }}>Model inputs · {inputs ? "modified by you" : `seeded from the inputs for ${target ?? "the scored month"}`}</div>
            {features.map((f) => {
              const v = effective.inputs[f.key];
              const month = monthOf(f.month);
              return (
                <SliderRow
                  key={f.key}
                  label={`${f.label} · ${monthsWord(f.lag_months)} before`}
                  name={f.label}
                  valueText={fmtFeatureValue(v, f.unit)}
                  value={v}
                  min={f.slider.min}
                  max={f.slider.max}
                  step={f.slider.step}
                  input={{ unit: f.unit, dp: 2, keepUnedited: true }}
                  onChange={(x) => update(f.key, x)}
                  baseline={seed?.inputs[f.key]}
                  format={(x) => `${x} ${f.unit}`}
                  note={month ? `Scored input: ${month}` : undefined}
                />
              );
            })}
            <div style={{ paddingTop: 10 }}>
              <button
                type="button"
                className="mrr-btn"
                data-touch={isNarrow ? "true" : "false"}
                onClick={() => onInputsChange(null)}
                disabled={!inputs}
                title={inputs ? "Return every input to the scored month's own inputs" : "Inputs already match the scored month's inputs"}
              >
                ↻ Reset to the scored inputs
              </button>
            </div>
          </Card>
          <ResultTile
            m={m}
            prob={prob}
            scenario={scenario}
            touched={inputs != null}
            headCaption="Reads each input at its own lag; the sliders never move it."
            untouchedEyebrow="Scenario at the scored inputs · unchanged"
            untouchedCaption={SCENARIO_SERVED_UNTOUCHED}
          />
        </div>
      </>
    );
  }

  return (
    <Card as="section" variant="panel" id="sensitivity" style={{ minWidth: 0 }}>
      <SectionHeader
        layout="panel"
        title="Sensitivity"
        description="Move an input and the fitted model rescores live"
        right={
          <MetaWithStamp
            meta={`${count} inputs · the fitted model rescored live`}
            stamp={<Stamp source={SRC.recession} asOf={recessionVintage(vintageOf(m))} />}
          />
        }
      />
      {body}
    </Card>
  );
}

/** The revised model's panel when the API serves its features, else the older five-input panel. */
export default function SensitivityPanel(props: SensitivityPanelProps): JSX.Element {
  const features = servedFeatures(props.m);
  return features && props.m ? <ServedSensitivity {...props} m={props.m} features={features} /> : <LegacySensitivity {...props} />;
}

/**
 * Hero copy and the summary strip for the Credit TabHero (redesign Phase 6,
 * checklist 06 C.1 rules 1 to 8 and the B.2 strip table). Pure: no hooks, no
 * state; the one React call is `createElement` for the Tight lede's Jargon
 * affordance (rule 6). Every figure is a served field of CreditMetrics or its
 * formatted value. The strip never invents a widening threshold (G5): it reads
 * the sign-and-ordering flags of credit-rules.ts plus today's tension rule.
 */

import { Fragment, createElement, type ReactNode } from "react";
import type { CreditMetrics } from "../../api/types";
import { fmtBps, fmtMonYr, ordinal } from "../../lib/format";
import Jargon from "../shared/Jargon";
import type { StatusTone } from "../shared/SummaryCard";
import type { TabHeroPillTone } from "../shared/TabHero";
import { ladderFlags } from "./credit-rules";
import { creditStateName } from "./state-name";
import type { CreditPanelProps } from "./panel-props";

export { ladderFlags };
export type { LadderFlags } from "./credit-rules";

/** The query status the screen passes to every panel. */
export type CreditStatus = CreditPanelProps["status"];

/** Glow behind the hero's right column: the amber HY line lights the card
 * for Normal, Tight and Stressed (mockup credit.html:169); red for Crisis;
 * the derived gray for the loading and unavailable heroes (G4). */
export const CREDIT_GLOW = {
  amber: "rgba(245,181,46,.05)",
  crisis: "rgba(240,80,63,.06)",
  gray: "rgba(200,210,220,.05)",
} as const;

export interface CreditHeroCopy {
  /** The served credit_label, alone (rule 1). */
  headline: string;
  /** "HY OAS {n} bps"; null when hy_oas is null. */
  pill: string | null;
  pillTone: TabHeroPillTone;
  glow: string;
  /** Never empty (rule 2). */
  subhead: string;
  /** The why sentence plus the ladder sentence; for Tight, the rule-6 sentence
   * follows with its Jargon affordance. Null when nothing can be said. */
  lede: ReactNode;
  /** The same lede as plain text. */
  ledeText: string;
  footnote: string[];
}

const n = (v: number): number => Math.round(v);

/**
 * Site audit 2026-12-01 #3: what the tight-tercile sentences must not talk over.
 * `hy`: the HY index's month-over-month spread change by sign: "widened" (> 0),
 * "not_widened" (<= 0) or "unknown" (not served; never read as "did not widen",
 * owner's re-check of PR 87). `rungs`: the ladder rungs (BB, B, CCC, in the
 * ladder's order) whose spread widened on the month; sign only, served fields,
 * never a magnitude threshold (G5). The sentence names whichever series moved:
 * with the HY index down and CCC up, "spreads widened" would misstate the index,
 * and with BB, B and CCC all up, "only CCC" would misstate the ladder (owner's
 * reviews, PR 87). The magnitudes follow in the ladder sentence.
 * `distressed`: CCC at or past the 1,000 bps distress line, the same rule that
 * badges the CCC card "Distressed" (SpreadMonitor.tsx). Any of them softens the
 * tight-tercile sentences, so the hero never says "little default stress"
 * beside a widening ladder or a Distressed CCC card.
 */
export type RungName = "BB" | "B" | "CCC";
export interface LadderStress {
  hy: "widened" | "not_widened" | "unknown";
  rungs: RungName[];
  distressed: boolean;
}

const CALM: LadderStress = { hy: "not_widened", rungs: [], distressed: false };

type StressFields = "hy_1w_change" | "bb_1w_change" | "b_1w_change" | "ccc_1w_change" | "ccc_oas";

export function ladderStress(m: Pick<CreditMetrics, StressFields> | null | undefined): LadderStress {
  if (!m) return CALM;
  const up = (v: number | null | undefined) => v != null && v > 0;
  const rungs: RungName[] = [];
  if (up(m.bb_1w_change)) rungs.push("BB");
  if (up(m.b_1w_change)) rungs.push("B");
  if (up(m.ccc_1w_change)) rungs.push("CCC");
  return {
    hy: m.hy_1w_change == null ? "unknown" : m.hy_1w_change > 0 ? "widened" : "not_widened",
    rungs,
    distressed: m.ccc_oas != null && m.ccc_oas >= 1000,
  };
}

/** "CCC", "B and CCC", "BB, B and CCC". */
function rungList(rungs: RungName[]): string {
  return rungs.length <= 1 ? rungs.join("") : `${rungs.slice(0, -1).join(", ")} and ${rungs[rungs.length - 1]}`;
}

/** The C4 why sentence by HY-percentile tercile (CreditScreen.tsx:321-325);
 * null without a rank (rule 3). The tercile is the served hy_pct_rank, the HY
 * index's rank in its history since 1996 (the subhead names it), so the
 * sentence names that basis too: Desk > Macro ranks the same spread against
 * three years and can call it wide (site audit 2026-12-01 #3). In the tight
 * third it names every series that widened, says the index did not widen only
 * when its change is served, and leaves the sizes to the ladder sentence. */
export function whySentence(rank: number | null | undefined, stress: LadderStress = CALM): string | null {
  if (rank == null) return null;
  if (rank <= 33) {
    const { hy, rungs, distressed } = stress;
    const below = rungs.length ? `${rungList(rungs)} spread${rungs.length > 1 ? "s" : ""} widened on the month` : null;
    if (distressed) {
      const moved = hy === "widened" ? ", and the HY spread widened on the month" : "";
      return `The HY index still sits in the tight third since 1996, but CCC is at or past the 1,000 bps distress line${moved}: the weakest credits are priced for real default risk.`;
    }
    if (hy === "widened") {
      return `The HY spread still sits in the tight third since 1996 but widened on the month${below ? `, as did ${rungList(rungs)}` : ""}, from a level that leaves little cushion.`;
    }
    if (below && hy === "not_widened") {
      return `The HY index sits in the tight third since 1996 and did not widen on the month, but the ${below}: the added stress is below the index.`;
    }
    if (below) {
      return `The HY index sits in the tight third since 1996; the ${below}, so stress is building below the index.`;
    }
    return "Lenders are pricing little default stress: spreads in the tight third since 1996 leave little cushion, so the risk is asymmetric to widening, not to further tightening.";
  }
  if (rank <= 67) {
    return "Spreads sit mid-range since 1996: neither stress nor complacency, so credit is not the deciding input for the regime call right now.";
  }
  return "Lenders are charging real default risk: spreads in the wide third since 1996 are the credit market's own recession vote and feed the recession model directly.";
}

/** The hero chart caption's tercile sentence (CreditScreen.tsx:409-414; C13),
 * on the same since-1996 basis and the same softeners as the lede; null
 * without a rank. The tercile is the HY index's rank alone, so the caption
 * says "HY reading", never that every plotted series sits there (owner's
 * review, PR 87), and "latest monthly", never "today's" (Codex S-02). */
export function chartTercile(rank: number | null | undefined, stress: LadderStress = CALM): string | null {
  if (rank == null) return null;
  const head = "The latest monthly HY reading sits";
  if (rank <= 33) {
    if (stress.distressed) return `${head} in the tight third since 1996, though CCC is at or past its distress line.`;
    if (stress.hy === "widened") return `${head} in the tight third since 1996, though it widened on the month.`;
    if (stress.rungs.length) return `${head} in the tight third since 1996, though ${rungList(stress.rungs)} widened on the month.`;
    return `${head} in the tight third since 1996: the index prices little default stress.`;
  }
  if (rank <= 67) return `${head} mid-range since 1996: neither stress nor complacency.`;
  return `${head} in the wide third since 1996: lenders are charging real default risk.`;
}

/** "CCC moved +34 bps in the month, BB -2 bps and B +1 bps." A null rung's
 * clause is dropped (without CCC: "BB -2 bps and B +1 bps in the month.");
 * null when all three are null (rule 4). */
export function ladderSentence(m: CreditMetrics): string | null {
  const rest: string[] = [];
  if (m.bb_1w_change != null) rest.push(`BB ${fmtBps(m.bb_1w_change)}`);
  if (m.b_1w_change != null) rest.push(`B ${fmtBps(m.b_1w_change)}`);
  const tail = rest.join(" and ");
  if (m.ccc_1w_change != null) {
    const head = `CCC moved ${fmtBps(m.ccc_1w_change)} in the month`;
    if (!rest.length) return `${head}.`;
    return rest.length === 1 ? `${head} and ${tail}.` : `${head}, ${tail}.`;
  }
  return rest.length ? `${tail} in the month.` : null;
}

/** The C16 norm word for the HY / IG ratio (CreditScreen.tsx:447-453). */
export function ratioNormWord(ratio: number): "right on" | "near" | "above" | "below" {
  if (Math.abs(ratio - 3.5) <= 0.1) return "right on";
  if (Math.abs(ratio - 3.5) <= 0.75) return "near";
  return ratio > 3.5 ? "above" : "below";
}

/* Decision 3: the state name explained on screen, with the affordance; the
   h1 stays plain (G3). */
const TIGHT_LEAD = "Strained here means ";
const TIGHT_TERM = "IG above 150 bps";
const TIGHT_TAIL = " with high yield still at or under 400 bps.";

/** Site audit 2026-12-01 #13: data_as_of is a monthly observation stamped on
 * the 1st ("Nov 01, 2026"), which reads as a day; print the month it stands
 * for ("Nov 2026"). Any other shape passes through unchanged. */
export function monthStamp(asOf: string): string {
  const hit = /^([A-Z][a-z]{2}) 01, (\d{4})$/.exec(asOf.trim());
  return hit ? `${hit[1]} ${hit[2]}` : asOf;
}

export function creditHero(m: CreditMetrics): CreditHeroCopy {
  const label = m.credit_label;
  const name = creditStateName(label);
  const asOfIso = m.hy_series.length ? m.hy_series[m.hy_series.length - 1].date : null;

  // Rule 1: the pill is the only place besides the subhead that prints HY.
  const pill = m.hy_oas != null ? `HY OAS ${n(m.hy_oas)} bps` : null;

  // Rule 2: never an empty h2.
  let subhead: string;
  if (m.hy_oas == null) {
    subhead = "Spread levels are not stored for this month.";
  } else {
    subhead = `High yield at ${n(m.hy_oas)} bps`;
    if (m.hy_pct_rank != null) subhead += `, the ${ordinal(m.hy_pct_rank)} percentile since 1996`;
    if (m.ig_oas != null) subhead += `, with investment grade at ${n(m.ig_oas)} bps`;
    subhead += ".";
  }

  // Rules 3, 4 and 6.
  const parts = [whySentence(m.hy_pct_rank, ladderStress(m)), ladderSentence(m)].filter((s): s is string => s != null);
  const tight = label === "Tight";
  const ledeText = tight ? [...parts, `${TIGHT_LEAD}${TIGHT_TERM}${TIGHT_TAIL}`].join(" ") : parts.join(" ");
  let lede: ReactNode = null;
  if (tight) {
    lede = createElement(
      Fragment,
      null,
      parts.length ? `${parts.join(" ")} ` : "",
      TIGHT_LEAD,
      createElement(Jargon, { term: "Strained" }, TIGHT_TERM),
      TIGHT_TAIL,
    );
  } else if (ledeText) {
    lede = ledeText;
  }

  // Rule 5.
  const footnote: string[] = [];
  if (m.data_as_of) footnote.push(`Monthly spreads through ${monthStamp(m.data_as_of)}`);
  footnote.push(asOfIso ? `Classification ${name} for ${fmtMonYr(asOfIso)}` : `Classification ${name}`);

  // Rule 7.
  const pillTone: TabHeroPillTone = label === "Normal" ? "mint" : "amber";
  const glow = label === "Crisis" ? CREDIT_GLOW.crisis : CREDIT_GLOW.amber;

  return { headline: name, pill, pillTone, glow, subhead, lede, ledeText, footnote };
}

/** "+29", "-3", "0": a whole-bps move without its unit (the strip closes the
 * list with one "bps"). */
function signedInt(v: number): string {
  const r = Math.round(v);
  return `${r > 0 ? "+" : ""}${r}`;
}

export interface LadderStripWords {
  tone: StatusTone;
  title: string;
  /** Always a string; "" when every clause is null (the screen omits it). */
  detail: string;
}

/** The summary card's strip: the quality-ladder read from served fields only
 * (B.2 table; rule 8). `diverges` outranks `tension`, which outranks `past`;
 * loading and error come from the query status, never from the payload.
 * Iteration 1 step 5 (G4): title and detail are one line each at 390 px. The
 * month-on-month moves read "MoM" like the summary rows, one bps unit closes
 * the rung list, the CCC row carries "of the 1,000 bps line", and the
 * tension callout on the ladder the strip opens carries the long sentence. */
export function ladderStrip(m: CreditMetrics | null, status: CreditStatus = "ready"): LadderStripWords {
  if (!m || status !== "ready") {
    return status === "error"
      ? { tone: "gray", title: "Ladder unavailable", detail: "The data service did not answer" }
      : { tone: "gray", title: "Reading the ladder…", detail: "Opens the quality ladder" };
  }
  const label = m.credit_label;
  const { diverges, tension, past } = ladderFlags(m);
  const ccc = m.ccc_1w_change;
  const bb = m.bb_1w_change;
  const b = m.b_1w_change;
  const distress = m.ccc_pct_of_distress_line != null ? m.ccc_pct_of_distress_line.toFixed(0) : null;
  const clauses = (xs: (string | null)[]): string => xs.filter((x): x is string => x != null).join(" · ");

  if (diverges) {
    const moves = clauses([ccc != null ? `CCC ${signedInt(ccc)}` : null, bb != null ? `BB ${signedInt(bb)}` : null, b != null ? `B ${signedInt(b)}` : null]);
    return {
      tone: "amber",
      title: "Watch · CCC widening",
      detail: moves ? `${moves} bps MoM` : "",
    };
  }
  if (tension) {
    return {
      tone: "amber",
      title: `Watch · CCC ${distress ?? "—"}% of distress`,
      detail: `Weakest rung stressed · index ${creditStateName(label)}`,
    };
  }
  if (past) {
    return {
      tone: "amber",
      title: m.hy_oas != null ? `${label} · HY ${n(m.hy_oas)} bps` : label,
      detail: `HY past the ${label === "Crisis" ? 700 : 400} bps rule`,
    };
  }
  const detail = clauses([ccc != null ? `CCC ${fmtBps(ccc)} MoM` : null, distress != null ? `distress ${distress}%` : null]);
  return { tone: "mint", title: "Clear · ladder in step", detail };
}

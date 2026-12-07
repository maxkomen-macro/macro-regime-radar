/**
 * The credit state's on-screen name (owner decision, 2026-12-07, site audit
 * leftover): the stored state "Tight" (IG spread above 150 bps, high yield
 * still at or under 400) reads "Strained", because to a trader "tight" means
 * narrow, calm spreads, the opposite of this state. Only the name changes: the
 * rule, the store, the API's `credit_label` and the transition tables keep
 * "Tight" as their key.
 */
export function creditStateName(label: string): string {
  return label === "Tight" ? "Strained" : label;
}

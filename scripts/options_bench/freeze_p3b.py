"""scripts/options_bench/freeze_p3b.py — the Phase 3b freeze (design amendment P3-AM9, section G).

Phase 3b is one new pre-registered held-out experiment, as Phase 3 (the 73133a3 freeze) with these differences:
the P3-AM9 code, a fresh seed, and larger sizes for the rows that failed or ran short, each computed from dev rates
(seed 20261026 only) by the integer formulas below and frozen before the seed is drawn. Nothing here reads a
held-out case. Building a freeze, its CPU cap and the run itself each need Max's separate approval.

- `sizes(dev, base)`: G's formulas, exact (Fraction arithmetic, every size rounded up); a zero or undefined rate
  refuses. M = 650 scored for each such row (the 1% rule then allows 2 misses).
- `draw_seed()`: `secrets.randbelow(2**31)`, the first value not among the registered seeds.
- `build(base, dev, seed, cap_hours)`: the Phase 3b freeze from Phase 3's, with the sizes and the dev counts.
- `check(freeze)`: every refusal: a registered seed, a size that G's formulas do not give from the frozen dev
  counts, a measurement plan other than G's fixed one.
"""

from __future__ import annotations

import copy
import secrets
from fractions import Fraction

from . import freeze_p3 as F

M = 650                         # scored target per failed or short row (650 passes with at most 2 misses)
MARGIN = Fraction(5, 4)         # supply margin over the selected count
PHASE3_SEED = 1861184458
REGISTERED = tuple(F.USED_SEEDS)
# section G, "Fixed measurement plan" (DR-AM9-19): the dev plans that give the rates, fixed before any rate is
# measured. Each is Phase 3's own frozen plan; the acceptance counts are its frozen dev_acceptance.
PLAN = {"G5": {"group": "G5-extreme-vol", "draws": 500},
        "E-vol": {"proposals": 20000, "base": 388, "dividend": 375, "kept": 3572, "kept_with_dividends": 546},
        "G6": {"group": "G6-long", "draws": 2000, "base": 375, "dividend": 375}}
# the Phase 3 sizes no Phase 3b size may fall below
FLOORS = {"G5": 900, "E-vol": {"proposals": 27473, "base": 388, "dividend": 375}, "G6": {"dividend": 375, "size": 570}}


class Refused(ValueError):
    """The freeze refuses: a zero or undefined rate, a registered seed, or sizes that do not follow section G."""


def _rate(num: int, den: int, what: str) -> Fraction:
    if not (isinstance(num, int) and isinstance(den, int)) or den <= 0 or num <= 0 or num > den:
        raise Refused(f"{what}: rate {num}/{den} is zero or undefined")
    return Fraction(num, den)


def _ceil(x: Fraction) -> int:
    return -((-x.numerator) // x.denominator)


def sizes(dev: dict) -> dict:
    """Section G's formulas on the dev counts (integers measured once under the fixed plan):

    dev = {"G5": {"draws", "dividend_bearing", "scored"},
           "E-vol": {"base_run", "scored_vega", "dividend_run", "scored_dividend"},
           "G6": {"draws", "dividend_bearing", "dividend_run", "scored_fd", "scored_q"}}

    `dividend_run` counts the distinct dividend-bearing controls run (base and prefix deduplicated). Returns the
    G5 size, the E-vol plan and G6-long's dividend target and extension."""
    g5, ev, g6 = dev["G5"], dev["E-vol"], dev["G6"]
    if g5["draws"] != PLAN["G5"]["draws"] or g6["draws"] != PLAN["G6"]["draws"]:
        raise Refused("the dev populations are not section G's fixed plan")
    a5 = _rate(g5["dividend_bearing"], g5["draws"], "G5 a5")
    s5 = _rate(g5["scored"], g5["dividend_bearing"], "G5 s5")
    g5_size = max(FLOORS["G5"], _ceil(_ceil(M / s5) * MARGIN / a5))

    s_v = _rate(ev["scored_vega"], ev["base_run"], "E-vol s_v")
    s_d = _rate(ev["scored_dividend"], ev["dividend_run"], "E-vol s_d")
    a_k = _rate(PLAN["E-vol"]["kept"], PLAN["E-vol"]["proposals"], "E-vol a_k")
    a_d = _rate(PLAN["E-vol"]["kept_with_dividends"], PLAN["E-vol"]["proposals"], "E-vol a_d")
    base = max(FLOORS["E-vol"]["base"], _ceil(M / s_v))
    dividend = max(FLOORS["E-vol"]["dividend"], _ceil(M / s_d))
    proposals = max(FLOORS["E-vol"]["proposals"], _ceil(base * MARGIN / a_k), _ceil(dividend * MARGIN / a_d))

    a6 = _rate(g6["dividend_bearing"], g6["draws"], "G6 a6")
    s6 = min(_rate(g6["scored_fd"], g6["dividend_run"], "G6 s_FD"), _rate(g6["scored_q"], g6["dividend_run"], "G6 s_Q"))
    div6 = max(FLOORS["G6"]["dividend"], _ceil(M / s6))
    d6 = _ceil(div6 * MARGIN / a6)
    return {"G5-extreme-vol": g5_size,
            "E-vol": {"proposals": proposals, "base": base, "dividend": dividend},
            "G6-long": {"dividend": div6, "draws_needed": d6, "ext": max(0, d6 - FLOORS["G6"]["size"])}}


def draw_seed(rand=secrets.randbelow) -> int:
    """The first value of `secrets.randbelow(2**31)` that is no registered seed (section G)."""
    while True:
        s = rand(2 ** 31)
        if s not in REGISTERED:
            return s


def build(base: dict, dev: dict, seed: int, cap_hours: float) -> dict:
    """The Phase 3b freeze: Phase 3's (`base`, the 73133a3 freeze) with section G's sizes, the dev counts that
    give them, the fresh seed and the CPU cap Max approves. Every other size, rule and setting is Phase 3's."""
    if seed in REGISTERED:
        raise Refused(f"seed {seed} is registered already: a held-out seed is fresh")
    sz = sizes(dev)
    out = copy.deepcopy(base)
    out["about"] = ("Phase 3b held-out freeze (design amendment P3-AM9, section G): one new experiment; "
                    "heldout_p3.py refuses any file, seed, plan or size that differs.")
    out["held_out"]["seed"] = seed
    out["held_out"]["sizes"]["G5-extreme-vol"] = sz["G5-extreme-vol"]
    out["controls"]["e_strata"]["E-vol"].update(sz["E-vol"])
    out["controls"]["c2"]["G6-long"] = {**out["controls"]["c2"]["G6-long"], "dividend": sz["G6-long"]["dividend"],
                                        "ext": sz["G6-long"]["ext"]}
    out["used_seeds"] = list(REGISTERED)
    out["cpu"]["cap_hours"] = float(cap_hours)
    out.pop("amendments", None)
    out["phase3b"] = {"m": M, "margin": [MARGIN.numerator, MARGIN.denominator], "plan": PLAN, "dev": dev,
                      "sizes": sz, "phase3_seed": PHASE3_SEED}
    return out


def check(freeze: dict) -> list[str]:
    """Why a Phase 3b freeze must be refused (empty when none): a registered seed; a plan other than section G's;
    sizes that the formulas do not give from the frozen dev counts (or a zero or undefined rate)."""
    why = []
    p = freeze.get("phase3b")
    if p is None:
        return ["not a Phase 3b freeze"]
    seed = freeze["held_out"]["seed"]
    if seed in REGISTERED or seed in freeze.get("used_seeds", []):
        why.append(f"seed {seed} is registered")
    if p.get("plan") != PLAN or p.get("m") != M or p.get("margin") != [MARGIN.numerator, MARGIN.denominator]:
        why.append("the measurement plan, target or margin is not section G's")
    try:
        sz = sizes(p["dev"])
    except (Refused, KeyError, TypeError) as e:
        return why + [f"sizes: {e}"]
    if sz != p.get("sizes"):
        why.append("the recorded sizes are not the formulas' result")
    ev = freeze["controls"]["e_strata"]["E-vol"]
    g6 = freeze["controls"]["c2"]["G6-long"]
    if (freeze["held_out"]["sizes"].get("G5-extreme-vol") != sz["G5-extreme-vol"]
            or {k: ev.get(k) for k in ("proposals", "base", "dividend")} != sz["E-vol"]
            or g6.get("dividend") != sz["G6-long"]["dividend"] or g6.get("ext") != sz["G6-long"]["ext"]
            or freeze["held_out"]["sizes"].get("G6-long") != FLOORS["G6"]["size"]):
        why.append("a frozen size differs from section G's formulas")
    return why

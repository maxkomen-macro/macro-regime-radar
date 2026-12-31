"""scripts/options_bench/gates_am9.py — the build gates of design amendment P3-AM9 (section C.7), on dev only.

Dev seed 20261026 only; nothing here draws or reads a held-out case. The dev re-measure set is fixed by the design:
the 1,080-context dev set of P3-AM8 (`cases.suite(20261026, 120, named=False)`) plus dev G5 indices 0-499, and the
31 preselected contexts of appendix M (gate G-2).

`run` (stage A): one record per context (resumable JSON lines, each with its own CPU seconds):
- production under the frozen configuration and claim regions, with the P3-AM9 code and with the frozen 03f08323
  Greeks (tests/fixtures/options_pre_am9) in the same process: the dividend sensitivity both ways (G-3), and every
  other Greek, Tier 2, the price status and the cross-check compared bit for bit (G-4, beside the unit tests);
- the lattice's raw half-bump difference for vega, rho and the dividend (G-5's scan). Stage A's dividend-only
  reference ("ref", "score") is a diagnostic with its own work budget: no gate reads it (code review CR2-AM9-4).
`fullrefs` (stage B): every dev context whose references run (run_p3.one's condition), the reference study exactly
  as `run_p3.one` runs it (every quantity in its order under one shared budget, the frozen smoothing), with the
  P3-AM9 code; the frozen (03f08323) references are rebuilt from the same studies (`fulljob`). G-1 and G-2 score
  the dividend against the P3-AM9 reference with the frozen scorer; G-5 compares every quantity both ways.
`refcheck` (stage C): the frozen reference code run whole on a fixed outcome-blind sample (every 30th in-domain
  context of the 1,080 set), checked against stage B's rebuilt frozen references.
`report`: the gates; refuses an incomplete run (exit 1 unless every gate passes on complete stages).

G-5's argument (code review CR3-AM9-1): nothing in `references` that decides which solves run (pass 1, the pass 2
extensions, pass 3, the cap) reads the lattice's u_seq, u_bump or u_L or a resolve() result, so the frozen code
makes the same studies on the same solves. It differs from P3-AM9 only in lattice_seq's arithmetic (u_seq's floor
for vega and the dividend, 0.02 -> 0.05 of the tolerance lattice_seq is given, which can be pass 1's and larger
than the final one; the stated bump 4/3 of the raw difference; u_L) and in resolve() reading it. Stage B therefore
calls the frozen resolve() on the frozen lattice dict beside every P3-AM9 call, and G-5 requires each difference
to be a lattice qualification lost under P3-AM9 for its bump term or its sequence uncertainty, reproduced exactly
by the frozen resolve() given P3-AM9's stated bump and the frozen u_seq (the counterfactual; outside review OR-4,
code review CR6-AM9-1): design D says the new floor changes no qualification, so a flip it causes is unexplained.
Stage C checks the rebuilt frozen references against the frozen code itself, whole summaries; any mismatch fails
G-5. Stage B also records each quantity's last resolve() inputs (its last resolve() call, the one its reference
comes from). The report trusts no stored derived value (re-check RC-3): from those inputs it re-derives the
lattice's stated bump (4/3 of the raw difference), u_seq, the frozen u_seq and u_L, and rebuilds the P3-AM9
reference, the frozen reference and the bump-only counterfactual itself; any disagreement with stage B's stored
values fails G-5, and only the rebuilt results explain a difference. Re-check 2 (RC2-1, RC2-2): every quantity is
either rebuilt from valid recorded inputs, with its stored summaries compared whole, or a pre-resolver refusal
re-verified from its context (redrawn from the dev seed); anything else fails G-5. A resolver-only change can
therefore be re-checked from the inputs without the studies.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import os
import sys
import time
import traceback
from pathlib import Path

from collections import Counter

from src.desk import options_adaptive as oa
from src.desk import options_greeks as G
from src.desk import options_math as om

from . import cases, controls_p3 as C, greek_reference as GR, regions_p3 as RG, run_p3, score_p3 as S

DEV_SEED = 20261026
FREEZE_PATH = Path(__file__).resolve().parent / "calibration" / "phase3-freeze.json"
APPENDIX_M = ("G2-dividends/940 G2-dividends/119 G4-negrate/180 G2-dividends/1423 G2-dividends/908 "
              "G5-extreme-vol/449 T1-near-boundary/440 G5-extreme-vol/285 G2-dividends/1075 G2-dividends/1180 "
              "G6-long/14 T1-near-boundary/349 G4-negrate/656 G2-dividends/1447 G4-negrate/1481 G2-dividends/1037 "
              "G2-dividends/863 G5-extreme-vol/232 G2-dividends/896 G2-dividends/1332 G3-carry-itm/565 "
              "G2-dividends/757 G2-dividends/1282 G2-dividends/1378 G2-dividends/303 G2-dividends/811 "
              "G2-dividends/1076 G2-dividends/475 G2-dividends/809 G3-carry-itm/180 G6-long/144").split()
SCAN = (G.VEGA, G.RHO, G.DIVIDEND)
WINDOW = (0.0215, 0.0315)     # stage A's diagnostic flag only (raw/tol near the 0.03/(4/3) bump threshold); no gate reads it
SAMPLE_EVERY = 30             # refcheck's fixed sample: every 30th in-domain context of the 1,080 set
REF_KEYS = ("status", "R", "u", "tol", "R_FD", "u_FD", "G_L", "u_L", "diff", "corroborated_by", "corroborators")
CMP_KEYS = ("status", "R", "u", "corroborated_by", "corroborators")    # G-5: what may not change unexplained


def refs_run(c) -> bool:
    """run_p3.one's condition for running the reference study."""
    return om.in_domain(c) is None and c.spot - c.pv() > 0 and c.days > 0


def remeasure_ids() -> set[str]:
    """C.7's dev re-measure set: the 1,080-context P3-AM8 set plus dev G5 indices 0-499."""
    return {c.id for c in cases.suite(DEV_SEED, 120, named=False)} | {f"G5-extreme-vol/{i}" for i in range(500)}


def dev_set() -> list[cases.Case]:
    out = list(cases.suite(DEV_SEED, 120, named=False))
    out += [cases.case(DEV_SEED, "G5-extreme-vol", i) for i in range(120, 500)]
    seen = {c.id for c in out}
    for cid in APPENDIX_M:
        g, i = cid.rsplit("/", 1)
        if cid not in seen:
            out.append(cases.case(DEV_SEED, g, int(i)))
    ids = [c.id for c in out]
    assert len(ids) == len(set(ids))
    return out


_W: dict = {}


def init(freeze: dict) -> None:
    from tests.fixtures import options_pre_am9 as frozen
    over = freeze["config"]
    _W.update(cfg=run_p3.greek_config(over), xcfg=run_p3.x_config(over), smooth=bool(over.get("smooth_divs", False)),
              regions=RG.Regions.from_json(freeze["regions"]), old=frozen.load(frozen.GREEKS),
              old_gr=frozen.load(frozen.REFERENCE))


def _view(a) -> list:
    return [a.status, a.value, a.estimate, a.reason, a.audit]


def _phase3(c, greeks_fn):
    real = G.greeks
    G.greeks = greeks_fn
    try:
        reg = _W["regions"]
        return oa.phase3(c, gcfg=_W["cfg"], xcfg=_W["xcfg"], x_region=reg.fd_role_region, g_region=reg.greek_region)
    finally:
        G.greeks = real


def _lattice_raw(c, name: str) -> dict:
    sp = GR.spec(c, name, _W["cfg"])
    if isinstance(sp, str):
        return {"status": sp}
    try:
        lat = GR.lattice_seq(GR.Runner(GR.RefBudget(), american=True, smooth_divs=_W["smooth"]), c, sp, tol=1.0)
    except GR.CapHit as e:
        return {"status": f"cap: {e}"}
    if lat["G"] is None:
        return {"status": "; ".join(lat["flags"])}
    tol = G.tolerance(name, lat["G"], c.spot)
    return {"G": lat["G"], "raw": lat["u_bump_raw"], "tol": tol, "raw_over_tol": lat["u_bump_raw"] / tol,
            "flagged": WINDOW[0] < lat["u_bump_raw"] / tol < WINDOW[1]}


def job(case_json: dict) -> dict:
    t0 = time.process_time()
    out = {"id": case_json["id"], "case": case_json}
    try:
        case = cases.Case.from_json(case_json)
        c = C.to_ctx(case)
        new = _phase3(c, G.greeks)
        old = _phase3(c, _W["old"].greeks)
        out["region"] = {g: _W["regions"].greek_region(c, g) for g in G.GREEKS}
        out["identity"] = {
            "tier2": new.tier2 == old.tier2, "price_status": new.price_status == old.price_status,
            "cross_check": new.cross_check == old.cross_check and new.cross_check.audit == old.cross_check.audit,
            "units_old": old.units, "units_new": new.units,
            "others": {g: _view(new.greeks[g]) == _view(old.greeks[g]) for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA)}}
        out["div_new"] = _view(new.greeks[G.DIVIDEND])
        out["div_old"] = _view(old.greeks[G.DIVIDEND])
        # the record the frozen scorer reads (score_p3.score_greek), built as run_p3.one builds it, dividend only
        in_domain = om.in_domain(c) is None and c.spot - c.pv() > 0
        a = new.greeks[G.DIVIDEND]
        srec = {"case": case_json, "regions": {G.DIVIDEND: out["region"][G.DIVIDEND]},
                "greeks": {G.DIVIDEND: {"status": a.status, "value": a.value, "estimate": a.estimate,
                                        "reason": a.reason}},
                "tier2_deep_exercise": new.tier2.audit.get("delta_rule") == "deep exercise",
                "bounds": C.bound_violations(c, new.tier2, new.greeks) if in_domain else [], "exact": {}, "refs": {}}
        if case.divs and in_domain and c.days > 0 and a.status != G.WITHHELD:
            if C.stencil_exempt(c, G.DIVIDEND, _W["cfg"]):
                srec["exact"][G.DIVIDEND] = C.exact(c, G.DIVIDEND)
            r = GR.references(c, _W["cfg"], quantities=(G.DIVIDEND,), smooth_divs=_W["smooth"])[G.DIVIDEND]
            lat = r.get("lattice") or {}
            srec["refs"][G.DIVIDEND] = {k: r.get(k) for k in ("status", "R", "u", "tol", "R_FD", "u_FD", "G_L", "u_L",
                                                              "diff", "corroborated_by")}
            out["ref"] = {"tol": r.get("tol"), "lattice_raw": lat.get("u_bump_raw")}
        out["score_rec"] = srec
        out["score"] = S.score_greek(srec, G.DIVIDEND)
        out["scan"] = {}
        if c.days > 0 and G.state_failure(c) is None:
            for name in SCAN:
                if name == G.DIVIDEND and not case.divs:
                    continue
                if name == G.DIVIDEND and "ref" in out and out["ref"]["lattice_raw"] is not None and out["ref"]["tol"]:
                    raw, tol = out["ref"]["lattice_raw"], out["ref"]["tol"]
                    out["scan"][name] = {"raw": raw, "tol": tol, "raw_over_tol": raw / tol,
                                         "flagged": WINDOW[0] < raw / tol < WINDOW[1], "from": "reference"}
                    continue
                out["scan"][name] = _lattice_raw(c, name)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["traceback"] = traceback.format_exc()[-2000:]
    out["cpu_s"] = time.process_time() - t0
    return out


def _summary(refs: dict) -> dict:
    out = {}
    for q, v in refs.items():
        lat = v.get("lattice") or {}
        out[q] = {**{k: v.get(k) for k in REF_KEYS},
                  "lattice": {k: lat.get(k) for k in ("G", "u_seq", "u_bump", "u_bump_raw", "u_L", "E", "flags")}}
    return out


def _old_lattice(lat: dict, tol: float) -> dict:
    """The frozen (03f08323) lattice_seq's return on the same solves: u_seq floored at REF_FLOOR·tol (tol the one
    lattice_seq was given), u_bump the raw half-bump difference, no u_L or u_bump_raw."""
    if lat.get("G") is None:
        return {"G": None, "u_seq": None, "u_bump": None, "flags": lat["flags"], "levels": lat["levels"],
                "values": lat["values"]}
    old = {k: v for k, v in lat.items() if k not in ("u_bump_raw", "u_L", "u_seq_frozen")}
    old["u_seq"] = max(_W["old_gr"].LATTICE_F * lat["E"], _W["old_gr"].REF_FLOOR * tol)
    old["u_bump"] = lat["u_bump_raw"]
    return old


F_KEYS = ("R", "u_ref", "u_bump", "flags", "tol")              # what resolve() reads of the FD side
Q_KEYS = ("G", "u_ref", "u_bump", "flags")                      # and of Q (qe.conditioned's verdict)
L_KEYS = ("G", "u_seq", "u_bump", "u_bump_raw", "u_L", "u_seq_frozen", "E", "flags")


def _inputs(tol: float, f: dict, lat: dict, q: dict | None, lat_tol: float) -> dict:
    """A resolve() call's inputs, enough to replay it without the study (a later resolver-only change)."""
    return {"tol": tol, "f": {k: f.get(k) for k in F_KEYS}, "lattice": {k: lat.get(k) for k in L_KEYS},
            "q": None if q is None else {k: q.get(k) for k in Q_KEYS}, "lattice_tol": lat_tol}


def replay(inp: dict, resolver=None) -> dict:
    """resolve() on recorded inputs (`resolver` defaults to this checkout's GR.resolve)."""
    return (resolver or GR.resolve)(inp["tol"], inp["f"], inp["lattice"], inp["q"])


def _frozen_reference():
    from tests.fixtures import options_pre_am9 as frozen
    return frozen.load(frozen.REFERENCE)


def lattice_derivation(name: str, inp: dict, old_gr) -> list[str]:
    """Re-check RC-3: the recorded lattice's derived values that disagree with their formulas from E, the raw
    half-bump difference and the tolerance lattice_seq was given (exact: the same float operations)."""
    lat, tl = inp["lattice"], inp.get("lattice_tol")
    if lat.get("G") is None:      # no value: every derived field must be null too (re-check RC2-2)
        return [k for k in ("u_seq", "u_bump", "u_bump_raw", "u_L", "u_seq_frozen", "E") if lat.get(k) is not None]
    if not isinstance(tl, (int, float)) or lat.get("E") is None or lat.get("u_bump_raw") is None:
        return ["missing"]
    want = {"u_seq": max(GR.LATTICE_F * lat["E"], GR.LATTICE_FLOOR.get(name, GR.REF_FLOOR) * tl),
            "u_seq_frozen": max(old_gr.LATTICE_F * lat["E"], old_gr.REF_FLOOR * tl),
            "u_bump": GR.LATTICE_BUMP_F * lat["u_bump_raw"]}
    want["u_L"] = want["u_seq"] + want["u_bump"]
    return [k for k, v in want.items() if not _same(lat.get(k), v)]


LAT_SUMMARY = ("G", "u_seq", "u_bump", "u_bump_raw", "u_L", "E", "flags")


NEW_SUMMARY_KEYS = frozenset(REF_KEYS) | {"lattice", "lattice_tol", "lattice_stricter_why"}   # stage B, studied
OLD_SUMMARY_KEYS = frozenset(REF_KEYS) | {"lattice"}           # stage B's frozen summary, and either refusal summary
INPUT_KEYS = frozenset(("tol", "f", "lattice", "q", "lattice_tol"))


# ── one strict, type-aware record schema (outside re-check RC4-1, RC4-2) ────────────────────────────────────────
# Every stage B and stage C record is checked against exactly what the writers (fulljob, refjob, _summary, _inputs,
# resolve()) produce, field by field and type by type, before anything is counted or compared: a value of the wrong
# type (JSON false for 0.0, "" for a list of flags), a negative uncertainty, a non-positive tolerance or a non-finite
# number makes the whole record malformed. Python's == treats False == 0.0 and 1 == 1.0, so every comparison G-5 and
# stage C make also goes through _same, which requires the same type at every level. The schema admits the nulls
# the writers can produce and nothing else.

class _P:
    """A named predicate on one value."""
    def __init__(self, what: str, ok):
        self.what, self.ok = what, ok


def _opt(p: _P) -> _P:
    return _P(p.what + " or null", lambda v: v is None or p.ok(v))


FIN = _P("a finite float", lambda v: type(v) is float and math.isfinite(v))
NONNEG = _P("a finite float >= 0", lambda v: type(v) is float and math.isfinite(v) and v >= 0.0)
POS = _P("a finite float > 0", lambda v: type(v) is float and math.isfinite(v) and v > 0.0)
COUNT = _P("an int >= 0", lambda v: type(v) is int and v >= 0)
NUM = _P("a finite number >= 0", lambda v: (type(v) is int and v >= 0) or NONNEG.ok(v))
STR = _P("a non-empty string", lambda v: type(v) is str and v != "")
STRS = _P("a list of strings", lambda v: type(v) is list and all(type(x) is str for x in v))
REASONS = _P("a non-empty list of non-empty strings",            # resolve() sets lattice_stricter_why only when
             lambda v: type(v) is list and v != [] and all(STR.ok(x) for x in v))   # it has one (CR17)
CORR_BY = _P("a non-empty list of distinct corroborator names",  # resolve() sets corroborated_by only when resolved
             lambda v: type(v) is list and v != [] and len(set(map(str, v))) == len(v)
             and all(x in ("Q", "lattice") for x in v))
BOOL = _P("a boolean", lambda v: type(v) is bool)
NULL = _P("null", lambda v: v is None)

_CORR = {"qualified": BOOL, "agrees": BOOL, "why": STRS}
REF_SPEC = {"status": STR, "R": _opt(FIN), "u": _opt(NONNEG), "tol": POS, "R_FD": FIN, "u_FD": NONNEG,
            "G_L": _opt(FIN), "u_L": _opt(NONNEG), "diff": _opt(NONNEG), "corroborated_by": _opt(CORR_BY),
            "corroborators": (None, {"Q": _CORR, "lattice": _CORR})}          # (None, spec): null or that record
LAT_NEW_SPEC = {"G": _opt(FIN), "u_seq": _opt(NONNEG), "u_bump": _opt(NONNEG), "u_bump_raw": _opt(NONNEG),
                "u_L": _opt(NONNEG), "E": _opt(NONNEG), "flags": STRS}
LAT_OLD_SPEC = {**LAT_NEW_SPEC, "u_bump_raw": NULL, "u_L": NULL}               # _old_lattice drops both
NEW_SPEC = {**REF_SPEC, "lattice": LAT_NEW_SPEC, "lattice_tol": POS, "lattice_stricter_why": _opt(REASONS)}
OLD_SPEC = {**REF_SPEC, "lattice": LAT_OLD_SPEC}
REFUSAL_SPEC = {**{k: NULL for k in REF_KEYS}, "status": STR, "lattice": {k: NULL for k in LAT_SUMMARY}}
INPUT_SPEC = {"tol": POS, "lattice_tol": POS,
              "f": {"R": FIN, "u_ref": NONNEG, "u_bump": NONNEG, "flags": STRS, "tol": POS},
              "lattice": {"G": _opt(FIN), "u_seq": _opt(NONNEG), "u_bump": _opt(NONNEG), "u_bump_raw": _opt(NONNEG),
                          "u_L": _opt(NONNEG), "u_seq_frozen": _opt(NONNEG), "E": _opt(NONNEG), "flags": STRS},
              "q": (None, {"G": _opt(FIN), "u_ref": _opt(NONNEG), "u_bump": _opt(NONNEG), "flags": STRS})}
WORK_SPEC = {"used": NONNEG, "cap": POS, "fd_solves": COUNT, "lattice_calls": COUNT, "q_cells": NUM, "secs": NONNEG}


def _schema_why(v, spec, what: str) -> list[str]:
    """Every way `v` departs from `spec` (exact keys, then each value), named by its path."""
    if isinstance(spec, tuple):                     # (None, record): null or that record
        return [] if v is None else _schema_why(v, spec[1], what)
    if isinstance(spec, dict):
        if type(v) is not dict:
            return [f"{what} is not a record"]
        if set(v) != set(spec):
            return [f"{what} has fields {sorted(map(str, set(v) ^ set(spec)))} wrong"]
        return [w for k in spec for w in _schema_why(v[k], spec[k], f"{what}.{k}")]
    if spec.ok(v):
        return []
    shown = repr(v)
    return [f"{what} is not {spec.what} (got {shown[:40] + '...' if len(shown) > 40 else shown})"]


def _same(a, b) -> bool:
    """Equal and of the same type at every level (RC4-1: JSON false is not 0.0, 1 is not 1.0)."""
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if type(a) is list:
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _studied(nv) -> bool:
    return type(nv) is dict and set(nv) == NEW_SUMMARY_KEYS


B_KEYS = frozenset(("id", "work", "cpu_s", "quantities", "old", "counterfactual", "resolve_inputs"))
C_KEYS = frozenset(("id", "work", "cpu_s", "quantities"))


def _top_why(x, keys: frozenset) -> list[str]:
    if type(x) is not dict:
        return ["the record is not a record"]
    if set(x) != keys:
        return [f"the record has fields {sorted(map(str, set(x) ^ keys))} wrong"]
    return (_schema_why(x["id"], STR, "id") + _schema_why(x["work"], WORK_SPEC, "work")
            + _schema_why(x["cpu_s"], NONNEG, "cpu_s"))


def stage_b_top_why(x) -> list[str]:
    """A stage B record's own fields: exactly what fulljob writes, its id, its work (mandatory metadata, as
    references() always returns it; RC4-5), its CPU time and four records, the inputs and counterfactuals keyed by
    exactly the studied quantities."""
    why = _top_why(x, B_KEYS)
    if why:
        return why
    for side in ("quantities", "old", "resolve_inputs", "counterfactual"):
        if type(x[side]) is not dict:
            why.append(f"{side} is not a record")
    if why:
        return why
    studied = {q for q, v in x["quantities"].items() if _studied(v)}
    for side in ("resolve_inputs", "counterfactual"):
        if set(x[side]) != studied:
            why.append(f"{side} is not for exactly the studied quantities")
    return why


def stage_b_quantity_why(x, q) -> list[str]:
    """One quantity of a stage B record whose own fields are sound (stage_b_top_why): its new and frozen summary,
    studied both ways or the same refusal shape both ways, and for a studied quantity its recorded call and
    counterfactual, every value of its type (RC4-1, RC4-2)."""
    nv, ov = x["quantities"].get(q), x["old"].get(q)
    if _studied(nv):
        return (_schema_why(nv, NEW_SPEC, f"{q} new summary") + _schema_why(ov, OLD_SPEC, f"{q} frozen summary")
                + _schema_why(x["resolve_inputs"].get(q), INPUT_SPEC, f"{q} recorded call")
                + _schema_why(x["counterfactual"].get(q), REF_SPEC, f"{q} counterfactual"))
    return _schema_why(nv, REFUSAL_SPEC, f"{q} new summary") + _schema_why(ov, REFUSAL_SPEC, f"{q} frozen summary")


def stage_b_record_why(x) -> list[str]:
    """A stage B record as a whole, before any quantity: its own fields (stage_b_top_why) and exactly the reference
    study's quantities both ways. A record that fails earns no credit for any quantity (CR17-AM9-1)."""
    why = stage_b_top_why(x)
    if why:
        return why
    if set(x["quantities"]) != set(GR.QUANTITIES) or set(x["old"]) != set(GR.QUANTITIES):
        why.append("the quantities are not exactly the reference study's")
    return why


def stage_b_why(x) -> list[str]:
    """The whole stage B record against the schema: its own fields, exactly the reference study's quantities both
    ways, and every quantity (completeness lists any record that fails)."""
    top = stage_b_top_why(x)
    if top:
        return top
    return stage_b_record_why(x) + [w for q in sorted(set(x["quantities"]) | set(x["old"])) for w in stage_b_quantity_why(x, q)]


def stage_c_why(x) -> list[str]:
    """A stage C record that did not fail is exactly what refjob writes: its id, work and CPU time, and for each
    quantity the frozen code's summary, a refusal (no FD value) or a studied frozen summary, every value of its
    type."""
    why = _top_why(x, C_KEYS)
    if why:
        return why
    qs = x["quantities"]
    if type(qs) is not dict or set(qs) != set(GR.QUANTITIES):
        return ["the quantities are not exactly the reference study's"]
    for q in GR.QUANTITIES:
        refused = type(qs[q]) is dict and qs[q].get("R_FD") is None
        why += _schema_why(qs[q], REFUSAL_SPEC if refused else OLD_SPEC, f"{q} frozen run")
    return why


def _keys_why(d, want, what: str) -> list[str]:
    if not isinstance(d, dict):
        return [f"{what} is not a record"]
    if set(d) != set(want):
        return [f"{what} has fields {sorted(set(d) ^ set(want))} wrong (stage B writes exactly {sorted(want)})"]
    return []


def _cpu_ok(v) -> bool:
    """A recorded CPU time is a finite, non-negative float or int (CR13-AM9: anything else is listed)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return 0.0 <= float(v) < float("inf")          # CR14-AM9-1: an oversized int does not convert
    except OverflowError:
        return False


def _ratio(a, b):
    """A diagnostic ratio of two finite numbers, or None: malformed stored values are listed, never a crash
    (CR12-AM9-1)."""
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (a, b)):
        return None
    try:
        r = a / b                   # CR13-AM9-2: an oversized int overflows; caught, never a crash
    except ArithmeticError:
        return None
    return r if math.isfinite(r) else None


def inputs_why(inp) -> list[str]:
    """Re-check RC2-1, RC3-3: a recorded resolve() call is exactly what stage B writes (_inputs): every field,
    explicit nulls included, numbers where numbers are read, and f's own tol equal to the call's."""
    why = _keys_why(inp, INPUT_KEYS, "the recorded call")
    if why:
        return why
    why += _keys_why(inp["f"], F_KEYS, "the recorded FD side") + _keys_why(inp["lattice"], L_KEYS,
                                                                          "the recorded lattice")
    if inp["q"] is not None:
        why += _keys_why(inp["q"], Q_KEYS, "the recorded Q side")
    for k in ("tol", "lattice_tol"):
        if type(inp[k]) is not float or not inp[k] > 0:
            why.append(f"the recorded {k} is not a positive number")
    if not why and not _same(inp["f"]["tol"], inp["tol"]):
        why.append("the recorded FD tol is not the call's tol")
    return why


def expected_refusal(cid: str, name: str, cfg) -> str | None:
    """Re-check RC3-1: the status references() gives `name` in the dev context `cid` before any solve (the state
    check, then the quantity's spec), redrawn from the dev seed and the id; None when the quantity is studied (it
    reaches resolve(), or stops at the work cap or a read outside the grid, which no record here may claim).
    Raises for an id that is not a dev context."""
    group, idx = cid.rsplit("/", 1)
    c = C.to_ctx(cases.case(DEV_SEED, group, int(idx)))
    bad = G.state_failure(c)
    if bad is not None or c.days == 0:
        return f"unresolved: {bad or G.R_EXPIRY}"
    sp = GR.spec(c, name, cfg)
    return f"unresolved: {sp}" if isinstance(sp, str) else None


def refusal_why(want: str, nv: dict, ov: dict) -> list[str]:
    """A refused quantity's stored summaries: stage B's exact fields, the same both ways, every value null except
    the status, which is the pre-solve refusal `want`."""
    why = _keys_why(nv, OLD_SUMMARY_KEYS, "the new summary") + _keys_why(ov, OLD_SUMMARY_KEYS, "the frozen summary")
    if why:
        return why
    why += _keys_why(nv["lattice"], LAT_SUMMARY, "the new lattice summary") + _keys_why(
        ov["lattice"], LAT_SUMMARY, "the frozen lattice summary")
    if why:
        return why
    if not _same(nv, ov):
        why.append("the refusal differs between the codes")
    if any(v is not None for k, v in nv.items() if k not in ("status", "lattice")) or any(
            v is not None for v in nv["lattice"].values()):
        why.append("a resolver field or lattice value on a refused quantity")
    if nv["status"] != want:
        why.append(f"the status is not the pre-resolver refusal {want!r}")
    return why


def frozen_lattice(inp: dict, old_gr) -> dict:
    """The frozen (03f08323) lattice_seq's return on the recorded study: u_seq = max(3E, 0.02·tol given), the raw
    bump, no u_bump_raw or u_L (as _old_lattice builds it in stage B)."""
    lat, tl = inp["lattice"], inp.get("lattice_tol")
    flags = list(lat.get("flags") or [])
    if lat.get("G") is None:
        return {"G": None, "u_seq": None, "u_bump": None, "flags": flags}
    return {"G": lat["G"], "u_seq": max(old_gr.LATTICE_F * lat["E"], old_gr.REF_FLOOR * tl),
            "u_bump": lat["u_bump_raw"], "E": lat["E"], "flags": flags}


def _ref_summary(res: dict, lat: dict) -> dict:
    """A resolve() result and its lattice as stage B's _summary stores them."""
    return {**{k: res.get(k) for k in REF_KEYS}, "lattice": {k: lat.get(k) for k in LAT_SUMMARY}}


def _stored_summary(v: dict) -> dict:
    return {**{k: v.get(k) for k in REF_KEYS}, "lattice": {k: (v.get("lattice") or {}).get(k) for k in LAT_SUMMARY}}


def rebuild(inp: dict, old_gr) -> tuple[dict, dict, dict]:
    """From one recorded resolve() call: the P3-AM9 reference (replay), the frozen reference (the frozen resolve()
    on the frozen lattice: u_seq = max(3E, 0.02·tol given), the raw bump) and the bump-only counterfactual (the
    frozen resolve() with only the bump stated as 4/3 of the raw difference), every value derived here."""
    lat, tl = inp["lattice"], inp.get("lattice_tol")
    if lat.get("G") is None:
        old_lat = {"G": None, "u_seq": None, "u_bump": None, "flags": list(lat.get("flags") or [])}
        cf_lat = old_lat
    else:
        old_lat = {"G": lat["G"], "u_seq": max(old_gr.LATTICE_F * lat["E"], old_gr.REF_FLOOR * tl),
                   "u_bump": lat["u_bump_raw"], "flags": list(lat.get("flags") or [])}
        cf_lat = {**old_lat, "u_bump": GR.LATTICE_BUMP_F * lat["u_bump_raw"]}
    new = replay(inp)
    old = old_gr.resolve(inp["tol"], inp["f"], old_lat, inp["q"])
    cf = old_gr.resolve(inp["tol"], inp["f"], cf_lat, inp["q"])
    return new, old, cf


def fulljob(case_json: dict) -> dict:
    """Stage B: the reference study as run_p3.one runs it (every quantity in its order under one shared budget, the
    frozen smoothing), with the P3-AM9 code; and the frozen code's references on the same studies.

    Nothing in `references` that decides what runs (pass 1, the pass 2 extensions, pass 3, the cap) reads the
    lattice's u_seq, u_bump or u_L or a resolve() result, and the solves are the same code, so the frozen run makes
    the same studies; it differs only in lattice_seq's arithmetic and in resolve() reading it. Each resolve() call
    is therefore also made with the frozen module's resolve() on the frozen lattice dict; a quantity's last call is
    the frozen reference's. Stage C checks this against the frozen code run whole."""
    t0 = time.process_time()
    out = {"id": case_json["id"]}
    lat_tol: dict = {}
    last_old: dict = {}
    last_cf: dict = {}
    last_in: dict = {}
    real_ls, real_res = GR.lattice_seq, GR.resolve

    def ls(r, c, sp, tol):
        lat = real_ls(r, c, sp, tol)
        lat_tol[id(lat)] = (sp.name, tol, lat)
        return lat

    def res(tol, f, lat, q=None):
        got = real_res(tol, f, lat, q)
        if lat is not None and id(lat) in lat_tol:
            name, tl, _ = lat_tol[id(lat)]
            old_lat = _old_lattice(lat, tl)
            # the frozen resolve()'s own fields replace every field the P3-AM9 resolve() returned (CR4-AM9-1): a
            # field only the new resolver set (e.g. corroborated_by) must not survive into the frozen reference
            last_old[name] = ({**_W["old_gr"].resolve(tol, f, old_lat, q), "lattice": old_lat}, tl, set(got))
            # the counterfactual (outside review OR-4, CR6-AM9-1): the frozen resolve() given P3-AM9's stated bump
            # and the frozen u_seq, i.e. E.2's change alone. A permitted difference must equal it on CMP_KEYS; a
            # flip the sequence floor causes (design D: none) does not, and stays unexplained.
            cf_lat = {**old_lat, "u_bump": lat["u_bump"]}
            last_cf[name] = _W["old_gr"].resolve(tol, f, cf_lat, q)
            last_in[name] = _inputs(tol, f, lat, q, tl)
        return got

    try:
        c = C.to_ctx(cases.Case.from_json(case_json))
        GR.lattice_seq, GR.resolve = ls, res
        try:
            refs = GR.references(c, _W["cfg"], smooth_divs=_W["smooth"])
        finally:
            GR.lattice_seq, GR.resolve = real_ls, real_res
        out["work"] = refs.pop("_work", None)
        new = _summary(refs)
        old, cfs, inputs = {}, {}, {}
        for q, v in refs.items():
            if q in last_old:
                o, tl, new_keys = last_old[q]
                study = {k: x for k, x in v.items() if k not in new_keys}   # fd, q, deep, deep3: the study as run
                old[q] = _summary({q: {**study, **o}})[q]
                new[q]["lattice_tol"] = tl
                new[q]["lattice_stricter_why"] = v.get("lattice_stricter_why")
                cfs[q] = {k: last_cf[q].get(k) for k in REF_KEYS}
                inputs[q] = last_in[q]
            else:
                old[q] = new[q]
        out["quantities"] = new
        out["old"] = old
        out["counterfactual"] = cfs
        out["resolve_inputs"] = inputs
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["traceback"] = traceback.format_exc()[-2000:]
    out["cpu_s"] = time.process_time() - t0
    return out


def refjob(case_json: dict) -> dict:
    """Stage C: the frozen (03f08323) reference code run whole, to check stage B's frozen references against."""
    t0 = time.process_time()
    out = {"id": case_json["id"]}
    try:
        c = C.to_ctx(cases.Case.from_json(case_json))
        old = _W["old_gr"].references(c, _W["cfg"], smooth_divs=_W["smooth"])
        out["work"] = old.pop("_work", None)
        out["quantities"] = _summary(old)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["traceback"] = traceback.format_exc()[-2000:]
    out["cpu_s"] = time.process_time() - t0
    return out


def _run(fn, todo: list[dict], path: Path, workers: int, freeze: dict) -> None:
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    done.add(json.loads(line)["id"])
                except json.JSONDecodeError:
                    pass
    todo = [c for c in todo if c["id"] not in done]
    print(f"{len(done)} done, {len(todo)} to run", flush=True)
    with mp.get_context("fork").Pool(workers, initializer=init, initargs=(freeze,)) as pool, path.open("a") as f:
        for rec in pool.imap_unordered(fn, todo, chunksize=1):
            f.write(json.dumps(rec) + "\n")
            f.flush()


def read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def read_opt(path: Path) -> list[dict]:
    return read(path) if path.exists() else []


def stage_b(r: dict) -> bool:
    """Stage B's contexts: every dev context whose references run (run_p3.one's condition)."""
    return "error" not in r and refs_run(C.to_ctx(cases.Case.from_json(r["case"])))


def needs_full(r: dict) -> bool:
    """G-1 and G-2's contexts: the dividend answered under the new code (FD route or exact), references run."""
    return (stage_b(r) and bool(r["case"]["divs"]) and r["div_new"][0] != G.WITHHELD
            and (r["id"] in remeasure_ids() or r["id"] in APPENDIX_M))


def sample_ids() -> list[str]:
    """Stage C's fixed sample: every 30th in-domain context of the 1,080 set, in suite order (outcome-blind)."""
    ids = [c.id for c in cases.suite(DEV_SEED, 120, named=False) if refs_run(C.to_ctx(c))]
    return ids[::SAMPLE_EVERY]


def git_head() -> str:
    import subprocess
    return subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


G4_FILE = "tests/test_options_greeks_am9.py"


def g4_nodes() -> list[str]:
    """The test nodes of G4_FILE at this checkout (pytest --collect-only)."""
    import subprocess
    root = Path(__file__).resolve().parents[2]
    got = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", G4_FILE],
                         cwd=root, capture_output=True, text=True, env={**os.environ, "FRED_API_KEY":
                                                                         os.environ.get("FRED_API_KEY", "x")})
    return sorted(x.strip() for x in got.stdout.splitlines() if x.startswith(G4_FILE + "::"))


def g4_evidence(path: Path | None, head: str | None = None, nodes: list[str] | None = None) -> dict:
    """G-4's unit tests (C.3): a log of `pytest -p no:cacheprovider -rA tests/test_options_greeks_am9.py` run at
    this checkout's commit, its first line `commit <sha>`. Passes when the commit is this checkout's, every test
    node the file has at this checkout is listed PASSED (-rA) and no other node is listed with any outcome, the
    collected count equals that node count, and the final summary is only `N passed` (CR3-AM9-3, CR4-AM9-2)."""
    import re
    if path is None or not path.exists():
        return {"pass": False, "why": "no G-4 test log"}
    head = git_head() if head is None else head
    nodes = g4_nodes() if nodes is None else sorted(nodes)
    text = path.read_text()
    first = text.splitlines()[0] if text else ""
    m = re.fullmatch(r"commit ([0-9a-f]{40})", first.strip())
    coll = re.search(r"^collected (\d+) items?$", text, re.M)
    summ = re.findall(r"^=+ (.*?) in [\d.]+s(?: \(.*\))? =+$", text, re.M)
    last = summ[-1] if summ else ""
    passed = re.match(r"(\d+) passed(?:, \d+ warnings?)?$", last)
    listed = re.findall(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (\S+::.*?)(?: - .*)?$", text, re.M)
    ok_nodes = sorted(n for st, n in listed if st == "PASSED")
    other = sorted(n for st, n in listed if st != "PASSED")
    missing = sorted(set(nodes) - set(ok_nodes))
    ok = bool(m and m.group(1) == head and nodes and coll and passed and int(coll.group(1)) == len(nodes)
              and int(passed.group(1)) == len(nodes) and ok_nodes == nodes and not other)
    return {"commit": m.group(1) if m else None, "expected_commit": head, "collected": int(coll.group(1)) if coll else None,
            "expected_nodes": len(nodes), "passed_nodes": len(ok_nodes), "missing_nodes": missing,
            "other_outcomes": other, "summary": last, "pass": ok}


def outcome(view: list) -> str:
    """The C.4 outcome of a dividend answer [status, value, estimate, reason, audit]."""
    st, _, _, reason, au = view
    if st != G.WITHHELD:
        return st
    if "level" in au:
        return f"base L{au['level']} refusal"
    if au.get("rule") == 2:
        return f"rule 2 at {au.get('bump_level')}"
    if au.get("rule") == 3:
        return "rule 3"
    if "bump_level" in au:
        return f"refusal at {au['bump_level']}"
    if reason == G.R_ESTIMATE:
        return "estimate above tolerance"
    return f"other: {reason}"


def _scored(r: dict, full: dict) -> tuple[dict, dict]:
    """The frozen scorer's outcome for the dividend, against stage B's reference (stage A's record otherwise)."""
    srec = json.loads(json.dumps(r["score_rec"]))
    f = ((full.get(r["id"]) or {}).get("quantities") or {}).get(G.DIVIDEND)
    srec["refs"] = {} if f is None else {G.DIVIDEND: {k: f.get(k) for k in REF_KEYS}}
    return srec, S.score_greek(srec, G.DIVIDEND)    # srec["exact"]: stage A's, as run_p3.one builds it


def report(recs: list[dict], fulls: list[dict], refs: list[dict], g4_log: Path | None = None) -> dict:
    F = G.DIVIDEND
    rm = remeasure_ids()
    want_ids = {c.id for c in dev_set()}
    # completeness (CR2-AM9-5, CR3-AM9-2): every dev context once with no error in stage A; every stage B context
    # once, no error, every quantity with a status both ways; every stage C sample context once, no error, every
    # quantity with a status. Checked on the raw records, before any dictionary is built.
    # CR13-AM9: a stage B or C line that is not a record with a string id is unreadable: listed, never a crash
    def readable(x) -> bool:
        return isinstance(x, dict) and isinstance(x.get("id"), str)
    unread_b, unread_c = [i for i, x in enumerate(fulls) if not readable(x)], [i for i, x in enumerate(refs) if not readable(x)]
    fulls, refs = [x for x in fulls if readable(x)], [x for x in refs if readable(x)]
    ids = [r["id"] for r in recs]
    errors = sorted(r["id"] for r in recs if "error" in r)
    dev = [r for r in recs if "error" not in r]

    def dups(xs):
        seen, out = set(), set()
        for x in xs:
            (out if x in seen else seen).add(x)
        return sorted(out)

    def quantities_ok(m: dict | None) -> bool:
        return isinstance(m, dict) and set(m) == set(GR.QUANTITIES) and all(
            isinstance(v, dict) and isinstance(v.get("status"), str) for v in m.values())

    b_ids, c_ids = [x["id"] for x in fulls], [x["id"] for x in refs]
    want_b = sorted(r["id"] for r in dev if stage_b(r))
    want_c = sample_ids()
    complete = {"stage_A_missing": sorted(want_ids - set(ids)), "stage_A_unexpected": sorted(set(ids) - want_ids),
                "stage_A_duplicates": dups(ids), "stage_A_errors": errors,
                "stage_B_missing": sorted(set(want_b) - set(b_ids)), "stage_B_unexpected": sorted(set(b_ids) - set(want_b)),
                "stage_B_unreadable": unread_b, "stage_C_unreadable": unread_c,
                "stage_B_duplicates": dups(b_ids), "stage_B_errors": sorted(x["id"] for x in fulls if "error" in x),
                "stage_B_incomplete": sorted(x["id"] for x in fulls if "error" not in x and not (
                    quantities_ok(x.get("quantities")) and quantities_ok(x.get("old")) and all(
                        isinstance(x.get("counterfactual"), dict) and isinstance(x.get("resolve_inputs"), dict)
                        and q in x["counterfactual"] and q in x["resolve_inputs"]
                        for q, v in x["quantities"].items() if v.get("lattice_tol") is not None))),
                "stage_C_missing": sorted(set(want_c) - set(c_ids)), "stage_C_unexpected": sorted(set(c_ids) - set(want_c)),
                "stage_C_duplicates": dups(c_ids), "stage_C_errors": sorted(x["id"] for x in refs if "error" in x),
                "stage_C_incomplete": sorted(x["id"] for x in refs if "error" not in x
                                             and not quantities_ok(x.get("quantities")))}
    complete["stage_B_bad_cpu"] = sorted(x["id"] for x in fulls if not _cpu_ok(x.get("cpu_s")))
    complete["stage_C_bad_cpu"] = sorted(x["id"] for x in refs if not _cpu_ok(x.get("cpu_s")))
    # RC4-1, RC4-2, RC4-5: the one strict schema, on every stage B and C record that did not fail
    malformed_b = {x["id"]: stage_b_why(x) for x in fulls if "error" not in x}
    malformed_c = {x["id"]: stage_c_why(x) for x in refs if "error" not in x}
    complete["stage_B_malformed"] = sorted(k for k, v in malformed_b.items() if v)
    complete["stage_C_malformed"] = sorted(k for k, v in malformed_c.items() if v)
    dup_b = set(complete["stage_B_duplicates"])
    # only sound, unique stage B records are read as references (G-1, G-2, stage C)
    full = {x["id"]: x for x in fulls if "error" not in x and not malformed_b[x["id"]] and x["id"] not in dup_b}
    complete["pass"] = not any(complete.values())
    # G-1: dividend sensitivities answered by the FD route, inside the frozen claim regions, re-measure set; scored by
    # the frozen scorer (score_p3.score_greek) against stage B's reference: covered = no fail, no straddle, no
    # coverage miss (|g - R| <= E)
    per_group: dict = {}
    fd_ret, scored, unscored, bad, exact_rows = [], [], [], [], []
    scores = {}
    unscorable = []
    for r in dev:
        if r["id"] in full and "error" not in full[r["id"]]:
            try:
                scores[r["id"]] = _scored(r, full)
            except Exception as e:       # CR13-AM9: a malformed stage B reference fails completeness, never a crash
                unscorable.append(f"{r['id']}: {type(e).__name__}: {e}")
    complete["stage_B_unscorable"] = unscorable
    complete["pass"] = not any(v for k, v in complete.items() if k != "pass")
    for r in dev:
        if r["id"] not in rm or r["id"] not in scores:
            continue
        _, sc = scores[r["id"]]
        if sc.get("outcome") != "returned" or not sc.get("in_region"):
            continue
        st, val, est, _, _ = r["div_new"]
        row = {"id": r["id"], "status": st, "value": val, "estimate": est, **{k: sc.get(k) for k in
               ("result", "reason", "R", "u", "tol", "source", "err_over_tol", "coverage_miss", "bound_violation")}}
        if row["R"] is not None and est:
            row["err_over_E"] = abs(val - row["R"]) / est
        if st != G.RETURNED:
            exact_rows.append(row)
            continue
        pg = per_group.setdefault(r["case"]["group"], {"returned": 0, "scored": 0, "unscored": 0, "not_covered": 0})
        fd_ret.append(row)
        pg["returned"] += 1
        if sc["result"] == "unscored":
            unscored.append(row)
            pg["unscored"] += 1
            continue
        scored.append(row)
        pg["scored"] += 1
        if sc["result"] != "pass" or sc["coverage_miss"]:
            bad.append(row)
            pg["not_covered"] += 1
    ex_scored = [x for x in exact_rows if x["result"] != "unscored"]
    g1 = {"returned": len(fd_ret), "scored": len(scored), "unscored": len(unscored),
          "unscored_share": len(unscored) / len(fd_ret) if fd_ret else None, "not_covered": bad,
          "unscored_rows": unscored,
          "largest_err_over_E": max((x.get("err_over_E") or 0.0 for x in scored), default=None),
          "largest_err_over_E_id": max(scored, key=lambda x: x.get("err_over_E") or 0.0)["id"] if scored else None,
          "per_group": per_group,
          "exact": {"answered": len(exact_rows), "scored": len(ex_scored),
                    "not_covered": [x for x in ex_scored if x["result"] != "pass" or x["coverage_miss"]]}}
    g1["pass"] = (complete["pass"] and len(scored) >= 300 and g1["unscored_share"] is not None
                  and g1["unscored_share"] <= 0.05 and not bad and not g1["exact"]["not_covered"])
    # G-2: the 31 preselected contexts: returned (FD route), stage B's reference resolved, covered
    by = {r["id"]: r for r in dev}
    g2rows = []
    for cid in APPENDIX_M:
        r = by.get(cid)
        if r is None or cid not in scores:
            g2rows.append({"id": cid, "ok": False,
                           "why": "no stage A record" if r is None else f"no stage B reference ({outcome(r['div_new'])})"})
            continue
        st, val, est, reason, _ = r["div_new"]
        srec, sc = scores[cid]
        ref = srec["refs"].get(F) or {}
        row = {"id": cid, "status": st, "reason": reason, "outcome": outcome(r["div_new"]),
               "ref_status": ref.get("status"), **{k: sc.get(k) for k in ("result", "err_over_tol", "coverage_miss")}}
        if sc.get("R") is not None and est:
            row["err_over_E"] = abs(val - sc["R"]) / est
        row["ok"] = (st == G.RETURNED and ref.get("status") == "resolved" and sc.get("result") == "pass"
                     and not sc.get("coverage_miss"))
        g2rows.append(row)
    g2 = {"rows": g2rows, "failed": [x["id"] for x in g2rows if not x["ok"]], "pass": all(x["ok"] for x in g2rows)}
    # G-3: re-measure set, returned under the frozen code, withheld under the new code (outside the claim region
    # both withhold, so the region needs no filter); by the outcome table of C.4
    base = [r for r in dev if r["id"] in rm and r["case"]["divs"]]
    old_ret = [r for r in base if r["div_old"][0] == G.RETURNED]
    newly = [r for r in old_ret if r["div_new"][0] == G.WITHHELD]
    g3 = {"old_returned": len(old_ret), "newly_withheld": len(newly),
          "share": len(newly) / len(old_ret) if old_ret else None,
          "by_outcome": dict(Counter(outcome(r["div_new"]) for r in newly)),
          "by_group": dict(Counter(r["case"]["group"] for r in newly)),
          "ids": [r["id"] for r in newly],
          "newly_returned": [r["id"] for r in base if r["div_old"][0] == G.WITHHELD and r["div_new"][0] == G.RETURNED],
          "new_outcomes_all": dict(Counter(outcome(r["div_new"]) for r in base))}
    g3["pass"] = complete["pass"] and g3["share"] is not None and g3["share"] <= 0.05
    # G-4: the C.3 unit tests (the log at this commit) and, beside them, identity on every dev context
    ident_bad = [r["id"] for r in dev if not (r["identity"]["tier2"] and r["identity"]["price_status"]
                                              and r["identity"]["cross_check"] and all(r["identity"]["others"].values()))]
    exact_changed = [r["id"] for r in dev if r["div_old"][0] in (G.EXACT_EXEMPT, G.EXACT_EXERCISED)
                     and r["div_old"] != r["div_new"]]
    ev = g4_evidence(g4_log)
    g4 = {"contexts": len(dev), "identity_failures": ident_bad, "exact_route_changes": exact_changed,
          "unit_tests": ev, "pass": complete["pass"] and ev["pass"] and not ident_bad and not exact_changed}
    # G-5: every dev reference (stage B: every in-domain context, every quantity), P3-AM9 against the frozen code on
    # the same studies; each difference must be a lattice qualification flip: qualified under the frozen code and
    # not under the new, for the new lattice's bump term (E.2) or its sequence floor. Stage C checks stage B's
    # frozen references against the frozen code run whole: any mismatch fails the gate.
    # Re-check RC-3: the report trusts no stored derived value. From each quantity's recorded resolve() inputs it
    # re-derives the lattice's stated values (u_bump = 4/3 of the raw difference, u_seq and the frozen u_seq from E
    # and the tolerance lattice_seq was given, u_L) and fails on any that disagree; it rebuilds the P3-AM9 reference
    # (replay), the frozen reference and the bump-only counterfactual itself, and fails where stage B's stored ones
    # differ. Re-check 2 (RC2-1, RC2-2): every resolver-produced result must have valid recorded inputs and be
    # rebuilt; a quantity without them is accepted only as a pre-resolver refusal re-verified here from its context
    # (no solve: the state check and the quantity's spec); the stored summaries are compared whole (every REF_KEY
    # and the lattice fields, expected nulls included), not only the registered fields.
    old_gr = _W.get("old_gr") or _frozen_reference()
    cfg = _W.get("cfg") or run_p3.greek_config(json.loads(FREEZE_PATH.read_text())["config"])
    diffs, unexplained, derivation_bad, rebuild_bad, replay_bad = [], [], [], [], []
    unverified, rebuilt, refusals, stricter = [], 0, 0, []
    acc = (diffs, unexplained, derivation_bad, rebuild_bad, replay_bad, unverified, stricter)
    for x in fulls:
        if "error" in x:
            continue
        # CR13-AM9: whatever else a record holds, a record that cannot be read whole is listed as unverified,
        # contributes nothing else and fails G-5 (fail-closed), never a crash
        if not _cpu_ok(x.get("cpu_s")):             # CR15-AM9-1: a record completeness rejects counts nothing here
            unverified.append({"id": x["id"], "quantity": None, "why": "the record's CPU time is not a finite number"})
            continue
        mark = (rebuilt, refusals, [len(v) for v in acc])
        try:
            # RC4-1, RC4-2, RC4-5: the strict schema decides credit before anything is counted. A record whose own
            # fields are unsound, or a duplicate of another record's context, earns no credit at all; a quantity
            # whose summaries, recorded call or counterfactual depart from it in any field or type earns none either
            own, top = stage_b_top_why(x), stage_b_record_why(x)   # CR17-AM9-1: the whole quantity set too
            credit_rec = not top and x["id"] not in dup_b
            if x["id"] in dup_b:
                unverified.append({"id": x["id"], "quantity": None, "why": "a duplicate record of this context"})
            for w in top:
                unverified.append({"id": x["id"], "quantity": None, "why": w})
            # CR12-AM9-1, CR13-AM9-1: a record or summary of the wrong shape is listed as unverified, never a crash
            qs, olds = x.get("quantities"), x.get("old")
            if not isinstance(qs, dict) or not all(isinstance(q, str) for q in qs):
                unverified.append({"id": x["id"], "quantity": None, "why": "the quantities are not a record"})
                continue
            # RC3-2: recorded inputs and counterfactuals belong to quantities only, and to studied ones (checked below)
            for side in ("resolve_inputs", "counterfactual"):
                if not isinstance(x.get(side), dict):
                    unverified.append({"id": x["id"], "quantity": None, "why": f"no {side} record"})
                else:
                    for q in sorted(map(str, set(x[side]) - set(qs))):
                        unverified.append({"id": x["id"], "quantity": q, "why": f"{side} for a quantity not studied"})
            if not isinstance(olds, dict):
                unverified.append({"id": x["id"], "quantity": None, "why": "the frozen summaries are not a record"})
                olds = {}
            for q in sorted(qs):
                nv, ov = qs[q], olds.get(q)
                if not isinstance(nv, dict) or not isinstance(ov, dict):
                    unverified.append({"id": x["id"], "quantity": q,
                                       "why": "a stored summary (new or frozen) is missing or not a record"})
                    continue
                ri, cfs = x.get("resolve_inputs"), x.get("counterfactual")
                ri, cfs = (ri if isinstance(ri, dict) else {}), (cfs if isinstance(cfs, dict) else {})
                inp = ri.get(q)
                stored_new, stored_old = {k: nv.get(k) for k in CMP_KEYS}, {k: ov.get(k) for k in CMP_KEYS}
                cf, lo, ln = None, {}, {}
                a_, b_ = stored_new, stored_old
                # re-check RC3-1: the dev context decides first whether the quantity is refused before any solve or
                # studied; RC3-2: only a studied quantity may carry recorded inputs and a counterfactual
                try:
                    want = expected_refusal(x["id"], q, cfg)
                except Exception as e:
                    unverified.append({"id": x["id"], "quantity": q, "why": f"not a dev context: {e}"})
                    continue
                qwhy = [] if own else stage_b_quantity_why(x, q)
                if want is not None:
                    why_not = refusal_why(want, nv, ov)
                    if q in ri or q in cfs:
                        why_not.append("a refused quantity carries recorded inputs or a counterfactual")
                    why_not = why_not or qwhy
                    if why_not:
                        unverified.append({"id": x["id"], "quantity": q, "why": "; ".join(why_not)})
                    elif credit_rec:
                        refusals += 1
                else:
                    why_not = (inputs_why(inp) + _keys_why(cfs.get(q), REF_KEYS, "the stored counterfactual")
                               + _keys_why(nv, NEW_SUMMARY_KEYS, "the new summary")
                               + _keys_why(ov, OLD_SUMMARY_KEYS, "the frozen summary"))
                    if not why_not:
                        why_not = (_keys_why(nv["lattice"], LAT_SUMMARY, "the new lattice summary")
                                   + _keys_why(ov["lattice"], LAT_SUMMARY, "the frozen lattice summary"))
                    why_not = why_not or qwhy           # every value of its type before it is replayed (RC4-2)
                    if not why_not:
                        try:
                            bad = lattice_derivation(q, inp, old_gr)
                            got_new, got_old, got_cf = rebuild(inp, old_gr)
                        except Exception as e:          # RC3-3: a malformed call is listed, never a crash
                            why_not = [f"the recorded call does not replay: {type(e).__name__}: {e}"]
                    if why_not:
                        unverified.append({"id": x["id"], "quantity": q, "why": "; ".join(why_not)})
                if want is None and not why_not:
                    if bad:
                        derivation_bad.append({"id": x["id"], "quantity": q, "fields": bad})
                    marks = (len(replay_bad), len(rebuild_bad))
                    a_, b_ = {k: got_new.get(k) for k in CMP_KEYS}, {k: got_old.get(k) for k in CMP_KEYS}
                    # every comparison is type-aware (RC4-1): _same, never ==
                    if (not _same(_ref_summary(got_new, inp["lattice"]), _stored_summary(nv))
                            or not _same(nv.get("lattice_tol"), inp.get("lattice_tol"))
                            or not _same(nv.get("lattice_stricter_why"), got_new.get("lattice_stricter_why"))):
                        replay_bad.append({"id": x["id"], "quantity": q})                          # CR10-AM9-1
                    stored_cf = cfs[q]
                    if (not _same(_ref_summary(got_old, frozen_lattice(inp, old_gr)), _stored_summary(ov))
                            or not _same({k: got_cf.get(k) for k in REF_KEYS},
                                         {k: stored_cf.get(k) for k in REF_KEYS})):               # CR10-AM9-2
                        rebuild_bad.append({"id": x["id"], "quantity": q})
                    # RC4-3: credit only for a quantity whose rebuild matched everything stored for it
                    rebuilt += credit_rec and not bad and marks == (len(replay_bad), len(rebuild_bad))
                    cf = {k: got_cf.get(k) for k in CMP_KEYS}
                    if got_new.get("lattice_stricter_why"):
                        stricter.append(f"{x['id']} {q}")
                    lo = (got_old.get("corroborators") or {}).get("lattice") or {}
                    ln = (got_new.get("corroborators") or {}).get("lattice") or {}
                    if bad:
                        cf = None                     # a mis-stated lattice explains nothing
                if _same(a_, b_):
                    continue
                why = [w for w in (ln.get("why") or []) if w.startswith("lattice ")]
                # explained only as a lattice qualification flip caused by E.2's stated bump alone, reproduced by the
                # frozen resolver given that bump and the frozen u_seq, all rebuilt here (OR-4, CR6-AM9-1, RC-3)
                flip = (bool(lo.get("qualified")) and not ln.get("qualified") and why == [GR.LATTICE_BUMP_WHY]
                        and cf is not None and _same(cf, a_))
                lat = inp["lattice"] if want is None and not why_not else {}
                d = {"id": x["id"], "quantity": q, "old": b_, "new": a_, "new_lattice_why": why,
                     "raw_over_tol": _ratio(lat.get("u_bump_raw"), nv.get("tol")),
                     "lattice_tol_over_tol": _ratio(nv.get("lattice_tol"), nv.get("tol")),
                     "cause": ("lattice qualification flip: " + "; ".join(why)) if flip else "unexplained"}
                diffs.append(d)
                if not flip:
                    unexplained.append(d)
        except Exception as e:
            rebuilt, refusals = mark[0], mark[1]
            for v, n in zip(acc, mark[2]):
                del v[n:]
            unverified.append({"id": x["id"], "quantity": None,
                               "why": f"the record cannot be read: {type(e).__name__}: {e}"})
    # stage C: the frozen code run whole against stage B's rebuild, the whole summary (every REF_KEY, u_L included,
    # and the lattice's G, u_seq, u_bump, E, flags; outside review OR-5)
    mismatch = []
    for x in refs:
        if "error" in x:
            continue
        if malformed_c[x["id"]]:                 # RC4-1: a malformed frozen run is a mismatch, never compared
            mismatch.append({"id": x["id"], "quantity": None, "frozen_run": None, "stage_B": None,
                             "why": malformed_c[x["id"]][:5]})
            continue
        if x["id"] not in full:
            continue
        qs, olds = x.get("quantities"), full[x["id"]].get("old")
        if not isinstance(qs, dict):
            mismatch.append({"id": x["id"], "quantity": None, "frozen_run": qs, "stage_B": None})
            continue
        for q, v in qs.items():
            st = (olds if isinstance(olds, dict) else {}).get(q) or {}
            if not _same(v, st):
                mismatch.append({"id": x["id"], "quantity": q, "frozen_run": v, "stage_B": st})
    g5 = {"contexts": len(full), "differences": diffs, "unexplained": unexplained,
          "by_cause": dict(Counter(d["cause"] for d in diffs)), "sample": want_c,
          "reconstruction_checked": len(refs), "reconstruction_mismatch": mismatch, "replay_mismatch": replay_bad,
          "derivation_mismatch": derivation_bad, "rebuild_mismatch": rebuild_bad,
          "rebuilt": rebuilt, "refusals_verified": refusals, "unverified": unverified,
          "quantities": sum(len(x["quantities"]) for x in fulls
                            if "error" not in x and isinstance(x.get("quantities"), dict)),
          "stricter_reason_only": sorted(stricter)}
    g5["pass"] = (complete["pass"] and not unexplained and not mismatch and not replay_bad and not derivation_bad
                  and not rebuild_bad and not unverified and rebuilt + refusals == g5["quantities"])
    cpu = {"stage_A": sum(r.get("cpu_s", 0.0) for r in recs) / 3600.0,
           "stage_B": sum(float(x["cpu_s"]) for x in fulls if _cpu_ok(x.get("cpu_s"))) / 3600.0,
           "stage_C": sum(float(x["cpu_s"]) for x in refs if _cpu_ok(x.get("cpu_s"))) / 3600.0}
    cpu["total"] = sum(cpu.values())
    gates = {"G-1": g1, "G-2": g2, "G-3": g3, "G-4": g4, "G-5": g5}
    return {"complete": complete, "cpu_hours": cpu, **gates, "pass": complete["pass"] and all(g["pass"] for g in gates.values())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("run", "fullrefs", "refcheck", "report"))
    ap.add_argument("--only-g1", action="store_true", help="fullrefs: only G-1 and G-2's contexts first")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids", help="comma-separated dev ids (a smoke run of chosen contexts)")
    ap.add_argument("--g4-log", help="report: the pytest log of tests/test_options_greeks_am9.py at this commit, "
                                     "its first line 'commit <sha>'")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    freeze = json.loads(FREEZE_PATH.read_text())
    if a.cmd == "run":
        todo = [c.to_json() for c in dev_set()][: a.limit]
        if a.ids:
            want = set(a.ids.split(","))
            todo = [c for c in todo if c["id"] in want]
        _run(job, todo, out / "gates.jsonl", a.workers, freeze)
        return 0
    recs = read(out / "gates.jsonl")
    dev = [r for r in recs if "error" not in r]
    if a.cmd == "fullrefs":
        todo = [r["case"] for r in dev if needs_full(r)] + [r["case"] for r in dev if stage_b(r) and not needs_full(r)]
        if a.only_g1:
            todo = [r["case"] for r in dev if needs_full(r)]
        if a.ids:
            todo = [c for c in todo if c["id"] in set(a.ids.split(","))]
        _run(fulljob, todo, out / "fullrefs.jsonl", a.workers, freeze)
        return 0
    fulls = read_opt(out / "fullrefs.jsonl")
    if a.cmd == "refcheck":
        want = set(a.ids.split(",")) if a.ids else set(sample_ids())
        _run(refjob, [r["case"] for r in dev if r["id"] in want], out / "refcheck.jsonl", a.workers, freeze)
        return 0
    refs = read_opt(out / "refcheck.jsonl")
    rep = report(recs, fulls, refs, Path(a.g4_log) if a.g4_log else None)
    (out / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps({k: (v["pass"] if isinstance(v, dict) and "pass" in v else v) for k, v in rep.items()},
                     default=str))
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())

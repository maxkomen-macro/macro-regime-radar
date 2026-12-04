"""Design amendment P3-AM9 change 1: the dividend sensitivity served at L2s = (2·m2, p2) with a split space/time
estimate (src/desk/options_greeks.py `_dividend`; design-P3-AM9-5.md sections C.1–C.4, tests I-1 to I-5).

Stub solvers give each level (a, b) = (log2 m/m1, log2 per_day/p1) a known sensitivity, so the served value and the
estimate can be checked exactly; dev contexts (seed 20261026, bench-generated, invented) check the bit identity of
everything the change must leave alone against the frozen 03f08323 copy (tests/fixtures/options_pre_am9)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from scripts.options_bench import cases, run_p3
from scripts.options_bench import controls_p3 as C
from src.desk import options_adaptive as oa
from src.desk import options_fd as fd
from src.desk import options_greeks as G
from src.desk import options_math as om
from tests.fixtures import options_pre_am9 as frozen

OLD = frozen.load(frozen.GREEKS)
FREEZE = json.loads(Path("scripts/options_bench/calibration/phase3-freeze.json").read_text())
CFG = run_p3.greek_config(FREEZE["config"])
TOL = 2.5e-3
FAR = 1e9            # a free value nowhere near the exercise value: rule 2's zone test never fires
FULL = {"L2", "L2s", "L2st", "L2s_half", "h", "tol", "space", "time", "bump"}


def ctx(is_call=False, spot=100.0, strike=110.0, days=120, rho=0.04, q=0.0, sigma=0.3, divs=((30, 1.2),)):
    return om.Context(is_call, spot, strike, days, rho, q, sigma, tuple(divs))


C0 = ctx()


def _level(run, k):
    l1, lv = run.levels[0], run.levels[k]
    return round(math.log2(lv.m / l1.m)), round(math.log2(lv.per_day / l1.per_day))


def stub(monkeypatch, sens, q=0.0, calls=None, hook=None):
    """Replace `_bump_state`: at level (a, b) the value is sens(a, b)·x + q·x³ with x the bump of D_1, so the
    central difference at h is sens(a, b) + q·h². `hook(k, x)` may return a refusal or a read instead. Other
    Greeks' bump states (D_1 unmoved) are read for real."""
    real = G._bump_state

    def fake(run, s, k):
        j = G.next_dividend(run.c)
        x = s.divs[j][1] - run.c.divs[j][1]
        if x == 0.0:                                          # another Greek's bump state: the real read
            return real(run, s, k)
        if calls is not None:
            calls.append((k, abs(x)))
        if hook is not None:
            got = hook(k, x)
            if got is not None:
                return got
        a, b = _level(run, k)
        return G._Read(sens(a, b) * x + q * x ** 3, False, FAR)
    monkeypatch.setattr(G, "_bump_state", fake)


def div(c=C0, **k):
    return G.greeks(c, **k)[G.DIVIDEND]


# ── I-1: served value and estimate ────────────────────────────────────────────────────────────────────────────────

def test_the_dividend_sensitivity_is_last_and_served_from_l2s_with_the_split_estimate(monkeypatch):
    assert G.GREEKS[-1] == G.DIVIDEND and G.VERSION == "greeks-p3.1"
    sens = lambda a, b: -0.4 + 1e-4 * 2.0 ** -a + 2e-5 * 2.0 ** -b
    q = 0.5
    stub(monkeypatch, sens, q)
    got = div()
    h = G.bump_size(C0, G.DIVIDEND, G.GreekConfig())
    g = {lv: sens(*lv) + q * h * h for lv in ((1, 1), (2, 1), (2, 2))}
    half = sens(2, 1) + q * h * h / 4.0
    space, time_, bump = abs(g[2, 1] - g[1, 1]), abs(g[2, 2] - g[2, 1]), abs(g[2, 1] - half)
    est = max(2.0 * (space + time_), 0.1 * TOL) + 4.0 / 3.0 * bump
    assert got.status == G.RETURNED and got.reason is None
    assert got.value == pytest.approx(g[2, 1], rel=1e-9)
    assert got.estimate == pytest.approx(est, rel=1e-6)
    assert set(got.audit) == FULL
    a = got.audit
    assert a["L2s"] == got.value and a["h"] == h and a["tol"] == TOL
    assert (a["space"], a["time"], a["bump"]) == pytest.approx((space, time_, bump), rel=1e-6)


def test_the_factor_and_floor_come_from_the_config(monkeypatch):
    stub(monkeypatch, lambda a, b: -0.4 + 1e-4 * 2.0 ** -a)
    for f in (2.0, 3.0):
        cfg = G.GreekConfig(factors=tuple((g, f) for g in G.GREEKS))
        a = div(cfg=cfg).audit
        got = div(cfg=cfg)
        assert got.estimate == pytest.approx(max(f * (a["space"] + a["time"]), 0.1 * TOL) + 4 / 3 * a["bump"])


# ── I-2: the cancellation of F1, and a time error that appears only at the finer space level ─────────────────────

def test_a_time_error_that_cancels_the_space_error_at_l1_is_still_covered(monkeypatch):
    s, t = 2e-3, -2e-3 * 2.0 / 3.0                        # L2 − L1 = 0: the Phase 3 F1 mechanism
    truth = -0.4
    sens = lambda a, b: truth + s * 2.0 ** -a + t * 4.0 ** -b
    old_e = max(2.0 * abs(sens(1, 1) - sens(0, 0)), 0.1 * TOL)
    assert abs(sens(1, 1) - truth) > old_e                  # the frozen estimate at L2 misses this stub
    stub(monkeypatch, sens)
    got = div()
    assert got.status == G.RETURNED and abs(got.value - truth) <= got.estimate


def test_a_time_error_seen_only_at_l2s_is_measured_at_the_served_grid(monkeypatch):
    truth = -0.4
    sens = lambda a, b: truth + 4e-4 * 2.0 ** -a + (1e-3 * 2.0 ** -b if a >= 2 else 0.0)
    assert sens(1, 2) == sens(1, 1)                         # time measured at L2 would see nothing
    stub(monkeypatch, sens)
    got = div()
    assert got.audit["time"] == pytest.approx(abs(sens(2, 2) - sens(2, 1)))
    assert got.status == G.RETURNED and abs(got.value - truth) <= got.estimate


# ── I-3: order, rules and refusals (C.2), each with its record (C.4) ─────────────────────────────────────────────

SENS = lambda a, b: -0.4 + 1e-4 * 2.0 ** -a


def _ks(calls):
    return sorted({k for k, _ in calls})


@pytest.mark.parametrize("k,half,refusal,reason,name,extra", [
    (1, False, fd.Refused(fd.R_WORK, "9 units with 1 of 5 used"), G.R_WORK, "L2", {"detail": "9 units with 1 of 5 used"}),
    (2, False, G._ReadRefused(G.R_READ, "ln X_0 outside"), G.R_READ, "L2s", {"detail": "ln X_0 outside"}),
    (2, True, G._ReadRefused("price at or below", "", shifted=True), f"{G.R_FD}: price at or below", "L2s",
     {"shifted_state": True}),
    (3, False, fd.Refused("penalty iteration", ""), f"{G.R_FD}: penalty iteration", "L2st", {}),
])
def test_a_refusal_at_a_dividend_level_withholds_with_the_level_named(monkeypatch, k, half, refusal, reason, name, extra):
    h = G.bump_size(C0, G.DIVIDEND, G.GreekConfig())
    hh = h / 2.0 if half else h
    calls = []
    stub(monkeypatch, SENS, calls=calls,
         hook=lambda kk, x: refusal if kk == k and math.isclose(abs(x), hh) else None)
    got = div()
    assert got.status == G.WITHHELD and got.reason == reason and got.value is None and got.estimate is None
    assert got.audit == {"bump_level": name, "h": hh, **extra}
    assert max(_ks(calls)) == k                              # nothing after the refusing step was solved


@pytest.mark.parametrize("k,name", [(1, "L2"), (2, "L2s")])
def test_rule_2_is_checked_on_the_l2_and_the_l2s_pairs(monkeypatch, k, name):
    calls = []
    flips = iter([True, False])
    stub(monkeypatch, SENS, calls=calls,
         hook=lambda kk, x: G._Read(SENS(*(1, 1)) * x, next(flips), FAR) if kk == k else None)
    got = div()
    h = G.bump_size(C0, G.DIVIDEND, G.GreekConfig())
    assert got.reason == G.R_NEAR and got.audit == {"rule": 2, "bump_level": name, "h": h}
    assert max(_ks(calls)) == k


def test_rule_2_at_l2s_reads_the_zone_against_the_base_exercise_value(monkeypatch):
    c = C0
    ex_now = -(c.spot - c.strike)                            # a put: sgn·(S − K), the base's unclipped value
    stub(monkeypatch, SENS, hook=lambda kk, x: G._Read(0.0, False, ex_now) if kk == 2 else None)
    got = div(c)
    assert got.reason == G.R_NEAR and got.audit["bump_level"] == "L2s"


def test_rule_3_is_checked_on_l2s_before_the_time_level(monkeypatch):
    calls = []
    stub(monkeypatch, SENS, q=1e6, calls=calls)              # q·h² ≫ tol: unstable under the bump
    got = div()
    h = G.bump_size(C0, G.DIVIDEND, G.GreekConfig())
    assert got.reason == G.R_UNSTABLE and set(got.audit) == {"rule", "L2s", "L2s_half", "h", "tol"}
    assert got.audit["rule"] == 3 and got.audit["h"] == h and abs(got.audit["L2s"] - got.audit["L2s_half"]) > TOL
    assert 3 not in _ks(calls)


def test_an_estimate_above_the_tolerance_withholds_with_the_full_audit(monkeypatch):
    stub(monkeypatch, lambda a, b: -0.4 + 4e-3 * 2.0 ** -a)
    got = div()
    assert got.status == G.WITHHELD and got.reason == G.R_ESTIMATE and got.value is None
    assert got.estimate > TOL and set(got.audit) == FULL


def test_a_base_refusal_keeps_its_integer_level_and_a_bump_outside_the_domain_keeps_no_audit(monkeypatch):
    got = G.greeks(C0, budget=fd.Budget(1))[G.DIVIDEND]
    assert got.reason == G.R_WORK and got.audit == {"level": 1}
    real = G._stencil_states
    monkeypatch.setattr(G, "_stencil_states", lambda c, g, cfg: None if g == G.DIVIDEND else real(c, g, cfg))
    calls = []
    stub(monkeypatch, SENS, calls=calls)
    got = div()
    assert got.reason == G.R_BUMP_DOMAIN and got.audit == {} and calls == []


# ── I-4: bit identity of everything else against the frozen code (C.3) ──────────────────────────────────────────

DEV = [("G2-dividends", 4), ("G5-extreme-vol", 3), ("G5-extreme-vol", 1), ("G3-carry-itm", 7), ("T1-near-boundary", 1)]


def _view(a):
    return (a.status, a.value, a.estimate, a.reason, a.audit)


def _same_solve(x, y):
    assert type(x) is type(y)
    if isinstance(x, fd.Refused):
        assert (x.reason, x.detail) == (y.reason, y.detail)
        return
    assert (x.value, x.delta, x.level, x.units) == (y.value, y.delta, y.level, y.units)
    assert x.grids.keys() == y.grids.keys()
    for k in x.grids:
        assert np.asarray(x.grids[k]).tobytes() == np.asarray(y.grids[k]).tobytes(), k


def _dev(group, i):
    return C.to_ctx(cases.case(20261026, group, i))


@pytest.mark.parametrize("group,i", DEV)
def test_greeks_other_than_the_dividend_fd_route_are_bit_identical_to_the_frozen_code(group, i):
    c = _dev(group, i)
    new, old = G.greeks(c, CFG), OLD.greeks(c, CFG)
    for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA):
        assert _view(new[g]) == _view(old[g]), g
    if new[G.DIVIDEND].status != G.RETURNED and new[G.DIVIDEND].status != G.WITHHELD:
        assert _view(new[G.DIVIDEND]) == _view(old[G.DIVIDEND])      # exempt and exercised-now: unchanged
    assert new["_fd"] == old["_fd"]
    assert new["_base"].keys() == old["_base"].keys()
    for k in new["_base"]:
        _same_solve(new["_base"][k], old["_base"][k])


@pytest.mark.parametrize("group,i", DEV[:3])
def test_phase3_tier2_price_and_cross_check_are_identical(monkeypatch, group, i):
    c = _dev(group, i)
    new = oa.phase3(c, gcfg=CFG)
    monkeypatch.setattr(G, "greeks", OLD.greeks)
    old = oa.phase3(c, gcfg=CFG)
    assert new.tier2 == old.tier2 and new.price_status == old.price_status
    assert new.cross_check == old.cross_check and new.cross_check.audit == old.cross_check.audit
    for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA):
        assert _view(new.greeks[g]) == _view(old.greeks[g])


@pytest.mark.parametrize("group,i", [("G2-dividends", 4), ("G5-extreme-vol", 3)])
def test_at_the_work_cap_only_the_dividend_sensitivity_changes(group, i):
    c = _dev(group, i)
    old = OLD.greeks(c, CFG)
    cap = old["_units"]                                       # enough for everything the frozen code solved
    new = G.greeks(c, CFG, budget=fd.Budget(cap))
    for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA):
        assert _view(new[g]) == _view(old[g]), g
    a = new[G.DIVIDEND]
    assert a.status == G.WITHHELD and a.reason == G.R_WORK and a.audit["bump_level"] in ("L2s", "L2st")
    assert new["_units"] <= cap                               # precharged: nothing ran past the cap


# ── I-5: the persisted record keeps every key of C.4 ───────────────────────────────────────────────────────────────

def test_the_record_keeps_every_dividend_audit_key_and_leaves_other_greeks_as_before():
    rows = [G.GreekAnswer(G.DIVIDEND, G.RETURNED, -0.4, 1e-4, None, {k: 1.0 for k in FULL}),
            G.GreekAnswer(G.DIVIDEND, G.WITHHELD, None, None, G.R_WORK, {"level": 2}),
            G.GreekAnswer(G.DIVIDEND, G.WITHHELD, None, None, G.R_WORK,
                          {"bump_level": "L2st", "h": 0.01, "detail": "x", "shifted_state": True}),
            G.GreekAnswer(G.DIVIDEND, G.WITHHELD, None, None, G.R_NEAR, {"rule": 2, "bump_level": "L2s", "h": 0.01}),
            G.GreekAnswer(G.DIVIDEND, G.WITHHELD, None, None, G.R_UNSTABLE,
                          {"rule": 3, "L2s": 1.0, "L2s_half": 2.0, "h": 0.01, "tol": TOL})]
    for a in rows:
        assert run_p3.greek_record(G.DIVIDEND, a) == {"status": a.status, "value": a.value, "estimate": a.estimate,
                                                      "reason": a.reason, "audit": a.audit}
    v = G.GreekAnswer(G.VEGA, G.WITHHELD, None, None, G.R_WORK, {"level": 2, "h": 0.01})
    assert run_p3.greek_record(G.VEGA, v)["audit"] == {"h": 0.01}          # today's whitelist, unchanged


def test_run_p3_one_and_the_held_out_record_carry_the_finer_grid_audit():
    case = cases.case(20261026, "G2-dividends", 4)
    rec = run_p3.one((case.to_json(), None, False, False, FREEZE["config"]))
    a = rec["greeks"][G.DIVIDEND]
    assert rec["versions"]["greeks"] == "greeks-p3.1"
    assert a["status"] == G.RETURNED and set(a["audit"]) == FULL and a["value"] == a["audit"]["L2s"]


# ── code review CR-AM9-4: the exact routes taken unconditionally, European mode and C1 ─────────────────────────────

EXEMPT_CASE = cases.Case("syn-exempt/1", "G2-dividends", "random", True, 100.0, 110.0, 120, 0.04, 0.0, 0.3, ((60, 0.01),))
EXERCISED = ("G3-carry-itm", 7)                               # a dev context whose dividend is exercised now


@pytest.mark.parametrize("which,status,route", [("exempt", G.EXACT_EXEMPT, "exempt"),
                                                ("exercised", G.EXACT_EXERCISED, "exercised now")])
def test_the_exact_routes_are_taken_and_unchanged(which, status, route):
    c = C.to_ctx(EXEMPT_CASE) if which == "exempt" else _dev(*EXERCISED)
    new, old = G.greeks(c, CFG)[G.DIVIDEND], OLD.greeks(c, CFG)[G.DIVIDEND]
    assert new.status == status and new.audit == {"route": route}          # never regressed to withheld
    assert _view(new) == _view(old)


@pytest.mark.parametrize("group,i", DEV)
def test_in_european_mode_everything_but_the_dividend_fd_route_is_bit_identical(group, i):
    c = _dev(group, i)
    new, old = G.greeks(c, CFG, american=False), OLD.greeks(c, CFG, american=False)
    for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA):
        assert _view(new[g]) == _view(old[g]), g
    assert new["_fd"] == old["_fd"] and new["_base"].keys() == old["_base"].keys()
    for k in new["_base"]:
        _same_solve(new["_base"][k], old["_base"][k])


@pytest.mark.parametrize("group,i", DEV[:3])
def test_c1_rows_other_than_the_dividend_are_identical(monkeypatch, group, i):
    c = _dev(group, i)
    new = C.c1(c, CFG)
    monkeypatch.setattr(G, "greeks", OLD.greeks)
    old = C.c1(c, CFG)
    for g in (G.GAMMA, G.VEGA, G.RHO, G.THETA):
        assert new[g] == old[g], g


# ── code review CR-AM9-3/4: every C.4 outcome, from the producer through both persisted records ─────────────────

from scripts.options_bench import heldout_p3 as H                    # noqa: E402

CASE = cases.case(20261026, "G2-dividends", 4)
NODIV = cases.Case("syn-nodiv/1", "G2-dividends", "random", False, 100.0, 110.0, 120, 0.04, 0.0, 0.3, ())
OUTSIDE = cases.Case("syn-out/1", "G2-dividends", "random", False, 100.0, 110.0, 120, 0.04, 0.0, 1.75,
                     ((30, 1.0),))                                   # in the domain, between the sampled sigma bands


def _syn(tag, **k):
    base = dict(is_call=False, spot=100.0, strike=110.0, days=120, rho=0.04, q=0.0, sigma=0.3, divs=((30, 1.0),))
    base.update(k)
    return cases.Case(f"syn-{tag}/1", "G2-dividends", "random", base["is_call"], base["spot"], base["strike"],
                      base["days"], base["rho"], base["q"], base["sigma"], tuple(base["divs"]))


L1_UNITS = 184884                     # CASE's base L1 solve under the frozen configuration (L2 needs 738,792 more)


def _outcome(monkeypatch, name):
    """(case, config overrides, expected): the producer set up to end in C.4 outcome `name`. `expected` gives the
    status, the reason and the exact audit (every key present with its value, or a callable check of the value)."""
    h = G.bump_size(C.to_ctx(CASE), G.DIVIDEND, CFG)
    W = G.WITHHELD
    if name == "no dividend owed":
        return NODIV, {}, (W, G.R_NO_DIVIDEND, {})
    if name == "outside a region":
        return OUTSIDE, {}, (W, "outside the sampled region", {})
    if name == "input failure":
        return _syn("inp", spot=-100.0), {}, (W, G.R_INPUT, {"detail": "the price, strike and volatility must be positive"})
    if name == "at expiry":
        return _syn("exp", days=0, divs=()), {}, (W, G.R_EXPIRY, {})
    if name == "outside the domain":
        return _syn("dom", sigma=9.0), {}, (W, G.R_DOMAIN, {"detail": "volatility outside 0.1% to 500%"})
    if name == "exempt":
        return EXEMPT_CASE, {}, (G.EXACT_EXEMPT, None, {"route": "exempt"})
    if name == "exercised now":
        return cases.case(20261026, *EXERCISED), {}, (G.EXACT_EXERCISED, None, {"route": "exercised now"})
    if name == "bump domain":
        real = G._stencil_states
        monkeypatch.setattr(G, "_stencil_states", lambda c, g, cfg: None if g == G.DIVIDEND else real(c, g, cfg))
        return CASE, {}, (W, G.R_BUMP_DOMAIN, {})
    if name == "base L1":
        return CASE, {"work_cap": 1}, (W, G.R_WORK, {"level": 1})
    if name == "base L2":
        return CASE, {"work_cap": L1_UNITS}, (W, G.R_WORK, {"level": 2})
    if name.startswith("refusal at "):
        where = name.split()[-1]
        half = where == "L2s/2"
        k = {"L2": 1, "L2s": 2, "L2s/2": 2, "L2st": 3}[where]
        hh = h / 2.0 if half else h
        stub(monkeypatch, SENS, hook=lambda kk, x: G._ReadRefused("price at or below", "why", shifted=True)
             if kk == k and math.isclose(abs(x), hh) else None)
        return CASE, {}, (W, f"{G.R_FD}: price at or below",
                          {"bump_level": "L2s" if half else where, "h": hh, "detail": "why", "shifted_state": True})
    if name.startswith("rule 2 at "):
        where = name.split()[-1]
        k = {"L2": 1, "L2s": 2}[where]                                          # up exercised, down not: rule 2
        stub(monkeypatch, SENS, hook=lambda kk, x: G._Read(SENS(1, 1) * x, x > 0, FAR) if kk == k else None)
        return CASE, {}, (W, G.R_NEAR, {"rule": 2, "bump_level": where, "h": h})
    if name == "rule 3":
        stub(monkeypatch, SENS, q=1e6)
        return CASE, {}, (W, G.R_UNSTABLE, {"rule": 3, "h": h, "tol": TOL, "L2s": lambda v: isinstance(v, float),
                                            "L2s_half": lambda v: isinstance(v, float)})
    full = {k: (lambda v: isinstance(v, float)) for k in FULL}
    if name == "estimate above tolerance":
        stub(monkeypatch, lambda a, b: -0.4 + 8e-3 * 2.0 ** -a)            # space 2e-3: E = 2·2e-3 > tol
        return CASE, {}, (W, G.R_ESTIMATE, {**full, "h": h, "tol": TOL})
    stub(monkeypatch, SENS)
    return CASE, {}, (G.RETURNED, None, {**full, "h": h, "tol": TOL})


OUTCOMES = ["no dividend owed", "outside a region", "input failure", "at expiry", "outside the domain", "exempt",
            "exercised now", "bump domain", "base L1", "base L2", "refusal at L2", "refusal at L2s",
            "refusal at L2s/2", "refusal at L2st", "rule 2 at L2", "rule 2 at L2s", "rule 3",
            "estimate above tolerance", "returned"]


def _held_out_record(monkeypatch, case, over):
    """The held-out runner's case record (heldout_p3.case_job), its references replaced by cheap stand-ins: only
    the stored Greek records are under test here."""
    monkeypatch.setattr(run_p3.GR, "references", lambda *a, **k: {"_work": 0})
    monkeypatch.setattr(run_p3.reference, "reference", lambda case: {
        "value": {"status": "x", "ref": 0.0, "u": 0.0, "tol": 0.0}, "delta": {}})
    from tests.fixtures import options_pre_phase3 as p3frozen
    monkeypatch.setattr(H, "_W", {"over": over, "cfg": run_p3.greek_config(over), "xcfg": run_p3.x_config(over),
                                  "regions": FREEZE["regions"], "repeat_every": 10 ** 9,
                                  "regions_obj": run_p3.Regions.from_json(FREEZE["regions"]),
                                  "p21": p3frozen.load(H.P21_FILE, H.P21_BLOB)})
    return H.case_job({"case": case.to_json()})


@pytest.mark.parametrize("name", OUTCOMES)
def test_every_dividend_outcome_keeps_its_audit_in_run_p3_one_and_the_held_out_record(monkeypatch, name):
    case, extra, (status, reason, audit) = _outcome(monkeypatch, name)
    over = {**FREEZE["config"], **extra}
    cfg = run_p3.greek_config(over)
    reg = run_p3.Regions.from_json(FREEZE["regions"])
    a = oa.phase3(C.to_ctx(case), gcfg=cfg, xcfg=run_p3.x_config(over), x_region=reg.fd_role_region,
                  g_region=reg.greek_region).greeks[G.DIVIDEND]                 # the producer's answer
    assert (a.status, a.reason) == (status, reason)                              # the outcome asked for
    assert set(a.audit) == set(audit), a.audit                                  # absent keys stay absent
    for k, v in audit.items():
        assert v(a.audit[k]) if callable(v) else a.audit[k] == v, (k, a.audit[k])
    assert (a.value is None) == (status == G.WITHHELD)
    want = {"status": a.status, "value": a.value, "estimate": a.estimate, "reason": a.reason, "audit": a.audit}
    rec = run_p3.one((case.to_json(), FREEZE["regions"], False, False, over))
    assert rec["greeks"][G.DIVIDEND] == want
    held = _held_out_record(monkeypatch, case, over)
    assert held["greeks"][G.DIVIDEND] == want

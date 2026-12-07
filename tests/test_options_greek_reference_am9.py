"""Design amendment P3-AM9 changes 2 and 3 (scripts/options_bench/greek_reference.py, controls_p3.c2_lattice):
the lattice's sequence floor 0.05·tol_G for the dividend sensitivity and vega, and its stated bump uncertainty
4/3·|y(h) − y(h/2)|, which is what meets the unchanged 0.03·tol_G budget (design-P3-AM9-5.md D, E; tests I-6, I-7)."""

from __future__ import annotations

import pytest

from scripts.options_bench import controls_p3 as C
from scripts.options_bench import greek_reference as GR
from scripts.options_bench import ql_escrowed as qe
from src.desk import options_greeks as G
from src.desk import options_math as om
from tests.fixtures import options_pre_am9 as frozen

OLD = frozen.load(frozen.REFERENCE)


def ctx(is_call=False, spot=100.0, strike=105.0, days=90, rho=0.05, q=0.0, sigma=0.3, divs=((30, 1.0),)):
    return om.Context(is_call, spot, strike, days, rho, q, sigma, tuple(divs))


def _seq(monkeypatch, name, c=None, y=0.5, d=0.0):
    """lattice_seq on identical levels (e = 0, so the floor binds) with |y(h) − y(h/2)| = half."""
    c = c or ctx()
    monkeypatch.setattr(GR, "_lat_q", lambda r, cc, sp, mult, half=False: y + (d if half else 0.0))
    sp = GR.spec(c, name, G.GreekConfig())
    return GR.lattice_seq(GR.Runner(GR.RefBudget()), c, sp, tol=0.01)


# ── I-6: the floors ──────────────────────────────────────────────────────────────────────────────────────────────

def test_the_lattice_floor_is_005_for_vega_and_the_dividend_and_002_elsewhere(monkeypatch):
    assert GR.LATTICE_FLOOR == {G.DIVIDEND: 0.05, G.VEGA: 0.05}
    assert GR.REF_FLOOR == OLD.REF_FLOOR == 0.02 and qe.FLOOR == 0.02            # FD side, Q (and pilot) unchanged
    for name, floor in ((G.VEGA, 0.05), (G.DIVIDEND, 0.05), (G.RHO, 0.02), (G.GAMMA, 0.02), (GR.PRICE, 0.02),
                        (G.THETA, 0.02)):
        got = _seq(monkeypatch, name)
        assert got["u_seq"] == pytest.approx(floor * 0.01), name
    assert 0.05 < GR.U_REF_MAX                                                     # the floor alone never disqualifies


# ── I-7: the stated bump uncertainty and its budget ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [G.VEGA, G.RHO, G.DIVIDEND])
def test_the_lattice_states_four_thirds_of_the_raw_half_bump_difference(monkeypatch, name):
    got = _seq(monkeypatch, name, d=3e-4)
    assert got["u_bump_raw"] == pytest.approx(3e-4)
    assert got["u_bump"] == pytest.approx(4.0 / 3.0 * 3e-4)
    assert got["u_L"] == pytest.approx(got["u_seq"] + got["u_bump"])


def test_gamma_has_no_bump_term(monkeypatch):
    got = _seq(monkeypatch, G.GAMMA)
    assert got["u_bump_raw"] == 0.0 and got["u_bump"] == 0.0 and got["u_L"] == got["u_seq"]


def _f(R=0.0):
    return {"R": R, "u_ref": 0.02, "u_bump": 0.0, "flags": []}


def _lat(raw, tol=1.0):
    u_bump = GR.LATTICE_BUMP_F * raw
    return {"G": 0.0, "u_seq": 0.02 * tol, "u_bump": u_bump, "u_bump_raw": raw, "u_L": 0.02 * tol + u_bump,
            "flags": []}


def test_a_raw_bump_of_0029_tolerances_states_00387_and_is_not_qualified_in_either_resolver():
    lat = _lat(0.029)
    assert lat["u_bump"] == pytest.approx(0.0386667, rel=1e-5)
    alone = GR.resolve(1.0, _f(), lat)                                             # lattice-only branch
    assert alone["R"] is None and "lattice bump term above 0.03 tolerances" in alone["status"]
    q = {"G": 0.0, "u_ref": 0.02, "u_bump": 0.0, "flags": []}
    both = GR.resolve(1.0, _f(), lat, q)                                           # with Q (P3-AM2)
    assert both["corroborators"]["lattice"]["qualified"] is False
    assert both["corroborated_by"] == ["Q"]
    assert both["u_L"] == pytest.approx(lat["u_L"]) and both["R"] == 0.0 and both["u"] == 0.02
    ok = GR.resolve(1.0, _f(), _lat(0.0225))                                       # stated 0.03: inside
    assert ok["status"] == GR.RESOLVED and ok["u_L"] == pytest.approx(0.02 + 0.03)


def test_the_resolved_u_never_contains_u_l():
    got = GR.resolve(1.0, _f(R=0.05), _lat(0.02), {"G": 0.0, "u_ref": 0.02, "u_bump": 0.0, "flags": []})
    assert got["status"] == GR.RESOLVED and got["R"] == 0.05 and got["u"] == pytest.approx(0.05)


def test_the_c2_lattice_control_reads_u_l_and_judges_the_stated_bump_against_its_budget(monkeypatch):
    c = ctx(is_call=True, q=0.0, divs=())                    # an American call without dividends: exempt
    assert C.stencil_exempt(c, G.VEGA)
    ex = C.exact(c, G.VEGA)
    tol = GR._tol(G.VEGA, ex, c.spot)
    monkeypatch.setattr(GR, "_lat_q", lambda r, cc, sp, mult, half=False: ex + (0.029 * tol if half else 0.0))
    got = C.c2_lattice(c, quantities=(G.VEGA,))[G.VEGA]
    assert got["status"] == "scored" and got["u_bump_raw"] == pytest.approx(0.029 * tol)
    assert got["u_L"] == pytest.approx(0.05 * tol + 4.0 / 3.0 * 0.029 * tol)
    assert got["within_budget"] is False and got["covered"] is True


# ── outside review OR-4: a stricter check that changes no qualification changes no registered field ──────────────

CMP = ("status", "R", "u", "corroborated_by", "corroborators")
Q_OK = {"G": 0.0, "u_ref": 0.02, "u_bump": 0.0, "flags": []}


def _cmp(r):
    return {k: r.get(k) for k in CMP}


def test_lattice_seq_keeps_the_frozen_sequence_estimate(monkeypatch):
    got = _seq(monkeypatch, G.VEGA)
    assert got["u_seq"] == pytest.approx(0.05 * 0.01) and got["u_seq_frozen"] == pytest.approx(0.02 * 0.01)
    assert _seq(monkeypatch, G.RHO)["u_seq_frozen"] == _seq(monkeypatch, G.RHO)["u_seq"]


@pytest.mark.parametrize("q", [None, Q_OK])
def test_a_lattice_already_unqualified_keeps_the_frozen_reasons(q):
    """G6-long/113 shape: the sequence check already fails; the stricter bump (raw .025, stated .0333) also fails,
    but only the frozen reasons enter the status and corroborators, and the extra one is a diagnostic."""
    lat = {**_lat(0.025), "u_seq": 0.5, "u_seq_frozen": 0.5, "u_L": 0.5 + GR.LATTICE_BUMP_F * 0.025}
    old_lat = {k: v for k, v in lat.items() if k not in ("u_bump_raw", "u_L", "u_seq_frozen")}
    old_lat["u_bump"] = 0.025
    new, old = GR.resolve(1.0, _f(), lat, q), OLD.resolve(1.0, _f(), old_lat, q)
    assert _cmp(new) == _cmp(old)
    assert GR.LATTICE_BUMP_WHY not in new["status"]
    assert new["lattice_stricter_why"] == [GR.LATTICE_BUMP_WHY]
    if q is not None:
        assert new["corroborators"]["lattice"] == {"qualified": False, "agrees": False, "why": [GR.LATTICE_SEQ_WHY]}
        assert new["corroborated_by"] == ["Q"]


@pytest.mark.parametrize("q", [None, Q_OK])
def test_a_qualification_flip_lists_the_stricter_reason(q):
    lat = _lat(0.025)                                   # raw .025 <= .03 (frozen: qualified); stated .0333 > .03
    new = GR.resolve(1.0, _f(), lat, q)
    assert GR.LATTICE_BUMP_WHY in new["status"] if q is None else (
        new["corroborators"]["lattice"]["why"] == [GR.LATTICE_BUMP_WHY])
    assert "lattice_stricter_why" not in new


@pytest.mark.parametrize("q", [None, Q_OK, {"G": 0.3, "u_ref": 0.02, "u_bump": 0.0, "flags": []},
                               {"G": 0.0, "u_ref": 0.2, "u_bump": 0.0, "flags": []}])
def test_every_registered_field_is_the_frozen_resolver_s_or_its_flip(q):
    """A sweep over u_seq (frozen and P3-AM9 floors) and the raw bump: the P3-AM9 reference equals the frozen
    resolver on the frozen lattice whenever the frozen lattice is unqualified or the stricter checks change nothing;
    otherwise (a flip) it equals the frozen resolver given P3-AM9's u_seq and stated bump. Qualification is always
    the stricter checks'."""
    import itertools
    for us_f, extra, raw, g in itertools.product((0.02, 0.05, 0.069, 0.071, 0.3), (0.0, 0.01, 0.03),
                                                 (0.0, 0.02, 0.0225, 0.025, 0.03, 0.031), (0.0, 0.05, 0.2)):
        us = us_f + extra
        lat = {"G": g, "u_seq": us, "u_seq_frozen": us_f, "u_bump": GR.LATTICE_BUMP_F * raw, "u_bump_raw": raw,
               "u_L": us + GR.LATTICE_BUMP_F * raw, "flags": []}
        frozen_lat = {"G": g, "u_seq": us_f, "u_bump": raw, "flags": []}
        cf_lat = {"G": g, "u_seq": us, "u_bump": GR.LATTICE_BUMP_F * raw, "flags": []}
        new = GR.resolve(1.0, _f(), lat, q)
        frozen_bad = us_f > 0.07 or raw > 0.03
        strict_bad = us > 0.07 or GR.LATTICE_BUMP_F * raw > 0.03
        want = OLD.resolve(1.0, _f(), frozen_lat if frozen_bad or not strict_bad else cf_lat, q)
        assert _cmp(new) == _cmp(want), (us_f, extra, raw, g)
        if q is not None:
            assert new["corroborators"]["lattice"]["qualified"] is (not strict_bad)
        assert ("lattice_stricter_why" in new) is (frozen_bad and strict_bad and
                                                   (us > 0.07) + (GR.LATTICE_BUMP_F * raw > 0.03)
                                                   > (us_f > 0.07) + (raw > 0.03))


@pytest.mark.parametrize("q", [None, Q_OK])
@pytest.mark.parametrize("flags", [["lattice boundary not settled"], ["a", "b"]])
@pytest.mark.parametrize("raw", [0.0, 0.02, 0.0225, 0.025, 0.03, 0.031])
@pytest.mark.parametrize("us_f, us", [(0.02, 0.02), (0.02, 0.05), (0.069, 0.071), (0.3, 0.3)])
def test_a_lattice_with_its_own_flag_keeps_the_frozen_registered_fields(q, flags, raw, us_f, us):
    """Re-check RC-2: a lattice with a value and a flag of its own is already unqualified under the frozen rule, so
    no stricter check (a bump of 4/3·raw, the 0.05 floor) may add a reason to the status or the corroborators, in
    either resolver; the stricter reasons the frozen ones lack are a diagnostic only."""
    lat = {"G": 0.0, "u_seq": us, "u_seq_frozen": us_f, "u_bump": GR.LATTICE_BUMP_F * raw, "u_bump_raw": raw,
           "u_L": us + GR.LATTICE_BUMP_F * raw, "flags": list(flags)}
    frozen_lat = {"G": 0.0, "u_seq": us_f, "u_bump": raw, "flags": list(flags)}
    new, old = GR.resolve(1.0, _f(), lat, q), OLD.resolve(1.0, _f(), frozen_lat, q)
    assert _cmp(new) == _cmp(old)
    assert new["status"] == old["status"]
    if q is not None:
        assert new["corroborators"] == old["corroborators"]
        assert new["corroborators"]["lattice"]["qualified"] is False
    strict = [w for w, bad in ((GR.LATTICE_SEQ_WHY, us > 0.07), (GR.LATTICE_BUMP_WHY, GR.LATTICE_BUMP_F * raw > 0.03))
              if bad]
    frozen_why = [w for w, bad in ((GR.LATTICE_SEQ_WHY, us_f > 0.07), (GR.LATTICE_BUMP_WHY, raw > 0.03)) if bad]
    extra = [w for w in strict if w not in frozen_why]
    assert new.get("lattice_stricter_why", []) == extra

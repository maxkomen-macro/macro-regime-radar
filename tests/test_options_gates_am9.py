"""The P3-AM9 build-gate script (scripts/options_bench/gates_am9.py, design section C.7): the fixed dev
re-measure set and appendix M, and the C.4 outcome classification its G-3 report uses. Dev seed only."""

from __future__ import annotations

from scripts.options_bench import gates_am9 as A
from src.desk import options_greeks as G


def test_the_dev_sets_are_the_design_s():
    rm = A.remeasure_ids()
    assert len(rm) == 1080 + 380                                   # the P3-AM8 set plus G5 120-499
    ids = [c.id for c in A.dev_set()]
    assert len(ids) == len(set(ids)) and rm <= set(ids) and set(A.APPENDIX_M) <= set(ids)
    assert len(A.APPENDIX_M) == len(set(A.APPENDIX_M)) == 31 and "G2-dividends/811" in A.APPENDIX_M
    assert "G6-long/144" in A.APPENDIX_M
    assert all(c.id.split("/")[0] != "X0" for c in A.dev_set())


def test_the_outcome_table_of_c4():
    W = G.WITHHELD
    assert A.outcome([G.RETURNED, 1.0, 0.1, None, {}]) == G.RETURNED
    assert A.outcome([W, None, None, G.R_WORK, {"level": 2}]) == "base L2 refusal"
    assert A.outcome([W, None, None, G.R_NEAR, {"rule": 2, "bump_level": "L2s", "h": 0.1}]) == "rule 2 at L2s"
    assert A.outcome([W, None, None, G.R_UNSTABLE, {"rule": 3}]) == "rule 3"
    assert A.outcome([W, None, None, G.R_WORK, {"bump_level": "L2st", "h": 0.1}]) == "refusal at L2st"
    assert A.outcome([W, None, None, G.R_ESTIMATE, {"L2": 1.0}]) == "estimate above tolerance"
    assert A.outcome([W, None, None, G.R_BUMP_DOMAIN, {}]) == f"other: {G.R_BUMP_DOMAIN}"


# ── code review CR2-AM9-3/5: incomplete runs fail, and G-5's candidates cannot miss a flip ─────────────────────────

from pathlib import Path                                               # noqa: E402

import pytest                                                          # noqa: E402

from scripts.options_bench import cases                                # noqa: E402


def test_an_empty_or_partial_run_passes_no_gate(tmp_path):
    rep = A.report([], [], [], None)
    assert rep["pass"] is False and rep["complete"]["pass"] is False
    assert all(rep[g]["pass"] is False for g in ("G-1", "G-2", "G-3", "G-4", "G-5"))
    assert len(rep["complete"]["stage_A_missing"]) == len(A.dev_set())
    (tmp_path / "gates.jsonl").write_text("")
    assert A.main(["report", "--out", str(tmp_path)]) == 1                 # a failed or incomplete report exits 1


def _rec(case, scan):
    return {"id": case.id, "case": case.to_json(), "scan": scan}


def test_a_flip_hidden_by_a_disagreeing_lattice_is_a_candidate():
    """The review's counterexample: vega R_FD = 100 (tol 1), G_L = 110, spot 100, raw .023: the scan's ratio at
    G_L's tolerance (.0209) is outside any window read from G_L, but the lowest tolerance (1e-3) catches it."""
    case = cases.case(20261026, "G1-nodiv", 0)
    spot = case.spot
    raw = 0.023 * max(0.01 * 100.0, 1e-5 * spot)
    got = A.flip_candidates([_rec(case, {G.VEGA: {"raw": raw}})], {})
    assert case.id in got and got[case.id][0][0] == G.VEGA
    # with the stage B study's own tolerance the window decides exactly
    full = {case.id: {"quantities": {G.VEGA: {"tol": 1.0, "lattice": {"u_bump_raw": 0.023}}}}}
    assert A.flip_candidates([_rec(case, {G.VEGA: {"raw": raw}})], full)[case.id][0][2] == "stage B reference"
    full[case.id]["quantities"][G.VEGA]["tol"] = 2.0                        # .0115: no flip possible
    assert A.flip_candidates([_rec(case, {G.VEGA: {"raw": raw}})], full) == {}


@pytest.mark.parametrize("x,flag", [(0.0224, False), (0.02251, True), (0.03, True), (0.0301, False)])
def test_the_dividend_window_is_exact_since_its_tolerance_is_fixed(x, flag):
    case = cases.case(20261026, "G2-dividends", 4)
    got = A.flip_candidates([_rec(case, {G.DIVIDEND: {"raw": x * 2.5e-3}})], {})
    assert (case.id in got) is flag


def _diff(old_q, new_q, raw_over_tol, why=("lattice bump term above 0.03 tolerances",)):
    cor = lambda q: {"lattice": {"qualified": q, "agrees": q, "why": [] if q else list(why)}}
    return {"id": "x", "quantities": {G.VEGA: {
        "same": False, "tol": 1.0, "lattice_new": {"u_bump_raw": raw_over_tol},
        "old": {"status": "resolved", "R": 1.0, "u": 0.1, "corroborated_by": ["lattice"], "corroborators": cor(old_q)},
        "new": {"status": "unresolved", "R": None, "u": None, "corroborated_by": [], "corroborators": cor(new_q)}}}}


def test_g5_explains_only_a_lattice_bump_flip_inside_the_window():
    def g5(refs):
        return A.report([], [], refs, None)["G-5"]
    assert g5([_diff(True, False, 0.025)])["unexplained"] == []
    assert len(g5([_diff(True, False, 0.04)])["unexplained"]) == 1          # outside the flip window
    assert len(g5([_diff(True, True, 0.025)])["unexplained"]) == 1          # no qualification change
    assert len(g5([_diff(True, False, 0.025, why=("lattice sequence uncertainty above 0.07 tolerances",))])
               ["unexplained"]) == 1


def test_g4_needs_a_passing_test_log(tmp_path):
    log = tmp_path / "g4.log"
    assert A.g4_evidence(None)["pass"] is False
    log.write_text("commit abc123\n...\n===== 55 passed, 1 warning in 99.52s =====\n")
    assert A.g4_evidence(log)["pass"] is True
    log.write_text("commit abc123\n===== 1 failed, 54 passed in 99.52s =====\n")
    assert A.g4_evidence(log)["pass"] is False
    log.write_text("===== 55 passed in 99.52s =====\n")
    assert A.g4_evidence(log)["pass"] is False                              # no commit named

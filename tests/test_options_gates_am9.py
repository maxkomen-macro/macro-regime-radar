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


# ── code review CR2-AM9-3/5 and CR3-AM9-1..3: incomplete runs fail; G-5 compares every reference both ways ────────

import json                                                            # noqa: E402
from pathlib import Path                                               # noqa: E402
from types import SimpleNamespace                                      # noqa: E402

import pytest                                                          # noqa: E402

from scripts.options_bench import cases                                # noqa: E402
from scripts.options_bench import greek_reference as GR                 # noqa: E402
from tests.fixtures import options_pre_am9 as frozen                    # noqa: E402


def test_an_empty_or_partial_run_passes_no_gate(tmp_path):
    rep = A.report([], [], [], None)
    assert rep["pass"] is False and rep["complete"]["pass"] is False
    assert all(rep[g]["pass"] is False for g in ("G-1", "G-2", "G-3", "G-4", "G-5"))
    assert len(rep["complete"]["stage_A_missing"]) == len(A.dev_set())
    assert rep["complete"]["stage_C_missing"] == A.sample_ids()
    (tmp_path / "gates.jsonl").write_text("")
    assert A.main(["report", "--out", str(tmp_path)]) == 1                 # a failed or incomplete report exits 1


def test_stage_b_and_c_records_must_be_whole():
    full = {q: {"status": "resolved"} for q in GR.QUANTITIES}
    fulls = [{"id": "a", "quantities": full, "old": full}, {"id": "a", "quantities": full, "old": full},
             {"id": "b", "error": "boom"}, {"id": "c", "quantities": full, "old": {}},
             {"id": "d", "quantities": {**full, G.VEGA: {}}, "old": full}]
    refs = [{"id": "e", "quantities": {GR.PRICE: {"status": "resolved"}}}, {"id": "f", "error": "boom"}]
    comp = A.report([], fulls, refs, None)["complete"]
    assert comp["stage_B_duplicates"] == ["a"] and comp["stage_B_errors"] == ["b"]
    assert comp["stage_B_incomplete"] == ["c", "d"] and "a" in comp["stage_B_unexpected"]
    assert comp["stage_C_incomplete"] == ["e"] and comp["stage_C_errors"] == ["f"] and comp["pass"] is False


def test_the_sample_is_fixed_and_outcome_blind():
    ids = A.sample_ids()
    assert ids == A.sample_ids() and 30 <= len(ids) <= 40 and len(set(ids)) == len(ids)
    assert ids[0] == next(c.id for c in cases.suite(A.DEV_SEED, 120, named=False) if A.refs_run(C.to_ctx(c)))


from scripts.options_bench import controls_p3 as C                     # noqa: E402


def _new_lattice(tol_given: float, E: float = 1e-7, raw: float = 0.0, G_: float = 1.0, name=G.VEGA) -> dict:
    u_seq = max(GR.LATTICE_F * E, GR.LATTICE_FLOOR.get(name, GR.REF_FLOOR) * tol_given)
    return {"G": G_, "u_seq": u_seq, "u_bump": GR.LATTICE_BUMP_F * raw, "u_bump_raw": raw,
            "u_seq_frozen": max(GR.LATTICE_F * E, GR.REF_FLOOR * tol_given),
            "u_L": u_seq + GR.LATTICE_BUMP_F * raw, "E": E, "flags": [], "levels": [1, 2, 4], "values": [G_] * 3,
            "extrapolations": []}


def test_the_frozen_lattice_is_rebuilt_from_the_new_one(monkeypatch):
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE)})
    old = A._old_lattice(_new_lattice(2.0, raw=0.03), 2.0)
    assert old["u_seq"] == pytest.approx(0.02 * 2.0) and old["u_bump"] == 0.03
    assert "u_L" not in old and "u_bump_raw" not in old and old["E"] == 1e-7
    gone = {"G": None, "u_seq": None, "u_bump": None, "u_bump_raw": None, "u_L": None, "flags": ["short"],
            "levels": [1], "values": [0.5]}
    assert A._old_lattice(gone, 1.0) == {"G": None, "u_seq": None, "u_bump": None, "flags": ["short"],
                                         "levels": [1], "values": [0.5]}


WORK = {"used": 1.0, "cap": 10.0, "fd_solves": 1, "lattice_calls": 1, "q_cells": 0.0, "secs": 0.1}


def _fake_study(tol_given: float, raw: float = 0.0, G_: float = 1.0, q: dict | None = None):
    """A stand-in for references(): vega's lattice run at pass 1's tolerance `tol_given`, resolved at tolerance 1
    with Q `q` (unqualified by default); every other quantity unresolved without a lattice."""
    f = {"R": 1.0, "u_ref": 0.01, "u_bump": 0.0, "flags": [], "tol": 1.0}
    q = q or {"G": None, "u_ref": None, "u_bump": None, "flags": ["Q not run"]}

    def refs(c, cfg, quantities=GR.QUANTITIES, smooth_divs=False, **_):
        out = {n: {"status": "unresolved: not studied"} for n in quantities}
        lat = GR.lattice_seq(None, c, SimpleNamespace(name=G.VEGA), tol_given)
        out[G.VEGA] = {**GR.resolve(1.0, f, lat, q), "lattice": lat}
        out["_work"] = dict(WORK)                        # references() always returns its work record
        return out
    return refs, (lambda r, c, sp, tol: _new_lattice(tol, raw=raw, G_=G_, name=sp.name))


@pytest.mark.parametrize("tol_given,raw,why,explained", [
    # CR3-AM9-1: pass 1's larger tolerance lets the new floor flip qualification; design D says it never does, so
    # G-5 lists it and does not explain it (CR6-AM9-1)
    (2.0, 0.0, "lattice sequence uncertainty above 0.07 tolerances", False),
    (1.0, 0.025, "lattice bump term above 0.03 tolerances", True),        # the stated bump crosses 0.03 (E.2)
])
def test_stage_b_rebuilds_the_frozen_reference_and_g5_explains_the_flip(monkeypatch, tol_given, raw, why, explained):
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": G.GreekConfig(), "smooth": False})
    refs, ls = _fake_study(tol_given, raw)
    monkeypatch.setattr(GR, "references", refs)
    monkeypatch.setattr(GR, "lattice_seq", ls)
    rec = A.fulljob(cases.case(A.DEV_SEED, "G1-nodiv", 0).to_json())
    assert "error" not in rec, rec.get("traceback")
    assert rec["old"][G.VEGA]["status"] == "resolved" and rec["quantities"][G.VEGA]["status"].startswith("unresolved")
    assert rec["quantities"][G.VEGA]["lattice_tol"] == tol_given
    assert rec["old"][GR.PRICE] == rec["quantities"][GR.PRICE]                 # no lattice: nothing to rebuild
    assert GR.lattice_seq is ls and GR.resolve.__module__ == GR.__name__     # hooks removed
    g5 = A.report([], [rec], [], None)["G-5"]
    assert len(g5["differences"]) == 1 and g5["differences"][0]["new_lattice_why"] == [why]
    if explained:
        assert g5["unexplained"] == [] and g5["differences"][0]["cause"] == f"lattice qualification flip: {why}"
    else:
        assert g5["unexplained"] == g5["differences"] and g5["pass"] is False
    # stage C: the frozen code run whole must give the rebuilt reference; any difference fails G-5
    same = {"id": rec["id"], "quantities": rec["old"], "work": dict(WORK), "cpu_s": 0.1}   # as refjob writes it
    assert A.report([], [rec], [same], None)["G-5"]["reconstruction_mismatch"] == []
    other = json.loads(json.dumps(same))              # CR17-AM9-3: the valid run with only vega's R changed
    other["quantities"][G.VEGA]["R"] = 1.5
    assert A.stage_c_why(other) == []                  # still writer-shaped: the difference is a comparison
    got = A.report([], [rec], [other], None)["G-5"]["reconstruction_mismatch"]
    assert got == [{"id": rec["id"], "quantity": G.VEGA, "frozen_run": other["quantities"][G.VEGA],
                    "stage_B": rec["old"][G.VEGA]}]


def test_the_rebuilt_reference_keeps_no_field_of_the_new_resolver(monkeypatch):
    """CR4-AM9-1: the frozen lattice is qualified but disagrees (unresolved); P3-AM9's bump term disqualifies it and
    Q agrees (resolved, corroborated by Q). The rebuilt frozen reference must not inherit corroborated_by."""
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": G.GreekConfig(), "smooth": False})
    refs, ls = _fake_study(1.0, raw=0.025, G_=1.5, q={"G": 1.0, "u_ref": 0.001, "u_bump": 0.0, "flags": []})
    monkeypatch.setattr(GR, "references", refs)
    monkeypatch.setattr(GR, "lattice_seq", ls)
    rec = A.fulljob(cases.case(A.DEV_SEED, "G1-nodiv", 0).to_json())
    assert "error" not in rec, rec.get("traceback")
    new, old = rec["quantities"][G.VEGA], rec["old"][G.VEGA]
    assert new["status"] == "resolved" and new["corroborated_by"] == ["Q"]
    assert old["status"].startswith("unresolved") and "corroborators disagree" in old["status"]
    assert old["corroborated_by"] is None and old["R"] is None and old["u"] is None
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["unexplained"] == [] and len(g5["differences"]) == 1


def _pair(old_q, new_q, why=("lattice bump term above 0.03 tolerances",), new_status="unresolved", cf=True):
    cor = lambda q: {"lattice": {"qualified": q, "agrees": q, "why": [] if q else list(why)}}
    nv = {"status": new_status, "R": None, "u": None, "corroborated_by": [], "corroborators": cor(new_q)}
    return {"id": "G1-nodiv/0", "quantities": {G.VEGA: {**nv, "tol": 1.0, "lattice": {}}},
            "old": {G.VEGA: {"status": "resolved", "R": 1.0, "u": 0.1, "corroborated_by": ["lattice"],
                             "corroborators": cor(old_q)}},
            "counterfactual": {G.VEGA: dict(nv) if cf is True else cf}, "cpu_s": 0.5}


def test_g5_explains_nothing_without_recorded_inputs():
    """Re-check RC-3: G-5 rebuilds every explanation from the recorded resolve() inputs, so a difference whose
    quantity has none (stored fields and a stored counterfactual only) is unexplained, whatever they say. (Before
    RC-3 the first case was explained from the stored counterfactual: this expectation is stricter.)"""
    def g5(*fulls):
        return A.report([], list(fulls), [], None)["G-5"]
    assert len(g5(_pair(True, False))["unexplained"]) == 1
    assert len(g5(_pair(True, False, why=("lattice sequence uncertainty above 0.07 tolerances",)))["unexplained"]) == 1
    assert len(g5(_pair(True, True))["unexplained"]) == 1
    assert len(g5(_pair(False, False))["unexplained"]) == 1
    assert len(g5(_pair(True, False, cf=None))["unexplained"]) == 1
    got = g5(_pair(True, False))
    assert got["pass"] is False and G.VEGA in [u["quantity"] for u in got["unverified"]]   # studied, no inputs


def test_g5_rejects_a_mis_stated_bump(monkeypatch):
    """Re-check RC-3, the reviewer's probe: raw 0.020 stated as 0.040 (E.2 gives 0.0267, still qualified). The
    stored new reference, the stored counterfactual and the replay all agree with the wrong value; G-5 re-derives
    4/3 of the raw difference and fails."""
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": G.GreekConfig(), "smooth": False})
    refs, _ = _fake_study(1.0, 0.02)
    monkeypatch.setattr(GR, "references", refs)
    monkeypatch.setattr(GR, "lattice_seq", lambda r, c, sp, tol: {**_new_lattice(tol, raw=0.02, name=sp.name),
                                                                    "u_bump": 0.04})
    rec = A.fulljob(cases.case(A.DEV_SEED, "G1-nodiv", 0).to_json())
    assert "error" not in rec and rec["quantities"][G.VEGA]["status"].startswith("unresolved")
    g5 = A.report([], [json.loads(json.dumps(rec))], [], None)["G-5"]
    assert g5["derivation_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA, "fields": ["u_bump"]}]
    assert len(g5["unexplained"]) == 1 and g5["pass"] is False


def test_g5_rebuilds_the_frozen_reference_and_counterfactual_itself(monkeypatch):
    """Re-check RC-3, the reviewer's second probe: an unrelated change to the stored references, with a stored
    counterfactual edited to match, is caught by the rebuild from the recorded inputs."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.025)))           # a genuine bump flip
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["unexplained"] == [] and len(g5["differences"]) == 1 and g5["replay_mismatch"] == []
    assert g5["rebuilt"] == 1 and g5["rebuild_mismatch"] == [] and g5["derivation_mismatch"] == []
    for field in ("quantities", "counterfactual"):
        rec[field][G.VEGA]["R"] = 7.0
    got = A.report([], [rec], [], None)["G-5"]
    assert got["replay_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA}] and got["pass"] is False
    assert got["rebuild_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA}]
    rec2 = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.025)))
    rec2["old"][G.VEGA]["status"] = "unresolved: edited"
    assert A.report([], [rec2], [], None)["G-5"]["rebuild_mismatch"] == [{"id": rec2["id"], "quantity": G.VEGA}]


def test_g4_needs_every_test_of_the_file_passed_at_this_commit(tmp_path):
    head = "a" * 40
    nodes = [f"{A.G4_FILE}::test_{i}" for i in range(2)] + [f"{A.G4_FILE}::test_p[at expiry-L2s]"]   # ids with spaces
    log = tmp_path / "g4.log"
    ok = (f"commit {head}\ncollected 3 items\n\n{A.G4_FILE} ... [100%]\n"
          "=========================== short test summary info ============================\n"
          + "".join(f"PASSED {n}\n" for n in nodes) + "===== 3 passed, 1 warning in 9.52s =====\n")
    assert A.g4_evidence(None, head, nodes)["pass"] is False
    log.write_text(ok)
    assert A.g4_evidence(log, head, nodes)["pass"] is True
    assert A.g4_evidence(log, "b" * 40, nodes)["pass"] is False                 # another commit's log
    assert A.g4_evidence(log, head, nodes + [f"{A.G4_FILE}::test_9"])["pass"] is False   # a test not run
    one = (f"commit {head}\ncollected 1 item\n\n{A.G4_FILE} . [100%]\nPASSED {nodes[0]}\n"
           "===== 1 passed in 0.52s =====\n")
    log.write_text(one)                                                         # CR4-AM9-2: one node selected
    got = A.g4_evidence(log, head, nodes)
    assert got["pass"] is False and got["missing_nodes"] == nodes[1:]
    log.write_text(ok.replace(f"PASSED {nodes[2]}", f"SKIPPED {nodes[2]}").replace("3 passed", "2 passed, 1 skipped"))
    assert A.g4_evidence(log, head, nodes)["pass"] is False
    log.write_text(ok.replace(f"PASSED {nodes[2]}", f"FAILED {nodes[2]} - assert 1 == 2").replace("3 passed", "1 failed, 2 passed"))
    assert A.g4_evidence(log, head, nodes)["other_outcomes"] == [nodes[2]]
    assert A.g4_evidence(log, head, nodes)["pass"] is False
    log.write_text(ok.replace(f"commit {head}\n", ""))
    assert A.g4_evidence(log, head, nodes)["pass"] is False                     # no commit named
    assert A.g4_evidence(log, head, [])["pass"] is False                       # no nodes collected


def test_g4_nodes_are_the_file_s_collected_tests():
    nodes = A.g4_nodes()
    assert len(nodes) >= 55 and all(n.startswith(A.G4_FILE + "::") for n in nodes)


def _stage_b(monkeypatch, tol_given, raw, E=1e-7, q=None):
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": G.GreekConfig(), "smooth": False})
    refs, _ = _fake_study(tol_given, raw, q=q)
    monkeypatch.setattr(GR, "references", refs)
    monkeypatch.setattr(GR, "lattice_seq", lambda r, c, sp, tol: _new_lattice(tol, E=E, raw=raw, name=sp.name))
    rec = A.fulljob(cases.case(A.DEV_SEED, "G1-nodiv", 0).to_json())
    assert "error" not in rec, rec.get("traceback")
    return rec


def test_stage_b_records_its_counterfactual_and_replayable_inputs(monkeypatch):
    rec = _stage_b(monkeypatch, 1.0, 0.025)                                  # a flip (bump)
    cf, nv = rec["counterfactual"][G.VEGA], rec["quantities"][G.VEGA]
    assert {k: cf[k] for k in A.CMP_KEYS} == {k: nv[k] for k in A.CMP_KEYS}
    inp = rec["resolve_inputs"][G.VEGA]
    assert inp["lattice_tol"] == 1.0 and inp["lattice"]["u_bump_raw"] == 0.025
    rep = A.report([], [json.loads(json.dumps(rec))], [], None)["G-5"]
    assert rep["replay_mismatch"] == [] and rep["unexplained"] == []


def test_a_redundant_stricter_reason_is_no_difference(monkeypatch):
    """The nine dev rows of the first gate run: the lattice already fails its sequence check (3E = .5 tol) and the
    stricter bump (raw .025) adds a reason; the registered fields are the frozen code's, so G-5 sees nothing."""
    rec = _stage_b(monkeypatch, 1.0, 0.025, E=0.5 / 3, q={"G": 1.0, "u_ref": 0.001, "u_bump": 0.0, "flags": []})
    assert rec["quantities"][G.VEGA]["lattice_stricter_why"] == [GR.LATTICE_BUMP_WHY]
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["differences"] == [] and g5["stricter_reason_only"] == [f"{rec['id']} {G.VEGA}"]


def test_a_replay_that_disagrees_fails_g5(monkeypatch):
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0)))
    rec["resolve_inputs"][G.VEGA]["f"]["R"] = 5.0                           # the recorded inputs are not the study's
    assert A.report([], [rec], [], None)["G-5"]["replay_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA}]


Q_AGREE = {"G": 1.0, "u_ref": 0.001, "u_bump": 0.0, "flags": []}


# ── re-check 2, RC2-1 and RC2-2: every resolver result rebuilt, every refusal re-verified, whole summaries ────────

def test_a_resolver_result_without_valid_inputs_fails_g5(monkeypatch):
    """RC2-1, the reviewer's probe: the replay input nulled and both stored R values edited. Before, the quantity
    was skipped and still counted; now it is neither rebuilt nor a verifiable refusal, so G-5 fails."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    assert A.report([], [rec], [], None)["G-5"]["rebuilt"] == 1
    rec["resolve_inputs"][G.VEGA] = None
    for side in ("quantities", "old"):
        rec[side][G.VEGA]["R"] = rec[side][G.VEGA]["R"] + 1.0
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["rebuilt"] == 0 and g5["pass"] is False
    assert [u["quantity"] for u in g5["unverified"] if u["quantity"] == G.VEGA] == [G.VEGA]
    rec["resolve_inputs"][G.VEGA] = {"tol": 1.0}                              # present but not a whole call
    got = A.report([], [rec], [], None)["G-5"]["unverified"]
    assert [u for u in got if u["quantity"] == G.VEGA] == [   # RC4-4: the record id, quantity and whole reason
        {"id": rec["id"], "quantity": G.VEGA,
         "why": "the recorded call has fields ['f', 'lattice', 'lattice_tol', 'q'] wrong "
                "(stage B writes exactly ['f', 'lattice', 'lattice_tol', 'q', 'tol'])"}]


def _whole_study(cid: str, q: dict):
    """A stand-in for references() that studies a dev context whole, as the real one does: every quantity the context
    refuses before a solve carries that refusal (expected_refusal), every other one is resolved at tolerance 1 with a
    lattice run and Q `q` (CR17-AM9-1, -2)."""
    f = {"R": 1.0, "u_ref": 0.01, "u_bump": 0.0, "flags": [], "tol": 1.0}

    def refs(c, cfg, quantities=GR.QUANTITIES, smooth_divs=False, **_):
        out = {}
        for n in quantities:
            want = A.expected_refusal(cid, n, cfg)
            if want is not None:
                out[n] = {"status": want}
            else:
                lat = GR.lattice_seq(None, c, SimpleNamespace(name=n), 1.0)
                out[n] = {**GR.resolve(1.0, f, lat, q), "lattice": lat}
        out["_work"] = dict(WORK)
        return out
    return refs


def _whole_record(monkeypatch, group: str, idx: int, q: dict | None = None) -> dict:
    """Stage B's record of one dev context studied whole by _whole_study, through fulljob (writer-shaped)."""
    if "regions" not in A._W:                    # the frozen configuration, as the gate runs use it
        monkeypatch.setattr(A, "_W", {})
        A.init(json.loads(A.FREEZE_PATH.read_text()))
    cid = f"{group}/{idx}"
    monkeypatch.setattr(GR, "references", _whole_study(cid, q or Q_AGREE))
    monkeypatch.setattr(GR, "lattice_seq", lambda r, c, sp, tol: _new_lattice(tol, name=sp.name))
    rec = A.fulljob(cases.case(A.DEV_SEED, group, idx).to_json())
    assert "error" not in rec, rec.get("traceback")
    return json.loads(json.dumps(rec))


def _passing_run(monkeypatch, group: str = "G0-exempt", idx: int = 31):
    """A complete run G-5 passes (CR17-AM9-2): the dev set, re-measure set and stage C sample narrowed to one dev
    context (G0-exempt/31: a 0.1 s stage A, every quantity but the dividend studied), its real stage A record, its
    whole stage B record and its stage C run as refjob writes it. Returns (stage A, stage B, stage C) records."""
    case = cases.case(A.DEV_SEED, group, idx)
    monkeypatch.setattr(A, "_W", {})
    A.init(json.loads(A.FREEZE_PATH.read_text()))
    monkeypatch.setattr(A, "dev_set", lambda: [case])
    monkeypatch.setattr(A, "remeasure_ids", lambda: set())
    monkeypatch.setattr(A, "sample_ids", lambda: [case.id])
    stage_a = A.job(case.to_json())
    assert "error" not in stage_a and A.stage_b(stage_a)
    rec = _whole_record(monkeypatch, group, idx)
    run = {"id": rec["id"], "quantities": json.loads(json.dumps(rec["old"])), "work": dict(WORK), "cpu_s": 0.1}
    return stage_a, rec, run


def _g5_of(run3) -> tuple[dict, dict]:
    out = A.report([run3[0]], [run3[1]], [run3[2]], None)
    return out["complete"], out["G-5"]


def test_the_passing_baseline_passes_g5(monkeypatch):
    """CR17-AM9-2: the baseline the damage tests start from is a complete run on which G-5 passes, every quantity
    credited (five rebuilt, the dividend a verified refusal)."""
    run3 = _passing_run(monkeypatch)
    assert A.stage_b_why(run3[1]) == [] and A.stage_c_why(run3[2]) == []
    complete, g5 = _g5_of(run3)
    assert complete["pass"] is True and g5["pass"] is True and _sound(g5)
    assert (g5["rebuilt"], g5["refusals_verified"], g5["quantities"]) == (5, 1, 6)


def _refusal_record(group, idx, name, cfg, monkeypatch):
    """A whole stage B record of a dev context that refuses `name` before any solve (CR17-AM9-1: a record earns
    credit only with every quantity of the reference study)."""
    sp = GR.spec(C.to_ctx(cases.case(A.DEV_SEED, group, idx)), name, cfg)
    assert isinstance(sp, str)
    rec = _whole_record(monkeypatch, group, idx)
    assert rec["quantities"][name]["status"] == f"unresolved: {sp}" and name not in rec["resolve_inputs"]
    return rec


def test_a_pre_resolver_refusal_is_re_verified_from_its_context(monkeypatch):
    cfg = G.GreekConfig()
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": cfg})
    rec = _refusal_record("G0-exempt", 0, G.DIVIDEND, cfg, monkeypatch)            # no dividend owed
    g5 = A.report([], [rec], [], None)["G-5"]
    # CR17-AM9-1: the record is whole, so the other five quantities are rebuilt beside the verified refusal
    assert g5["refusals_verified"] == 1 and g5["unverified"] == [] and (g5["rebuilt"], g5["quantities"]) == (5, 6)
    for edit in (lambda r: r["quantities"][G.DIVIDEND].update(status="unresolved: something else"),
                 lambda r: r["quantities"][G.DIVIDEND].update(R=1.0),
                 lambda r: r["quantities"][G.DIVIDEND]["lattice"].update(G=1.0),
                 lambda r: r["old"][G.DIVIDEND].update(status="unresolved: edited")):
        bad = json.loads(json.dumps(rec))
        edit(bad)
        got = A.report([], [bad], [], None)["G-5"]
        assert got["refusals_verified"] == 0 and len(got["unverified"]) == 1
    other = {**json.loads(json.dumps(rec)), "id": "not-a-dev/0"}
    got = A.report([], [other], [], None)["G-5"]                            # no dev context to verify it against
    assert sorted(u["quantity"] for u in got["unverified"]) == sorted(GR.QUANTITIES)
    assert all(u["why"].startswith("not a dev context") for u in got["unverified"])
    assert got["refusals_verified"] == 0 and got["rebuilt"] == 0


def test_g5_compares_the_whole_stored_summaries(monkeypatch):
    """RC2-2: a stored lattice field or a non-registered reference field that disagrees with the rebuild fails."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    for side, edit in (("quantities", lambda v: v["lattice"].update(u_bump=0.5)),
                       ("quantities", lambda v: v.update(u_L=9.0)),
                       ("old", lambda v: v["lattice"].update(u_seq=0.5)),
                       ("old", lambda v: v.update(diff=9.0))):
        bad = json.loads(json.dumps(rec))
        edit(bad[side][G.VEGA])
        got = A.report([], [bad], [], None)["G-5"]
        key = "replay_mismatch" if side == "quantities" else "rebuild_mismatch"
        assert got[key] == [{"id": rec["id"], "quantity": G.VEGA}], (side, got[key])


def test_a_lattice_without_a_value_has_only_null_derived_fields():
    old_gr = frozen.load(frozen.REFERENCE)
    inp = {"lattice": {"G": None, "u_seq": None, "u_bump": None, "u_bump_raw": None, "u_L": None,
                       "u_seq_frozen": None, "E": None, "flags": ["short"]}, "lattice_tol": 1.0}
    assert A.lattice_derivation(G.GAMMA, inp, old_gr) == []
    inp["lattice"]["u_seq_frozen"] = 1.0                                    # the reviewer's gamma probe
    assert A.lattice_derivation(G.GAMMA, inp, old_gr) == ["u_seq_frozen"]


def test_g5_checks_the_stored_stricter_reasons_and_the_whole_counterfactual(monkeypatch):
    """Code review CR10-AM9-1 and -2: the stored lattice_stricter_why and every stored counterfactual field are
    compared with the rebuild, and stricter_reason_only comes from the rebuilt results."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.025, E=0.5 / 3, q=Q_AGREE)))
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["stricter_reason_only"] == [f"{rec['id']} {G.VEGA}"] and g5["replay_mismatch"] == []
    bad = json.loads(json.dumps(rec))
    bad["quantities"][G.VEGA]["lattice_stricter_why"] = None
    got = A.report([], [bad], [], None)["G-5"]
    assert got["replay_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA}]
    assert got["stricter_reason_only"] == [f"{rec['id']} {G.VEGA}"]           # from the rebuild, not the record
    bad = json.loads(json.dumps(rec))
    bad["counterfactual"][G.VEGA]["u_L"] = 987.0
    assert A.report([], [bad], [], None)["G-5"]["rebuild_mismatch"] == [{"id": rec["id"], "quantity": G.VEGA}]


# ── re-check 3: the dev context decides refusal or replay; records are exactly what stage B writes ──────────────

def _whys(rec, q):
    return [u["why"] for u in A.report([], [rec], [], None)["G-5"]["unverified"] if u["quantity"] == q]


def test_a_planted_resolved_record_on_a_refused_quantity_fails(monkeypatch):
    """RC3-1, the reviewer's probe: G0-exempt/1 owes no dividend, so its dividend must be the pre-solve refusal
    whatever the record says; a whole, consistent studied record planted there is not rebuilt and fails G-5."""
    src = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    rec = _refusal_record("G0-exempt", 1, G.DIVIDEND, G.GreekConfig(), monkeypatch)
    rec["quantities"][G.DIVIDEND] = src["quantities"][G.VEGA]
    rec["old"][G.DIVIDEND] = src["old"][G.VEGA]
    rec["resolve_inputs"][G.DIVIDEND] = src["resolve_inputs"][G.VEGA]
    rec["counterfactual"][G.DIVIDEND] = src["counterfactual"][G.VEGA]
    g5 = A.report([], [rec], [], None)["G-5"]
    # the record is whole (CR17-AM9-1): its five genuine quantities are rebuilt, the planted dividend earns nothing
    assert g5["rebuilt"] == 5 and g5["refusals_verified"] == 0 and g5["pass"] is False
    assert [u["quantity"] for u in g5["unverified"]] == [G.DIVIDEND]
    assert any("refused quantity carries" in u["why"] for u in g5["unverified"])


def test_a_refusal_carrying_a_counterfactual_or_inputs_fails(monkeypatch):
    """RC3-2: a genuine refusal with a stored counterfactual (or recorded inputs) beside it is not accepted."""
    monkeypatch.setattr(A, "_W", {"old_gr": frozen.load(frozen.REFERENCE), "cfg": G.GreekConfig()})
    rec = _refusal_record("G0-exempt", 1, G.DIVIDEND, G.GreekConfig(), monkeypatch)
    assert A.report([], [rec], [], None)["G-5"]["refusals_verified"] == 1
    for side in ("counterfactual", "resolve_inputs"):
        bad = json.loads(json.dumps(rec))
        bad[side][G.DIVIDEND] = {**{k: None for k in A.REF_KEYS}, "R": 1.0}
        g5 = A.report([], [bad], [], None)["G-5"]
        assert g5["refusals_verified"] == 0 and g5["pass"] is False
    bad = json.loads(json.dumps(rec))
    bad["resolve_inputs"]["not-a-quantity"] = {}
    assert _whys(bad, "not-a-quantity") == ["resolve_inputs for a quantity not studied"]


@pytest.mark.parametrize("edit,start", [
    (lambda r: r["resolve_inputs"][G.VEGA].pop("q"), "the recorded call has fields"),          # was a KeyError
    (lambda r: r["resolve_inputs"][G.VEGA]["f"].update(tol=999.0), "the recorded FD tol"),
    (lambda r: r["resolve_inputs"][G.VEGA]["lattice"].pop("u_seq_frozen"), "the recorded lattice has fields"),
    (lambda r: r["old"][G.VEGA]["lattice"].pop("u_L"), "the frozen lattice summary has fields"),  # an expected null
    (lambda r: r["quantities"][G.VEGA].pop("lattice_tol"), "the new summary has fields"),
    (lambda r: r["counterfactual"][G.VEGA].pop("u_L"), "the stored counterfactual has fields"),
    (lambda r: r["resolve_inputs"][G.VEGA].update(tol="1.0"), "the recorded tol is not"),
])
def test_a_partial_or_contradictory_studied_record_is_listed(monkeypatch, edit, start):
    """RC3-3: every field stage B writes, explicit nulls included, and f.tol == tol; listed, never a crash."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    assert _whys(rec, G.VEGA) == []
    edit(rec)
    whys = _whys(rec, G.VEGA)
    assert len(whys) == 1 and whys[0].startswith(start), whys


def _set(path, value):
    def edit(r):
        d = r
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = value
    return edit


def _listed(q):
    return lambda g5: any(u["quantity"] == q for u in g5["unverified"])


def _no_credit(q):
    """The quantity is listed with the schema's reason and earns no rebuild (RC4-2, RC4-3)."""
    return lambda g5: g5["rebuilt"] == 0 and any(u["quantity"] == q and "is not a finite float" in u["why"]
                                                 for u in g5["unverified"])


@pytest.mark.parametrize("edits,check", [
    ([_set(("quantities", G.VEGA), None)], _listed(G.VEGA)),                           # CR12-AM9-1: was AttributeError
    ([_set(("old", G.VEGA), None)], _listed(G.VEGA)),
    ([_set(("quantities", G.VEGA), [])], _listed(G.VEGA)),
    ([_set(("quantities",), [])], _listed(None)),
    ([_set(("old",), "x")], _listed(None)),
    # was TypeError in a ratio; then a replay mismatch; now the schema refuses the type before replay (RC4-2, stricter)
    ([_set(("quantities", G.VEGA, "tol"), "1.0")], _no_credit(G.VEGA)),
    ([_set(("quantities", G.VEGA, "tol"), "1.0"),
      lambda r: r["resolve_inputs"][G.VEGA].pop("q")], _listed(G.VEGA)),
    ([_set(("quantities", G.VEGA, "tol"), "1.0"), _set(("quantities", G.VEGA, "lattice_tol"), 0.5),
      _set(("quantities", G.VEGA, "R"), 2.0), lambda r: r["resolve_inputs"][G.VEGA].pop("q")], _listed(G.VEGA)),             # the reviewer's TypeError probe
    ([_set(("quantities", G.VEGA, "tol"), float("nan")),
      _set(("quantities", G.VEGA, "R"), 2.0)], _no_credit(G.VEGA)),
    ([_set(("quantities",), 1)], _listed(None)),                                       # CR13-AM9-1: was TypeError
    ([_set(("quantities",), [{}])], _listed(None)),
    ([_set(("quantities", G.VEGA, "tol"), 10 ** 400), _set(("quantities", G.VEGA, "lattice_tol"), 0.5),
      _set(("quantities", G.VEGA, "R"), 2.0), lambda r: r["resolve_inputs"][G.VEGA].pop("q")],
     _listed(G.VEGA)),                                                                  # CR13-AM9-2: was OverflowError
])
def test_a_malformed_summary_fails_g5_without_a_crash(monkeypatch, edits, check):
    """CR12-AM9-1: a stored summary or record of the wrong shape, or a non-numeric stored value, fails G-5 and is
    listed; the report never raises."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    g5 = A.report([], [rec], [], None)["G-5"]
    assert _whys(rec, G.VEGA) == [] and not g5["replay_mismatch"] and not _listed(None)(g5)
    for edit in edits:
        edit(rec)
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["pass"] is False and check(g5)


def test_stage_c_with_a_malformed_record_is_a_mismatch(monkeypatch):
    """CR12-AM9-1: stage C's record of the wrong shape is a mismatch, never a crash."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    g5 = A.report([], [rec], [{"id": rec["id"], "quantities": None}], None)["G-5"]
    assert g5["reconstruction_mismatch"] and g5["pass"] is False


def test_a_record_that_cannot_be_read_whole_contributes_nothing(monkeypatch):
    """CR13-AM9: any failure while checking a record rolls back what that record added and lists it (fail-closed)."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    assert A.report([], [rec], [], None)["G-5"]["rebuilt"] == 1

    def boom(*a, **k):
        raise RuntimeError("probe")
    monkeypatch.setattr(A, "_ref_summary", boom)
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["rebuilt"] == 0 and g5["pass"] is False
    assert [u for u in g5["unverified"] if u["quantity"] is None] == [
        {"id": rec["id"], "quantity": None, "why": "the record cannot be read: RuntimeError: probe"}]
    assert not any(u["quantity"] == G.VEGA for u in g5["unverified"])


@pytest.mark.parametrize("fulls,refs,key", [
    (lambda r: [r, 5], lambda r: [], "stage_B_unreadable"),
    (lambda r: [{**r, "id": ["x"]}], lambda r: [], "stage_B_unreadable"),
    (lambda r: [r], lambda r: [None], "stage_C_unreadable"),
    (lambda r: [{**r, "cpu_s": "1"}], lambda r: [], "stage_B_bad_cpu"),
    (lambda r: [{**r, "cpu_s": float("nan")}], lambda r: [], "stage_B_bad_cpu"),
    (lambda r: [r], lambda r: [{"id": r["id"], "quantities": {}, "cpu_s": -1.0}], "stage_C_bad_cpu"),
    (lambda r: [{**r, "cpu_s": 10 ** 400}], lambda r: [], "stage_B_bad_cpu"),          # CR14-AM9-1: was OverflowError
    (lambda r: [r], lambda r: [{"id": r["id"], "quantities": {}, "cpu_s": 10 ** 400}], "stage_C_bad_cpu"),
])
def test_an_unreadable_stage_b_or_c_line_fails_completeness(monkeypatch, fulls, refs, key):
    """CR13-AM9: a stage B or C line that is not a record with a string id, or a CPU time that is not a finite
    non-negative number, is listed in completeness and fails every gate; the report never raises."""
    rec = json.loads(json.dumps(_stage_b(monkeypatch, 1.0, 0.0, q=Q_AGREE)))
    out = A.report([], fulls(rec), refs(rec), None)
    assert out["complete"][key] and out["complete"]["pass"] is False and out["G-5"]["pass"] is False


@pytest.mark.parametrize("studied", [True, False])
def test_a_record_with_a_bad_cpu_time_counts_nothing(monkeypatch, studied):
    """CR15-AM9-1: a stage B record that completeness rejects adds neither a rebuild nor a verified refusal."""
    if studied:
        rec = _whole_record(monkeypatch, "G1-nodiv", 0)
    else:
        rec = _refusal_record("G0-exempt", 1, G.DIVIDEND, G.GreekConfig(), monkeypatch)
    g5 = A.report([], [rec], [], None)["G-5"]
    # CR17-AM9-1: credit needs a whole record, so every quantity of it is credited before the CPU time is damaged
    assert g5["rebuilt"] + g5["refusals_verified"] == g5["quantities"] == 6 and g5["unverified"] == []
    rec["cpu_s"] = 10 ** 400
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["rebuilt"] == 0 and g5["refusals_verified"] == 0 and g5["pass"] is False


def _sound(g5) -> bool:
    """G-5's own verdict on the records given, completeness aside: nothing listed, nothing mismatched, every
    quantity credited."""
    return (not g5["unverified"] and not g5["unexplained"] and not g5["reconstruction_mismatch"]
            and not g5["replay_mismatch"] and not g5["derivation_mismatch"] and not g5["rebuild_mismatch"]
            and g5["rebuilt"] + g5["refusals_verified"] == g5["quantities"])


@pytest.mark.parametrize("path,value", [
    # RC4-1: a stored value of another type that Python's == calls equal (false == 0.0, 1 == 1.0, 1 == True)
    (("quantities", G.VEGA, "diff"), False),
    (("old", G.VEGA, "diff"), False),
    (("counterfactual", G.VEGA, "diff"), False),
    (("quantities", G.VEGA, "lattice", "u_bump"), False),
    (("old", G.VEGA, "lattice", "u_bump"), False),
    (("quantities", G.VEGA, "R"), 1),
    (("old", G.VEGA, "u_FD"), 0),
    (("counterfactual", G.VEGA, "corroborators", "Q", "qualified"), 1),
    (("quantities", G.VEGA, "corroborators", "lattice", "agrees"), 1),
    # RC4-2, the reviewer's probes on a recorded call, and more of the kind
    (("resolve_inputs", G.VEGA, "q", "u_ref"), -99.0),
    (("resolve_inputs", G.VEGA, "f", "flags"), {}),
    (("resolve_inputs", G.VEGA, "q", "flags"), ""),
    (("resolve_inputs", G.VEGA, "lattice", "u_bump_raw"), False),
    (("resolve_inputs", G.VEGA, "f", "u_bump"), False),
    (("resolve_inputs", G.VEGA, "f", "u_ref"), -0.01),
    (("resolve_inputs", G.VEGA, "f", "R"), float("inf")),
    (("resolve_inputs", G.VEGA, "f", "flags"), [1]),
    (("resolve_inputs", G.VEGA, "lattice", "flags"), None),
    (("resolve_inputs", G.VEGA, "lattice_tol"), -1.0),
    (("resolve_inputs", G.VEGA, "f", "tol"), 0.0),
    # stored summaries of the wrong type or sign
    (("quantities", G.VEGA, "u"), -0.01),
    (("quantities", G.VEGA, "status"), ""),
    (("quantities", G.VEGA, "corroborated_by"), "lattice"),
    (("quantities", G.VEGA, "lattice", "flags"), None),
    (("quantities", G.VEGA, "lattice_stricter_why"), []),                 # resolve() never writes an empty one
    (("quantities", G.VEGA, "lattice_stricter_why"), [""]),
    (("quantities", G.VEGA, "corroborated_by"), []),
    (("old", G.VEGA, "corroborated_by"), ["FD"]),
    (("counterfactual", G.VEGA, "corroborated_by"), ["lattice", "lattice"]),
    (("old", G.VEGA, "lattice", "u_L"), 0.05),
    (("counterfactual", G.VEGA, "tol"), float("nan")),
])
def test_a_damaged_quantity_loses_its_credit_from_a_sound_baseline(monkeypatch, path, value):
    """RC4-1, RC4-2, RC4-3 (CR17-AM9-2): from a complete run on which G-5 passes, one damaged value of vega (of
    another type, sign or range, or one == cannot tell apart) takes vega's credit away and G-5 fails."""
    run3 = _passing_run(monkeypatch)
    complete, g5 = _g5_of(run3)
    assert complete["pass"] and g5["pass"] and (g5["rebuilt"], g5["refusals_verified"]) == (5, 1)
    _set(path, value)(run3[1])
    complete, g5 = _g5_of(run3)
    assert g5["pass"] is False and not _sound(g5)
    assert (g5["rebuilt"], g5["refusals_verified"]) == (4, 1)           # vega alone lost its credit
    assert [u["quantity"] for u in g5["unverified"]] == [G.VEGA]             # listed by the schema
    assert complete["stage_B_malformed"] == [run3[1]["id"]] and complete["pass"] is False


@pytest.mark.parametrize("path,value", [
    ((G.VEGA, "diff"), False), ((G.VEGA, "R"), 1), ((G.VEGA, "lattice", "u_bump"), False),
    ((G.VEGA, "corroborators", "Q", "agrees"), 1), ((G.VEGA, "tol"), "1.0"), ((GR.PRICE, "status"), ""),
])
def test_a_damaged_stage_c_value_is_a_mismatch(monkeypatch, path, value):
    """RC4-1 for stage C (CR17-AM9-2): from a complete run G-5 passes, a frozen-run value of another type, though
    == calls it equal, is a mismatch and G-5 fails."""
    run3 = _passing_run(monkeypatch)
    assert _g5_of(run3)[1]["pass"] is True
    _set(("quantities",) + path, value)(run3[2])
    complete, g5 = _g5_of(run3)
    assert g5["pass"] is False and g5["reconstruction_mismatch"]
    assert complete["stage_C_malformed"] == [run3[2]["id"]]


def test_work_is_mandatory_and_a_duplicate_earns_no_credit(monkeypatch):
    """RC4-5: work is metadata stage B always writes, so a record without it is malformed and earns no credit;
    a duplicate of a context earns none for either copy. From a complete run G-5 passes (CR17-AM9-2)."""
    run3 = _passing_run(monkeypatch)
    rec = run3[1]
    assert _g5_of(run3)[1]["pass"] is True
    bare = {k: v for k, v in rec.items() if k != "work"}
    complete, g5 = _g5_of((run3[0], bare, run3[2]))
    assert (g5["rebuilt"], g5["refusals_verified"]) == (0, 0) and g5["pass"] is False
    assert complete["stage_B_malformed"] == [rec["id"]]
    bad = json.loads(json.dumps(rec))
    bad["work"]["fd_solves"] = 1.5
    complete, g5 = _g5_of((run3[0], bad, run3[2]))
    assert complete["stage_B_malformed"] == [rec["id"]] and (g5["rebuilt"], g5["refusals_verified"]) == (0, 0)
    out = A.report([run3[0]], [rec, json.loads(json.dumps(rec))], [run3[2]], None)
    assert (out["G-5"]["rebuilt"], out["G-5"]["refusals_verified"]) == (0, 0) and out["G-5"]["pass"] is False
    assert out["complete"]["stage_B_duplicates"] == [rec["id"]]
    assert [u["why"] for u in out["G-5"]["unverified"] if u["quantity"] is None].count(
        "a duplicate record of this context") == 2


@pytest.mark.parametrize("edit", [
    lambda r: r["old"].pop(GR.PRICE),                                        # Codex's probe: a frozen summary gone
    lambda r: r["quantities"].pop(GR.PRICE),
    lambda r: r["quantities"].update(extra=dict(r["quantities"][G.DIVIDEND])),
    lambda r: r["old"].update(extra=dict(r["old"][G.DIVIDEND])),
    # a partial refusal record: the dividend's refusal alone
    lambda r: [r[k].pop(q) for k in ("quantities", "old") for q in GR.QUANTITIES if q != G.DIVIDEND]
    and [r[k].clear() for k in ("resolve_inputs", "counterfactual")],
])
def test_a_record_without_every_quantity_earns_no_credit(monkeypatch, edit):
    """CR17-AM9-1: a stage B record without exactly the reference study's quantities, both ways, earns no credit
    for any of them, rebuilt or refused, and G-5 fails."""
    run3 = _passing_run(monkeypatch)
    assert _g5_of(run3)[1]["pass"] is True
    edit(run3[1])
    complete, g5 = _g5_of(run3)
    assert (g5["rebuilt"], g5["refusals_verified"]) == (0, 0) and g5["pass"] is False
    assert [u["why"] for u in g5["unverified"] if u["quantity"] is None]          # the record itself is listed
    assert complete["stage_B_malformed"] == [run3[1]["id"]] and complete["pass"] is False


def test_refusal_summaries_must_have_every_field(monkeypatch):
    """RC3-3: refusal summaries reduced to their status alone are not accepted."""
    rec = _refusal_record("G0-exempt", 1, G.DIVIDEND, G.GreekConfig(), monkeypatch)
    for side in ("quantities", "old"):
        rec[side][G.DIVIDEND] = {"status": rec[side][G.DIVIDEND]["status"]}
    g5 = A.report([], [rec], [], None)["G-5"]
    assert g5["refusals_verified"] == 0 and len(g5["unverified"]) == 1

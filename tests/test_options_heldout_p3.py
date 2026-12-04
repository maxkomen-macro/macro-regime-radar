"""The Phase 3 freeze and held-out runner (design-P3-approved.md 8.2, 8.5, 10; Max's P3-A21 of 2026-11-18).

freeze_p3: the FD role rule (a refusal is not agreement), the sizes and caps, the controls' sizes and the E-strata's
proposal counts, the hash check, and the seed refusal. heldout_p3: the population is the freeze's and nothing else
(seed order, controls taken from it by inputs alone, a fixed interleaved order), the refusals before any work, the
resumable results, and the CPU meter (clean and stopped sessions, the stop before the cap). One end-to-end run on a
test seed exercises every job kind, the Phase 2 rows, resume and the report. No held-out seed is used here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.options_bench import cases
from scripts.options_bench import controls_p3 as C
from scripts.options_bench import freeze_p3 as F
from scripts.options_bench import heldout_p3 as H
from scripts.options_bench import regions_p3 as RG
from scripts.options_bench import report_p3 as R
from scripts.options_bench import run_p3
from src.desk import options_greeks as G

TEST_SEED = 4242      # test-only; never a registered or held-out seed


def wide_regions() -> dict:
    s = RG.Support(ks_call=(0.05, 20.0), ks_put=(0.05, 20.0), rho=(-0.75, 0.75), q=(-0.1, 0.1), n_divs_max=64,
                   pv_over_s_max=0.9)
    return RG.Regions(s, {}, (RG.Carve("sigma < 0.01", "sigma", "<", 0.01),)).to_json()


@pytest.fixture(autouse=True)
def _runner_mechanics(monkeypatch):
    """These tests exercise the runner's mechanics on tiny freezes, which are no Phase 3b freeze: the P3-AM9 guard
    that requires one (CR2-AM9-2) is cleared in-process here and tested in test_options_heldout_p3b.py."""
    monkeypatch.setattr(H, "REQUIRE_PHASE3B", False)


def tiny_freeze(**over) -> dict:
    fr = {"held_out": {"seed": TEST_SEED, "sizes": {"G0-exempt": 1, "X1-outside": 1}, "named": False},
          "used_seeds": list(F.USED_SEEDS), "config": {"f_p": 2.0}, "regions": wide_regions(),
          "targeted": {G.GAMMA: ["G0-exempt"]}, "cross_check_required": [],
          "controls": {"c2": {"G0-exempt": {"base": 1, "dividend": 0}},
                       "e_strata": {"G0-exempt": {"proposals": 6, "base": 1, "dividend": 0}}},
          "repeat_every": 50,
          "cpu": {"cap_hours": 130.0, "stop_margin_hours": 0.05, "no_submit_margin_hours": 0.5, "sample_seconds": 1.0},
          "workers": 2, "files_sha256": F.file_hashes()}
    fr.update(over)
    return fr


# ── freeze_p3 ───────────────────────────────────────────────────────────────

def _role_rows():
    rec = lambda i, g: {"case": cases.case(F.DEV_SEED, g, i).to_json()}
    recs = {f"G1-nodiv/{i}": rec(i, "G1-nodiv") for i in range(200)}
    rows = []
    for i in range(200):
        r = {"id": f"G1-nodiv/{i}", "group": "G1-nodiv", "ref": {"status": "resolved", "R": 1.0, "u": 0.0001, "tol": 0.01},
             "v1": 1.0, "v2": 1.0}
        rows.append(r)
    return rows, recs


def test_the_fd_role_rule_counts_a_refusal_as_not_agreeing():
    rows, recs = _role_rows()
    reg = RG.Regions(RG.Support((0.05, 20), (0.05, 20), (-1, 1), (-1, 1), 64, 0.9))
    assert F.fd_role_rule(rows, recs, reg)["holds"]
    rows[0] = {**rows[0], "refused": "work cap"}
    rows[0].pop("v2")
    rows[1] = {**rows[1], "refused": "work cap"}
    rows[1].pop("v2")
    rows[2] = {**rows[2], "refused": "work cap"}
    rows[2].pop("v2")
    got = F.fd_role_rule(rows, recs, reg)
    assert got["groups"]["G1-nodiv"]["refused"] == 3 and got["groups"]["G1-nodiv"]["share"] == 197 / 200
    assert not got["holds"]                                   # 98.5% < 99%


def test_the_fd_role_rule_fails_on_any_confirmed_failure_and_skips_inputs_outside_omega_x():
    rows, recs = _role_rows()
    rows[5] = {**rows[5], "v2": 1.0 + 0.02}                   # |V − R| > tol + u: a confirmed failure
    reg = RG.Regions(RG.Support((0.05, 20), (0.05, 20), (-1, 1), (-1, 1), 64, 0.9))
    got = F.fd_role_rule(rows, recs, reg)
    assert got["groups"]["G1-nodiv"]["failures"] == ["G1-nodiv/5"] and not got["holds"]
    sigma5 = cases.Case.from_json(recs["G1-nodiv/5"]["case"]).sigma
    carved = RG.Regions(reg.support, {}, (RG.Carve("x", "sigma", "==", sigma5),))
    assert F.fd_role_rule(rows, recs, carved)["holds"]       # the carve-out removes it from Ω_X


def test_sizes_follow_8_2_with_each_group_s_cap():
    rt = {"G1-nodiv": {G.GAMMA: (100, 0.5), G.DIVIDEND: (0, 0.0)},
          "G6-long": {G.DIVIDEND: (80, 0.1)},
          "G3-carry-itm": {G.DIVIDEND: (40, 0.1), G.GAMMA: (100, 0.0)}}
    got = F.plan_sizes(rt)
    assert got["pairs"]["gamma|G1-nodiv"]["n"] == 750 and got["groups"]["G1-nodiv"] == 750
    assert got["pairs"]["dividend|G1-nodiv"]["standing"] == "not applicable"
    # 300/(0.8·0.1) = 3,750 > 3,500 (G6) and > 2,500 (G3): both are the owner's decision, never left untargeted
    assert got["pairs"]["dividend|G6-long"]["standing"] == "decision needed"
    assert got["pairs"]["dividend|G3-carry-itm"]["standing"] == "decision needed"
    assert got["pairs"]["gamma|G3-carry-itm"]["standing"] == "not targeted"
    assert set(got["decisions"]) == {"dividend|G6-long", "dividend|G3-carry-itm", "gamma|G3-carry-itm"}
    assert F.plan_sizes({"G6-long": {G.DIVIDEND: (80, 0.11)}})["groups"]["G6-long"] == 3410


def test_control_sizes_give_each_quantity_300_scored_at_80_percent_of_its_dev_rate():
    rows = []
    for i in range(100):
        st = {k: "scored" for k in ("price", "gamma", "vega", "rho")}
        st["theta"] = "scored" if i < 92 else "unresolved: x"
        st["dividend"] = ("scored" if i % 2 == 0 else "unresolved: not applicable: no dividend owed")
        rows.append({"stage": "c2_fd", "key": f"c2_fd|G3-carry-itm/{i}", "status": st, "error": None})
    got = F.control_sizes(rows)["c2_fd|G3-carry-itm"]
    assert got["base"] == 408                              # theta: ceil(300 / (0.8·0.92))
    assert got["dividend_applicable"] == 50 and got["dividend"] == 375


def test_e_strata_proposals_follow_dr_15():
    acc = {"proposals": 1000, "kept": 250, "kept_with_dividends": 25}
    got = F.e_plan(388, 375, acc)
    assert got["proposals"] == max(RG.stratum_proposals(388, 0.25), RG.stratum_proposals(375, 0.025)) == 30000
    assert F.e_plan(300, 0, acc)["proposals"] == 2400


def test_the_freeze_check_names_every_changed_file(tmp_path):
    fr = {"files_sha256": F.file_hashes()}
    assert F.check_freeze(fr) == []
    fr["files_sha256"]["scripts/options_bench/score_p3.py"] = "0" * 64
    fr["files_sha256"]["scripts/options_bench/not_a_file.py"] = "0" * 64
    assert F.check_freeze(fr) == ["scripts/options_bench/not_a_file.py", "scripts/options_bench/score_p3.py"]
    assert "scripts/options_bench/heldout_p3.py" in fr["files_sha256"]
    assert "tests/fixtures/options_pre_phase3/options_adaptive_2ff3e8b.py" in fr["files_sha256"]


def test_the_freeze_refuses_a_registered_seed(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"sizes": {"groups": {}}, "regions": {}, "targeted": {}, "rates": {}, "controls": {}}))
    cfg = tmp_path / "cfg.json"
    cfg.write_text("{}")
    for seed in F.USED_SEEDS:
        with pytest.raises(SystemExit, match="registered"):
            F.main(["freeze", "--plan", str(plan), "--config", str(cfg), "--seed", str(seed), "--seed-note", "x",
                    "--out", str(tmp_path / "f.json")])


def test_the_cross_check_factor_is_a_config_key():
    assert run_p3.x_config({"f_p": 2.0, "h_r": 1e-4}).f_p == 2.0
    assert run_p3.x_config(None) == run_p3.oa.XConfig()
    run_p3.greek_config({"f_p": 2.0, "smooth_divs": True})   # neither is a GreekConfig key, and neither raises


# ── heldout_p3: the population ───────────────────────────────────────────────

def test_the_population_is_the_freeze_s_in_seed_order_with_controls_chosen_by_inputs():
    fr = tiny_freeze(held_out={"seed": TEST_SEED, "sizes": {"G3-carry-itm": 30, "X1-outside": 2}, "named": True},
                     controls={"c2": {"G3-carry-itm": {"base": 10, "dividend": 12}},
                               "e_strata": {"E-div": {"proposals": 4000, "base": 5, "dividend": 8}}})
    jobs, short = H.population(fr)
    again, _ = H.population(fr)
    assert [j["key"] for j in jobs] == [j["key"] for j in again]
    drawn = [cases.Case.from_json(j["case"]) for j in jobs if j["key"].startswith("case|G3")]
    assert [c.to_json() for c in sorted(drawn, key=lambda c: int(c.id.split("/")[1]))] == \
        [c.to_json() for c in RG.held_out(TEST_SEED, {"G3-carry-itm": 30})]
    assert {j["case"]["id"] for j in jobs if j["key"].startswith("case|named/")} == {c.id for c in cases.NAMED}
    base = [j for j in jobs if j["key"].startswith("c2_fd|")]
    assert sorted(int(j["case"]["id"].split("/")[1]) for j in base) == list(range(10))
    div = [j for j in jobs if j["key"].startswith("c2_fd_div|")]
    assert all(j["case"]["divs"] and int(j["case"]["id"].split("/")[1]) >= 10 for j in div)
    assert all(j["quantities"] == [G.DIVIDEND] for j in div)
    with_div = [c for c in RG.held_out(TEST_SEED, {"G3-carry-itm": 30}) if c.divs]
    in_base = sum(1 for c in with_div[:12] if int(c.id.split("/")[1]) < 10)
    assert len(div) == min(12, len(with_div)) - in_base
    kept = C.e_population(TEST_SEED, "E-div", 4000)
    assert sorted(j["case"]["id"] for j in jobs if j["key"].startswith("e|")) == sorted(c.id for c in kept[:5])
    assert ("c2|G3-carry-itm|dividend" in short) == (len(with_div) < 12)


def test_the_population_reports_a_sample_not_reached_and_never_draws_more():
    fr = tiny_freeze(held_out={"seed": TEST_SEED, "sizes": {"G1-nodiv": 3}, "named": False},
                     controls={"c2": {"G1-nodiv": {"base": 5, "dividend": 0}},
                               "e_strata": {"E-vol": {"proposals": 10, "base": 50, "dividend": 0}}})
    jobs, short = H.population(fr)
    assert short["c2|G1-nodiv|base"] == {"needed": 5, "available": 3}
    assert short["e|E-vol|base"]["needed"] == 50 and short["e|E-vol|base"]["available"] <= 10
    assert sum(1 for j in jobs if j["key"].startswith("case|")) == 3


def test_the_order_interleaves_every_stream_by_its_fraction():
    fr = tiny_freeze(held_out={"seed": TEST_SEED, "sizes": {"G0-exempt": 40, "G1-nodiv": 4}, "named": False},
                     controls={"c2": {}, "e_strata": {}})
    jobs, _ = H.population(fr)
    first = [j["key"] for j in jobs[:12]]
    assert sum(k.startswith("case|G1") for k in first) == 1   # 1 of 4 G1 cases in the first 10 of 40 G0 ones
    assert H.fingerprint(jobs) != H.fingerprint(H.population(tiny_freeze(
        held_out={"seed": TEST_SEED + 1, "sizes": {"G0-exempt": 40, "G1-nodiv": 4}, "named": False},
        controls={"c2": {}, "e_strata": {}}))[0])


# ── heldout_p3: refusals, results, meter ────────────────────────────────────

@pytest.fixture
def clean_git(monkeypatch):
    monkeypatch.setattr(H, "git_state", lambda: {"head": "f" * 40, "tracked_changes": ""})


def test_preflight_refuses_changed_files_used_seeds_tracked_changes_and_foreign_runs(tmp_path, monkeypatch, clean_git):
    fp = tmp_path / "freeze.json"
    fr = tiny_freeze()
    fp.write_text(json.dumps(fr))
    jobs, _ = H.population(fr)
    H.preflight(fr, fp, tmp_path / "out", jobs)
    bad = tiny_freeze()
    bad["files_sha256"] = {**bad["files_sha256"], "scripts/options_bench/score_p3.py": "0" * 64}
    with pytest.raises(SystemExit, match="differ from the freeze"):
        H.preflight(bad, fp, tmp_path / "out", jobs)
    for seed in (F.DEV_SEED, 20261117):
        with pytest.raises(SystemExit, match="registered seed"):
            H.preflight(tiny_freeze(held_out={**fr["held_out"], "seed": seed}), fp, tmp_path / "out", jobs)
    monkeypatch.setattr(H, "git_state", lambda: {"head": "f" * 40, "tracked_changes": " M src/desk/options_fd.py"})
    with pytest.raises(SystemExit, match="tracked changes"):
        H.preflight(fr, fp, tmp_path / "out", jobs)
    monkeypatch.setattr(H, "git_state", lambda: {"head": "f" * 40, "tracked_changes": ""})
    out = tmp_path / "run"
    out.mkdir()
    (out / H.RESULTS).write_text('{"key": "x"}\n')
    with pytest.raises(SystemExit, match="no manifest"):
        H.preflight(fr, fp, out, jobs)
    (out / H.RESULTS).unlink()
    (out / H.MANIFEST).write_text(json.dumps({**H.preflight(fr, fp, out, jobs), "population_sha256": "0"}))
    with pytest.raises(SystemExit, match="population_sha256"):
        H.preflight(fr, fp, out, jobs)


def test_results_drop_only_a_partial_last_line(tmp_path):
    p = tmp_path / "r.jsonl"
    p.write_text('{"key": "a"}\n{"key": "b"}\n{"key": "c", "tru')
    assert [r["key"] for r in H.read_results(p)] == ["a", "b"]
    assert p.read_text() == '{"key": "a"}\n{"key": "b"}\n'
    p.write_text('{"key": "a"}\n{"ke\n{"key": "b"}\n')
    with pytest.raises(SystemExit, match="damaged line 2"):
        H.read_results(p)


def test_the_meter_counts_every_session_and_surcharges_one_that_stopped_without_an_end(tmp_path):
    m = tmp_path / H.METER
    rows = [{"session": "a", "kind": "start", "wall_s": 0, "cpu_s": 1.0, "workers": 4},
            {"session": "a", "kind": "sample", "wall_s": 100, "cpu_s": 380.0, "workers": 4},
            {"session": "a", "kind": "end", "wall_s": 101, "cpu_s": 400.5, "workers": 4, "why": "finished"},
            {"session": "b", "kind": "start", "wall_s": 0, "cpu_s": 0.5, "workers": 4},
            {"session": "b", "kind": "sample", "wall_s": 60, "cpu_s": 230.0, "workers": 4}]
    m.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"session": "b", "kind": "sam')
    total, sessions = H.prior_cpu(m, 4, 15.0)
    assert total == pytest.approx(400.5 + 230.0 + 4 * 15.0)
    assert {s["session"]: s["end"] for s in sessions} == {"a": True, "b": False}
    assert H.proc_cpu(os.getpid()) >= 0.0 and H.proc_cpu(2 ** 22 + 12345) is None


def test_a_run_at_its_cap_submits_nothing(tmp_path, clean_git):
    fp = tmp_path / "freeze.json"
    fr = tiny_freeze(cpu={"cap_hours": 1.0, "stop_margin_hours": 0.05, "no_submit_margin_hours": 0.5,
                          "sample_seconds": 1.0})
    fp.write_text(json.dumps(fr))
    out = tmp_path / "run"
    out.mkdir()
    (out / H.METER).write_text(json.dumps({"session": "a", "kind": "end", "wall_s": 9, "cpu_s": 0.6 * 3600,
                                           "workers": 2}) + "\n")
    assert H.main(["--freeze", str(fp), "--out", str(out)]) == 3
    assert not (out / H.RESULTS).exists() or not (out / H.RESULTS).read_text()


def test_end_to_end_on_a_test_seed_every_job_kind_resume_and_the_report(tmp_path, clean_git):
    fp = tmp_path / "freeze.json"
    fr = tiny_freeze()
    fp.write_text(json.dumps(fr))
    out = tmp_path / "run"
    assert H.main(["--freeze", str(fp), "--out", str(out)]) == 0
    res = H.read_results(out / H.RESULTS)
    jobs, _ = H.population(fr)
    assert sorted(r["key"] for r in res) == sorted(j["key"] for j in jobs)
    assert not [r for r in res if "error" in r]
    by = {r["key"]: r for r in res}
    g0 = by["case|G0-exempt/0"]["rec"]
    assert g0["phase2_rows"]["answer_json_identical"] and g0["phase2_rows"]["full_identical"]
    assert g0["phase2_rows"]["old_version"] == "adaptive-p2.1" and g0["repeat_identical"] is True
    assert "refs" in g0 and "delta_ref" in g0 and g0["case"]["id"] == "G0-exempt/0"
    assert "c2" in by["c2_fd|G0-exempt/0"] and "c2" in by["c2_q|G0-exempt/0"]
    e = [r for r in res if r["kind"] == "e"]
    assert len(e) == 1 and "c1" in e[0] and "c2" in e[0]
    meter = [json.loads(x) for x in (out / H.METER).read_text().splitlines()]
    assert meter[0]["kind"] == "start" and meter[-1]["kind"] == "end" and meter[-1]["why"] == "finished"
    assert meter[-1]["cpu_s"] >= sum(r["cpu_s"] for r in res) * 0.9
    man = json.loads((out / H.MANIFEST).read_text())
    assert man["seed"] == TEST_SEED and man["sessions"][0]["why"] == "finished"
    # resume: nothing left to run, a second session recorded, the results untouched
    before = (out / H.RESULTS).read_text()
    assert H.main(["--freeze", str(fp), "--out", str(out)]) == 0
    assert (out / H.RESULTS).read_text() == before
    assert len(json.loads((out / H.MANIFEST).read_text())["sessions"]) == 2
    rep = R.report(fp, out)
    assert rep["complete"] and rep["finished"] == len(jobs)
    assert rep["rows"]["X1"] == "pass" and rep["rows"]["Phase 2 rows: Tier 2 bit-identical to adaptive-p2.1"] == "pass"
    assert rep["rows"]["pair gamma|G0-exempt"] == "not established"      # one context: fewer than 300 scored
    assert rep["by_the_frozen_rules"] == "not accepted by the frozen rules"
    assert rep["c2"]["c2_fd"]["G0-exempt"]["quantities"]["dividend"]["verdict"] == "not applicable"
    assert rep["cpu"]["total_cpu_hours"] > 0


def test_a_foreign_result_is_refused_on_resume(tmp_path, clean_git):
    fp = tmp_path / "freeze.json"
    fr = tiny_freeze(controls={"c2": {}, "e_strata": {}}, held_out={"seed": TEST_SEED, "sizes": {"X1-outside": 1},
                                                                  "named": False})
    fp.write_text(json.dumps(fr))
    out = tmp_path / "run"
    assert H.main(["--freeze", str(fp), "--out", str(out)]) == 0
    other = cases.case(TEST_SEED + 1, "X1-outside", 0).to_json()
    lines = (out / H.RESULTS).read_text().splitlines()
    r = json.loads(lines[0])
    r["rec"]["case"] = other
    (out / H.RESULTS).write_text(json.dumps(r) + "\n")
    with pytest.raises(SystemExit, match="not jobs of this population"):
        H.main(["--freeze", str(fp), "--out", str(out)])


def test_report_marks_a_short_control_and_a_partial_run():
    assert R.is_short({"c2|G5-extreme-vol|dividend": {}}, "c2_fd", "G5-extreme-vol", G.DIVIDEND)
    assert not R.is_short({"c2|G5-extreme-vol|dividend": {}}, "c2_fd", "G5-extreme-vol", G.GAMMA)
    assert R.is_short({"e|E-vol|base": {}}, "c2_lattice", "E-vol", G.GAMMA)
    assert not R.is_short({"e|E-vol|base": {}}, "c2_fd", "E-vol", G.GAMMA)


# ── the report refuses what is not this freeze's run, and every blocking result fails it (code review F-1) ──

def _g0_run(tmp_path, **over):
    fp = tmp_path / "freeze.json"
    fr = tiny_freeze(controls={"c2": {}, "e_strata": {}},
                     held_out={"seed": TEST_SEED, "sizes": {"G0-exempt": 1}, "named": False}, **over)
    fp.write_text(json.dumps(fr))
    out = tmp_path / "run"
    assert H.main(["--freeze", str(fp), "--out", str(out)]) == 0
    return fp, fr, out


def test_the_report_refuses_a_run_that_is_not_this_freezes(tmp_path, clean_git):
    fp, fr, out = _g0_run(tmp_path)
    assert R.report(fp, out)["complete"]
    good = (out / H.RESULTS).read_text()
    man = (out / H.MANIFEST).read_text()
    # another freeze file over the same population: its hash is not the run's
    other = tmp_path / "other.json"
    other.write_text(json.dumps({**fr, "repeat_every": 51}))
    with pytest.raises(SystemExit, match="not run under this freeze .*freeze_sha256"):
        R.report(other, out)
    # a manifest naming another seed
    (out / H.MANIFEST).write_text(json.dumps({**json.loads(man), "seed": TEST_SEED + 1}))
    with pytest.raises(SystemExit, match="not run under this freeze .*seed"):
        R.report(fp, out)
    # no manifest at all
    (out / H.MANIFEST).unlink()
    with pytest.raises(SystemExit, match="no manifest"):
        R.report(fp, out)
    (out / H.MANIFEST).write_text(man)
    # a result whose case comes from another seed under the same job key (keys repeat across seeds)
    r = json.loads(good.splitlines()[0])
    assert r["key"] == "case|G0-exempt/0"
    r["rec"]["case"] = cases.case(TEST_SEED + 1, "G0-exempt", 0).to_json()
    (out / H.RESULTS).write_text(json.dumps(r) + "\n")
    with pytest.raises(SystemExit, match="not jobs of this population"):
        R.report(fp, out)
    # an unexpected key, and the same job twice
    (out / H.RESULTS).write_text(good + json.dumps({**json.loads(good.splitlines()[0]), "key": "case|G0-exempt/7"}) + "\n")
    with pytest.raises(SystemExit, match="not jobs of this population"):
        R.report(fp, out)
    (out / H.RESULTS).write_text(good + good)
    with pytest.raises(SystemExit, match="duplicate results"):
        R.report(fp, out)
    (out / H.RESULTS).write_text(good)
    assert R.report(fp, out)["complete"]


def _passing_scorers(monkeypatch, blocking=None):
    """Every sampled-population scorer reports a pass, so only what the test adds can fail the run."""
    monkeypatch.setattr(R.S, "score_greeks", lambda recs, targeted: {
        "pairs": {f"{g}|{grp}": {"verdict": "validated"} for g, grps in targeted.items() for grp in grps},
        "blocking": dict(blocking or {}), "standing": {}})
    monkeypatch.setattr(R.S, "score_cross_check", lambda recs: {})
    monkeypatch.setattr(R.S, "score_c1", lambda recs: {"verdict": "pass"})
    monkeypatch.setattr(R.S, "score_x1", lambda recs: {"verdict": "pass"})


def _add_named(out, defect):
    """Append a named-case record (a copy of the G0 case's own record, renamed) carrying one gamma defect, and
    let the report accept the extra job (identity checks are covered above)."""
    lines = (out / H.RESULTS).read_text().splitlines()
    r = json.loads(lines[0])
    rec = r["rec"]
    rec["case"] = {**rec["case"], "id": "named/test", "kind": "named", "expect": "test"}
    a = rec["greeks"][G.GAMMA]
    assert a["status"] in R.S.RETURNED and rec.get("regions", {}).get(G.GAMMA) is None
    t = G.tolerance(G.GAMMA, a["value"], rec["case"]["spot"])
    rec.get("exact", {}).pop(G.GAMMA, None)
    if defect == "fail":
        rec.setdefault("refs", {})[G.GAMMA] = {"status": "resolved", "R": a["value"] + 10 * t, "u": 0.0}
    elif defect == "straddle":
        rec.setdefault("refs", {})[G.GAMMA] = {"status": "resolved", "R": a["value"] + t, "u": 0.5 * t}
    else:
        rec.setdefault("refs", {})[G.GAMMA] = {"status": "resolved", "R": a["value"], "u": 0.0}
        rec["bounds"] = [f"{G.GAMMA}: test bound"]
    r["key"] = "case|named/test"
    (out / H.RESULTS).write_text("\n".join(lines + [json.dumps(r)]) + "\n")


@pytest.mark.parametrize("defect", ["fail", "straddle", "bound"])
def test_a_named_case_blocking_result_fails_an_otherwise_passing_run(tmp_path, monkeypatch, clean_git, defect):
    fp, fr, out = _g0_run(tmp_path)
    _passing_scorers(monkeypatch)
    base = R.report(fp, out)
    assert base["rows_not_passing"] == [] and base["by_the_frozen_rules"] == "accepted by the frozen rules"
    _add_named(out, defect)
    monkeypatch.setattr(R, "check_run", lambda *a: None)
    rep = R.report(fp, out)
    assert S_result(rep) == ("straddle" if defect == "straddle" else "fail")
    assert rep["rows"][f"no blocking result in Ω_G: {G.GAMMA}"] == "failed"
    assert rep["rows_not_passing"] == [f"no blocking result in Ω_G: {G.GAMMA}"]
    assert rep["by_the_frozen_rules"] == "not accepted by the frozen rules"


def S_result(rep):
    (b,) = rep["greeks"]["blocking"][G.GAMMA]
    assert b["case"] == "named/test"
    return b["result"]


def test_a_sampled_blocking_result_in_an_untargeted_pair_fails_the_run(tmp_path, monkeypatch, clean_git):
    fp, fr, out = _g0_run(tmp_path)
    _passing_scorers(monkeypatch, blocking={G.VEGA: [{"case": "G0-exempt/0", "result": "fail"}]})
    rep = R.report(fp, out)
    assert rep["rows"][f"no blocking result in Ω_G: {G.VEGA}"] == "failed"
    assert rep["by_the_frozen_rules"] == "not accepted by the frozen rules"


def test_a_targeted_pair_no_record_reached_is_not_established(tmp_path, clean_git):
    fp, fr, out = _g0_run(tmp_path, targeted={G.GAMMA: ["G0-exempt", "G1-nodiv"]})
    rep = R.report(fp, out)
    assert rep["rows"][f"pair {G.GAMMA}|G1-nodiv"] == "not established"
    assert rep["by_the_frozen_rules"] == "not accepted by the frozen rules"


def test_main_refuses_before_drawing_any_case(tmp_path, monkeypatch, clean_git):
    """Code review S-F-3: the file-hash, seed and checkout refusals run before population() in both modes."""
    drawn = []

    def sentinel(freeze):
        drawn.append(freeze["held_out"]["seed"])
        raise RuntimeError("population drawn")

    monkeypatch.setattr(H, "population", sentinel)
    fp = tmp_path / "freeze.json"
    changed = tiny_freeze()
    changed["files_sha256"] = {**changed["files_sha256"], "scripts/options_bench/score_p3.py": "0" * 64}
    for mode in ([], ["--population-only"]):
        argv = ["--freeze", str(fp), "--out", str(tmp_path / "run")] + mode
        fp.write_text(json.dumps(changed))
        with pytest.raises(SystemExit, match="differ from the freeze"):
            H.main(argv)
        fp.write_text(json.dumps(tiny_freeze(held_out={**tiny_freeze()["held_out"], "seed": F.DEV_SEED})))
        with pytest.raises(SystemExit, match="registered seed"):
            H.main(argv)
        fp.write_text(json.dumps(tiny_freeze()))
        with monkeypatch.context() as m:
            m.setattr(H, "git_state", lambda: {"head": "f" * 40, "tracked_changes": " M src/desk/options_fd.py"})
            with pytest.raises(SystemExit, match="tracked changes"):
                H.main(argv)
        assert drawn == []
        with pytest.raises(RuntimeError, match="population drawn"):
            H.main(argv)                 # a clean freeze reaches the draw
        drawn.clear()
    assert not (tmp_path / "run").exists()


# ── P3-A22: the cap-only amendment (130 -> 165 aggregate CPU hours) ─────────

def _amendment_setup(tmp_path, monkeypatch):
    """A run started under freeze `old` at commit a*40, and the cap-only amended freeze at commit b*40."""
    fp = tmp_path / "freeze.json"
    old = tiny_freeze()
    old["cpu"] = {**old["cpu"], "cap_hours": 130.0}
    raw = json.dumps(old).encode()
    fp.write_bytes(raw)
    jobs, _ = H.population(old)
    out = tmp_path / "run"
    out.mkdir()
    monkeypatch.setattr(H, "git_state", lambda: {"head": "a" * 40, "tracked_changes": ""})
    (out / H.MANIFEST).write_text(json.dumps(H.preflight(old, fp, out, jobs)))
    monkeypatch.setattr(H, "git_state", lambda: {"head": "b" * 40, "tracked_changes": ""})
    monkeypatch.setattr(H, "prior_freeze_bytes", lambda head, rel: raw if head == "a" * 40 else None)
    new = json.loads(raw)
    new["cpu"]["cap_hours"] = 165.0
    new["amendments"] = [{"id": "P3-A22", "approved": "test", "prior_freeze_sha256": F.sha(fp),
                          "prior_git_head": "a" * 40, "cap_hours_from": 130.0, "cap_hours_to": 165.0}]
    return fp, old, new, jobs, out


def test_a_cap_only_amendment_resumes_the_run_and_is_recorded(tmp_path, monkeypatch):
    fp, old, new, jobs, out = _amendment_setup(tmp_path, monkeypatch)
    old_sha = F.sha(fp)
    fp.write_text(json.dumps(new))
    man = H.preflight(new, fp, out, jobs)
    assert man["freeze_sha256"] == F.sha(fp) != old_sha and man["git_head"] == "b" * 40
    (a,) = man["amendments"]
    assert a["id"] == "P3-A22" and a["cap_hours"] == [130.0, 165.0] and a["files_changed"] == []
    assert a["from"] == {"freeze_sha256": old_sha, "git_head": "a" * 40}
    assert a["to"] == {"freeze_sha256": F.sha(fp), "git_head": "b" * 40}
    # once recorded, later sessions resume under the amended freeze with no further amendment
    (out / H.MANIFEST).write_text(json.dumps(man))
    assert len(H.preflight(new, fp, out, jobs)["amendments"]) == 1
    # and the report accepts the run under the amended freeze
    R.check_run(fp, new, out, jobs, [])


def test_without_an_amendment_a_changed_cap_is_still_refused(tmp_path, monkeypatch):
    fp, old, new, jobs, out = _amendment_setup(tmp_path, monkeypatch)
    del new["amendments"]
    fp.write_text(json.dumps(new))
    with pytest.raises(SystemExit, match="another freeze"):
        H.preflight(new, fp, out, jobs)


@pytest.mark.parametrize("change", ["repeat_every", "stop_margin", "lower_cap", "wrong_to", "unreadable"])
def test_an_amendment_that_changes_more_than_the_cap_is_refused(tmp_path, monkeypatch, change):
    fp, old, new, jobs, out = _amendment_setup(tmp_path, monkeypatch)
    if change == "repeat_every":
        new["repeat_every"] = new["repeat_every"] + 1
    elif change == "stop_margin":
        new["cpu"]["stop_margin_hours"] = 1.0
    elif change == "lower_cap":
        new["cpu"]["cap_hours"] = 120.0
        new["amendments"][0]["cap_hours_to"] = 120.0
    elif change == "wrong_to":
        new["amendments"][0]["cap_hours_to"] = 200.0
    elif change == "unreadable":
        monkeypatch.setattr(H, "prior_freeze_bytes", lambda head, rel: None)
    fp.write_text(json.dumps(new))
    with pytest.raises(SystemExit, match="does not apply"):
        H.preflight(new, fp, out, jobs)


def test_an_amendment_refuses_a_changed_frozen_file_other_than_the_runner(tmp_path, monkeypatch):
    fp, old, new, jobs, out = _amendment_setup(tmp_path, monkeypatch)
    real = F.file_hashes()
    fake = {**real, "scripts/options_bench/score_p3.py": "0" * 64}
    monkeypatch.setattr(F, "file_hashes", lambda: fake)
    new["files_sha256"] = fake
    fp.write_text(json.dumps(new))
    with pytest.raises(SystemExit, match="does not apply: frozen files other than the runner"):
        H.preflight(new, fp, out, jobs)


def test_the_committed_freeze_is_the_73133a3_freeze_with_only_the_cap_and_runner_hash_changed():
    import hashlib
    import subprocess
    path = "scripts/options_bench/calibration/phase3-freeze.json"
    r = subprocess.run(["git", "-C", str(F.REPO), "show", f"73133a3c3d14207a898e2fbe20eaa5f10a89a103:{path}"],
                       capture_output=True)
    if r.returncode:
        pytest.skip("the freeze commit is not in this checkout")
    old = json.loads(r.stdout)
    new = json.loads((F.REPO / path).read_text())
    (a,) = new.pop("amendments")
    assert a["prior_freeze_sha256"] == hashlib.sha256(r.stdout).hexdigest()
    assert old["cpu"]["cap_hours"] == 130.0 and new["cpu"]["cap_hours"] == 165.0
    new["cpu"]["cap_hours"] = 130.0
    new["files_sha256"]["scripts/options_bench/heldout_p3.py"] = old["files_sha256"]["scripts/options_bench/heldout_p3.py"]
    assert new == old


@pytest.mark.parametrize("absolute", [False, True])
def test_the_amendment_reads_the_run_s_freeze_from_git_whether_its_path_was_relative_or_absolute(absolute):
    """No mock: the committed P3-A22 freeze applied to a manifest as the 73133a3 run wrote it (code review S-1)."""
    import hashlib
    import subprocess
    head = "73133a3c3d14207a898e2fbe20eaa5f10a89a103"
    rel = "scripts/options_bench/calibration/phase3-freeze.json"
    r = subprocess.run(["git", "-C", str(F.REPO), "show", f"{head}:{rel}"], capture_output=True)
    if r.returncode:
        pytest.skip("the freeze commit is not in this checkout")
    old = json.loads(r.stdout)
    new = json.loads((F.REPO / rel).read_text())
    prior = {"freeze": str(F.REPO / rel) if absolute else rel, "freeze_sha256": hashlib.sha256(r.stdout).hexdigest(),
             "git_head": head, "files_sha256": old["files_sha256"]}
    man = {"freeze_sha256": F.sha(F.REPO / rel), "git_head": "e" * 40, "files_sha256": new["files_sha256"]}
    a = H.cap_amendment(new, prior, man)
    assert a["id"] == "P3-A22" and a["cap_hours"] == [130.0, 165.0]
    assert a["files_changed"] == ["scripts/options_bench/heldout_p3.py"]
    assert H.repo_path("/elsewhere/freeze.json") is None

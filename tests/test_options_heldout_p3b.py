"""Design amendment P3-AM9: change 4 (dividend controls continue into the group's own extension draws,
scripts/options_bench/heldout_p3.py) and the Phase 3b freeze (section G, scripts/options_bench/freeze_p3b.py):
the sizes are the integer formulas on the frozen dev counts, a zero or undefined rate refuses, a registered seed
refuses, and the seed is the first fresh value drawn (tests I-9 and I-10). No held-out seed is used here."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

from scripts.options_bench import cases
from scripts.options_bench import freeze_p3 as F
from scripts.options_bench import freeze_p3b as B
from scripts.options_bench import heldout_p3 as H
from scripts.options_bench import regions_p3 as RG
from src.desk import options_greeks as G
from tests.test_options_heldout_p3 import TEST_SEED, tiny_freeze

PHASE3 = json.loads(Path("scripts/options_bench/calibration/phase3-freeze.json").read_text())


# ── I-9: extension draws ─────────────────────────────────────────────────────────────────────────────────────────

def _g2(size, base, dividend, ext=None):
    plan = {"base": base, "dividend": dividend, **({} if ext is None else {"ext": ext})}
    return tiny_freeze(held_out={"seed": TEST_SEED, "sizes": {"G2-dividends": size}, "named": False},
                       controls={"c2": {"G2-dividends": plan}, "e_strata": {}})


def test_without_ext_the_population_is_phase_3_s():
    a, sa = H.population(_g2(12, 4, 30))
    b, sb = H.population(_g2(12, 4, 30, ext=0))
    assert a == b and sa == sb and "c2|G2-dividends|dividend" in sa       # short, never topped up


def test_the_dividend_list_continues_into_extension_draws_of_the_group_s_own_stream():
    size, ext, want = 12, 40, 25
    jobs, short = H.population(_g2(size, 4, want, ext=ext))
    pop = [c for c in RG.held_out(TEST_SEED, {"G2-dividends": size})]
    extra = [cases.case(TEST_SEED, "G2-dividends", i) for i in range(size, size + ext)]
    expect = [c for c in pop + extra if c.divs][:want]
    base_ids = {c.id for c in pop[:4]}
    for stage in ("c2_fd", "c2_q"):
        div = [j for j in jobs if j["key"].startswith(f"{stage}_div|")]
        assert [j["case"] for j in div] == [c.to_json() for c in expect if c.id not in base_ids]
        assert all(j["quantities"] == [G.DIVIDEND] for j in div)
    ids = {j["case"]["id"] for j in jobs if j["key"].startswith("c2_fd_div|")}
    assert any(int(i.rsplit("/", 1)[1]) >= size for i in ids)              # extension draws are used
    cases_run = {j["case"]["id"] for j in jobs if j["kind"] == "case"}
    assert cases_run == {c.id for c in pop}                                # never population cases
    assert "c2|G2-dividends|dividend" not in short
    keys = [j["key"] for j in jobs]
    assert len(keys) == len(set(keys))                                     # nothing run twice


def test_a_short_extension_is_reported_and_never_topped_up():
    jobs, short = H.population(_g2(5, 2, 50, ext=3))
    n = len([c for c in RG.held_out(TEST_SEED, {"G2-dividends": 5}) +
             [cases.case(TEST_SEED, "G2-dividends", i) for i in range(5, 8)] if c.divs])
    assert short["c2|G2-dividends|dividend"] == {"needed": 50, "available": n}
    assert max(int(j["case"]["id"].rsplit("/", 1)[1]) for j in jobs) < 8


# ── I-10: the Phase 3b freeze ────────────────────────────────────────────────────────────────────────────────────

# the dev counts of section G's fixed plan (DR-AM9-19): E-vol and G6-long's base and dividend prefix are filled,
# and the distinct dividend-bearing controls run are the longer of the two prefixes of one ordered list. The supply
# counts are the dev stream's own (CR2-AM9-1); the scored counts are invented.
DEV = {"G5": {"draws": 500, "dividend_bearing": 231, "scored": 200},
       "E-vol": {"proposals": 20000, "kept": 3572, "kept_with_dividends": 546, "base_run": 388, "base_dividend": 52,
                 "prefix_run": 375, "dividend_run": 375, "scored_vega": 380, "scored_dividend": 370},
       "G6": {"draws": 2000, "dividend_bearing": 1357, "base_run": 375, "base_dividend": 252, "prefix_run": 375,
              "dividend_run": 375, "scored_fd": 360, "scored_q": 352}}


RECORD = b'{"synthetic": "dev measurement record for tests"}\n'
RECORD_SHA = __import__("hashlib").sha256(RECORD).hexdigest()


ROOT = None                    # each test's records folder (the autouse fixture below)


REAL_CODE_AT = B._code_at
TEST_COMMIT = "a" * 40


@pytest.fixture(autouse=True)
def _records(tmp_path, monkeypatch):
    global ROOT
    (tmp_path / "dev-measure.jsonl").write_bytes(RECORD)
    ROOT = tmp_path
    # re-check RC-5 reads the measuring code at the evidence's commit from git; the tests' synthetic commit stands
    # for one whose code is this checkout's (the real lookup has its own tests below)
    monkeypatch.setattr(B, "_code_at", lambda commit, paths: (
        {p: F.file_hashes().get(p) for p in paths} if commit == TEST_COMMIT else None))


def _approval(hours, **k):
    return {"hours": hours, "by": "Max", "utc": "2026-12-08T00:00:00+00:00", "ref": "test card", **k}


def _ev():
    """A well-formed dev evidence record (outside review OR-7): the measuring code is this checkout's frozen files,
    the whole manifest (CR6-AM9-2)."""
    return {"records_sha256": {"dev-measure.jsonl": RECORD_SHA}, "commit": TEST_COMMIT, "code_sha256": F.file_hashes()}


def _build(*a, **k):
    cap = a[3] if len(a) > 3 else k.get("cap_hours")
    return B.build(*a, **{"evidence": _ev(), "cap_approval": _approval(cap), "records_root": ROOT, **k})


def test_the_sizes_are_section_g_s_integer_formulas():
    import math
    got = B.sizes(DEV)
    need5 = -(-650 * 231 // 200)                                        # ceil(M / s5), exact integers
    assert got["G5-extreme-vol"] == max(900, -(-need5 * 5 * 500 // (4 * 231)))
    base = max(388, math.ceil(650 * 388 / 380))
    div = max(375, math.ceil(650 * 375 / 370))
    assert got["E-vol"] == {"base": base, "dividend": div,
                            "proposals": max(27473, math.ceil(base * 1.25 * 20000 / 3572), math.ceil(div * 1.25 * 20000 / 546))}
    d6 = max(375, math.ceil(650 * 375 / 352))
    draws = math.ceil(d6 * 1.25 * 2000 / 1357)
    assert got["G6-long"] == {"dividend": d6, "draws_needed": draws, "ext": draws - 570}


def test_no_size_falls_below_phase_3_s():
    rich = json.loads(json.dumps(DEV))
    rich["G5"].update(scored=231)                                     # every rate 1 (supply is the stream's)
    rich["E-vol"].update(scored_vega=388, scored_dividend=375)
    rich["G6"].update(scored_fd=375, scored_q=375)
    got = B.sizes(rich)
    assert got["G5-extreme-vol"] >= 900 and got["E-vol"]["proposals"] >= 27473
    assert got["E-vol"]["base"] >= 388 and got["E-vol"]["dividend"] >= 375 and got["G6-long"]["dividend"] >= 375


@pytest.mark.parametrize("where,key,value", [("G5", "scored", 0), ("G5", "dividend_bearing", 0),
                                             ("E-vol", "scored_vega", 0), ("E-vol", "dividend_run", 0),
                                             ("G6", "scored_q", 0), ("G6", "scored_fd", 600),
                                             ("G5", "draws", 400)])
def test_a_zero_or_undefined_rate_or_another_plan_refuses(where, key, value):
    dev = json.loads(json.dumps(DEV))
    dev[where][key] = value
    with pytest.raises(B.Refused):
        B.sizes(dev)


def test_the_seed_is_the_first_fresh_value_and_never_a_registered_one():
    assert 1861184458 in B.REGISTERED and 1861184458 in F.USED_SEEDS and F.DEV_SEED in B.REGISTERED
    draws = iter([20261026, 1861184458, 777])
    assert B.draw_seed(lambda n: next(draws)) == 777
    for s in B.REGISTERED:
        with pytest.raises(B.Refused):
            _build(PHASE3, DEV, s, 200.0)


def test_a_built_freeze_passes_and_any_change_to_a_size_or_count_is_refused():
    fr = _build(PHASE3, DEV, 777, 200.0)
    assert B.check(fr) == []
    sz = B.sizes(DEV)
    assert fr["held_out"]["sizes"]["G5-extreme-vol"] == sz["G5-extreme-vol"]
    assert fr["controls"]["c2"]["G6-long"]["ext"] == sz["G6-long"]["ext"] and fr["held_out"]["sizes"]["G6-long"] == 570
    for k, v in PHASE3["held_out"]["sizes"].items():                 # every other size is Phase 3's
        if k != "G5-extreme-vol":
            assert fr["held_out"]["sizes"][k] == v
    bad = json.loads(json.dumps(fr))
    bad["held_out"]["sizes"]["G5-extreme-vol"] += 1
    assert B.check(bad)
    bad = json.loads(json.dumps(fr))
    bad["phase3b"]["dev"]["G5"]["scored"] -= 1                       # counts that no longer give the sizes
    assert B.check(bad)
    bad = json.loads(json.dumps(fr))
    bad["controls"]["e_strata"]["E-vol"]["proposals"] -= 1
    assert B.check(bad)
    bad = json.loads(json.dumps(fr))
    bad["phase3b"]["plan"]["E-vol"]["base"] = 500                    # a different measurement plan
    assert B.check(bad)
    bad = json.loads(json.dumps(fr))
    bad["held_out"]["seed"] = 1861184458
    assert B.check(bad)


def test_the_runner_s_guard_refuses_a_phase_3b_freeze_that_fails_its_check(monkeypatch):
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["files_sha256"] = F.file_hashes()
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    H.guard(fr, ROOT)                                                       # passes
    fr["held_out"]["sizes"]["G5-extreme-vol"] += 1
    with pytest.raises(SystemExit, match="Phase 3b freeze is refused"):
        H.guard(fr, ROOT)


# ── code review CR-AM9-1: the fixed plan must have been filled, and the counts must be the plan's ───────────────

def _dev(**edits):
    dev = json.loads(json.dumps(DEV))
    for path, v in edits.items():
        where, key = path.split(".")
        if v is None:
            dev[where].pop(key)
        else:
            dev[where][key] = v
    return dev


@pytest.mark.parametrize("edits", [
    # rates from a single control (the review's reproduction): base and prefix not filled
    {"E-vol.base_run": 1, "E-vol.scored_vega": 1, "E-vol.base_dividend": 1, "E-vol.prefix_run": 1,
     "E-vol.dividend_run": 1, "E-vol.scored_dividend": 1},
    {"G6.base_run": 1, "G6.base_dividend": 1, "G6.prefix_run": 1, "G6.dividend_run": 1, "G6.scored_fd": 1,
     "G6.scored_q": 1},
    {"E-vol.base_run": 387, "E-vol.scored_vega": 380},                    # base short of 388
    {"E-vol.prefix_run": 374, "E-vol.base_dividend": 374, "E-vol.dividend_run": 374, "E-vol.scored_dividend": 370},
    {"G6.base_run": 374},
    {"G6.prefix_run": 374, "G6.dividend_run": 374},
    {"G6.dividend_bearing": 374},                                         # fewer dividend draws than the plan
    {"E-vol.proposals": 10000},                                           # another proposal population
    {"E-vol.kept": 3571},                                                 # not the frozen dev acceptance
    {"E-vol.kept_with_dividends": 547},
    {"E-vol.dividend_run": 376, "E-vol.scored_dividend": 370},            # not the union of the two prefixes
    {"G6.dividend_run": 498, "G6.scored_fd": 480, "G6.scored_q": 470},
    {"E-vol.base_dividend": 389},                                         # more dividend-bearing than were run
    {"G6.base_dividend": 376},
    {"E-vol.base_dividend": -1},
    {"G6.prefix_run": True},                                              # not an integer count
    {"E-vol.prefix_run": None},                                           # a count missing
])
def test_a_plan_that_was_not_filled_or_counts_that_do_not_fit_it_refuse(edits):
    with pytest.raises(B.Refused):
        B.sizes(_dev(**edits))
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["phase3b"]["dev"] = _dev(**edits)
    assert B.check(fr)


# ── code review CR-AM9-2: every setting outside section G's amendment is Phase 3's ──────────────────────────────

def _set(d, path, v):
    *head, last = path
    for k in head:
        d = d[k]
    d[last] = v


@pytest.mark.parametrize("path,value", [
    (("held_out", "sizes", "G2-dividends"), 1),                           # the review's reproduction
    (("held_out", "sizes", "G6-long"), 571),
    (("held_out", "named"), False),
    (("controls", "c2", "G2-dividends", "base"), 10),
    (("controls", "c2", "G5-extreme-vol", "ext"), 5),
    (("controls", "e_strata", "E-div", "proposals"), 100),
    (("controls", "e_strata", "E-vol", "dev_acceptance", "kept"), 3000),
    (("config", "factors"), [["gamma", 1.0]]),
    (("config", "h_d_frac"), 0.005),
    (("regions", "fd_carves"), []),
    (("targeted", "dividend"), []),
    (("cross_check_required",), []),
    (("repeat_every",), 100),
    (("cpu", "stop_margin_hours"), 1.0),
    (("workers",), 8),
    (("plan_sha256",), "0" * 64),
    (("new_setting",), 1),
    (("used_seeds",), [20261026]),
    (("amendments",), []),
])
def test_any_setting_outside_the_amendment_is_refused(path, value):
    fr = _build(PHASE3, DEV, 777, 200.0)
    assert B.check(fr) == []
    _set(fr, path, value)
    assert B.check(fr)


def test_the_amendment_s_own_fields_may_differ():
    fr = _build(PHASE3, DEV, 777, 180.0, seed_note="drawn after the freeze review")
    assert B.check(fr) == [] and fr["cpu"]["cap_hours"] == 180.0
    assert fr["held_out"]["seed_note"] == "drawn after the freeze review"
    assert fr["files_sha256"] == F.file_hashes() and "amendments" not in fr


def test_the_canonical_phase_3_settings_are_pinned_to_the_73133a3_freeze():
    import subprocess
    old = json.loads(subprocess.run(["git", "show", "73133a3:scripts/options_bench/calibration/phase3-freeze.json"],
                                    capture_output=True, text=True, check=True).stdout)
    assert B.settings_sha256(old) == B.PHASE3_SETTINGS_SHA256 == B.settings_sha256(PHASE3)
    tampered = json.loads(json.dumps(PHASE3))
    tampered["held_out"]["sizes"]["G2-dividends"] = 1
    with pytest.raises(B.Refused):
        _build(tampered, DEV, 777, 200.0)
    fr = _build(PHASE3, DEV, 777, 200.0)
    _set(fr, ("held_out", "sizes", "G2-dividends"), 1)
    assert B.check(fr, base=tampered)                                     # a tampered base never vouches


def test_the_runner_s_guard_refuses_a_changed_population_size(monkeypatch):
    fr = _build(PHASE3, DEV, 777, 200.0)
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    H.guard(fr, ROOT)
    fr["held_out"]["sizes"]["G2-dividends"] = 1
    with pytest.raises(SystemExit, match="Phase 3b freeze is refused"):
        H.guard(fr, ROOT)


# ── code review CR2-AM9-1: the supply counts are the dev stream's, never merely consistent ────────────────────────

def test_the_supply_counts_are_read_from_the_dev_stream():
    want = B.stream_counts()
    assert want == {"G5": {"dividend_bearing": 231}, "E-vol": {"kept": 3572, "kept_with_dividends": 546,
                                                                "base_dividend": 52},
                    "G6": {"dividend_bearing": 1357, "base_dividend": 252}}
    for g, counts in want.items():
        for k, v in counts.items():
            assert DEV[g][k] == v


@pytest.mark.parametrize("edits", [
    {"G6.dividend_bearing": 2000, "G6.base_dividend": 0},                # the review's reproduction: impossible
    {"G6.dividend_bearing": 1358},
    {"G6.base_dividend": 251},
    {"G5.dividend_bearing": 230},
    {"E-vol.base_dividend": 53},
])
def test_supply_counts_other_than_the_dev_stream_s_refuse(edits):
    with pytest.raises(B.Refused, match="dev stream"):
        B.sizes(_dev(**edits))


# ── code review CR2-AM9-2: the guard requires a Phase 3b freeze; dropping the section is no way around it ─────────

def test_the_guard_refuses_a_freeze_without_its_phase_3b_section(monkeypatch):
    assert H.REQUIRE_PHASE3B is True
    fr = _build(PHASE3, DEV, 777, 200.0)
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    H.guard(fr, ROOT)
    fr.pop("phase3b")
    fr["held_out"]["sizes"]["G2-dividends"] = 1                           # the review's reproduction
    with pytest.raises(SystemExit, match="not a Phase 3b freeze"):
        H.guard(fr, ROOT)
    with pytest.raises(SystemExit):
        H.guard(PHASE3)                                                   # Phase 3's own freeze: its seed is spent


# ── outside review OR-7: the seed range, a finite approved cap, and the dev evidence pinned ─────────────────────────

@pytest.mark.parametrize("seed", [2 ** 31, -1, True, 777.0, "777"])
def test_a_seed_outside_the_draw_s_range_is_refused(seed):
    with pytest.raises(B.Refused, match="not an integer"):
        _build(PHASE3, DEV, seed, 200.0)
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["held_out"]["seed"] = seed
    assert any("not an integer" in w for w in B.check(fr))


@pytest.mark.parametrize("cap", [float("inf"), float("nan"), 0.0, -1.0, 200, None])
def test_a_cap_that_is_not_finite_and_positive_is_refused(cap):
    with pytest.raises(B.Refused, match="finite positive"):
        _build(PHASE3, DEV, 777, cap)
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["cpu"]["cap_hours"] = cap
    assert any("finite positive" in w for w in B.check(fr))


def test_the_cap_is_bound_to_the_owner_s_recorded_approval():
    """Re-check RC-4: the approval is a record of exactly the cap, by the owner, with its time and decision."""
    fr = _build(PHASE3, DEV, 777, 200.0, cap_approval=_approval(200.0, ref="card cmsg_x"))
    assert B.check(fr) == [] and fr["phase3b"]["cap_approval"]["hours"] == 200.0
    for appr, msg in [(_approval(200.0), "not the approved"),                         # 201 h against 200 approved
                      ("Max, card cmsg_x, 2026-12-08", "no approval record"),
                      (_approval(201.0, by="someone"), "not Max's"),
                      (_approval(201.0, utc="2026-12-08"), "time with its zone"),
                      (_approval(201.0, utc="soon"), "time with its zone"),
                      (_approval(201.0, ref=" "), "names no decision"),
                      (_approval(201), "not the approved")]:
        with pytest.raises(B.Refused, match=msg):
            _build(PHASE3, DEV, 777, 201.0, cap_approval=appr)
    fr["cpu"]["cap_hours"] = 201.0                                       # the cap edited after the approval
    assert any("not the approved" in w for w in B.check(fr))
    del fr["phase3b"]["cap_approval"]
    assert any("no approval record" in w for w in B.check(fr))


@pytest.mark.parametrize("cap", [1e306, 1.7e308, 1e305])
def test_a_cap_whose_stop_thresholds_overflow_is_refused(cap, monkeypatch):
    """Re-check RC-4: 1e306 h is finite, but its 3,600-fold is not, which disabled both of the runner's stops."""
    assert not math.isfinite(B.stop_thresholds({**PHASE3["cpu"], "cap_hours": cap})[0])
    assert B._cap_why(4e304, PHASE3["cpu"]) == []                       # finite thresholds: this check allows it
    with pytest.raises(B.Refused, match="stop thresholds"):
        _build(PHASE3, DEV, 777, cap)
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["cpu"]["cap_hours"] = cap
    fr["phase3b"]["cap_approval"]["hours"] = cap
    assert any("stop thresholds" in w for w in B.check(fr))
    fr["files_sha256"] = F.file_hashes()
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    with pytest.raises(SystemExit, match="stop thresholds"):
        H.guard(fr, ROOT)


def test_the_runner_s_thresholds_are_the_checked_ones():
    cpu = {**PHASE3["cpu"], "cap_hours": 200.0}
    cap_s, stop_s, nosub_s = B.stop_thresholds(cpu)
    assert cap_s == 200.0 * 3600.0 and stop_s == cap_s - cpu["stop_margin_hours"] * 3600.0
    assert nosub_s == cap_s - cpu["no_submit_margin_hours"] * 3600.0
    import inspect
    assert "freeze_p3b.stop_thresholds(cpu)" in inspect.getsource(H.main)


# ── re-check RC-5: the measurement commit is real and its code is the hashed code; the runner re-hashes ─────────

def test_an_unknown_or_all_zero_commit_is_refused(monkeypatch):
    monkeypatch.setattr(B, "_code_at", REAL_CODE_AT)
    for commit in ("0" * 40, "f" * 40):
        ev = {**_ev(), "commit": commit}
        with pytest.raises(B.Refused, match="not in this repository"):
            _build(PHASE3, DEV, 777, 200.0, evidence=ev)


def test_the_code_lookup_reads_the_commit_s_files():
    import subprocess
    head = subprocess.run(["git", "-C", str(F.REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    path = "scripts/options_bench/freeze_p3.py"
    blob = subprocess.run(["git", "-C", str(F.REPO), "show", f"HEAD:{path}"], capture_output=True).stdout
    got = REAL_CODE_AT(head, [path, "no/such/file.py"])
    assert got == {path: hashlib.sha256(blob).hexdigest(), "no/such/file.py": None}
    assert REAL_CODE_AT("0" * 40, [path]) is None


def test_measuring_code_that_differs_at_the_commit_is_refused(monkeypatch):
    monkeypatch.setattr(B, "_code_at", lambda commit, paths: {
        **{p: F.file_hashes().get(p) for p in paths}, "scripts/options_bench/freeze_p3b.py": "0" * 64})
    with pytest.raises(B.Refused, match="at the dev measurement's commit is not the hashed code"):
        _build(PHASE3, DEV, 777, 200.0)


def test_the_runner_re_hashes_the_dev_records(monkeypatch):
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["files_sha256"] = F.file_hashes()
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    H.guard(fr, ROOT)
    with pytest.raises(SystemExit, match="no dev records folder"):
        H.guard(fr)
    (ROOT / "dev-measure.jsonl").write_bytes(RECORD + b"\n")              # the records changed after the freeze
    with pytest.raises(SystemExit, match="sha256 differs"):
        H.guard(fr, ROOT)


@pytest.mark.parametrize("edit,msg", [
    (lambda ev: ev.pop("records_sha256"), "records"),
    (lambda ev: ev.update(records_sha256={}), "records"),
    (lambda ev: ev.update(records_sha256={"x": "nothex"}), "records"),
    (lambda ev: ev.update(commit="abc"), "commit"),
    (lambda ev: ev.update(code_sha256={}), "measuring code"),
    (lambda ev: ev["code_sha256"].update({"scripts/options_bench/freeze_p3b.py": "0" * 64}), "measuring code differs"),
    (lambda ev: ev["code_sha256"].update({"scripts/not_frozen.py": "0" * 64}), "not frozen"),
    # CR6-AM9-2: the whole manifest, real digests
    (lambda ev: ev.update(code_sha256={"scripts/options_bench/freeze_p3b.py":
                                       F.file_hashes()["scripts/options_bench/freeze_p3b.py"]}), "omits frozen files"),
    (lambda ev: ev["code_sha256"].pop("src/desk/options_greeks.py"), "omits frozen files"),
    (lambda ev: ev.update(code_sha256={"nonexistent.py": None}), "measuring code"),
    (lambda ev: ev["code_sha256"].update({"src/desk/options_greeks.py": None}), "measuring code differs"),
    (lambda ev: ev["records_sha256"].update({"dev-measure.jsonl": "1" * 64}), "sha256 differs"),
    (lambda ev: ev["records_sha256"].update({"absent.jsonl": RECORD_SHA}), "missing"),
])
def test_the_dev_evidence_must_be_whole_and_its_code_the_frozen_code(edit, msg):
    ev = _ev()
    edit(ev)
    with pytest.raises(B.Refused, match=msg):
        _build(PHASE3, DEV, 777, 200.0, evidence=ev)
    fr = _build(PHASE3, DEV, 777, 200.0)
    edit(fr["phase3b"]["evidence"])
    assert any(msg in w for w in B.check(fr, records_root=ROOT))


def test_a_freeze_with_omitted_measuring_code_never_reaches_the_runner(monkeypatch):
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["phase3b"]["evidence"]["code_sha256"] = {"nonexistent.py": None}
    monkeypatch.setattr(H, "git_state", lambda: {"tracked_changes": []})
    with pytest.raises(SystemExit, match="Phase 3b freeze is refused"):
        H.guard(fr, ROOT)


def test_the_dev_counts_and_sizes_are_hashed():
    fr = _build(PHASE3, DEV, 777, 200.0)
    assert fr["phase3b"]["dev_sha256"] == B._canon_sha(DEV) and fr["phase3b"]["sizes_sha256"] == B._canon_sha(B.sizes(DEV))
    fr["phase3b"]["dev_sha256"] = "0" * 64
    assert any("dev counts' sha256" in w for w in B.check(fr))
    fr = _build(PHASE3, DEV, 777, 200.0)
    fr["phase3b"]["sizes_sha256"] = "0" * 64
    assert any("sizes' sha256" in w for w in B.check(fr))


def test_a_build_without_the_records_folder_is_refused():
    """CR7-AM9-1: a valid-looking record hash is not enough; build re-hashes the records from their folder."""
    with pytest.raises(B.Refused, match="no dev records folder"):
        _build(PHASE3, DEV, 777, 200.0, records_root=None)

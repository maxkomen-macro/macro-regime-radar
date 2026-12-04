"""Design amendment P3-AM9: change 4 (dividend controls continue into the group's own extension draws,
scripts/options_bench/heldout_p3.py) and the Phase 3b freeze (section G, scripts/options_bench/freeze_p3b.py):
the sizes are the integer formulas on the frozen dev counts, a zero or undefined rate refuses, a registered seed
refuses, and the seed is the first fresh value drawn (tests I-9 and I-10). No held-out seed is used here."""

from __future__ import annotations

import json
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

DEV = {"G5": {"draws": 500, "dividend_bearing": 231, "scored": 200},
       "E-vol": {"base_run": 388, "scored_vega": 380, "dividend_run": 400, "scored_dividend": 390},
       "G6": {"draws": 2000, "dividend_bearing": 1357, "dividend_run": 498, "scored_fd": 480, "scored_q": 470}}


def test_the_sizes_are_section_g_s_integer_formulas():
    import math
    got = B.sizes(DEV)
    need5 = -(-650 * 231 // 200)                                        # ceil(M / s5), exact integers
    assert got["G5-extreme-vol"] == max(900, -(-need5 * 5 * 500 // (4 * 231)))
    base = max(388, math.ceil(650 * 388 / 380))
    div = max(375, math.ceil(650 * 400 / 390))
    assert got["E-vol"] == {"base": base, "dividend": div,
                            "proposals": max(27473, math.ceil(base * 1.25 * 20000 / 3572), math.ceil(div * 1.25 * 20000 / 546))}
    d6 = max(375, math.ceil(650 * 498 / 470))
    draws = math.ceil(d6 * 1.25 * 2000 / 1357)
    assert got["G6-long"] == {"dividend": d6, "draws_needed": draws, "ext": draws - 570}


def test_no_size_falls_below_phase_3_s():
    rich = {"G5": {"draws": 500, "dividend_bearing": 500, "scored": 500},
            "E-vol": {"base_run": 388, "scored_vega": 388, "dividend_run": 400, "scored_dividend": 400},
            "G6": {"draws": 2000, "dividend_bearing": 2000, "dividend_run": 498, "scored_fd": 498, "scored_q": 498}}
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
            B.build(PHASE3, DEV, s, 200.0)


def test_a_built_freeze_passes_and_any_change_to_a_size_or_count_is_refused():
    fr = B.build(PHASE3, DEV, 777, 200.0)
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
    fr = B.build(PHASE3, DEV, 777, 200.0)
    fr["files_sha256"] = F.file_hashes()
    monkeypatch.setattr(H, "git_state", lambda: {"head": "x", "tracked_changes": ""})
    H.guard(fr)                                                       # passes
    fr["held_out"]["sizes"]["G5-extreme-vol"] += 1
    with pytest.raises(SystemExit, match="Phase 3b freeze is refused"):
        H.guard(fr)

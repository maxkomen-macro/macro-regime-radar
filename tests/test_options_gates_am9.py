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

"""scripts/options_bench/gates_am9.py — the build gates of design amendment P3-AM9 (section C.7), on dev only.

Dev seed 20261026 only; nothing here draws or reads a held-out case. The dev re-measure set is fixed by the design:
the 1,080-context dev set of P3-AM8 (`cases.suite(20261026, 120, named=False)`) plus dev G5 indices 0–499, and the
31 preselected contexts of appendix M (gate G-2).

`run`: one record per context (resumable JSON lines, each with its own CPU seconds):
- production under the frozen configuration and claim regions, with the P3-AM9 code and with the frozen 03f08323
  Greeks (tests/fixtures/options_pre_am9) in the same process: the dividend sensitivity both ways (G-3), and every
  other Greek, Tier 2, the price status and the cross-check compared bit for bit (G-4, beyond the unit tests);
- the dividend sensitivity's reference (P3-AM9 code) wherever the dividend is answered (G-1, G-2);
- the lattice's raw half-bump difference for vega, rho and the dividend (G-5's scan): a reference can differ from
  the frozen code's only where the lattice's qualification flips, which needs a raw difference in
  (0.0225, 0.03]·tol; contexts with one in a wider window are flagged for a full old-against-new comparison.
`refcheck`: for the flagged contexts and a fixed sample, every quantity's reference with the frozen and the new
reference code, compared (G-5).
`report`: the gates' numbers.
"""

from __future__ import annotations

import argparse
import json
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
WINDOW = (0.0215, 0.0315)     # raw/tol: a flip needs (0.0225, 0.03]; the margin covers tol read from G_L, not R_FD
SAMPLE_EVERY = 30             # refcheck's fixed sample: every 30th context of the 1,080 set (36 contexts)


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
              regions=RG.Regions.from_json(freeze["regions"]), old=frozen.load(frozen.GREEKS))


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


def refjob(case_json: dict) -> dict:
    """Every quantity's reference with the frozen (03f08323) and the P3-AM9 reference code, in one process."""
    from tests.fixtures import options_pre_am9 as frozen
    old_gr = frozen.load(frozen.REFERENCE)
    t0 = time.process_time()
    out = {"id": case_json["id"]}
    try:
        c = C.to_ctx(cases.Case.from_json(case_json))
        keys = ("status", "R", "u", "corroborated_by", "corroborators")
        new = GR.references(c, _W["cfg"], smooth_divs=_W["smooth"])
        old = old_gr.references(c, _W["cfg"], smooth_divs=_W["smooth"])
        new.pop("_work", None)
        old.pop("_work", None)
        out["quantities"] = {}
        for q in new:
            a, b = {k: new[q].get(k) for k in keys}, {k: old[q].get(k) for k in keys}
            lat = new[q].get("lattice") or {}
            out["quantities"][q] = {"same": a == b, "new": a, "old": b,
                                    "lattice": {k: lat.get(k) for k in ("u_seq", "u_bump", "u_bump_raw", "u_L")},
                                    "tol": new[q].get("tol")}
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


def flagged(recs: list[dict]) -> list[str]:
    return sorted({r["id"] for r in recs if any(v.get("flagged") for v in (r.get("scan") or {}).values())})


def sample_ids() -> list[str]:
    return [c.id for c in list(cases.suite(DEV_SEED, 120, named=False))[::SAMPLE_EVERY]]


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


def report(recs: list[dict], refs: list[dict]) -> dict:
    F = G.DIVIDEND
    m = set(APPENDIX_M)
    rm = remeasure_ids()
    dev = [r for r in recs if "error" not in r]
    errors = [r["id"] for r in recs if "error" in r]
    # G-1: dividend sensitivities answered by the FD route, inside the frozen claim regions, re-measure set; scored by
    # the frozen scorer (score_p3.score_greek): covered = no fail, no straddle, no coverage miss (|g - R| <= E)
    per_group: dict = {}
    fd_ret, scored, unscored, bad, exact_rows = [], [], [], [], []
    for r in dev:
        sc = r["score"]
        if r["id"] not in rm or sc.get("outcome") != "returned" or not sc.get("in_region"):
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
    g1["pass"] = (len(scored) >= 300 and g1["unscored_share"] is not None and g1["unscored_share"] <= 0.05
                  and not bad)
    # G-2: the 31 preselected contexts: returned (FD route), reference resolved, covered
    by = {r["id"]: r for r in dev}
    g2rows = []
    for cid in APPENDIX_M:
        r = by.get(cid)
        if r is None:
            g2rows.append({"id": cid, "ok": False, "why": "no record (error)"})
            continue
        st, val, est, reason, _ = r["div_new"]
        sc = r["score"]
        ref = (r["score_rec"]["refs"].get(F) or {})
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
    g3["pass"] = g3["share"] is not None and g3["share"] <= 0.05
    # G-4 (beyond the unit tests): identity of everything else on every dev context
    ident_bad = [r["id"] for r in dev if not (r["identity"]["tier2"] and r["identity"]["price_status"]
                                              and r["identity"]["cross_check"] and all(r["identity"]["others"].values()))]
    exact_changed = [r["id"] for r in dev if r["div_old"][0] in (G.EXACT_EXEMPT, G.EXACT_EXERCISED)
                     and r["div_old"] != r["div_new"]]
    g4 = {"contexts": len(dev), "identity_failures": ident_bad, "exact_route_changes": exact_changed,
          "pass": not ident_bad and not exact_changed}
    # G-5: references
    fl = flagged(recs)
    diffs = []
    for x in refs:
        for q, v in (x.get("quantities") or {}).items():
            if not v["same"]:
                diffs.append({"id": x["id"], "quantity": q, "old": v["old"], "new": v["new"], "lattice": v["lattice"],
                              "tol": v["tol"]})
    unexplained = []
    for d in diffs:
        lat_old = (d["old"].get("corroborators") or {}).get("lattice") or {}
        lat_new = (d["new"].get("corroborators") or {}).get("lattice") or {}
        flip = lat_old.get("qualified") and not lat_new.get("qualified")
        d["cause"] = "lattice qualification flip (stated bump above 0.03 tol)" if flip else "unexplained"
        if not flip:
            unexplained.append(d)
    g5 = {"flagged_contexts": fl, "checked": len(refs), "ref_errors": [x["id"] for x in refs if "error" in x],
          "differences": diffs, "unexplained": unexplained,
          "unchecked_flagged": sorted(set(fl) - {x["id"] for x in refs})}
    g5["pass"] = not unexplained and not g5["ref_errors"] and not g5["unchecked_flagged"]
    cpu = sum(r.get("cpu_s", 0.0) for r in recs) + sum(x.get("cpu_s", 0.0) for x in refs)
    return {"records": len(recs), "errors": errors, "cpu_hours": cpu / 3600.0, "G-1": g1, "G-2": g2, "G-3": g3,
            "G-4": g4, "G-5": g5}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("run", "refcheck", "report"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--ids", help="comma-separated dev ids (a smoke run of chosen contexts)")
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
    if a.cmd == "refcheck":
        want = set(flagged(recs)) | set(sample_ids())
        todo = [r["case"] for r in recs if r["id"] in want]
        _run(refjob, todo, out / "refcheck.jsonl", a.workers, freeze)
        return 0
    refs = read(out / "refcheck.jsonl") if (out / "refcheck.jsonl").exists() else []
    rep = report(recs, refs)
    (out / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps({k: (v["pass"] if isinstance(v, dict) and "pass" in v else v)
                      for k, v in rep.items() if k not in ("errors",)}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

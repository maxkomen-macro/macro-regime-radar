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
`fullrefs` (stage B): for every context whose dividend is answered (re-measure set and appendix M), the frozen
  reference study exactly as `run_p3.one` runs it (every quantity in its order under one shared budget, the
  frozen smoothing); G-1 and G-2 score the dividend against it with the frozen scorer.
`refcheck` (stage C): every quantity's reference with the frozen and the new reference code, compared, on the
  contexts where a lattice qualification flip cannot be excluded (`flip_candidates`) and a fixed sample (G-5).
`report`: the gates; refuses an incomplete run (exit 1 unless every gate passes on complete stages).

G-5's argument: the new reference code differs from the frozen one only in the lattice's u_seq floor (vega and
dividend, 0.02 -> 0.05 tol) and stated bump term (4/3 of the raw difference), and resolve() reads them only for
the lattice's qualification (u_seq <= 0.07 tol, below which both floors sit, and u_bump <= 0.03 tol); R and u do
not read u_L. So a reference changes only where the stated bump crosses 0.03·tol: raw/tol in (0.0225, 0.03], tol
the FD study's (max(1%·|R_FD|, 1e-5·S) for vega and rho, 2.5e-3 for the dividend). Gamma, theta and the price have
no lattice bump term. Where stage B ran the study, its tol and raw decide exactly; elsewhere the scan's raw is
compared with the lowest tolerance the quantity can have (vega, rho: 1e-5·S; no upper limit is assumed, CR2-AM9-3).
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
WINDOW = (0.0215, 0.0315)     # stage A's diagnostic flag only (tol read from G_L); G-5 uses flip_candidates
FLIP = (0.0225, 0.03)         # raw/tol where the stated bump (4/3·raw) crosses 0.03·tol: a qualification flip
EPS = 1e-9                    # relative slack on the flip window's ends (floating point)
SAMPLE_EVERY = 30             # refcheck's fixed sample: every 30th in-domain context of the 1,080 set
REF_KEYS = ("status", "R", "u", "tol", "R_FD", "u_FD", "G_L", "u_L", "diff", "corroborated_by", "corroborators")
CMP_KEYS = ("status", "R", "u", "corroborated_by", "corroborators")    # G-5: what may not change unexplained


def refs_run(c) -> bool:
    """run_p3.one's condition for running the reference study."""
    return om.in_domain(c) is None and c.spot - c.pv() > 0 and c.days > 0


def tol_min(q: str, spot: float) -> float:
    """The lowest tolerance quantity q can have (G.tolerance's floor): its FD study's tol is never below it."""
    return {G.VEGA: 1e-5 * spot, G.RHO: 1e-5 * spot, G.DIVIDEND: 2.5e-3}[q]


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


def _summary(refs: dict) -> dict:
    out = {}
    for q, v in refs.items():
        lat = v.get("lattice") or {}
        out[q] = {**{k: v.get(k) for k in REF_KEYS},
                  "lattice": {k: lat.get(k) for k in ("G", "u_seq", "u_bump", "u_bump_raw", "u_L", "flags")}}
    return out


def fulljob(case_json: dict) -> dict:
    """Stage B: the frozen reference study as run_p3.one runs it (every quantity, its order, one shared budget)."""
    t0 = time.process_time()
    out = {"id": case_json["id"]}
    try:
        c = C.to_ctx(cases.Case.from_json(case_json))
        refs = GR.references(c, _W["cfg"], smooth_divs=_W["smooth"])
        out["work"] = refs.pop("_work", None)
        out["quantities"] = _summary(refs)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        out["traceback"] = traceback.format_exc()[-2000:]
    out["cpu_s"] = time.process_time() - t0
    return out


def refjob(item: dict) -> dict:
    """Stage C: every quantity's reference with the frozen (03f08323) and the P3-AM9 reference code. The new side
    is stage B's when that ran (the same call), else run here."""
    from tests.fixtures import options_pre_am9 as frozen
    old_gr = frozen.load(frozen.REFERENCE)
    t0 = time.process_time()
    out = {"id": item["id"]}
    try:
        c = C.to_ctx(cases.Case.from_json(item["case"]))
        new = item.get("new")
        out["new_from"] = "stage B" if new is not None else "stage C"
        if new is None:
            r = GR.references(c, _W["cfg"], smooth_divs=_W["smooth"])
            r.pop("_work", None)
            new = _summary(r)
        old = old_gr.references(c, _W["cfg"], smooth_divs=_W["smooth"])
        old.pop("_work", None)
        old = _summary(old)
        out["quantities"] = {}
        for q in sorted(set(new) | set(old)):
            a = {k: (new.get(q) or {}).get(k) for k in CMP_KEYS}
            b = {k: (old.get(q) or {}).get(k) for k in CMP_KEYS}
            out["quantities"][q] = {"same": a == b, "new": a, "old": b, "lattice_new": (new.get(q) or {}).get("lattice"),
                                    "lattice_old": (old.get(q) or {}).get("lattice"), "tol": (new.get(q) or {}).get("tol")}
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


def needs_full(r: dict) -> bool:
    """Stage B's contexts: the dividend answered under the new code (FD route or exact), references run."""
    c = C.to_ctx(cases.Case.from_json(r["case"]))
    return ("error" not in r and bool(r["case"]["divs"]) and refs_run(c) and r["div_new"][0] != G.WITHHELD
            and (r["id"] in remeasure_ids() or r["id"] in APPENDIX_M))


def flip_candidates(recs: list[dict], full: dict) -> dict:
    """{id: [(quantity, raw/tol, source)]}: where a lattice qualification flip cannot be excluded (module doc)."""
    out: dict = {}
    for r in recs:
        if "error" in r:
            continue
        spot = r["case"]["spot"]
        for q in SCAN:
            f = ((full.get(r["id"]) or {}).get("quantities") or {}).get(q)
            if f is not None:
                raw, tol = (f.get("lattice") or {}).get("u_bump_raw"), f.get("tol")
                if raw is None or not tol:
                    continue
                x = raw / tol
                if FLIP[0] * (1 - EPS) < x <= FLIP[1] * (1 + EPS):
                    out.setdefault(r["id"], []).append((q, x, "stage B reference"))
                continue
            s = (r.get("scan") or {}).get(q) or {}
            if s.get("raw") is None:
                continue
            x = s["raw"] / tol_min(q, spot)
            hit = (FLIP[0] * (1 - EPS) < x <= FLIP[1] * (1 + EPS)) if q == G.DIVIDEND else x > FLIP[0] * (1 - EPS)
            if hit:
                out.setdefault(r["id"], []).append((q, x, "scan at the lowest tolerance"))
    return out


def sample_ids(recs: list[dict]) -> list[str]:
    """Stage C's fixed sample: every 30th in-domain context of the 1,080 set, in suite order (outcome-blind)."""
    by = {r["id"]: r for r in recs}
    ids = [c.id for c in cases.suite(DEV_SEED, 120, named=False) if refs_run(C.to_ctx(c))]
    return ids[::SAMPLE_EVERY]


def required_scans(r: dict) -> list[str]:
    c = C.to_ctx(cases.Case.from_json(r["case"]))
    if not refs_run(c):
        return []
    return [q for q in SCAN if q != G.DIVIDEND or r["case"]["divs"]]


def g4_evidence(path: Path | None) -> dict:
    """G-4's unit tests (C.3): a pytest log of tests/test_options_greeks_am9.py at the gate's commit."""
    import re
    if path is None or not path.exists():
        return {"pass": False, "why": "no G-4 test log"}
    text = path.read_text()
    head = re.search(r"^commit (\w+)", text, re.M)
    summ = re.findall(r"=+ (.*?) in [\d.]+s", text)
    last = summ[-1] if summ else ""
    passed = re.search(r"(\d+) passed", last)
    bad = re.search(r"failed|error", last)
    return {"commit": head.group(1) if head else None, "summary": last,
            "pass": bool(passed) and not bad and head is not None}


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
    # completeness (CR2-AM9-5): every dev context once, no error, every required scan, every stage B and C record
    ids = [r["id"] for r in recs]
    errors = sorted(r["id"] for r in recs if "error" in r)
    dev = [r for r in recs if "error" not in r]
    full = {x["id"]: x for x in fulls}
    need_full = sorted(r["id"] for r in dev if needs_full(r))
    missing_scans = sorted(f"{r['id']}:{q}" for r in dev for q in required_scans(r) if q not in (r.get("scan") or {}))
    cands = flip_candidates(dev, full)
    want_refs = sorted(set(cands) | set(sample_ids(dev)))
    have_refs = {x["id"]: x for x in refs}
    complete = {"stage_A_missing": sorted(want_ids - set(ids)), "stage_A_unexpected": sorted(set(ids) - want_ids),
                "stage_A_duplicates": sorted({i for i in ids if ids.count(i) > 1}), "stage_A_errors": errors,
                "missing_scans": missing_scans,
                "stage_B_missing": sorted(set(need_full) - set(full)),
                "stage_B_errors": sorted(i for i, x in full.items() if "error" in x),
                "stage_C_missing": sorted(set(want_refs) - set(have_refs)),
                "stage_C_errors": sorted(i for i, x in have_refs.items() if "error" in x)}
    complete["pass"] = not any(complete.values())
    # G-1: dividend sensitivities answered by the FD route, inside the frozen claim regions, re-measure set; scored by
    # the frozen scorer (score_p3.score_greek) against stage B's reference: covered = no fail, no straddle, no
    # coverage miss (|g - R| <= E)
    per_group: dict = {}
    fd_ret, scored, unscored, bad, exact_rows = [], [], [], [], []
    scores = {}
    for r in dev:
        if r["id"] in full and "error" not in full[r["id"]]:
            scores[r["id"]] = _scored(r, full)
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
    # G-5: every reference difference on the stage C contexts, each explained by a lattice qualification flip
    diffs, unexplained = [], []
    for x in refs:
        for q, v in (x.get("quantities") or {}).items():
            if v["same"]:
                continue
            lat_old = (v["old"].get("corroborators") or {}).get("lattice") or {}
            lat_new = (v["new"].get("corroborators") or {}).get("lattice") or {}
            raw = (v.get("lattice_new") or {}).get("u_bump_raw")
            x_tol = raw / v["tol"] if raw is not None and v.get("tol") else None
            flip = (bool(lat_old.get("qualified")) and not lat_new.get("qualified")
                    and "lattice bump term above 0.03 tolerances" in (lat_new.get("why") or [])
                    and x_tol is not None and FLIP[0] * (1 - EPS) < x_tol <= FLIP[1] * (1 + EPS))
            d = {"id": x["id"], "quantity": q, "old": v["old"], "new": v["new"], "raw_over_tol": x_tol,
                 "cause": "lattice qualification flip (stated bump above 0.03 tol)" if flip else "unexplained"}
            diffs.append(d)
            if not flip:
                unexplained.append(d)
    g5 = {"candidates": {k: v for k, v in sorted(cands.items())}, "sample": sample_ids(dev), "checked": len(refs),
          "differences": diffs, "unexplained": unexplained,
          "stage_A_window_flags": sorted({r["id"] for r in dev if any(v.get("flagged") for v in (r.get("scan") or {}).values())})}
    g5["pass"] = complete["pass"] and not unexplained
    cpu = {"stage_A": sum(r.get("cpu_s", 0.0) for r in recs) / 3600.0,
           "stage_B": sum(x.get("cpu_s", 0.0) for x in fulls) / 3600.0,
           "stage_C": sum(x.get("cpu_s", 0.0) for x in refs) / 3600.0}
    cpu["total"] = sum(cpu.values())
    gates = {"G-1": g1, "G-2": g2, "G-3": g3, "G-4": g4, "G-5": g5}
    return {"complete": complete, "cpu_hours": cpu, **gates, "pass": complete["pass"] and all(g["pass"] for g in gates.values())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("run", "fullrefs", "refcheck", "report"))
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
        _run(fulljob, [r["case"] for r in dev if needs_full(r)], out / "fullrefs.jsonl", a.workers, freeze)
        return 0
    fulls = read_opt(out / "fullrefs.jsonl")
    if a.cmd == "refcheck":
        full = {x["id"]: x for x in fulls if "error" not in x}
        want = set(flip_candidates(dev, full)) | set(sample_ids(dev))
        todo = [{"id": r["id"], "case": r["case"], "new": (full.get(r["id"]) or {}).get("quantities")}
                for r in dev if r["id"] in want]
        _run(refjob, todo, out / "refcheck.jsonl", a.workers, freeze)
        return 0
    refs = read_opt(out / "refcheck.jsonl")
    rep = report(recs, fulls, refs, Path(a.g4_log) if a.g4_log else None)
    (out / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps({k: (v["pass"] if isinstance(v, dict) and "pass" in v else v) for k, v in rep.items()},
                     default=str))
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())

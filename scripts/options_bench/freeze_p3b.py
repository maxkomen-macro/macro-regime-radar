"""scripts/options_bench/freeze_p3b.py — the Phase 3b freeze (design amendment P3-AM9, section G).

Phase 3b is one new pre-registered held-out experiment, as Phase 3 (the 73133a3 freeze) with these differences:
the P3-AM9 code, a fresh seed, and larger sizes for the rows that failed or ran short, each computed from dev rates
(seed 20261026 only) by the integer formulas below and frozen before the seed is drawn. Nothing here reads a
held-out case. Building a freeze, its CPU cap and the run itself each need Max's separate approval.

- `sizes(dev, base)`: G's formulas, exact (Fraction arithmetic, every size rounded up); a zero or undefined rate
  refuses. M = 650 scored for each such row (the 1% rule then allows 2 misses).
- `draw_seed()`: `secrets.randbelow(2**31)`, the first value not among the registered seeds.
- `build(base, dev, seed, cap_hours, *, evidence, cap_approval, records_root)`: the Phase 3b freeze from Phase 3's,
  with the sizes and the dev counts; the cap's stop thresholds finite and the cap exactly the owner's recorded
  approval (re-check RC-4); the dev records re-hashed, the measurement commit in this repository and its measuring
  code the hashed code (RC-5). Counts recomputed from the records are the measurement script's (freeze proposal).
- `check(freeze)`: every refusal: a registered seed, a size that G's formulas do not give from the frozen dev
  counts, a measurement plan other than G's fixed one or one that was not filled, and any setting outside the
  amendment's own fields (`AMENDED`) that differs from Phase 3's (code review CR-AM9-1, CR-AM9-2).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import secrets
from datetime import datetime, timezone
from fractions import Fraction

from functools import lru_cache

from . import cases, controls_p3 as C, freeze_p3 as F

M = 650                         # scored target per failed or short row (650 passes with at most 2 misses)
MARGIN = Fraction(5, 4)         # supply margin over the selected count
PHASE3_SEED = 1861184458
REGISTERED = tuple(F.USED_SEEDS)
# section G, "Fixed measurement plan" (DR-AM9-19): the dev plans that give the rates, fixed before any rate is
# measured. Each is Phase 3's own frozen plan; the acceptance counts are its frozen dev_acceptance.
PLAN = {"G5": {"group": "G5-extreme-vol", "draws": 500},
        "E-vol": {"proposals": 20000, "base": 388, "dividend": 375, "kept": 3572, "kept_with_dividends": 546},
        "G6": {"group": "G6-long", "draws": 2000, "base": 375, "dividend": 375}}
# the Phase 3 sizes no Phase 3b size may fall below
FLOORS = {"G5": 900, "E-vol": {"proposals": 27473, "base": 388, "dividend": 375}, "G6": {"dividend": 375, "size": 570}}


# CR-AM9-2: the only fields a Phase 3b freeze may change from Phase 3's. Each is checked on its own: the seed
# (fresh), the three sizes (section G's formulas), used_seeds (the registered list), the cap (Max's approval), the
# files (freeze_p3.check_freeze against the checkout), "amendments" (absent), "phase3b" (the plan and dev counts).
AMENDED = (("about",), ("held_out", "seed"), ("held_out", "seed_note"), ("held_out", "sizes", "G5-extreme-vol"),
           ("controls", "e_strata", "E-vol", "proposals"), ("controls", "e_strata", "E-vol", "base"),
           ("controls", "e_strata", "E-vol", "dividend"), ("controls", "c2", "G6-long", "dividend"),
           ("controls", "c2", "G6-long", "ext"), ("used_seeds",), ("cpu", "cap_hours"), ("amendments",),
           ("phase3b",), ("frozen_utc",), ("files_sha256",))
PHASE3_FREEZE = F.REPO / "scripts/options_bench/calibration/phase3-freeze.json"
# sha256 of the 73133a3 freeze's settings outside AMENDED (the P3-A22 amendment changed only AMENDED fields)
PHASE3_SETTINGS_SHA256 = "ea11fa763bbe6e025efbf47983ecb8cfd6ac57572f600c724d8b4e91efb4888c"


class Refused(ValueError):
    """The freeze refuses: a zero or undefined rate, a registered seed, or sizes that do not follow section G."""


def _rate(num: int, den: int, what: str) -> Fraction:
    if not (isinstance(num, int) and isinstance(den, int)) or den <= 0 or num <= 0 or num > den:
        raise Refused(f"{what}: rate {num}/{den} is zero or undefined")
    return Fraction(num, den)


def _ceil(x: Fraction) -> int:
    return -((-x.numerator) // x.denominator)


DEV_KEYS = {"G5": ("draws", "dividend_bearing", "scored"),
            "E-vol": ("proposals", "kept", "kept_with_dividends", "base_run", "base_dividend", "prefix_run",
                      "dividend_run", "scored_vega", "scored_dividend"),
            "G6": ("draws", "dividend_bearing", "base_run", "base_dividend", "prefix_run", "dividend_run",
                   "scored_fd", "scored_q")}


DEV_SEED = 20261026


@lru_cache(maxsize=1)
def _stream() -> dict:
    g5 = [bool(cases.case(DEV_SEED, PLAN["G5"]["group"], i).divs) for i in range(PLAN["G5"]["draws"])]
    g6 = [bool(cases.case(DEV_SEED, PLAN["G6"]["group"], i).divs) for i in range(PLAN["G6"]["draws"])]
    kept = C.e_population(DEV_SEED, "E-vol", PLAN["E-vol"]["proposals"])
    kd = [bool(c.divs) for c in kept]
    return {"G5": {"dividend_bearing": sum(g5)},
            "E-vol": {"kept": len(kept), "kept_with_dividends": sum(kd), "base_dividend": sum(kd[:PLAN["E-vol"]["base"]])},
            "G6": {"dividend_bearing": sum(g6), "base_dividend": sum(g6[:PLAN["G6"]["base"]])}}


def stream_counts() -> dict:
    """CR2-AM9-1: the supply counts of section G's fixed plan, read from the dev stream itself (seed 20261026): G5's
    dividend-bearing draws of 0-499; E-vol's kept proposals of 0-19,999, those with a dividend, and the
    dividend-bearing members of its 388-control base; G6-long's dividend-bearing draws of 0-1,999 and of its
    375-control base. Only the scored counts are measured."""
    return copy.deepcopy(_stream())


def _counts(dev: dict) -> None:
    """CR-AM9-1: the dev counts are the fixed plan's, filled. Every count is a non-negative integer; the
    populations are the plan's (G5 500 draws, E-vol proposals 0-19,999 with the frozen acceptance counts, G6-long
    2,000 draws); each base and dividend prefix ran in full (388/375 and 375/375), or the plan could not be filled
    and the freeze refuses; and the distinct dividend-bearing controls run are the union of the two prefixes of the
    one ordered list: the longer of the prefix and the base's dividend-bearing members."""
    for g, keys in DEV_KEYS.items():
        if set(dev.get(g, {})) != set(keys):
            raise Refused(f"{g}: the dev counts are not {sorted(keys)}")
        for k in keys:
            v = dev[g][k]
            if type(v) is not int or v < 0:
                raise Refused(f"{g} {k}: {v!r} is not a count")
    for g, counts in stream_counts().items():
        for k, v in counts.items():
            if dev[g][k] != v:
                raise Refused(f"{g} {k}: {dev[g][k]} is not the dev stream's count ({v})")
    g5, ev, g6 = dev["G5"], dev["E-vol"], dev["G6"]
    pe, p6 = PLAN["E-vol"], PLAN["G6"]
    if g5["draws"] != PLAN["G5"]["draws"] or g5["dividend_bearing"] > g5["draws"]:
        raise Refused("G5: the dev population is not section G's fixed plan (indices 0-499)")
    if (ev["proposals"], ev["kept"], ev["kept_with_dividends"]) != (pe["proposals"], pe["kept"], pe["kept_with_dividends"]):
        raise Refused("E-vol: the dev proposals are not section G's (0-19,999, 3,572 kept, 546 with a dividend)")
    if g6["draws"] != p6["draws"] or g6["dividend_bearing"] > g6["draws"]:
        raise Refused("G6: the dev population is not section G's fixed plan (indices 0-1,999)")
    for name, d, p, supply, div_supply in (("E-vol", ev, pe, ev["kept"], ev["kept_with_dividends"]),
                                           ("G6", g6, p6, g6["draws"], g6["dividend_bearing"])):
        if supply < p["base"] or div_supply < p["dividend"]:
            raise Refused(f"{name}: the plan cannot be filled on dev ({supply} draws for a base of {p['base']}, "
                          f"{div_supply} dividend-bearing for a prefix of {p['dividend']}): Max decides")
        if d["base_run"] != p["base"] or d["prefix_run"] != p["dividend"]:
            raise Refused(f"{name}: the plan was not filled (base {d['base_run']} of {p['base']}, dividend prefix "
                          f"{d['prefix_run']} of {p['dividend']})")
        if d["base_dividend"] > min(d["base_run"], div_supply):
            raise Refused(f"{name}: {d['base_dividend']} dividend-bearing base controls of {d['base_run']} run")
        if d["dividend_run"] != max(d["prefix_run"], d["base_dividend"]):
            raise Refused(f"{name}: {d['dividend_run']} distinct dividend controls is not the union of the base "
                          f"and the prefix ({max(d['prefix_run'], d['base_dividend'])})")


def sizes(dev: dict) -> dict:
    """Section G's formulas on the dev counts (integers measured once under the fixed plan, `_counts`):

    dev = {"G5": {"draws", "dividend_bearing", "scored"},
           "E-vol": {"proposals", "kept", "kept_with_dividends", "base_run", "base_dividend", "prefix_run",
                     "dividend_run", "scored_vega", "scored_dividend"},
           "G6": {"draws", "dividend_bearing", "base_run", "base_dividend", "prefix_run", "dividend_run",
                  "scored_fd", "scored_q"}}

    `base_run` and `prefix_run` are the base and dividend-prefix controls run, `base_dividend` the dividend-bearing
    base controls, `dividend_run` the distinct dividend-bearing controls run (base and prefix deduplicated). Returns
    the G5 size, the E-vol plan and G6-long's dividend target and extension."""
    _counts(dev)
    g5, ev, g6 = dev["G5"], dev["E-vol"], dev["G6"]
    a5 = _rate(g5["dividend_bearing"], g5["draws"], "G5 a5")
    s5 = _rate(g5["scored"], g5["dividend_bearing"], "G5 s5")
    g5_size = max(FLOORS["G5"], _ceil(_ceil(M / s5) * MARGIN / a5))

    s_v = _rate(ev["scored_vega"], ev["base_run"], "E-vol s_v")
    s_d = _rate(ev["scored_dividend"], ev["dividend_run"], "E-vol s_d")
    a_k = _rate(PLAN["E-vol"]["kept"], PLAN["E-vol"]["proposals"], "E-vol a_k")
    a_d = _rate(PLAN["E-vol"]["kept_with_dividends"], PLAN["E-vol"]["proposals"], "E-vol a_d")
    base = max(FLOORS["E-vol"]["base"], _ceil(M / s_v))
    dividend = max(FLOORS["E-vol"]["dividend"], _ceil(M / s_d))
    proposals = max(FLOORS["E-vol"]["proposals"], _ceil(base * MARGIN / a_k), _ceil(dividend * MARGIN / a_d))

    a6 = _rate(g6["dividend_bearing"], g6["draws"], "G6 a6")
    s6 = min(_rate(g6["scored_fd"], g6["dividend_run"], "G6 s_FD"), _rate(g6["scored_q"], g6["dividend_run"], "G6 s_Q"))
    div6 = max(FLOORS["G6"]["dividend"], _ceil(M / s6))
    d6 = _ceil(div6 * MARGIN / a6)
    return {"G5-extreme-vol": g5_size,
            "E-vol": {"proposals": proposals, "base": base, "dividend": dividend},
            "G6-long": {"dividend": div6, "draws_needed": d6, "ext": max(0, d6 - FLOORS["G6"]["size"])}}


def draw_seed(rand=secrets.randbelow) -> int:
    """The first value of `secrets.randbelow(2**31)` that is no registered seed (section G)."""
    while True:
        s = rand(2 ** 31)
        if s not in REGISTERED:
            return s


def _drop(d: dict, path: tuple) -> None:
    *head, last = path
    for k in head:
        d = d.get(k)
        if not isinstance(d, dict):
            return
    d.pop(last, None)


def settings(freeze: dict) -> dict:
    """The freeze without the amendment's own fields (`AMENDED`): what must be Phase 3's, unchanged."""
    out = copy.deepcopy(freeze)
    for path in AMENDED:
        _drop(out, path)
    return out


def settings_sha256(freeze: dict) -> str:
    return hashlib.sha256(json.dumps(settings(freeze), sort_keys=True).encode()).hexdigest()


def _diff(a, b, path=()) -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b), key=str)
                for d in (_diff(a.get(k), b.get(k), path + (k,)) if k in a and k in b else [".".join(path + (k,))])]
    return [] if a == b else [".".join(map(str, path))]


def _phase3(base: dict | None) -> dict:
    base = json.loads(PHASE3_FREEZE.read_text()) if base is None else base
    if settings_sha256(base) != PHASE3_SETTINGS_SHA256:
        raise Refused("the Phase 3 freeze given is not the 73133a3 freeze's settings")
    return base


SEED_RANGE = 2 ** 31            # draw_seed's range: a held-out seed is an int in [0, 2**31)
_HEX64, _HEX40 = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{40}")


def _canon_sha(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


def _seed_why(seed) -> list[str]:
    if type(seed) is not int or not 0 <= seed < SEED_RANGE:
        return [f"seed {seed!r} is not an integer in [0, 2**31)"]
    return [f"seed {seed} is registered"] if seed in REGISTERED else []


OWNER = "Max"


def stop_thresholds(cpu: dict) -> tuple[float, float, float]:
    """The runner's CPU thresholds in seconds, (cap, stop, no-submit), exactly as heldout_p3.main computes them."""
    cap_s = cpu["cap_hours"] * 3600.0
    return cap_s, cap_s - cpu["stop_margin_hours"] * 3600.0, cap_s - cpu["no_submit_margin_hours"] * 3600.0


def _cap_why(cap, cpu: dict | None = None) -> list[str]:
    """A finite positive cap in hours whose effective stop thresholds (seconds, `cpu`'s margins) are finite and
    positive too (re-check RC-4: 1e306 hours is finite but its 3,600-fold is not, which disables both stops)."""
    if type(cap) is not float or not math.isfinite(cap) or not cap > 0:
        return [f"the CPU cap {cap!r} is not a finite positive number of hours"]
    try:
        th = stop_thresholds({**(cpu or {}), "cap_hours": cap})
    except (KeyError, TypeError) as e:
        return [f"the CPU cap's stop margins are unreadable: {e}"]
    if not all(isinstance(t, float) and math.isfinite(t) and t > 0 for t in th):
        return [f"the CPU cap {cap!r} h gives stop thresholds that are not finite and positive"]
    return []


def _approval_why(appr, cap) -> list[str]:
    """Re-check RC-4: the cap is bound to the owner's recorded approval: {"hours": the exact approved cap, "by":
    OWNER, "utc": when (ISO 8601 with its zone), "ref": where (the decision's message or card)}."""
    if not isinstance(appr, dict):
        return ["the CPU cap names no approval record (hours, by, utc, ref)"]
    why = []
    if type(appr.get("hours")) is not float or appr["hours"] != cap:
        why.append(f"the CPU cap {cap!r} h is not the approved {appr.get('hours')!r} h")
    if appr.get("by") != OWNER:
        why.append(f"the CPU cap's approval is not {OWNER}'s")
    try:
        when = datetime.fromisoformat(appr["utc"]) if isinstance(appr.get("utc"), str) else None
    except ValueError:
        when = None
    if when is None or when.tzinfo is None:
        why.append("the CPU cap's approval has no time with its zone")
    if not (isinstance(appr.get("ref"), str) and appr["ref"].strip()):
        why.append("the CPU cap's approval names no decision")
    return why


def _code_at(commit: str, paths) -> dict | None:
    """sha256 of each path as committed at `commit` (None for a path the commit lacks); None when the commit is
    not in this repository (re-check RC-5)."""
    import subprocess
    ok = subprocess.run(["git", "-C", str(F.REPO), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True)
    if ok.returncode != 0:
        return None
    out = {}
    for p in paths:
        r = subprocess.run(["git", "-C", str(F.REPO), "show", f"{commit}:{p}"], capture_output=True)
        out[p] = hashlib.sha256(r.stdout).hexdigest() if r.returncode == 0 else None
    return out


def _evidence_why(ev, files: dict, records_root=None) -> list[str]:
    """Outside review OR-7, code review CR6-AM9-2: the one-time dev measurement's records (each file's sha256,
    re-hashed from `records_root` when given), the commit it ran at, and its measuring code: the sha256 of every
    frozen file (the whole manifest, freeze_p3.frozen_paths: engine, references, scorer, runner, controls), each a
    digest equal to the frozen file's, and no other path."""
    if not isinstance(ev, dict):
        return ["no dev evidence (records, commit, code hashes)"]
    why = []
    rec, code = ev.get("records_sha256"), ev.get("code_sha256")
    if not (isinstance(rec, dict) and rec and all(isinstance(k, str) and isinstance(v, str) and _HEX64.fullmatch(v)
                                                  for k, v in rec.items())):
        why.append("the dev records' sha256 are missing or malformed")
    elif records_root is not None:
        from pathlib import Path
        for name, h in sorted(rec.items()):
            fp = Path(records_root) / name
            if not fp.is_file() or hashlib.sha256(fp.read_bytes()).hexdigest() != h:
                why.append(f"the dev record {name} is missing or its sha256 differs")
    commit_ok = isinstance(ev.get("commit"), str) and bool(_HEX40.fullmatch(ev["commit"]))
    if not commit_ok:
        why.append("the dev measurement's commit is missing or malformed")
    manifest = set(F.frozen_paths())
    if not isinstance(code, dict) or not code:
        why.append("the measuring code's sha256 are missing")
    else:
        bad = sorted(p for p, h in code.items() if not (isinstance(h, str) and _HEX64.fullmatch(h))
                     or files.get(p) != h)
        missing, extra = sorted(manifest - set(code)), sorted(set(code) - manifest)
        if missing:
            why.append("the measuring code's manifest omits frozen files: " + ", ".join(missing[:5]))
        if extra:
            why.append("the measuring code's manifest names files that are not frozen: " + ", ".join(extra[:5]))
        if bad:
            why.append("the measuring code differs from the frozen files: " + ", ".join(bad[:5]))
        if commit_ok:           # re-check RC-5: the commit is real and its measuring code is the hashed code
            at = _code_at(ev["commit"], sorted(code))
            if at is None:
                why.append(f"the dev measurement's commit {ev['commit']} is not in this repository")
            else:
                off = sorted(p for p, h in code.items() if at.get(p) != h)
                if off:
                    why.append("the measuring code at the dev measurement's commit is not the hashed code: "
                               + ", ".join(off[:5]))
    return why


def build(base: dict, dev: dict, seed: int, cap_hours: float, seed_note: str | None = None, *,
          evidence: dict, cap_approval: dict, records_root) -> dict:
    """The Phase 3b freeze: Phase 3's (`base`, the 73133a3 freeze or its P3-A22 amendment) with section G's
    sizes, the dev counts that give them, the fresh seed, the CPU cap Max approves (`cap_approval`, his recorded
    approval of exactly `cap_hours`: _approval_why) and the checkout's file hashes; `evidence` (OR-7) pins the dev measurement: {"records_sha256":
    {file: sha256}, "commit": sha, "code_sha256": {path: sha256} for every frozen path}, each record re-hashed from
    `records_root`. Recomputing the counts from the records is the measurement script's job (part of the freeze
    proposal). Every other size, rule and setting is Phase 3's."""
    why = _seed_why(seed) + _cap_why(cap_hours, base.get("cpu")) + _approval_why(cap_approval, cap_hours)
    if records_root is None:     # CR7-AM9-1: the dev records are re-hashed at build, always
        why.append("no dev records folder: the records must be re-hashed at build")
    files = F.file_hashes()
    why += _evidence_why(evidence, files, records_root)
    if why:
        raise Refused("; ".join(why))
    _phase3(base)
    sz = sizes(dev)
    out = copy.deepcopy(base)
    out["about"] = ("Phase 3b held-out freeze (design amendment P3-AM9, section G): one new experiment; "
                    "heldout_p3.py refuses any file, seed, plan or size that differs.")
    out["held_out"]["seed"] = seed
    out["held_out"]["seed_note"] = seed_note or ("drawn with secrets.randbelow(2**31) by freeze_p3b.draw_seed "
                                                 "after the freeze review; the first value not registered")
    out["held_out"]["sizes"]["G5-extreme-vol"] = sz["G5-extreme-vol"]
    out["controls"]["e_strata"]["E-vol"].update(sz["E-vol"])
    out["controls"]["c2"]["G6-long"] = {**out["controls"]["c2"]["G6-long"], "dividend": sz["G6-long"]["dividend"],
                                        "ext": sz["G6-long"]["ext"]}
    out["used_seeds"] = list(REGISTERED)
    out["cpu"]["cap_hours"] = cap_hours
    out.pop("amendments", None)
    out["frozen_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    out["files_sha256"] = files
    out["phase3b"] = {"m": M, "margin": [MARGIN.numerator, MARGIN.denominator], "plan": PLAN, "dev": dev,
                      "sizes": sz, "phase3_seed": PHASE3_SEED, "cap_approval": copy.deepcopy(cap_approval),
                      "evidence": copy.deepcopy(evidence), "dev_sha256": _canon_sha(dev), "sizes_sha256": _canon_sha(sz)}
    return out


def check(freeze: dict, base: dict | None = None, records_root=None) -> list[str]:
    """Why a Phase 3b freeze must be refused (empty when none): a registered seed; a plan other than section G's,
    or dev counts that did not fill it; sizes that the formulas do not give from the frozen dev counts (or a zero
    or undefined rate); any setting outside `AMENDED` that is not Phase 3's (`base`: the repository's Phase 3
    freeze, accepted only when its settings hash is the pinned 73133a3 one)."""
    why = []
    p = freeze.get("phase3b")
    if p is None:
        return ["not a Phase 3b freeze"]
    try:
        base = _phase3(base)
    except Refused as e:
        return [str(e)]
    changed = _diff(settings(freeze), settings(base))
    if changed:
        why.append("settings differ from Phase 3's: " + ", ".join(changed[:8]) + (" ..." if len(changed) > 8 else ""))
    if freeze.get("used_seeds") != list(REGISTERED):
        why.append("used_seeds is not the registered list")
    if "amendments" in freeze:
        why.append("a Phase 3b freeze carries no amendments")
    cap = (freeze.get("cpu") or {}).get("cap_hours")
    why += _cap_why(cap, freeze.get("cpu")) + _approval_why(p.get("cap_approval"), cap)
    seed = freeze["held_out"]["seed"]
    why += _seed_why(seed)
    if type(seed) is int and seed in freeze.get("used_seeds", []) and seed not in REGISTERED:
        why.append(f"seed {seed} is registered")
    why += _evidence_why(p.get("evidence"), freeze.get("files_sha256") or {}, records_root)
    if p.get("dev_sha256") != _canon_sha(p.get("dev")):
        why.append("the dev counts' sha256 is not theirs")
    if p.get("plan") != PLAN or p.get("m") != M or p.get("margin") != [MARGIN.numerator, MARGIN.denominator]:
        why.append("the measurement plan, target or margin is not section G's")
    try:
        sz = sizes(p["dev"])
    except (Refused, KeyError, TypeError, AttributeError) as e:
        return why + [f"sizes: {e}"]
    if sz != p.get("sizes"):
        why.append("the recorded sizes are not the formulas' result")
    if p.get("sizes_sha256") != _canon_sha(sz):
        why.append("the sizes' sha256 is not the formulas' result's")
    ev = freeze["controls"]["e_strata"]["E-vol"]
    g6 = freeze["controls"]["c2"]["G6-long"]
    if (freeze["held_out"]["sizes"].get("G5-extreme-vol") != sz["G5-extreme-vol"]
            or {k: ev.get(k) for k in ("proposals", "base", "dividend")} != sz["E-vol"]
            or g6.get("dividend") != sz["G6-long"]["dividend"] or g6.get("ext") != sz["G6-long"]["ext"]
            or freeze["held_out"]["sizes"].get("G6-long") != FLOORS["G6"]["size"]):
        why.append("a frozen size differs from section G's formulas")
    return why

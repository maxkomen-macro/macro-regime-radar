"""api/analytics_cache.py — the database-derived results the API serves, built
by the background worker (api/worker.py) and looked up by the handlers.

The source computations stay in src/analytics/ (nothing quantitative is
ported); this module (a) lists them as worker ITEMS, each a function of the
generation being built, and (b) converts pandas/numpy members into
JSON-serializable structures. Handlers call the get_* accessors, which only
read the published generation: they never compute (fix/prelaunch-1).

Until this branch the results sat in TTL caches that outlived a database swap
by up to an hour (B-H1). A generation is keyed on the database file key
instead, so a swap produces a new generation with every result rebuilt from
the new file, and the old results are never served beside the new data.

Every analytics module reads through src/analytics/dbpath.py, which routes the
worker's reads to the copy it is building. allocation.py computes from the
stored price histories and never downloads (AssetHistoriesNotStored on a
database that predates them).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from api import desk_catalog, desk_items


# ── JSON conversion ───────────────────────────────────────────────────────────

def jsonable(obj: Any) -> Any:
    """Recursively convert pandas/numpy members to JSON-safe structures.

    - Series on a DatetimeIndex → [{"date": "YYYY-MM-DD", "value": float}]
    - Series on any other index → {str(key): value}
    - DataFrame → {"index": [...], "columns": [...], "data": [[...]]}
    - numpy scalars/arrays → Python scalars/lists; NaN/inf → None
    """
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, np.ndarray):
        return [jsonable(v) for v in obj.tolist()]
    if isinstance(obj, (pd.Timestamp,)):
        return obj.strftime("%Y-%m-%d")
    if isinstance(obj, pd.Series):
        if isinstance(obj.index, pd.DatetimeIndex):
            return [
                {"date": idx.strftime("%Y-%m-%d"), "value": jsonable(v)}
                for idx, v in obj.items()
                if pd.notna(v)
            ]
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, pd.DataFrame):
        return {
            "index": [jsonable(i) if not isinstance(i, str) else i for i in obj.index],
            "columns": [str(c) for c in obj.columns],
            "data": [[jsonable(v) for v in row] for row in obj.to_numpy().tolist()],
        }
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return str(obj)


# ── worker items (fix/prelaunch-1) ───────────────────────────────────────────
# Each item takes the build context (the results computed so far in this
# generation, plus "credit_raw") and returns its JSON-safe payload. An item
# that raises stores that error as its answer; the rest of the generation
# still builds.

REGIMES = ("Goldilocks", "Overheating", "Stagflation", "Recession Risk")


from api.db import NotStored  # noqa: E402  (re-exported for the handlers)


def _label() -> str:
    from api import db

    row = db.latest_regime()
    return row["label"] if row else "Goldilocks"


def _credit(ctx: dict) -> dict:
    from src.analytics.credit import get_credit_metrics

    raw = get_credit_metrics()
    ctx["credit_raw"] = raw  # takeaway and analogues take the pandas members
    return jsonable(raw)


def _recession(ctx: dict) -> dict:
    from api.recession_cache import _to_jsonable
    from src.analytics.recession import get_recession_metrics

    # One selection and one fit for the generation (outside review, 2026-12-04): the headline, the
    # scenario scorer (`recession_model`), the Desk's provenance and the assistant all read this fit,
    # so a month turning between two items can never serve two models in one generation.
    raw, fitted = get_recession_metrics(with_model=True)
    ctx["recession_raw"] = raw  # the assistant's view reads the same fit
    ctx["recession_fit"] = fitted
    return _to_jsonable(raw)


def _assistant_recession(ctx: dict) -> dict:
    """The assistant's recession-model view (src/analytics/chat.py), from the
    metrics this generation already computed: its tool only looks it up."""
    from src.analytics.chat import recession_view_from_metrics

    if "recession_raw" not in ctx:
        raise RuntimeError("the recession model has no result in this generation")
    return recession_view_from_metrics(ctx["recession_raw"])


def _recession_model(ctx: dict):
    """The fit the `recession` item scored its headline with (None without a
    model): never a second fit."""
    if "recession_fit" not in ctx:
        raise RuntimeError("the recession model has no result in this generation")
    return ctx["recession_fit"]


def _lbo_defaults(ctx: dict) -> dict:
    from src.analytics.lbo import get_lbo_defaults

    return get_lbo_defaults()


def _rec_prob(ctx: dict) -> float | None:
    rec = ctx.get("recession")
    return rec.get("recession_prob") if isinstance(rec, dict) else None


def _takeaway(ctx: dict) -> dict:
    """generate_market_takeaway with its inputs assembled exactly the way the
    Streamlit Intelligence tab assembles them (probs, label, credit metrics,
    recession-model probability)."""
    from api import db
    from src.analytics.intelligence import generate_market_takeaway
    from src.analytics.regimes import get_current_regime_probs

    credit, rec_prob = ctx.get("credit_raw"), _rec_prob(ctx)
    if credit is None or rec_prob is None:
        # Never narrate a fabricated 0% — degrade to 503 instead.
        raise db.DBUnavailable("Recession model has no data — takeaway unavailable.")
    probs = get_current_regime_probs()
    label = _label()
    out = generate_market_takeaway(probs, label, credit, rec_prob)
    out["regime_probs"] = probs
    out["current_regime"] = label
    return jsonable(out)


def _duration(ctx: dict) -> dict:
    from src.analytics.intelligence import get_regime_duration

    return jsonable(get_regime_duration())


def _transitions(ctx: dict) -> dict:
    from src.analytics.intelligence import get_transition_narrative

    return jsonable(get_transition_narrative(_label()))


def _analogues(ctx: dict) -> list:
    """find_historical_analogues fed with the same live inputs the Streamlit
    tab uses: current regime, HY-spread percentile, recession-model prob."""
    from api import db
    from src.analytics.intelligence import find_historical_analogues

    credit, rec_prob = ctx.get("credit_raw"), _rec_prob(ctx)
    hy_pct = credit.get("hy_pct_rank") if credit else None
    if rec_prob is None or hy_pct is None:
        # The similarity scores are meaningless without their live inputs —
        # never substitute a median and caption it as measured.
        raise db.DBUnavailable("Analogue inputs unavailable (credit percentile / recession model).")
    return jsonable(find_historical_analogues(_label(), hy_pct, rec_prob, 4))


def _playbooks(ctx: dict) -> dict:
    """All four static regime playbooks in one payload (reference content —
    the client's selector switches without a refetch)."""
    from src.analytics.intelligence import get_regime_playbook

    return {r: jsonable(get_regime_playbook(r)) for r in REGIMES}


def _scenario_defs(ctx: dict) -> list:
    """The five prebuilt scenario definitions, key included."""
    from src.analytics.intelligence import SCENARIOS

    return [{"key": k, **jsonable(v)} for k, v in SCENARIOS.items()]


ALLOCATION_TIMEOUT_S = 300.0


class _AllocationInChild:
    """get_allocation_data() over the stored price histories, in a spawned
    child process (api/allocation_child.py): its numerical libraries hold the
    GIL long enough to stall the server's event loop, and a child has its own.
    An async item: the worker starts it before the rest of the generation and
    collects it last, so the child's imports overlap the other items."""

    def start(self, ctx: dict):
        import multiprocessing
        import os
        import sqlite3
        import tempfile

        from api import allocation_child
        from api import db
        from src.analytics import dbpath

        fd, snap = tempfile.mkstemp(prefix="mrr-allocation-", suffix=".db")
        os.close(fd)
        gen = dbpath.pinned_generation()
        dst = sqlite3.connect(snap)
        try:
            if gen is not None and getattr(gen, "anchor", None) is not None:
                gen.anchor.backup(dst)  # the generation's own copy, not the file on disk now
            else:
                src = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)
                try:
                    src.backup(dst)
                finally:
                    src.close()
        finally:
            dst.close()
        mp = multiprocessing.get_context("spawn")
        parent, child = mp.Pipe(duplex=False)
        proc = mp.Process(target=allocation_child.run, args=(snap, child), name="mrr-allocation", daemon=True)
        proc.start()
        child.close()
        return proc, parent, snap

    def finish(self, handle) -> dict:
        import os

        proc, conn, snap = handle
        try:
            if not conn.poll(ALLOCATION_TIMEOUT_S):
                proc.terminate()
                raise TimeoutError(f"allocation did not finish within {ALLOCATION_TIMEOUT_S:.0f} s")
            out = conn.recv()
        finally:
            conn.close()
            proc.join(10)
            if proc.is_alive():
                proc.kill()
            # The snapshot and any sidecar SQLite left beside it (item 2
            # re-audit: -wal/-shm files piled up in TMPDIR, one pair a build).
            for leftover in (snap, f"{snap}-wal", f"{snap}-shm", f"{snap}-journal"):
                try:
                    os.remove(leftover)
                except OSError:
                    pass
        if "not_stored" in out:
            raise NotStored(out["not_stored"])
        if "error" in out:
            if out.get("type") in ("ModuleNotFoundError", "ImportError") and out.get("module"):
                # /api/allocation answers 503 in plain words and logs the module name
                raise ModuleNotFoundError(out["error"], name=out["module"])
            raise RuntimeError(f"allocation failed in its child process: {out['error']}")
        return out["payload"]

    def cancel(self, handle) -> None:
        import os

        proc, conn, snap = handle
        proc.terminate()
        proc.join(5)
        conn.close()
        for leftover in (snap, f"{snap}-wal", f"{snap}-shm", f"{snap}-journal"):
            try:
                os.remove(leftover)
            except OSError:
                pass

    def __call__(self, ctx: dict) -> dict:
        return self.finish(self.start(ctx))


_allocation = _AllocationInChild()


def _desk_assets(ctx: dict) -> dict:
    """The Desk's assets list with stored coverage (src/desk/event_study)."""
    from src.desk import event_study as es

    return es.assets_with_coverage(es.DB_PATH)


def _desk_preset(name: str):
    """One precomputed event study (desk/event-study, 2026-09-21). Since
    desk/frame-3-api the catalog study that asks the same query is built first
    (api/desk_items.py) and its native payload, the one `es.run` returns, is
    reused; a refused catalog item falls through to `es.run`, so the legacy
    routes answer exactly as before (their NotStored included)."""

    def build(ctx: dict) -> dict:
        item = ctx.get(f"desk_study:{desk_catalog.BY_ENGINE_SLUG[name]}")
        if item is not None and "native" in item:
            return item["native"]
        from src.desk import event_study as es

        return es.run(es.PRESETS[name])

    build.__name__ = f"_desk_preset_{name.replace('-', '_')}"
    return build


DESK_PRESETS = ("gold-2sigma-spx-weak", "spx-golden-cross", "spx-death-cross")


def _desk_regime(ctx: dict) -> dict:
    """The Desk v2 regime item (api/desk_items_macro.py), one for /regime and
    /overview: the stored regimes rows, the recession block with its provenance
    (both routes serve it), the next-print thresholds. Reads the `recession`
    item above, so it is listed after it."""
    from api.desk_items_macro import desk_regime

    return desk_regime(ctx)


def _desk_macro(ctx: dict) -> dict:
    """The Desk v2 /macro item (api/desk_items_macro.py): the curve today and a
    month ago, and HY/IG credit with the rolling three-year HY statistics."""
    from api.desk_items_macro import desk_macro

    return desk_macro(ctx)


def _desk_etf(ctx: dict) -> dict:
    """The Desk's ETF blocks (api/desk_items_etf.py): sector leadership, and
    the blocks items 3 to 5 of desk/fill-etf add, each a part of its own."""
    from api.desk_items_etf import desk_etf

    return desk_etf(ctx)


def _desk_share_counts(ctx: dict) -> dict:
    """desk/cap-weight: the stored share counts Basket & Hedge's cap weight reads (api/desk_basket.py)."""
    from api.desk_basket import desk_share_counts

    return desk_share_counts(ctx)


def _desk_pipeline(ctx: dict) -> dict:
    """The Desk v2 /pipeline item (api/desk_pipeline.py): every Data Pipeline
    row's dates, provider, feeds and note, and the watermarks its statuses read."""
    from api.desk_pipeline import desk_pipeline

    return desk_pipeline(ctx)


def _desk_positioning(ctx: dict) -> dict:
    """Desk P4: the stored CFTC positions and SEC 13F holdings Basket & Hedge's Positioning card reads (api/desk_positioning.py)."""
    from api.desk_positioning import desk_positioning

    return desk_positioning(ctx)


def _desk_options_inputs(ctx: dict) -> dict:
    """The Options Finder's stored inputs (api/desk_options.py, design F3 §4): the Treasury curve, the macro
    calendar and the stored earnings rows. It never raises and reads no other item."""
    from api.desk_options import desk_options_inputs

    return desk_options_inputs(ctx)


def _sector_moves(ctx: dict) -> dict:
    """The Markets sector heatmap: the eleven sector ETFs' newest one-day and one-week moves from
    asset_prices, on one XNYS session (api/sector_moves.py). It reads no other item."""
    from api.sector_moves import sector_moves

    return sector_moves(ctx)


ITEMS = [
    ("credit", _credit),
    ("recession", _recession),
    ("assistant_recession", _assistant_recession),
    ("recession_model", _recession_model),
    ("lbo_defaults", _lbo_defaults),
    ("duration", _duration),
    ("transitions", _transitions),
    ("takeaway", _takeaway),
    ("analogues", _analogues),
    ("playbooks", _playbooks),
    ("scenario_defs", _scenario_defs),
    ("allocation", _allocation),
    ("desk_assets", _desk_assets),
    # desk/frame-3-api: the catalog's studies (fifteen since desk/fill-compute), before the presets that reuse them
    *[(f"desk_study:{slug}", desk_items.desk_study(slug)) for slug in desk_catalog.CATALOG_QUERY_SLUGS],
    *[(f"desk_preset:{name}", _desk_preset(name)) for name in DESK_PRESETS],
    ("desk_technicals", desk_items.desk_technicals),
    ("desk_facts", desk_items.desk_facts),
    # desk/usability: the stored instruments the Desk search falls back to
    ("desk_instruments", desk_items.desk_instruments),
    # Desk v2 (desk/frame-3-api-b2a): the one desk_regime item, which /regime and /overview's
    # regime and recession tiles read (after `recession`); then /macro's and /pipeline's
    ("desk_regime", _desk_regime),
    ("desk_macro", _desk_macro),
    ("desk_pipeline", _desk_pipeline),
    # desk/fill-etf: the Sectors, Technicals and Macro tabs' ETF blocks, one item (api/desk_items_etf.py)
    ("desk_etf", _desk_etf),
    # desk/cap-weight: the preset baskets' share counts, for Basket & Hedge's cap weight
    ("desk_share_counts", _desk_share_counts),
    # the Options Finder (design F3 §4), appended last so no other item's order changes
    ("desk_options_inputs", _desk_options_inputs),
    # Desk P4: the positioning disclosures, appended after it so no other item's order changes
    ("desk_positioning", _desk_positioning),
    # the Markets sector heatmap (eleven sector ETFs), appended last so no other item's order changes
    ("sector_moves", _sector_moves),
]


# ── accessors (handlers): look up, never compute ─────────────────────────────

def _result(name: str):
    from api.worker import get_worker

    return get_worker().result(name)


def get_cached_credit_metrics() -> dict:
    return _result("credit")


def get_cached_takeaway() -> dict:
    return _result("takeaway")


def get_cached_duration() -> dict:
    return _result("duration")


def get_cached_transitions() -> dict:
    return _result("transitions")


def get_cached_analogues() -> list[dict]:
    return _result("analogues")


def get_playbooks() -> dict:
    return _result("playbooks")


def get_scenario_defs() -> list[dict]:
    return _result("scenario_defs")


def get_lbo_defaults() -> dict:
    return _result("lbo_defaults")


def get_cached_allocation() -> dict:
    return _result("allocation")


def get_sector_moves() -> dict:
    return _result("sector_moves")


def run_scenario_cached_inputs(
    scenario_key: str | None, custom_shocks: dict | None
) -> dict:
    """The scenario stress POST is a calculator over the visitor's shocks: it
    reads the latest stored probabilities (from the published generation) and
    does arithmetic, so it has nothing to precompute."""
    from src.analytics.intelligence import run_scenario

    return jsonable(run_scenario(scenario_key=scenario_key, custom_shocks=custom_shocks))

"""api/desk.py — the Desk's endpoints, one router (desk/integration, 2026-09-22).

Two branches built this module apart and it carries both route sets:
desk/event-study's event-study endpoints (the base: its queue, cache,
generation lease and validation) and desk/frame's pipeline inventory.

GET /api/desk/event-study/assets
    The §3 lists from src/desk/series.py with `history_from`, `shock_unit`,
    stored coverage and status per series, the conditions, windows,
    thresholds, horizons and presets. A worker item (`desk_assets`), rebuilt
    with every generation.

GET /api/desk/event-study?study=<slug> | ?shock=&w=&z=&sign=&cond=&cond_value=&regime=&target=
    One study. The presets (`desk_preset:<name>` items) are precomputed by
    the worker and only looked up. A free-form query computes on request
    (decision 2026-09-21: it cannot be precomputed), behind the expensive-
    study ceiling (api/security.DESK_STUDY_PATHS, its own since
    desk/integration), pinned to the
    generation the request arrived on, and cached by the generation's identity,
    its effective as-of cutoff and the study's parameters (desk/hardening review
    R-07) so a repeat is a lookup. A request waits at most
    COMPUTE_TIMEOUT_S for its computation; past that it answers 202 with a
    `computing` body and Retry-After, and the computation keeps running for
    the next request. Outstanding computations are bounded at CACHE_MAX
    (R-13): a full queue answers 429 with Retry-After. A job leases the
    generation it was submitted under (R-16): it opens that generation's
    copy itself and computes only against it; if the copy has been released
    by the time the job runs, the job is cancelled and the client gets a
    fresh 202 for a job under the current generation. The cache key is the
    losslessly serialized validated parameters (R-07). Numeric parameters
    arrive as strings and are parsed by the engine's validation, so a parse
    failure is a 422 with the engine's reason (R-14). Never a blank panel:
    every answer is `ready`, `computing`, 429 `busy`, 422 or 503 `not_stored`,
    or (desk/integration) 200 `awaiting_refresh` when the database predates
    the full refresh that stores the study's inputs: the deployed database has
    no desk_series table until the first full refresh after the merge.

GET /api/desk/pipeline/inventory  (desk/frame, docs/desk/DESK_FRAME_SPEC.md §7)
    The series inventory the Data Pipeline page prints. It joins the
    per-series freshness states ``api/freshness.py`` already judges (the same
    ``series[]`` that ``/api/freshness`` serves, so the two can never
    disagree) with two static facts about each source: which provider
    publishes it and which modules read it. No analytics, no computation,
    nothing written. After those rows come the Desk's daily history rows
    (``desk:<series_id>``, one per desk_series series, judged by
    ``api/freshness.desk_series_states``; the event-study report's §10
    follow-up), which ``/api/freshness`` does not carry because no main-app
    page reads desk_series. ``/api/desk/positions`` (§7, "if a store exists") is not
    here: positions live in the visitor's browser (§5), the app has no
    accounts and no store.

``api/`` never imports ``src.config`` (it needs ``FRED_API_KEY``); the engine
and the registry it reads are config-free.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, TypeVar

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from api import bootstrap, db, stream
from api import freshness as freshness_mod
from api import provenance
from api.db import NotStored
from src.analytics import dbpath


class _Engine:
    """src.desk.event_study, imported on first use (desk/integration). The
    engine loads pandas, numpy and exchange_calendars at import, and api/
    imports no heavy dependency at module import (CLAUDE.md, FastAPI section),
    so `import api.main` stays as light as it was before the Desk. The worker's
    first build (desk_assets, the presets) or the first study loads it; every
    `es.<name>` below reads the real module, monkeypatches included.

    The proxy holds no state of its own: no instance ``__dict__`` (empty
    ``__slots__``), and Python's own ``__dunder__`` lookups are not forwarded,
    so ``es.__dict__`` is not the module's namespace either. A monkeypatch
    through ``es`` therefore records the module's real value as the one to
    restore. pytest 9 records an instance's own ``__dict__`` entry instead
    (pytest #10644); with an empty instance dict here it recorded "absent" and
    its undo deleted the attribute from src.desk.event_study for the rest of
    the session."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        from src.desk import event_study

        return getattr(event_study, name)

    # Writes reach the real module too (verifier V-07): a patch set and undone
    # through this name must leave no attribute here that later hides the module.
    def __setattr__(self, name: str, value: Any) -> None:
        from src.desk import event_study

        setattr(event_study, name, value)

    def __delattr__(self, name: str) -> None:
        from src.desk import event_study

        delattr(event_study, name)


es = _Engine()

router = APIRouter(prefix="/api/desk")

# ── Event study (desk/event-study) ──────────────────────────────────────────

# desk/integration (verifier V-03): under the browser's 15 s abort
# (web/src/api/client.ts TIMEOUT_MS), so a slow study reaches the page as 202
# `computing` and is polled, and a request holds its ceiling slot briefly.
COMPUTE_TIMEOUT_S = 8.0
RETRY_AFTER_S = 3
CACHE_MAX = 64

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mrr-desk-study")
_lock = threading.Lock()
_cache: "OrderedDict[tuple, Future]" = OrderedDict()
stats = {"computed": 0, "hits": 0, "computing": 0, "busy": 0, "expired": 0}


class QueueFull(RuntimeError):
    """CACHE_MAX computations are outstanding (R-13)."""


class GenerationExpired(RuntimeError):
    """The generation a job was submitted under was released before it ran (R-16)."""


def _worker():
    from api.worker import get_worker

    return get_worker()


def preset_name(q: es.Query) -> str | None:
    q = es.validate(q)
    for name, preset in es.PRESETS.items():
        if es.validate(preset) == replace(q, seed=es.DEFAULT_SEED):
            return name
    return None


def _cutoff(gen) -> str:
    """The generation's effective as-of cutoff: the date its studies read up to
    (review R-06), resolved once per submission and handed to the job, so the
    cache key and the computation can never use two different dates (R-07)."""
    return es.resolve_as_of(getattr(gen, "as_of", None) or None)


def _compute(gen, q: es.Query, cutoff: str) -> dict:
    """The job's lease on its generation: its own connection to that copy,
    never the served generation's fallback (R-16), read up to the cutoff its
    cache key carries (review R-06, R-07: the pool's thread carries no pin)."""
    conn = dbpath.open_generation(gen)
    if conn is None:
        raise GenerationExpired()
    try:
        return es.run_on(conn, q, generation=gen.key, as_of=cutoff)
    finally:
        conn.close()


def _compute_traced(gen, q: es.Query, cutoff: str) -> dict:
    """desk/usability §14.3: the same lease on the job's generation, running the
    engine's traced run, which the Desk v2 projection reads (the native payload,
    its full event table and its signal trace), shaped as a catalog study's
    worker item (api/desk_items.desk_study): the engine's NotStored and
    StudyError are refusal values."""
    from api.desk_items import pre1970_counts

    conn = dbpath.open_generation(gen)
    if conn is None:
        raise GenerationExpired()
    try:
        try:
            native, table, trace = es.run_on_traced(conn, q, generation=gen.key, as_of=cutoff)
        except es.NotStored as exc:
            return {"ok": False, "kind": "not_stored", "reason": str(exc), "series": exc.series}
        except es.StudyError as exc:
            return {"ok": False, "kind": "study_error", "reason": str(exc), "series": None}
        pre1970 = pre1970_counts(conn, native, trace, cutoff)
    finally:
        conn.close()
    return {"ok": True, "native": native, "events": table, "trace": trace, "pre1970": pre1970}


def traced_result(q: es.Query, gen) -> dict | None:
    """desk/usability §14.3: a question outside the catalog, computed on request
    for the Desk v2 routes, pinned to the request's generation `gen`, through
    this module's pool, cache and ceiling (a repeat is a lookup). The item, or
    None while it is still computing past COMPUTE_TIMEOUT_S; QueueFull when
    CACHE_MAX computations are outstanding; an expired generation re-submits
    under the current one and answers None, like study_result."""
    q = es.validate(q)
    key, fut = _submit(gen, q, job=_compute_traced, kind="traced")
    try:
        return fut.result(timeout=COMPUTE_TIMEOUT_S)
    except FutureTimeout:
        stats["computing"] += 1
        return None
    except GenerationExpired:
        stats["expired"] += 1
        with _lock:
            _cache.pop(key, None)
        cur = _worker().generation()
        if cur is not None and cur is not gen and getattr(cur, "id", None) != getattr(gen, "id", None):
            _submit(cur, q, job=_compute_traced, kind="traced")
        return None
    except BaseException:
        with _lock:
            _cache.pop(key, None)
        raise


def study_result(q: es.Query) -> dict | None:
    """The study's payload, or None while it is still computing."""
    q = es.validate(q)
    name = preset_name(q)
    w = _worker()
    if name is not None and q.seed == es.DEFAULT_SEED:
        return w.result(f"desk_preset:{name}")  # any other seed computes below (verifier defect 3)
    w.result("desk_assets")  # waits for a usable generation, or raises Warming like every handler
    gen = w.generation()
    if gen is None:
        from api.worker import Warming

        raise Warming()
    key, fut = _submit(gen, q)
    try:
        return fut.result(timeout=COMPUTE_TIMEOUT_S)
    except FutureTimeout:
        stats["computing"] += 1
        return None
    except GenerationExpired:
        stats["expired"] += 1
        with _lock:
            _cache.pop(key, None)
        cur = w.generation()
        if cur is not None and cur is not gen and getattr(cur, "id", None) != getattr(gen, "id", None):
            _submit(cur, q)  # a fresh job under the current generation; the client retries into it
        return None
    except BaseException:
        with _lock:
            _cache.pop(key, None)  # a failure is not pinned to the generation
        raise


def _submit(gen, q: es.Query, *, job: Callable = None, kind: str = "native") -> tuple[tuple, Future]:
    """The study's job, cached by what determines its answer (and so its
    inputs_hash, which only exists once it is computed): the generation's
    identity (its id, and the file key it was staged from), its effective
    as-of cutoff, and the validated parameters, losslessly (event-study R-07).
    desk/hardening review R-07: two generations of one file staged across New
    York midnight differ only in the cutoff, and keyed on the file alone they
    shared entries; finished entries of any other generation expire here."""
    cutoff = _cutoff(gen)
    # desk/usability: the traced run (the Desk v2 routes') is cached apart from the native one.
    key = (getattr(gen, "id", None), gen.key, cutoff, es.cache_key(q)) + (() if kind == "native" else (kind,))
    with _lock:
        fut = _cache.get(key)
        if fut is None:
            for stale in [k for k, f in _cache.items() if k[:2] != key[:2] and f.done()]:
                _cache.pop(stale, None)
            outstanding = sum(1 for f in _cache.values() if not f.done())
            if outstanding >= CACHE_MAX:
                stats["busy"] += 1
                raise QueueFull()
            fut = _pool.submit(job or _compute, gen, q, cutoff)
            _cache[key] = fut
            stats["computed"] += 1
            done_keys = [k for k, f in _cache.items() if f.done()]
            while len(_cache) > CACHE_MAX and done_keys:
                _cache.pop(done_keys.pop(0), None)
        else:
            _cache.move_to_end(key)
            stats["hits"] += 1
    return key, fut


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _query(study: str | None, **kw: Any) -> es.Query:
    """Strings in, a validated Query out; every parse failure is the engine's
    StudyError and a 422 with its reason (R-14)."""
    try:
        seed = kw.pop("seed", None)
        if study:
            q = es.parse_slug(study)
        else:
            q = es.Query(**{k: v for k, v in kw.items() if v is not None})
        if seed is not None:
            q = replace(q, seed=seed)
        return es.validate(q)
    except es.StudyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def schema_error_body(exc: Exception, slug: str | None = None) -> dict:
    """The body of a 503 for a schema check that could not run (Codex R-27): the message in both
    `detail`, which the web client reads, and `reason` (verifier V-50), with the client's `kind`
    and `retryable` beside `status: "error"`."""
    return {"status": "error", **({"slug": slug} if slug else {}), "detail": str(exc), "reason": str(exc),
            "kind": "schema_check", "provider": "api", "retryable": True}


def _schema_error(exc: Exception, slug: str | None = None) -> JSONResponse:
    """Codex R-27: whether the store carries provenance could not be read, so nothing is read
    without it; the study is an error with the reason, never a legacy read."""
    return JSONResponse(status_code=503, headers={"Cache-Control": "no-store"}, content=schema_error_body(exc, slug))


@router.get("/event-study/assets")
def desk_event_study_assets():
    try:
        return _worker().result("desk_assets")
    except provenance.SchemaCheckFailed as exc:
        return _schema_error(exc)


@router.get("/event-study")
def desk_event_study(
    study: str | None = Query(None, description="a preset name or a study slug (permalink)"),
    shock: str | None = None,
    w: str | None = None,
    z: str | None = None,
    sign: str | None = None,
    cond: str | None = None,
    cond_value: str | None = None,
    regime: str | None = None,
    target: str | None = None,
    kind: str | None = None,
    cross: str | None = None,
    seed: str | None = None,
):
    q = _query(study, kind=kind, shock=shock, w=w, z=z, sign=sign, cond=cond, cond_value=cond_value,
               regime=regime, target=target, cross=cross, seed=seed)
    try:
        payload = study_result(q)
    except provenance.SchemaCheckFailed as exc:
        return _schema_error(exc, es.slug_for(q))
    except es.StudyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except es.NotStored as exc:
        if getattr(exc, "awaiting_refresh", False):
            # desk/integration: the database predates the full refresh that
            # stores this study's inputs (the deployed one until the first run
            # after the merge). A state, not an error: 200 and plain words.
            return JSONResponse(
                status_code=200,
                headers={"Cache-Control": "no-store"},
                content={"status": "awaiting_refresh", "slug": es.slug_for(q), "series": getattr(exc, "series", None),
                         "detail": str(exc)},
            )
        raise NotStored(str(exc)) from exc  # the app answers 503 not_stored
    except QueueFull:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(RETRY_AFTER_S), "Cache-Control": "no-store"},
            content={"status": "busy", "slug": es.slug_for(q), "retry_after": RETRY_AFTER_S,
                     "detail": f"{CACHE_MAX} studies are computing; retry in {RETRY_AFTER_S} seconds."},
        )
    slug = es.slug_for(q)
    if payload is None:
        return JSONResponse(
            status_code=202,
            headers={"Retry-After": str(RETRY_AFTER_S), "Cache-Control": "no-store"},
            content={"status": "computing", "slug": slug, "retry_after": RETRY_AFTER_S,
                     "detail": f"The study {slug} is computing; retry in {RETRY_AFTER_S} seconds."},
        )
    return {"status": "ready", **payload}


# ── Pipeline inventory (desk/frame) ─────────────────────────────────────────

T = TypeVar("T")


def _guarded(fn: Callable[[], T]) -> T:
    """A missing or unopenable database is a 503, never a 500 (api/main.py idiom)."""
    try:
        return fn()
    except db.DBUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Provider per source. FRED series carry their own id as the source id; the
# stored market tables name the pipeline client that wrote them (CLAUDE.md,
# Data Source Rules); the relay names EODHD.
# market_daily's `source` column splits by symbol and date. Each stored ETF's
# bars from its Polygon.io start (2024-02-27 for 9 of the 23, 2026-02-18 for
# the other 14) to 2026-05-26 are Polygon.io bars the earlier pipeline wrote,
# one for every NYSE session, except one yfinance bar: SPY's 2026-03-12 close,
# a session that run stored none for. Every other row is yfinance. These are
# the rows' recorded sources. Nothing writes Polygon rows now. The scheduled
# writers start after each symbol's newest date; backfill_yfinance inserts
# only missing sessions, and every span holds every session. One path could
# make a recorded source false: fetch_market.py --mode backfill (manual, no
# workflow runs it) upserts over existing rows and keeps their `source`
# while rewriting prices and `fetched_at`. tests/test_stored_provenance.py
# checks all of this against the database, including that no Polygon row
# was rewritten after the last Polygon write, and the web's copy
# (web/src/screens/shared/stored-provenance.ts) against this one.
_POLYGON_LATE = ("CPER", "EEM", "EFA", "EMB", "IEF", "SHY", "SLV", "UNG", "VIXY", "VTV", "XLE", "XLF", "XLI", "XLK")
_POLYGON_EARLY = ("GLD", "HYG", "IWM", "LQD", "QQQ", "SPY", "TLT", "USO", "UUP")
POLYGON_DAILY_FIRST_BY_SYMBOL: dict[str, str] = {
    **{s: "2024-02-27" for s in _POLYGON_EARLY}, **{s: "2026-02-18" for s in _POLYGON_LATE}}
POLYGON_DAILY_LAST = "2026-05-26"
YFINANCE_DAILY_INSIDE: tuple[tuple[str, str], ...] = (("SPY", "2026-03-12"),)
SOURCE_BY_ID: dict[str, str] = {
    "market_daily": ("yfinance, except Polygon.io bars kept from the earlier pipeline for each stored ETF's sessions from "
                     f"2024-02-27 (2026-02-18 for {len(_POLYGON_LATE)} of the {len(POLYGON_DAILY_FIRST_BY_SYMBOL)}) to {POLYGON_DAILY_LAST}; "
                     + " and ".join(f"{sym}'s {d}" for sym, d in YFINANCE_DAILY_INSIDE)
                     + " bar is yfinance (stored daily bars)"),
    "market_intraday": "yfinance (stored 5-min bars)",
    "asset_prices": "EODHD first, Yahoo disclosed fallback (stored)",
    "live_quotes": "EODHD relay",
    "vix_delayed": "EODHD REST (delayed)",
    "lbo_all_in_rate": "derived: FEDFUNDS + BAMLH0A0HYM2",
    # desk/cap-weight: the preset baskets' share counts, read by the full refresh (src/market_data/share_counts.py)
    "share_counts": "Yahoo shares outstanding (stored by the full refresh)",
    # Recession model revision (plan v2): a monthly raw_series row that is not FRED's (src/fetch_ebp.py)
    "EBP": "Federal Reserve Board (excess bond premium file)",
}
# raw_series rows whose writer is not FRED: worded by SOURCE_BY_ID, never given a FRED series id.
NON_FRED_RAW: tuple[str, ...] = ("EBP",)
SOURCE_BY_KIND: dict[str, str] = {
    "fred": "FRED",
    "market": "stored market data",
    "live": "EODHD relay",
    "derived": "derived",
}

# The modules that read each series, in reader words. Regime, signal and
# recession inputs follow api/freshness.MONTHLY_INPUTS / DAILY_INPUTS and
# api/main.RECESSION_INPUTS; credit and priced series follow the tabs that
# print them (web/src/screens/shared/fresh-state.ts groups).
REGIME = "Regime classifier"
SIGNALS = "Monitored signals"
RECESSION = "Recession model"
CREDIT = "Credit"
PRICED = "What's priced"
LBO = "LBO all-in rate"
MARKETS = "Markets"
DASHBOARD = "Dashboard key levels"
ALLOCATION = "Asset allocation"
TAPE = "Live tape"
DESK_POSITIONS = "Desk · Position Monitor"
DESK_EVENT_STUDY = "Desk · Event Study"

FEEDS: dict[str, list[str]] = {
    "INDPRO": [REGIME, SIGNALS],
    "CPIAUCSL": [REGIME, SIGNALS],
    "UNRATE": [REGIME, SIGNALS],
    "DGS10": [SIGNALS, CREDIT, DASHBOARD, DESK_POSITIONS],
    "DGS2": [SIGNALS, DASHBOARD],
    "VIXCLS": [SIGNALS, DASHBOARD, DESK_POSITIONS],
    "BAMLH0A0HYM2": [SIGNALS, CREDIT, LBO, DESK_POSITIONS],
    "BAMLC0A0CM": [CREDIT],
    "BAMLH0A1HYBB": [CREDIT],
    "BAMLH0A2HYB": [CREDIT],
    "BAMLH0A3HYC": [CREDIT],
    "T10YIE": [PRICED],
    "T5YIE": [PRICED],
    "DFII10": [PRICED],
    "DFII5": [PRICED],
    "SOFR": [PRICED],
    "FEDFUNDS": [PRICED, LBO],
    "USREC": [f"{RECESSION} (training target)"],
    "USSLIND": ["Stored history only (discontinued Feb 2020; no model reads it)"],
    # Recession model revision (plan v2): the 10y-3m spread (GS10 - TB3MS), the Board's premium,
    # and Baa - GS10 for the all-FRED fallback.
    "GS10": [RECESSION],
    "TB3MS": [RECESSION],
    "EBP": [RECESSION],
    "BAA": [f"{RECESSION} (all-FRED fallback)"],
    "market_daily": [MARKETS, DASHBOARD, "Quote cards", DESK_POSITIONS],
    "market_intraday": [MARKETS, "Quote cards"],
    "asset_prices": [ALLOCATION, DESK_EVENT_STUDY],  # the engine reads ^GSPC and GC=F here
    "live_quotes": [TAPE, "Watchlist"],
    "vix_delayed": [TAPE],
    "lbo_all_in_rate": ["Tools · LBO calculator"],
    "share_counts": ["Desk · Basket & Hedge (cap weight)"],
}


class InventoryRow(BaseModel):
    id: str
    label: str
    kind: str
    cadence: str
    as_of: str | None
    state: str
    delay_min: int | None
    cycles_behind: int | None
    stale: bool
    discontinued: bool
    reason: str
    source: str
    source_id: str | None
    feeds: list[str]


class PipelineInventory(BaseModel):
    generated_at: str | None
    overall: str | None
    regimes_date: str | None
    signals_date: str | None
    market_daily_date: str | None
    market_intraday_ts: str | None
    news_published_at: str | None
    raw_series_date: str | None
    series: list[InventoryRow]


def inventory_rows(series: list[dict]) -> list[dict]:
    """Pure: the freshness ``series[]`` rows with their provider and readers."""
    rows: list[dict] = []
    for s in series:
        sid = str(s.get("id", ""))
        kind = str(s.get("kind", ""))
        rows.append(
            {
                **s,
                "source": SOURCE_BY_ID.get(sid) or SOURCE_BY_KIND.get(kind, kind or "unknown"),
                "source_id": sid if kind == "fred" and sid not in NON_FRED_RAW else None,
                "feeds": list(FEEDS.get(sid, [])),
            }
        )
    return rows


def desk_series_specs(stored: dict[str, str] | None) -> list[dict]:
    """The desk_series series the inventory lists (desk/integration, the
    event-study report's §10 follow-up): the ones the full refresh stores
    (registry.REFRESH_TIER), in registry order, then any other series the
    table holds (a series fetched by hand). Rates and spreads follow the bond
    calendar, everything else the NYSE's. Each carries its registry tier (the
    drawer's verdict judges tier 1, desk/hardening) and, for a series published
    less often than daily, its tolerance (api/freshness.DESK_SLOW_PUBLICATION).
    The refresh set is mirrored in api/freshness.DESK_REFRESH_SERIES for the
    drawer's verdict (parity pinned)."""
    from src.desk import series as registry

    ids = [s.series_id for s in registry.fetched(registry.REFRESH_TIER)]
    ids += sorted(sid for sid in (stored or {}) if sid not in ids)
    specs = []
    for sid in ids:
        spec = registry.BY_SERIES_ID.get(sid)
        kind = "fred" if spec is None or spec.source == "fred" else "market"
        calendar = freshness_mod.SERIES_REGISTRY.get(sid, {}).get("calendar") or ("bond" if spec is not None and spec.unit == "bp" else "nyse")
        specs.append({"id": sid, "label": spec.label if spec else sid, "kind": kind, "calendar": calendar,
                      "tier": spec.tier if spec else 3, **freshness_mod.DESK_SLOW_PUBLICATION.get(sid, {})})
    return specs


def desk_inventory_rows(stored: dict[str, str] | None, watermarks: dict | None, now) -> list[dict]:
    """Pure: the desk_series rows, judged by api/freshness.desk_series_states,
    with their provider and reader. The event study is the one reader."""
    rows = []
    for s in freshness_mod.desk_series_states(stored=stored, specs=desk_series_specs(stored), watermarks=watermarks, now=now):
        sid = s["id"].split(":", 1)[1]
        source = "FRED (Desk daily history)" if s["kind"] == "fred" else "EODHD first, Yahoo disclosed fallback (Desk daily history)"
        rows.append({**s, "source": source, "source_id": sid, "feeds": [DESK_EVENT_STUDY]})
    return rows


@router.get("/pipeline/inventory", response_model=PipelineInventory)
def pipeline_inventory() -> PipelineInventory:
    """Every stored source with its provider, cadence, true as-of date, the
    server's freshness state and the modules that read it. The states are the
    ones ``/api/freshness`` serves (api/freshness.assess), joined here with
    the static provider and reader facts; nothing is computed."""
    base = _guarded(db.freshness)
    series = _guarded(db.latest_series_all)
    marks = _guarded(db.watermarks)
    now = datetime.now(timezone.utc)
    report = freshness_mod.assess(
        db_fresh=base, series_latest=series, relay=stream.hub.debug(), bootstrap=bootstrap.status(), watermarks=marks, now=now,
        attempts=bootstrap.refresh_attempts(),
    )
    # desk/integration: the Desk's daily history, one row per desk_series
    # series, after the rows /api/freshness serves (which carries none of them:
    # no main-app page reads desk_series).
    desk_rows = desk_inventory_rows(base.get("desk_series_latest"), marks, now)
    return PipelineInventory(
        generated_at=report.get("generated_at"),
        overall=report.get("overall"),
        **{k: report.get(k) for k in ("regimes_date", "signals_date", "market_daily_date", "market_intraday_ts", "news_published_at", "raw_series_date")},
        series=[InventoryRow(**r) for r in inventory_rows(report.get("series") or []) + desk_rows],
    )

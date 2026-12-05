"""B-H1 and "off the request path" (fix/prelaunch-1).

The API serves every database-derived result from a generation: an in-memory
copy of the database file plus every result computed from that copy by the
background worker. A change in the database file key starts a new generation;
reads and results switch together once it is complete, so a swap can never
leave one screen on the old file and another on the new one, and no request
ever computes. These tests pin that contract on scratch copies of the local
snapshot; the repo database is only ever read.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api import db
from src.analytics import dbpath

REPO_DB = db.DB_PATH
pytestmark = pytest.mark.skipif(not REPO_DB.exists(), reason="local DB snapshot absent")

WORKER_SERVED = [
    "/api/credit/metrics",
    "/api/recession/probability",
    "/api/regime/intelligence",
    "/api/regime/playbooks",
    "/api/regime/duration",
    "/api/regime/transitions",
    "/api/regime/analogues",
    "/api/regime/scenarios",
    "/api/lbo/defaults",
    "/api/allocation",
]


# ── scratch databases ─────────────────────────────────────────────────────────

def _copy(src: Path, dst: Path) -> Path:
    """A consistent copy through SQLite's backup API (a WAL-mode source can hold
    committed pages in its -wal file, which a byte copy would miss)."""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    s.backup(d)
    s.close()
    d.close()
    return dst


def _seed_asset_prices(path: Path, seed: int = 7) -> None:
    """Deterministic synthetic histories for every ticker allocation reads, in
    the stored-histories table the refresh pipeline writes."""
    from src.market_data import asset_history

    rng = np.random.RandomState(seed)
    conn = sqlite3.connect(path)
    asset_history.ensure_table(conn)
    days = [d.strftime("%Y-%m-%d") for d in __import__("pandas").bdate_range("1990-01-02", "2026-09-18")]
    for spec in asset_history.SERIES:
        start = max(0, next((i for i, d in enumerate(days) if d >= spec.start), 0))
        span = days[start:]
        px = 100.0 * np.cumprod(1.0 + rng.normal(0.0003, 0.01, size=len(span)))
        rows = list(zip(span, px.tolist()))
        if spec.interval == "1mo":
            rows = asset_history.month_end_closes(rows)
        asset_history.write_series(conn, spec.symbol, spec.interval, rows, provider="eodhd")
    conn.commit()
    conn.close()


def _until(cond, timeout: float = 10.0) -> bool:
    """Poll `cond` until it holds or `timeout` passes. A build ends with
    db.freshness() over the whole copy (100-150 ms on the published one), so a
    fixed sleep after an item runs can look before the build has finished."""
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.005)
    return True


def _hy_oas_latest(path: Path) -> float:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return float(c.execute("SELECT value FROM raw_series WHERE series_id='BAMLH0A0HYM2' ORDER BY date DESC LIMIT 1").fetchone()[0])
    finally:
        c.close()


def _bump_hy_oas(path: Path, delta_pct: float) -> float:
    c = sqlite3.connect(path)
    d, v = c.execute("SELECT date, value FROM raw_series WHERE series_id='BAMLH0A0HYM2' ORDER BY date DESC LIMIT 1").fetchone()
    c.execute("UPDATE raw_series SET value = ? WHERE series_id='BAMLH0A0HYM2' AND date = ?", (v + delta_pct, d))
    c.commit()
    c.close()
    return v + delta_pct


def _bump_recession_credit(path: Path, delta_pct: float) -> None:
    """Move the newest stored month of both credit inputs the recession model can read (the Board's premium and
    BAA, plan v2): whichever version serves, its credit input is that newest month."""
    c = sqlite3.connect(path)
    for sid in ("EBP", "BAA"):
        row = c.execute("SELECT date, value FROM raw_series WHERE series_id=? ORDER BY date DESC LIMIT 1", (sid,)).fetchone()
        if row:
            c.execute("UPDATE raw_series SET value = ? WHERE series_id=? AND date = ?", (row[1] + delta_pct, sid, row[0]))
    c.commit()
    c.close()


@pytest.fixture()
def scratch(tmp_path, monkeypatch):
    """The API pointed at a scratch copy (A); B is a changed copy ready to swap in."""
    a = _copy(REPO_DB, tmp_path / "macro_radar.db")
    _seed_asset_prices(a)
    b = _copy(a, tmp_path / "incoming.db")
    _bump_hy_oas(b, 0.5)
    _bump_recession_credit(b, 0.25)
    monkeypatch.setattr(db, "DB_PATH", a)
    db.reset_connections_for_tests()
    yield a, b
    db.reset_connections_for_tests()


@pytest.fixture()
def serving_worker(install_worker):
    """A worker in serving mode (reads redirected to generations), the only one
    running during the test, torn down after it so no provider leaks."""
    from api import worker as worker_mod

    def make(**kw):
        return install_worker(worker_mod.AnalyticsWorker(poll_s=kw.pop("poll_s", 0.05), **kw))

    return make


# ── the file key ─────────────────────────────────────────────────────────────

def test_file_key_changes_on_an_atomic_swap_and_on_a_wal_commit(tmp_path):
    a = _copy(REPO_DB, tmp_path / "a.db")
    b = _copy(REPO_DB, tmp_path / "b.db")
    k1 = dbpath.file_key(a)
    assert k1 is not None and dbpath.file_key(a) == k1
    os.replace(b, a)
    k2 = dbpath.file_key(a)
    assert k2 != k1
    # an in-place commit in WAL mode lands in the -wal file first; the key sees it
    c = sqlite3.connect(a)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS wal_probe (x)")
    c.execute("INSERT INTO wal_probe VALUES (1)")
    c.commit()
    assert dbpath.file_key(a) != k2
    c.close()
    assert dbpath.file_key(tmp_path / "missing.db") is None


def test_reads_are_redirected_only_for_the_database_the_generation_was_built_from(tmp_path, serving_worker, scratch):
    a, _ = scratch
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    gen = w.current
    assert dbpath.generation_for(a) is gen
    assert dbpath.generation_for(dbpath.DEFAULT_DB_PATH) is gen  # analytics modules' default path
    elsewhere = _copy(REPO_DB, tmp_path / "elsewhere.db")
    assert dbpath.generation_for(elsewhere) is None  # a path a caller moved on purpose reads the file


# ── double-buffered generations ──────────────────────────────────────────────

def _count_regimes(ctx) -> int:
    conn = dbpath.connect_ro(dbpath.DEFAULT_DB_PATH)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM regimes").fetchone()[0])
    finally:
        conn.close()


def test_reads_and_results_switch_together_only_when_the_new_generation_is_complete(serving_worker, scratch):
    a, b = scratch
    gate = threading.Event()
    gate.set()
    w = serving_worker(items=[("regime_rows", _count_regimes)], build_gate=gate)
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    before = w.result("regime_rows")
    assert before == db.regime_history(None, None, 100000).__len__()

    # B carries one more regime row; hold its build open and swap it in.
    c = sqlite3.connect(b)
    last = c.execute("SELECT * FROM regimes ORDER BY date DESC LIMIT 1").fetchone()
    cols = [r[1] for r in c.execute("PRAGMA table_info(regimes)")]
    row = {k: v for k, v in zip(cols, last) if k != "id"}  # a new row: SQLite assigns the id
    row["date"] = "2099-01-01"
    c.execute(f"INSERT INTO regimes ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
    c.commit()
    c.close()
    gate.clear()
    os.replace(b, a)
    w.poke()
    time.sleep(0.3)  # the worker has seen the new key and is blocked mid-build
    assert w.current is first, "the old generation keeps serving while the new one builds"
    assert w.result("regime_rows") == before
    assert len(db.regime_history(None, None, 100000)) == before, "stored reads stay on the same generation as the results"

    gate.set()
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    assert w.result("regime_rows") == before + 1
    assert len(db.regime_history(None, None, 100000)) == before + 1


def _counting(monkeypatch, module, name: str) -> list:
    calls: list = []
    real = getattr(module, name)

    def wrapped(*a, **k):
        calls.append(threading.current_thread().name)
        return real(*a, **k)

    monkeypatch.setattr(module, name, wrapped)
    return calls


def test_every_derived_result_is_rebuilt_after_a_swap(serving_worker, scratch, monkeypatch):
    """The spec's "a test proves each cache misses after a swap": every item in
    the worker's registry (the former TTL caches, the recession model and the
    assistant's recession view) is recomputed from the new file, and the HY
    OAS that moved in B reaches every result that carries it. Under the API the
    assistant reads its view from the generation, never fitting the model on a
    request (verify loop 1)."""
    from api import analytics_cache
    from src.analytics import chat as chat_mod

    a, b = scratch
    monkeypatch.setattr(chat_mod, "_RECESSION_MODEL_CACHE", {})
    assistant_calls = _counting(monkeypatch, chat_mod, "_compute_recession_view")
    w = serving_worker()
    w.start(serving=True)
    assert w.wait_published(timeout=120)
    names = [n for n, _ in analytics_cache.ITEMS]
    assert set(names) >= {"credit", "recession", "assistant_recession", "recession_model", "takeaway", "duration",
                          "transitions", "analogues", "playbooks", "scenario_defs", "lbo_defaults", "allocation"}
    counts_a = dict(w.compute_counts)
    hy_a = _hy_oas_latest(a)
    credit_a = w.result("credit")
    rec_a = w.result("recession")
    lbo_a = w.result("lbo_defaults")
    view_a = chat_mod._recession_model_view()
    assert view_a is w.result("assistant_recession") and chat_mod._recession_model_view() is view_a
    assert assistant_calls == [], "the assistant computed its view on the request path"

    first_id = w.current.id
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first_id + 1, timeout=120)
    for n in names:
        assert w.compute_counts[n] == counts_a[n] + 1, f"{n} was not rebuilt after the swap"
    hy_b = _hy_oas_latest(a)
    assert abs(hy_b - hy_a - 0.5) < 1e-9
    assert w.result("credit") != credit_a
    # plan v2: the recession model reads a credit input (the premium, or Baa−10y in its fallback), moved in B
    credit = next(k for k in rec_a["current_inputs"] if k != "curve_3m")
    assert w.result("recession")["current_inputs"][credit] != rec_a["current_inputs"][credit]
    assert abs(w.result("lbo_defaults")["hy_oas_pct"] - lbo_a["hy_oas_pct"] - 0.5) < 1e-6
    # the assistant's view moved with the new generation, still without a request computing it
    view_b = chat_mod._recession_model_view()
    assert view_b is w.result("assistant_recession") and view_b is not view_a
    assert assistant_calls == []


def test_the_assistant_recession_cache_misses_after_a_file_swap_without_the_api(tmp_path, monkeypatch):
    """src/ cannot import api/, so the assistant's cache keys on its own file
    check: Streamlit and scripts get the same guarantee as the API."""
    from src.analytics import chat as chat_mod

    dbpath.clear_provider()
    a = _copy(REPO_DB, tmp_path / "chat.db")
    b = _copy(REPO_DB, tmp_path / "chat_b.db")
    monkeypatch.setattr(chat_mod, "DB_PATH", a)
    monkeypatch.setattr(chat_mod, "_RECESSION_MODEL_CACHE", {})
    calls = _counting(monkeypatch, chat_mod, "_compute_recession_view")
    chat_mod._recession_model_view()
    chat_mod._recession_model_view()
    assert len(calls) == 1  # warm: one compute
    os.replace(b, a)
    chat_mod._recession_model_view()
    assert len(calls) == 2  # the swap is a miss


def test_first_request_after_a_swap_is_served_from_rebuilt_results_in_under_a_second(serving_worker, scratch):
    from api.main import app

    a, b = scratch
    w = serving_worker()
    w.start(serving=True)
    assert w.wait_published(timeout=120)
    client = TestClient(app, raise_server_exceptions=False)
    hy_before = client.get("/api/credit/metrics").json()
    first_id = w.current.id
    os.replace(b, a)
    w.poke()
    # during the rebuild every request is answered at once from the previous generation
    t = time.perf_counter()
    r = client.get("/api/credit/metrics")
    assert r.status_code == 200 and time.perf_counter() - t < 1.0
    assert w.wait_published(min_id=first_id + 1, timeout=120)
    for path in WORKER_SERVED:
        t = time.perf_counter()
        r = client.get(path)
        ms = (time.perf_counter() - t) * 1000
        assert r.status_code == 200, (path, r.status_code, r.text[:200])
        assert ms < 1000, f"{path} took {ms:.0f} ms after the swap"
    assert client.get("/api/credit/metrics").json() != hy_before


def test_requests_before_the_first_pass_wait_then_get_503_warming(serving_worker, scratch):
    from api.main import app

    gate = threading.Event()
    w = serving_worker(build_gate=gate, wait_s=0.4)
    w.start(serving=True)
    client = TestClient(app, raise_server_exceptions=False)
    ready = client.get("/health/ready")
    assert ready.status_code == 503 and ready.json()["status"] == "warming"
    t = time.perf_counter()
    r = client.get("/api/credit/metrics")
    waited = time.perf_counter() - t
    assert r.status_code == 503
    assert 0.35 <= waited < 2.0
    assert int(r.headers["Retry-After"]) >= 1
    body = r.json()
    assert body["kind"] == "warming" and body["retryable"] is True and "warming" in body["detail"].lower()
    gate.set()
    assert w.wait_published(timeout=120)
    assert client.get("/api/credit/metrics").status_code == 200
    assert client.get("/health/ready").json()["status"] == "ready"


def test_the_production_wait_is_five_seconds(serving_worker, scratch):
    from api import worker as worker_mod
    from api.main import app

    assert worker_mod.WAIT_S == 5.0
    gate = threading.Event()
    w = serving_worker(build_gate=gate)
    w.start(serving=True)
    client = TestClient(app, raise_server_exceptions=False)
    t = time.perf_counter()
    r = client.get("/api/regime/duration")
    waited = time.perf_counter() - t
    gate.set()
    assert r.status_code == 503 and 4.9 <= waited < 7.0


def test_handlers_never_compute_on_the_request_path(serving_worker, scratch, monkeypatch):
    """Every analytics entry point is instrumented; after the first pass, a
    full sweep of the worker-served endpoints must not call any of them."""
    from api.main import app
    from src.analytics import allocation, credit, intelligence, lbo, recession, regimes

    calls: list = []
    for module, names in (
        (credit, ["get_credit_metrics"]),
        (recession, ["get_recession_metrics", "train_recession_model"]),
        (intelligence, ["generate_market_takeaway", "get_regime_duration", "get_transition_narrative", "find_historical_analogues", "get_regime_playbook"]),
        (regimes, ["get_current_regime_probs"]),
        (lbo, ["get_lbo_defaults"]),
        (allocation, ["get_allocation_data"]),
    ):
        for n in names:
            real = getattr(module, n)

            def wrapped(*a, _real=real, **k):
                calls.append(threading.current_thread().name)
                return _real(*a, **k)

            monkeypatch.setattr(module, n, wrapped)
    w = serving_worker()
    w.start(serving=True)
    assert w.wait_published(timeout=120)
    assert calls and set(calls) == {w.thread_name}
    during_build = len(calls)
    client = TestClient(app, raise_server_exceptions=False)
    for path in WORKER_SERVED:
        assert client.get(path).status_code == 200, path
    feats = client.get("/api/recession/probability").json()["model"]["features"]
    assert client.post("/api/recession/scenario", json={"inputs": {f["key"]: f["value"] for f in feats}}).status_code == 200
    assert len(calls) == during_build, f"a handler computed on the request path: {calls[during_build:]}"
    assert w.compute_threads == {w.thread_name}


def test_a_failed_item_is_served_as_its_own_error_and_does_not_block_the_rest(serving_worker, scratch):
    def boom(ctx):
        raise db.DBUnavailable("probe: this item has no data")

    w = serving_worker(items=[("ok", lambda ctx: 42), ("broken", boom)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    assert w.result("ok") == 42
    with pytest.raises(db.DBUnavailable):
        w.result("broken")


def test_stored_maxima_are_computed_once_per_generation_and_move_with_it(serving_worker, scratch, monkeypatch):
    """db.freshness() is read by every payload that carries a freshness block;
    within a generation its answer cannot change, across a swap it must. The
    worker computes it while it builds the generation (verify loop 1: the first
    request of a generation used to pay about 8 ms for it)."""
    a, b = scratch
    calls: list = []
    real = db._freshness_uncached
    monkeypatch.setattr(db, "_freshness_uncached", lambda: calls.append(threading.current_thread().name) or real())
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    assert calls == [w.thread_name], "computed once, by the worker, before the generation published"
    first = db.freshness()
    assert db.freshness() == first and first == real() and len(calls) == 1
    c = sqlite3.connect(b)
    c.execute("UPDATE asset_prices SET date = '2026-09-19' WHERE symbol = 'SPY' AND interval = '1d' AND date = '2026-09-18'")
    c.execute("DELETE FROM asset_prices WHERE interval = '1d' AND date = '2026-09-18' AND symbol <> 'SPY'")
    c.commit()
    c.close()
    first_id = w.current.id
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first_id + 1, timeout=30)
    moved = db.freshness()
    assert calls == [w.thread_name] * 2 and moved["asset_prices_date"] != first["asset_prices_date"]


def test_the_frontier_yields_the_gil_in_every_solver_callback_and_changes_nothing(monkeypatch):
    """SciPy's SLSQP held the GIL for up to ~250 ms per solve, freezing the
    event loop during a rebuild (measured: /health/live stalled ~1 s). Each
    callback now sleeps(0) first; with the sleep stubbed out the frontier is
    identical, so the yield is scheduling only."""
    from src.analytics import allocation as al

    rng = np.random.RandomState(3)
    a = rng.normal(0, 0.02, size=(120, 6))
    mu, cov = a.mean(axis=0) * 12, np.cov(a.T) * 12
    yields: list = []
    real_sleep = al.time.sleep
    monkeypatch.setattr(al.time, "sleep", lambda s: yields.append(s) or real_sleep(s))
    with_yield = al.generate_efficient_frontier(mu, cov, 0.03)
    assert yields and set(yields) == {0}, "every callback yields with a zero-length sleep"
    monkeypatch.setattr(al.time, "sleep", lambda s: None)
    without = al.generate_efficient_frontier(mu, cov, 0.03)
    assert len(with_yield) > 5 and with_yield.equals(without)


def test_allocation_is_computed_in_a_child_process_never_in_the_server(serving_worker, scratch, monkeypatch):
    """Its libraries hold the GIL long enough to stall the event loop (measured:
    /health/live up to ~124 ms even after the frontier fix), so it runs in a
    spawned child that reads a snapshot of the generation being built."""
    import multiprocessing

    from api import analytics_cache
    from src.analytics import allocation

    in_server: list = []
    monkeypatch.setattr(allocation, "get_allocation_data", lambda *a, **k: in_server.append(1) or {})
    spawned: list = []
    real_ctx = multiprocessing.get_context

    def spy(method=None):
        ctx = real_ctx(method)
        if method == "spawn":
            spawned.append(method)
        return ctx

    monkeypatch.setattr(multiprocessing, "get_context", spy)
    w = serving_worker(items=[("allocation", analytics_cache._allocation)])
    w.start(serving=True)
    assert w.wait_published(timeout=120)
    body = w.result("allocation")
    assert in_server == [] and spawned == ["spawn"]
    assert body["n_months"] > 100 and body["histories"]["as_of"] == "2026-09-18"


def test_an_overrunning_allocation_child_is_terminated_and_the_rest_still_publishes(serving_worker, scratch, monkeypatch):
    from api import analytics_cache

    monkeypatch.setattr(analytics_cache, "ALLOCATION_TIMEOUT_S", 0.05)
    w = serving_worker(items=[("allocation", analytics_cache._allocation), ("probe", lambda ctx: 7)])
    w.start(serving=True)
    assert w.wait_published(timeout=60)
    assert w.result("probe") == 7
    with pytest.raises(TimeoutError):
        w.result("allocation")
    import multiprocessing

    assert not [p for p in multiprocessing.active_children() if p.name == "mrr-allocation"], "the child was reaped"


# ── verify loop 1 (Item 1 verifier): publish instants, one request one ────────
# generation, files that cannot be staged, last good results, the assistant

def _regime_rows_via(connect) -> int:
    conn = connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM regimes").fetchone()[0])
    finally:
        conn.close()


def _swap_in_changed_copy(a: Path, delta_pct: float) -> None:
    nxt = _copy(a, a.parent / f"next-{time.monotonic_ns()}.db")
    _bump_hy_oas(nxt, delta_pct)
    os.replace(nxt, a)


def test_a_reader_that_resolved_a_generation_just_before_the_next_published_still_reads_it(serving_worker, scratch):
    """The worker used to release a generation's in-memory copy the moment the
    next one published; a reader that had looked it up an instant earlier then
    opened the name and got a new, empty database ("no such table")."""
    a, b = scratch
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    expected = _regime_rows_via(lambda: dbpath.connect_ro(dbpath.DEFAULT_DB_PATH))
    db.reset_connections_for_tests()  # no per-thread connection keeps the copy open
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    with dbpath.pinned(first):
        assert _regime_rows_via(lambda: dbpath.connect_ro(dbpath.DEFAULT_DB_PATH)) == expected
        assert len(db.regime_history(None, None, 100000)) == expected
    db.reset_connections_for_tests()


def test_a_reader_of_a_released_generation_falls_back_to_the_served_copy_never_an_empty_one(serving_worker, scratch):
    a, b = scratch
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    db.reset_connections_for_tests()
    for i in range(2):  # two more generations: the first one's copy is released
        _swap_in_changed_copy(a, 0.1 * (i + 1))
        w.poke()
        assert w.wait_published(min_id=first.id + 1 + i, timeout=30)
    current_hy = _hy_oas_latest(a)
    with dbpath.pinned(first):
        conn = dbpath.connect_ro(dbpath.DEFAULT_DB_PATH)
        try:
            hy = conn.execute("SELECT value FROM raw_series WHERE series_id='BAMLH0A0HYM2' ORDER BY date DESC LIMIT 1").fetchone()[0]
        finally:
            conn.close()
        assert hy == pytest.approx(current_hy)
        assert db.regime_history(None, None, 5), "api/db falls back the same way"
    db.reset_connections_for_tests()


def test_one_request_reads_one_generation_from_start_to_finish(serving_worker, scratch):
    """A response must not mix two generations (the verifier's straddle: a
    recession sensitivity scored on one generation's model with the next one's
    baseline). The API pins each request to the generation published when it
    arrived; results, stored reads and freshness all honour the pin."""
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from api import worker as worker_mod

    a, b = scratch
    w = serving_worker(items=[("hy", lambda ctx: _hy_oas_latest_ro())])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    old_hy = w.result("hy")

    def probe(request):
        before = w.result("hy")
        os.replace(b, a)
        w.poke()
        assert w.wait_published(min_id=first + 1, timeout=30)
        return JSONResponse({"before": before, "after": w.result("hy"), "stored": _hy_oas_latest_ro(),
                             "generation": w.generation().id})

    app = Starlette(routes=[Route("/probe", probe)], middleware=[Middleware(worker_mod.PinGeneration)])
    body = TestClient(app).get("/probe").json()
    assert body == {"before": old_hy, "after": old_hy, "stored": old_hy, "generation": first}
    assert w.result("hy") != old_hy, "outside the request, the new generation serves"


def _hy_oas_latest_ro() -> float:
    conn = dbpath.connect_ro(dbpath.DEFAULT_DB_PATH)
    try:
        return float(conn.execute("SELECT value FROM raw_series WHERE series_id='BAMLH0A0HYM2' ORDER BY date DESC LIMIT 1").fetchone()[0])
    finally:
        conn.close()


def test_the_api_pins_every_http_request_to_one_generation():
    from api import worker as worker_mod
    from api.main import app

    assert any(m.cls is worker_mod.PinGeneration for m in app.user_middleware)


def test_a_file_that_cannot_be_staged_keeps_the_last_generation_serving_and_says_so(serving_worker, scratch, monkeypatch):
    a, b = scratch
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    staged: list = []
    real_stage = w._stage
    monkeypatch.setattr(w, "_stage", lambda src, key: (staged.append(key), real_stage(src, key))[1])
    bad = a.parent / "bad.db"
    bad.write_bytes(b"this is not a database " * 400)
    os.replace(bad, a)
    w.poke()
    time.sleep(1.0)  # twenty polls at 0.05 s
    assert w.current is first, "the last good generation keeps serving"
    st = w.status()
    assert st["state"] == "ready" and st["current_with_file"] is False
    assert "stag" in (st["last_error"] or "")
    assert len(staged) <= 2, f"the unreadable file was staged {len(staged)} times in one second"
    # a readable file is picked up at once, without waiting out the backoff
    os.replace(_copy(REPO_DB, a.parent / "good.db"), a)
    w.poke()
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    assert w.status()["last_error"] is None


def test_an_item_that_fails_on_a_new_file_holds_the_whole_generation_back_then_publishes_it_with_the_error(serving_worker, scratch):
    """Item 4(b)'s last good result is the last good generation, whole: an item
    that fails on a new file holds the new generation back, so every result and
    every stored read keeps coming from the previous file (verify loop 2: a
    carried item beside fresh ones was the B-H1 symptom again). The worker
    retries; after HOLD_ATTEMPTS failures it publishes, and the failed item
    answers with its error, never with a result from another file."""
    from api import worker as worker_mod

    a, b = scratch
    builds = {"n": 0}

    def flaky(ctx):
        builds["n"] += 1
        if builds["n"] > 1:
            raise RuntimeError("probe: this item failed on the new file")
        return "good"

    w = serving_worker(items=[("flaky", flaky), ("hy", lambda ctx: _hy_oas_latest_ro())])
    w.hold_retry_s = 0.4
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    old_hy = w.result("hy")
    os.replace(b, a)
    w.poke()
    assert _until(lambda: w.status()["held"] is not None), "the new file's build never finished"
    assert w.current.id == first, "held back: the previous generation serves whole"
    assert w.result("flaky") == "good" and w.result("hy") == old_hy == _hy_oas_latest_ro()
    st = w.status()
    assert st["held"] == {"file": a.name, "attempts": 1, "items": ["flaky"]} and st["state"] == "ready"
    assert "flaky" in (st["last_error"] or "")
    assert w.wait_published(min_id=first + 1, timeout=30)
    assert builds["n"] == 1 + worker_mod.HOLD_ATTEMPTS
    assert w.result("hy") != old_hy and w.result("hy") == _hy_oas_latest_ro()
    with pytest.raises(RuntimeError):
        w.result("flaky")
    assert w.status()["held"] is None and "carried" not in w.status()


def test_a_failure_that_clears_on_retry_publishes_the_new_generation_whole(serving_worker, scratch):
    a, b = scratch
    builds = {"n": 0}

    def once(ctx):
        builds["n"] += 1
        if builds["n"] == 2:
            raise RuntimeError("probe: a transient failure")
        return builds["n"]

    w = serving_worker(items=[("once", once)])
    w.hold_retry_s = 0.05
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first + 1, timeout=30)
    assert w.result("once") == 3 and w.current.errors == {}


def test_not_stored_on_a_new_file_is_its_answer_and_publishes_at_once(serving_worker, scratch):
    a, b = scratch
    builds = {"n": 0}

    def histories(ctx):
        builds["n"] += 1
        if builds["n"] > 1:
            raise db.NotStored("probe: not stored in this file")
        return "stored"

    w = serving_worker(items=[("histories", histories)])
    w.hold_retry_s = 60.0
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first + 1, timeout=10)
    assert builds["n"] == 2
    with pytest.raises(db.NotStored):
        w.result("histories")


def test_a_stored_error_is_raised_as_a_fresh_copy_so_tracebacks_never_pile_up(serving_worker, scratch):
    """Verify loop 2 (Item 4, P1): raising the stored exception itself chained
    every request's frames onto its traceback, ~53 KB a request, unbounded."""
    def boom(ctx):
        raise db.NotStored("probe: histories not stored")

    w = serving_worker(items=[("histories", boom)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    stored = w.current.errors["histories"]
    assert stored.__traceback__ is None, "stored without the build's frames"
    for _ in range(50):
        with pytest.raises(db.NotStored) as exc:
            w.result("histories")
        assert exc.value is not stored and str(exc.value) == str(stored)
    assert stored.__traceback__ is None


def test_a_released_generation_with_a_failed_item_is_freed_with_the_heap_frozen(serving_worker, scratch, monkeypatch):
    """Verify loop 2 (Item 1, N2): a stored error's traceback tied the first
    generation into a reference cycle, and a frozen heap never freed it."""
    import gc
    import weakref

    from api import worker as worker_mod

    a, b = scratch
    builds = {"n": 0}

    def first_only(ctx):
        builds["n"] += 1
        if builds["n"] == 1:
            raise RuntimeError("probe: failed on the first file only")
        return builds["n"]

    monkeypatch.setattr(worker_mod, "_HEAP_FROZEN", False)
    w = serving_worker(items=[("first_only", first_only)])
    w.freeze_gc = True
    try:
        w.start(serving=True)
        assert w.wait_published(timeout=30)
        with pytest.raises(RuntimeError):
            w.result("first_only")
        ref = weakref.ref(w.current)
        for i in range(2):  # released two publishes later
            _swap_in_changed_copy(a, 0.1 * (i + 1))
            w.poke()
            assert w.wait_published(min_id=2 + i, timeout=30)
        # wait_published returns when the new generation is current, a moment
        # before the worker's publish drops its own reference to the released one
        deadline = time.monotonic() + 5
        while ref() is not None and time.monotonic() < deadline:
            gc.collect()
            time.sleep(0.05)
        assert ref() is None, "the released generation is freed"
    finally:
        gc.unfreeze()


def test_the_assistant_reads_the_recession_model_from_the_generation(serving_worker, scratch, monkeypatch):
    """The assistant's recession tool used to fit the model on the request path
    once per generation; the worker now derives its view from the recession
    item it already computes, and the tool only looks it up."""
    from api import analytics_cache
    from src.analytics import chat, recession

    calls: list = []
    real = recession.get_recession_metrics

    def counted(*a, **k):
        calls.append(threading.current_thread().name)
        return real(*a, **k)

    monkeypatch.setattr(recession, "get_recession_metrics", counted)
    chat._RECESSION_MODEL_CACHE.clear()
    items = [i for i in analytics_cache.ITEMS if i[0] in ("recession", "assistant_recession")]
    assert [n for n, _ in items] == ["recession", "assistant_recession"]
    w = serving_worker(items=items)
    w.start(serving=True)
    assert w.wait_published(timeout=120)
    assert set(calls) == {w.thread_name}
    during_build = len(calls)
    out = chat._tool_get_recession_probability()
    assert len(calls) == during_build, "the assistant fitted the recession model on the request path"
    assert out["recession_model"]["probability_pct"] == pytest.approx(w.result("recession")["recession_prob"])


def test_the_serving_process_freezes_its_heap_once_so_full_collections_stay_short(serving_worker, scratch, monkeypatch):
    """Verify loop 1: /health/live spiked past 100 ms under visitor load, outside
    rebuilds as well as inside them. A full collection walked the ~180k objects
    the libraries and a generation leave on the heap (about 30 ms idle, more on
    a busy host). The serving process freezes that heap once, after its first
    build: later collections walk only what came after."""
    import gc

    from api import worker as worker_mod

    a, b = scratch
    monkeypatch.setattr(worker_mod, "_HEAP_FROZEN", False)
    # Some interpreters start with objects already frozen (375 on Ubuntu's CPython 3.12.3), so count from here.
    before = gc.get_freeze_count()
    assert before < 1_000, before
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.freeze_gc = True
    try:
        w.start(serving=True)
        assert w.wait_published(timeout=30)
        frozen = gc.get_freeze_count()
        assert frozen - before > 10_000, (before, frozen)
        os.replace(b, a)
        w.poke()
        assert w.wait_published(min_id=2, timeout=30)
        # never a second freeze (released frozen objects are still freed by
        # reference counting, so the count can only fall)
        assert gc.get_freeze_count() <= frozen, "once per process, never per generation"
    finally:
        gc.unfreeze()


def test_the_api_freezes_the_heap_and_the_kill_switch_is_documented():
    import inspect

    from api import main

    src = inspect.getsource(main._lifespan)
    assert 'analytics.freeze_gc = os.environ.get("GC_FREEZE", "1") != "0"' in src
    assert "GC_FREEZE" in (Path(__file__).resolve().parents[1] / "docs/RUNBOOK.md").read_text()


def test_a_dependency_missing_in_the_allocation_child_keeps_its_plain_answer(monkeypatch):
    """Verify loop 1 (Item 4, point 10): the child used to flatten every
    failure into a RuntimeError, so a missing optimizer package reached the
    visitor as a 502 instead of the handler's 503 naming the package."""
    import types

    from api import allocation_child, analytics_cache

    class Pipe:
        def __init__(self):
            self.sent = None

        def send(self, value):
            self.sent = value

        def close(self):
            pass

    def missing(_snapshot):
        raise ModuleNotFoundError("No module named 'riskfolio'", name="riskfolio")

    monkeypatch.setattr(allocation_child, "compute", missing)
    pipe = Pipe()
    allocation_child.run("unused.db", pipe)
    assert pipe.sent["type"] == "ModuleNotFoundError" and pipe.sent["module"] == "riskfolio"

    class Conn:
        def poll(self, timeout):
            return True

        def recv(self):
            return pipe.sent

        def close(self):
            pass

    proc = types.SimpleNamespace(join=lambda t=None: None, is_alive=lambda: False, kill=lambda: None, terminate=lambda: None)
    with pytest.raises(ModuleNotFoundError) as exc:
        analytics_cache._AllocationInChild().finish((proc, Conn(), "/nonexistent-snapshot.db"))
    assert exc.value.name == "riskfolio"


# ── Items 1 and 4, verify loop 3: when a hold is worth it ─────────────────────

def test_a_failure_the_served_generation_already_has_publishes_at_once(serving_worker, scratch):
    """A hold keeps a good result serving; when the served generation already
    answers the item as an error there is nothing to keep, so waiting only made
    every refresh ~90 s late (up to ~16 min with a hanging child)."""
    a, b = scratch

    def always_fails(ctx):
        raise RuntimeError("probe: broken on every file")

    w = serving_worker(items=[("broken", always_fails), ("hy", lambda ctx: _hy_oas_latest_ro())])
    w.hold_retry_s = 60.0
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    old_hy = w.result("hy")
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first + 1, timeout=10), "published at once, not held"
    assert w.result("hy") != old_hy and w.status()["held"] is None
    with pytest.raises(RuntimeError):
        w.result("broken")


def test_failing_files_that_keep_arriving_publish_after_three_failed_builds(serving_worker, scratch):
    """Consecutive failed builds count across files: new failing files arriving
    faster than a hold's retries used to reset the count and never publish."""
    from api import worker as worker_mod

    a, b = scratch
    builds = {"n": 0}

    def good_then_broken(ctx):
        builds["n"] += 1
        if builds["n"] > 1:
            raise RuntimeError("probe: failed on every new file")
        return "good"

    w = serving_worker(items=[("item", good_then_broken)])
    w.hold_retry_s = 600.0  # no retry of the same file inside this test
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current.id
    for i in range(worker_mod.HOLD_ATTEMPTS):
        n = builds["n"]
        _swap_in_changed_copy(a, 0.1 * (i + 1))
        w.poke()
        deadline = time.monotonic() + 10
        while builds["n"] == n and time.monotonic() < deadline:
            time.sleep(0.01)
    assert w.wait_published(min_id=first + 1, timeout=10), "the third failed build published"
    assert builds["n"] == 1 + worker_mod.HOLD_ATTEMPTS
    with pytest.raises(RuntimeError):
        w.result("item")


def test_a_file_that_reverts_to_the_served_one_clears_the_hold(serving_worker, scratch):
    a, b = scratch
    builds = {"n": 0}

    def good_then_broken(ctx):
        builds["n"] += 1
        if builds["n"] > 1:
            raise RuntimeError("probe: failed on the new file")
        return "good"

    w = serving_worker(items=[("item", good_then_broken)])
    w.hold_retry_s = 600.0
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    original = a.parent / "original.db"
    os.link(a, original)  # keep the served file's inode to move it back
    os.replace(b, a)
    w.poke()
    assert _until(lambda: w.status()["held"] is not None)
    os.replace(original, a)  # the served file, byte for byte and inode for inode
    w.poke()
    assert _until(lambda: w.status()["held"] is None)
    st = w.status()
    assert w.current is first and st["held"] is None and st["last_error"] is None and st["current_with_file"] is True


def test_a_served_file_moved_back_over_an_unreadable_one_clears_the_staging_error(serving_worker, scratch):
    a, b = scratch
    w = serving_worker(items=[("probe", lambda ctx: 1)])
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    original = a.parent / "original.db"
    os.link(a, original)
    bad = a.parent / "bad.db"
    bad.write_bytes(b"this is not a database " * 400)
    os.replace(bad, a)
    w.poke()
    time.sleep(0.3)
    assert "stag" in (w.status()["last_error"] or "")
    os.replace(original, a)
    w.poke()
    time.sleep(0.3)
    st = w.status()
    assert w.current is first and st["last_error"] is None and st["current_with_file"] is True


# ── desk/hardening, review R-01: an item whose import failed ─────────────────

def test_an_import_failure_rebuilds_the_same_file_until_it_answers(serving_worker, scratch):
    """R-01: an item that failed to import has nothing to wait for (the file key
    never moves), so the worker rebuilds the same file, whole, and publishes the
    rebuild once it answers more. Every item is computed again from the
    rebuild's own copy; nothing is carried from the first generation."""
    builds = {"flaky": 0, "steady": 0}

    def flaky(ctx):
        builds["flaky"] += 1
        if builds["flaky"] == 1:
            raise ImportError("probe: a transient first import", name="src.desk.event_study")
        return "imported"

    def steady(ctx):
        builds["steady"] += 1
        return {"hy": _hy_oas_latest_ro(), "build": builds["steady"]}

    w = serving_worker(items=[("flaky", flaky), ("steady", steady)])
    w.import_retry_s = 0.2
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    assert isinstance(first.errors["flaky"], ImportError) and first.results["steady"]["build"] == 1
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    second = w.current
    assert second.key == first.key and second.errors == {} and second.results["flaky"] == "imported"
    assert second.results["steady"]["build"] == 2, "rebuilt whole, from the rebuild's own copy"
    assert w.status()["rebuild"] is None and w.status()["last_error"] is None
    time.sleep(0.5)
    assert w.current is second and builds == {"flaky": 2, "steady": 2}, "no rebuild once everything answers"


def test_an_import_failure_that_persists_is_rebuilt_a_bounded_number_of_times(serving_worker, scratch):
    """A package that is really missing fails every rebuild: IMPORT_RETRY_ATTEMPTS
    rebuilds, each dropped (it answers nothing more), then the served generation
    stands with the error and the worker says so."""
    from api import worker as worker_mod

    builds = {"n": 0}

    def missing(ctx):
        builds["n"] += 1
        raise ModuleNotFoundError("probe: No module named 'nowhere'", name="nowhere")

    w = serving_worker(items=[("missing", missing), ("hy", lambda ctx: _hy_oas_latest_ro())])
    w.import_retry_s = 0.05
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    deadline = time.monotonic() + 30
    while w.status()["rebuild"] is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(1.0)  # past every backoff: no further rebuild comes
    assert builds["n"] == 1 + worker_mod.IMPORT_RETRY_ATTEMPTS
    assert w.current is first, "a rebuild that answers nothing more is dropped, never published"
    st = w.status()
    assert st["rebuild"] is None and f"after {worker_mod.IMPORT_RETRY_ATTEMPTS} rebuilds" in (st["last_error"] or ""), st
    with pytest.raises(ModuleNotFoundError):
        w.result("missing")


def test_a_rebuild_that_loses_another_item_is_dropped_and_the_next_one_publishes(serving_worker, scratch):
    """Generation consistency: a rebuild publishes only when it answers strictly
    more. One that recovers the import but loses an item the served generation
    answers is dropped whole; the next rebuild, answering both, replaces it."""
    builds = {"n": 0}

    def imports_late(ctx):
        builds["n"] += 1
        if builds["n"] == 1:
            raise ImportError("probe: first import")
        return "imported"

    calls = {"n": 0}

    def breaks_once(ctx):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("probe: failed in the first rebuild only")
        return calls["n"]

    w = serving_worker(items=[("imports_late", imports_late), ("breaks_once", breaks_once)])
    w.import_retry_s = 0.1
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    published = w.current
    assert calls["n"] == 3 and published.id == first.id + 2, "the first rebuild (id + 1) was dropped"
    assert published.errors == {} and published.results == {"imports_late": "imported", "breaks_once": 3}


def test_a_new_file_resets_the_rebuild_count(serving_worker, scratch):
    """The bound is per file: a new file publishing starts the count again."""
    a, b = scratch
    builds = {"n": 0}

    def missing(ctx):
        builds["n"] += 1
        raise ImportError("probe: missing everywhere")

    w = serving_worker(items=[("missing", missing)])
    w.import_retry_s = 0.05
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    deadline = time.monotonic() + 30
    while w.status()["rebuild"] is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    before = builds["n"]
    os.replace(b, a)
    w.poke()
    assert w.wait_published(min_id=first.id + 1, timeout=30), "a failure the served generation already has publishes at once"
    deadline = time.monotonic() + 30
    while w.status()["rebuild"] is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    from api import worker as worker_mod

    assert builds["n"] - before == 1 + worker_mod.IMPORT_RETRY_ATTEMPTS


# ── desk/hardening, verifier round 1 (V-02, V-03, V-04) ─────────────────────

def test_a_rebuild_that_cannot_stage_keeps_the_import_failure_in_last_error(serving_worker, scratch):
    """V-02: a rebuild whose copy cannot be staged counts as an attempt, and
    the R-01 message stays in last_error through it and after the last one
    (the same-file branch used to clear it the next poll)."""
    from api import worker as worker_mod

    a, _ = scratch

    def missing(ctx):
        raise ImportError("probe: missing")

    w = serving_worker(items=[("missing", missing)])
    w.import_retry_s = 0.05
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    os.chmod(a, 0)  # the served generation reads its own copy; a rebuild cannot open the file
    try:
        deadline = time.monotonic() + 30
        while w.status()["rebuild"] is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)  # more polls of the same file
        st = w.status()
    finally:
        os.chmod(a, 0o644)
    assert st["rebuild"] is None and f"after {worker_mod.IMPORT_RETRY_ATTEMPTS} rebuilds" in (st["last_error"] or ""), st


def test_a_file_swapped_during_a_rebuilds_copy_is_never_published_under_the_served_key(serving_worker, scratch):
    """V-03: a rebuild reuses the served file's key. If the file is replaced
    between reading that key and copying it, the copy holds the new file:
    publishing it under the old key would let anything keyed on it (the Desk's
    study cache) treat two files as one. It is dropped; the next poll builds
    the new file under its own key."""
    a, b = scratch
    builds = {"n": 0}

    def imports_late(ctx):
        builds["n"] += 1
        if builds["n"] == 1:
            raise ImportError("probe: first import")
        return "imported"

    w = serving_worker(items=[("imports_late", imports_late), ("hy", lambda ctx: _hy_oas_latest_ro())])
    w.import_retry_s = 0.1
    published: list[tuple[tuple, float]] = []
    real_publish, real_stage = w._publish, w._stage

    def publish(gen, *args, **kw):
        published.append((gen.key, gen.results.get("hy")))
        return real_publish(gen, *args, **kw)

    def stage(src, key):
        cur = w.current
        if cur is not None and key == cur.key and os.path.exists(b):
            os.replace(b, a)  # the swap lands after the key was read, before the copy
        return real_stage(src, key)

    w._publish, w._stage = publish, stage
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first_key, old_hy = w.current.key, w.current.results["hy"]
    assert w.wait_published(min_id=w.current.id + 1, timeout=30)
    deadline = time.monotonic() + 10
    while w.current.key == first_key and time.monotonic() < deadline:
        time.sleep(0.05)
    new_hy = _hy_oas_latest_ro()
    assert new_hy != old_hy
    assert all(hy == old_hy for key, hy in published if key == first_key), published
    assert w.current.key != first_key and w.current.results["hy"] == new_hy


def test_the_rebuild_state_is_published_with_the_generation(serving_worker, scratch, monkeypatch):
    """V-04: status() read right after a publish agrees with the generation it
    reports: a pending rebuild for one whose import failed, none once it
    answers (the state used to be set after the publish was visible)."""
    from api import worker as worker_mod

    builds = {"n": 0}

    def flaky(ctx):
        builds["n"] += 1
        if builds["n"] == 1:
            raise ImportError("probe: first import")
        return "imported"

    real_info = worker_mod.log.info

    def slow_info(msg, *args, **kw):
        if str(msg).startswith("generation %d published"):
            time.sleep(0.3)  # widen the window between the publish and what follows it
        return real_info(msg, *args, **kw)

    monkeypatch.setattr(worker_mod.log, "info", slow_info)
    w = serving_worker(items=[("flaky", flaky)])
    w.import_retry_s = 0.5
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    st = w.status()
    assert st["errors"] == ["flaky"] and st["rebuild"] == {"items": ["flaky"], "done": 0, "of": worker_mod.IMPORT_RETRY_ATTEMPTS}, st
    assert w.wait_published(min_id=st["generation"] + 1, timeout=30)
    st = w.status()
    assert st["errors"] == [] and st["rebuild"] is None and st["last_error"] is None, st


def test_a_new_month_builds_a_new_generation_from_the_same_file(serving_worker, scratch, monkeypatch):
    """Codex A-07: the recession model chooses its version by how far the
    premium trails the current month, so a generation is rebuilt, whole, from
    the same file when the month changes; within a month it is not. A new
    month's build that fails an item is held back like a new file's, and then
    publishes after HOLD_ATTEMPTS (its attempts are not reset on each poll)."""
    from api import worker as worker_mod

    month = {"now": "2026-09"}
    monkeypatch.setattr(worker_mod, "_clock_month", lambda: month["now"])
    builds = {"n": 0}

    def probe(ctx):
        builds["n"] += 1
        if month["now"] == "2026-11":
            raise RuntimeError("probe: this item failed in the new month")
        return month["now"]

    w = serving_worker(items=[("probe", probe)])
    w.hold_retry_s = 0.2
    w.start(serving=True)
    assert w.wait_published(timeout=30)
    first = w.current
    assert w.result("probe") == "2026-09" and first.month == "2026-09"
    time.sleep(0.3)                                  # several polls in the same month
    assert w.current is first and builds["n"] == 1

    month["now"] = "2026-10"
    w.poke()
    assert w.wait_published(min_id=first.id + 1, timeout=30)
    second = w.current
    assert second.key == first.key and second.month == "2026-10" and w.result("probe") == "2026-10"
    assert builds["n"] == 2

    month["now"] = "2026-11"
    w.poke()
    assert _until(lambda: w.status()["held"] is not None)
    assert w.current is second and w.result("probe") == "2026-10"
    assert w.wait_published(min_id=second.id + 1, timeout=30)
    assert builds["n"] == 2 + worker_mod.HOLD_ATTEMPTS and w.current.month == "2026-11"
    with pytest.raises(RuntimeError):
        w.result("probe")

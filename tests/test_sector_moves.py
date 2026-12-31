"""tests/test_sector_moves.py — the Markets sector heatmap's item and route.

`sector_moves` (api/sector_moves.py) serves the eleven sector ETFs' one-day and
one-week moves from asset_prices on one XNYS session; `/api/sectors` looks it
up. The hermetic tests use the invented random-walk store of
tests/desk_etf_store.py and compute every expected value from its rows; the
last test reads the real database (skipped without it) and traces each served
move back to the two stored rows it says it reads.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import analytics_cache, db
from api.main import app
from api.sector_moves import sector_moves
from src.desk import series as registry
from tests import desk_etf_store as store
from tests.test_desk_v2_study import _serve
from tests.test_event_study import _synthetic_db

ITEMS = [(n, f) for n, f in analytics_cache.ITEMS if n == "sector_moves"]
REAL_DB = Path(__file__).resolve().parent.parent / "data" / "macro_radar.db"


def _db(tmp_path: Path, name: str = "macro_radar.db", **kw) -> Path:
    return store.add_etfs(_synthetic_db(tmp_path / name), **kw)


def _item(monkeypatch, path: Path) -> dict:
    monkeypatch.setattr(db, "DB_PATH", path)
    return sector_moves({})


def _pct(a: float, b: float) -> float:
    return (a / b - 1.0) * 100.0


def test_the_item_is_registered_last_so_no_other_items_order_changes():
    assert analytics_cache.ITEMS[-1][0] == "sector_moves"


def test_each_sector_moves_on_the_newest_session_against_the_previous_and_five_back(tmp_path, monkeypatch):
    path = _db(tmp_path)
    c, days = store.closes(path), store.sessions()
    t = max(max(c[s]) for s in store.SECTORS)
    i = days.index(t)
    d = _item(monkeypatch, path)
    assert (d["as_of"], d["source"], d["providers"]) == (t, "asset_prices", ["Yahoo"])
    assert [r["symbol"] for r in d["sectors"]] == [t for t, *_ in registry.SECTOR_ETFS]
    for r in d["sectors"]:
        p = c[r["symbol"]]
        assert (r["date"], r["prev_date"], r["week_date"]) == (t, days[i - 1], days[i - 5]), r["symbol"]
        assert (r["close"], r["prev_close"], r["week_close"]) == (p[t], p[days[i - 1]], p[days[i - 5]])
        assert r["ret_1d"] == pytest.approx(_pct(p[t], p[days[i - 1]]), abs=1e-12)
        assert r["ret_1w"] == pytest.approx(_pct(p[t], p[days[i - 5]]), abs=1e-12)
        assert r["reason_1d"] is None and r["reason_1w"] is None and r["providers"] == ["Yahoo"]


def test_a_missing_close_is_null_with_its_reason_never_an_older_move(tmp_path, monkeypatch):
    """XLE without the newest session and XLF without the one before it: both
    are null with why, on the same day as the others (never XLE's move on the
    session before, which would put two days in one heatmap)."""
    days = store.sessions()
    t = days[-1]
    path = _db(tmp_path, drop={"XLE": (t,), "XLF": (days[-2],)})
    rows = {r["symbol"]: r for r in _item(monkeypatch, path)["sectors"]}
    assert rows["XLE"]["ret_1d"] is None and rows["XLE"]["date"] is None and rows["XLE"]["close"] is None
    assert rows["XLE"]["ret_1w"] is None and rows["XLE"]["reason_1d"] == rows["XLE"]["reason_1w"] == f"no close stored for {t}"
    assert rows["XLF"]["ret_1d"] is None and rows["XLF"]["reason_1d"] == f"no close stored for {days[-2]}"
    assert rows["XLF"]["date"] == t and rows["XLF"]["ret_1w"] is not None and rows["XLF"]["reason_1w"] is None
    assert all(r["ret_1d"] is not None for s, r in rows.items() if s not in ("XLE", "XLF"))


def test_a_database_without_some_or_all_sector_etfs_names_them(tmp_path, monkeypatch):
    path = _db(tmp_path, only=("XLK", "XLV"))
    d = _item(monkeypatch, path)
    served = {r["symbol"] for r in d["sectors"] if r["ret_1d"] is not None}
    assert served == {"XLK", "XLV"}
    for r in d["sectors"]:
        if r["symbol"] not in served:
            assert r["reason_1d"] == r["reason_1w"] == "not stored in this database"
            assert r["close"] is None and r["providers"] == []
    bare = _item(monkeypatch, _synthetic_db(tmp_path / "bare.db"))
    assert bare["as_of"] is None and bare["providers"] == []
    assert {r["reason_1d"] for r in bare["sectors"]} == {r["reason_1w"] for r in bare["sectors"]} == {"not stored in this database"}


def test_each_null_horizon_has_its_own_reason(tmp_path, monkeypatch):
    """Review F2: a gap five sessions back nulls the week only, with the week's
    reason; the day keeps its value and no reason."""
    days = store.sessions()
    path = _db(tmp_path, drop={"XLE": (days[-6],)})
    xle = next(r for r in _item(monkeypatch, path)["sectors"] if r["symbol"] == "XLE")
    assert xle["ret_1d"] is not None and xle["reason_1d"] is None
    assert xle["ret_1w"] is None and xle["reason_1w"] == f"no close stored for {days[-6]}"


def test_a_series_without_a_valid_close_says_so_with_or_without_a_session(tmp_path, monkeypatch):
    """Review F2: XLK's rows all zero (not a valid close) says why on both
    horizons, both beside other sectors and when it is the only one stored."""
    for name, only in (("mixed.db", None), ("alone.db", ("XLK",))):
        path = _db(tmp_path, name, only=only)
        conn = sqlite3.connect(path)
        conn.execute("UPDATE asset_prices SET close = 0 WHERE symbol = 'XLK'")
        conn.commit()
        conn.close()
        d = _item(monkeypatch, path)
        xlk = next(r for r in d["sectors"] if r["symbol"] == "XLK")
        assert xlk["ret_1d"] is None and xlk["ret_1w"] is None and xlk["close"] is None, name
        assert xlk["reason_1d"] == xlk["reason_1w"] and xlk["reason_1d"].startswith("no valid close among its "), name
        assert (d["as_of"] is None) == (only is not None), name


def test_rows_the_reader_sets_aside_before_alignment_are_stored_rows_without_a_valid_close(tmp_path, monkeypatch):
    """Re-check F2a: XLK's closes all text (load_level reads none of them and
    answers NotStored) is a series with no valid close among its stored rows,
    never "not stored in this database"; a ticker with no row at all still is."""
    path = _db(tmp_path, only=("XLK", "XLV"))
    conn = sqlite3.connect(path)
    (n,) = conn.execute("SELECT COUNT(*) FROM asset_prices WHERE symbol = 'XLK' AND interval = '1d'").fetchone()
    conn.execute("UPDATE asset_prices SET close = 'n/a' WHERE symbol = 'XLK'")
    conn.commit()
    conn.close()
    rows = {r["symbol"]: r for r in _item(monkeypatch, path)["sectors"]}
    want = f"no valid close among its {n} stored rows (each must be a finite, positive close on an XNYS session)"
    assert n > 0 and rows["XLK"]["reason_1d"] == rows["XLK"]["reason_1w"] == want
    assert rows["XLK"]["ret_1d"] is None and rows["XLK"]["close"] is None and rows["XLK"]["providers"] == []
    assert rows["XLE"]["reason_1d"] == rows["XLE"]["reason_1w"] == "not stored in this database"
    assert rows["XLV"]["ret_1d"] is not None


def _with_freshness_tables(path: Path) -> Path:
    """api/db.freshness and latest_series_all read these tables (the Desk v2 gotcha); the real store has them."""
    conn = sqlite3.connect(path)
    for ddl in ("CREATE TABLE IF NOT EXISTS signals (date TEXT)", "CREATE TABLE IF NOT EXISTS market_daily (date TEXT)",
                "CREATE TABLE IF NOT EXISTS market_intraday (ts TEXT)", "CREATE TABLE IF NOT EXISTS news_feed (published_at TEXT)",
                "CREATE TABLE IF NOT EXISTS raw_series (series_id TEXT, date TEXT, value REAL)"):
        conn.execute(ddl)
    conn.commit()
    conn.close()
    return path


def test_the_route_serves_the_item_under_the_stored_read_ceiling(tmp_path, install_worker, monkeypatch):
    path = _with_freshness_tables(_db(tmp_path))
    _serve(install_worker, monkeypatch, path, items=ITEMS)
    r = TestClient(app).get("/api/sectors")
    assert r.status_code == 200
    body = r.json()
    fresh = body.pop("freshness")
    assert body == _item(monkeypatch, path)
    # Review F4: the state is judged on the board's own session, never the table's newest row
    assert fresh["sector_moves"]["as_of"] == body["as_of"] and fresh["sector_moves"]["id"] == "sector_moves"
    assert body["as_of"] in fresh["sector_moves"]["reason"]


def test_a_freshness_that_cannot_be_judged_never_takes_the_moves_down(tmp_path, install_worker, monkeypatch):
    path = _db(tmp_path)  # no signals table: api/db.freshness raises
    _serve(install_worker, monkeypatch, path, items=ITEMS)
    r = TestClient(app).get("/api/sectors")
    assert r.status_code == 200
    body = r.json()
    assert body["freshness"]["status"] == "awaiting" and body["as_of"] is not None
    from api import security

    assert not "/api/sectors".startswith(security.PROVIDER_PREFIX)  # a stored read, never a provider call


@pytest.mark.parametrize("read", ["freshness", "latest_series_all", "watermarks"])
def test_a_database_error_in_the_freshness_read_never_takes_the_moves_down(tmp_path, install_worker, monkeypatch, read):
    """Re-check F4a: db.DBUnavailable (which _guarded turns into a 503) raised
    by any freshness-side read leaves the served moves at 200, the state awaiting."""
    path = _with_freshness_tables(_db(tmp_path))
    _serve(install_worker, monkeypatch, path, items=ITEMS)

    def broken(*_a, **_k):
        raise db.DBUnavailable("the database file could not be opened")

    monkeypatch.setattr(db, read, broken)
    r = TestClient(app).get("/api/sectors")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["freshness"]["status"] == "awaiting" and body["as_of"] is not None
    assert sum(s["ret_1d"] is not None for s in body["sectors"]) == 11


@pytest.mark.skipif(not REAL_DB.exists(), reason="the data-latest database is not downloaded")
def test_on_the_real_database_every_served_move_is_two_stored_rows(monkeypatch):
    d = _item(monkeypatch, REAL_DB)
    assert d["as_of"] is not None
    conn = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    try:
        def stored(sym: str, day: str) -> float:
            (v,) = conn.execute("SELECT close FROM asset_prices WHERE symbol = ? AND interval = '1d' AND date = ?",
                                (sym, day)).fetchone()
            return v

        for r in d["sectors"]:
            if r["ret_1d"] is None:
                assert r["reason_1d"], r
                continue
            if r["ret_1w"] is None:
                assert r["reason_1w"], r
            assert r["date"] == d["as_of"]
            (newest,) = conn.execute("SELECT MAX(date) FROM asset_prices WHERE symbol = ? AND interval = '1d'",
                                     (r["symbol"],)).fetchone()
            assert newest == d["as_of"], r["symbol"]
            assert stored(r["symbol"], r["date"]) == r["close"] and stored(r["symbol"], r["prev_date"]) == r["prev_close"]
            assert r["ret_1d"] == pytest.approx(_pct(r["close"], r["prev_close"]), abs=1e-12)
    finally:
        conn.close()

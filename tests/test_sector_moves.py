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
        assert r["reason"] is None and r["providers"] == ["Yahoo"]


def test_a_missing_close_is_null_with_its_reason_never_an_older_move(tmp_path, monkeypatch):
    """XLE without the newest session and XLF without the one before it: both
    are null with why, on the same day as the others (never XLE's move on the
    session before, which would put two days in one heatmap)."""
    days = store.sessions()
    t = days[-1]
    path = _db(tmp_path, drop={"XLE": (t,), "XLF": (days[-2],)})
    rows = {r["symbol"]: r for r in _item(monkeypatch, path)["sectors"]}
    assert rows["XLE"]["ret_1d"] is None and rows["XLE"]["date"] is None and rows["XLE"]["close"] is None
    assert rows["XLE"]["ret_1w"] is None and rows["XLE"]["reason"] == f"no close stored for {t}"
    assert rows["XLF"]["ret_1d"] is None and rows["XLF"]["reason"] == f"no close stored for {days[-2]}"
    assert rows["XLF"]["date"] == t and rows["XLF"]["ret_1w"] is not None
    assert all(r["ret_1d"] is not None for s, r in rows.items() if s not in ("XLE", "XLF"))


def test_a_database_without_some_or_all_sector_etfs_names_them(tmp_path, monkeypatch):
    path = _db(tmp_path, only=("XLK", "XLV"))
    d = _item(monkeypatch, path)
    served = {r["symbol"] for r in d["sectors"] if r["ret_1d"] is not None}
    assert served == {"XLK", "XLV"}
    for r in d["sectors"]:
        if r["symbol"] not in served:
            assert r["reason"] == "not stored in this database" and r["close"] is None and r["providers"] == []
    bare = _item(monkeypatch, _synthetic_db(tmp_path / "bare.db"))
    assert bare["as_of"] is None and bare["providers"] == []
    assert {r["reason"] for r in bare["sectors"]} == {"not stored in this database"}


def test_the_route_serves_the_item_under_the_stored_read_ceiling(tmp_path, install_worker, monkeypatch):
    path = _db(tmp_path)
    _serve(install_worker, monkeypatch, path, items=ITEMS)
    r = TestClient(app).get("/api/sectors")
    assert r.status_code == 200
    body = r.json()
    assert body == _item(monkeypatch, path)
    from api import security

    assert not "/api/sectors".startswith(security.PROVIDER_PREFIX)  # a stored read, never a provider call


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
                assert r["reason"], r
                continue
            assert r["date"] == d["as_of"]
            (newest,) = conn.execute("SELECT MAX(date) FROM asset_prices WHERE symbol = ? AND interval = '1d'",
                                     (r["symbol"],)).fetchone()
            assert newest == d["as_of"], r["symbol"]
            assert stored(r["symbol"], r["date"]) == r["close"] and stored(r["symbol"], r["prev_date"]) == r["prev_close"]
            assert r["ret_1d"] == pytest.approx(_pct(r["close"], r["prev_close"]), abs=1e-12)
    finally:
        conn.close()

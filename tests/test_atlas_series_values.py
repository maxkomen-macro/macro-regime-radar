"""tests/test_atlas_series_values.py — the unprefixed Atlas series routes on a
stored value that is not a number.

Outside review (2026-12-07): text in a series' newest raw_series row made
`/series/latest` and `/series/{id}/latest` answer 500 (the response's value is
a float). Each series now answers its newest numeric row under that row's own
date; the response shape is unchanged. Hermetic: a hand-built store with
invented values.
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from api import db
from api.main import app
from src.analytics import dbpath


@pytest.fixture()
def store(tmp_path, monkeypatch):
    path = tmp_path / "macro_radar.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE raw_series (id INTEGER PRIMARY KEY AUTOINCREMENT, series_id TEXT NOT NULL, "
              "date TEXT NOT NULL, value REAL NOT NULL, fetched_at TEXT, UNIQUE(series_id, date))")
    c.executemany("INSERT INTO raw_series (series_id, date, value, fetched_at) VALUES (?,?,?,?)", [
        ("AAA", "2026-08-01", 1.25, "x"), ("AAA", "2026-09-01", 1.5, "x"),
        ("EBP", "2026-08-01", 0.11, "x"), ("EBP", "2026-09-01", 0.22, "x"), ("EBP", "2026-10-01", "n/a", "x"),
        # ±Infinity is stored as a real: it once answered 200 with value null (follow-up to the 2026-12-07 review)
        ("INF", "2026-08-01", 3.0, "x"), ("INF", "2026-09-01", float("inf"), "x"), ("INF", "2026-10-01", float("-inf"), "x"),
        ("MAX", "2026-09-01", 1.7976931348623157e308, "x"),
    ])
    c.commit()
    c.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(dbpath, "_provider", None)
    db.reset_connections_for_tests()
    yield path
    db.reset_connections_for_tests()


def test_a_text_value_in_the_newest_row_is_skipped_not_a_500(store):
    client = TestClient(app)
    every = client.get("/series/latest")
    assert every.status_code == 200
    assert every.json() == [
        {"series_id": "AAA", "date": "2026-09-01", "value": 1.5},
        {"series_id": "EBP", "date": "2026-09-01", "value": 0.22},   # its newest numeric row, under its own date
        {"series_id": "INF", "date": "2026-08-01", "value": 3.0},    # its newest finite row
        {"series_id": "MAX", "date": "2026-09-01", "value": 1.7976931348623157e308},  # the largest double is finite
    ]
    one = client.get("/series/EBP/latest")
    assert one.status_code == 200 and one.json() == {"series_id": "EBP", "date": "2026-09-01", "value": 0.22}
    assert client.get("/series/AAA/latest").json() == {"series_id": "AAA", "date": "2026-09-01", "value": 1.5}
    assert client.get("/series/INF/latest").json() == {"series_id": "INF", "date": "2026-08-01", "value": 3.0}
    assert client.get("/series").json() == ["AAA", "EBP", "INF", "MAX"]


def test_the_freshness_readers_still_see_each_series_newest_stored_date(store):
    """Second outside review (2026-12-07): the finite filter belongs to the two
    Atlas routes only. /api/freshness, the Regime Lab freshness blocks and the
    Desk pipeline inventory call ``latest_series_all()`` without it, and report
    when each series was last written, so a non-finite newest row keeps its date
    there (as before the filter) rather than making the series look a month
    stale."""
    newest = {r["series_id"]: r["date"] for r in db.latest_series_all()}
    assert newest == {"AAA": "2026-09-01", "EBP": "2026-10-01", "INF": "2026-10-01", "MAX": "2026-09-01"}
    finite = {r["series_id"]: r["date"] for r in db.latest_series_all(finite_only=True)}
    assert finite == {"AAA": "2026-09-01", "EBP": "2026-09-01", "INF": "2026-08-01", "MAX": "2026-09-01"}

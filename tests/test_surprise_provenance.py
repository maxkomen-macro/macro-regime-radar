"""The daily-sourced surprises' rules and the provenance the computation stores (V1, Oct 2026).

Each daily move spans exactly one session of its series' calendar; each weekly
change compares two consecutive W-FRI weeks; the 10Y-2Y spread takes both legs
from one date; the date a row read is written beside it (`<raw metric>_obs`,
`<SERIES>_daily_newest`) and api/db serves exactly that; a sentence's direction
word follows the move it prints; a VIX alert needs a rise and an observation date.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from api import db as api_db
from src.analytics import alerts, surprise
from src.analytics.surprise_dates import SUPPORTED_DATES, date_from_ordinal, parse_source_date
from src.utils.format import z_interpretation

ROOT = Path(__file__).resolve().parent.parent

DERIVED = """CREATE TABLE derived_metrics (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
    date TEXT NOT NULL, value REAL NOT NULL, computed_at TEXT NOT NULL, UNIQUE(name, date))"""
ALERTS = """CREATE TABLE alert_feed (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL,
    alert_type TEXT NOT NULL, name TEXT NOT NULL, level TEXT NOT NULL, value REAL, threshold REAL,
    direction TEXT, message TEXT NOT NULL, created_at TEXT NOT NULL)"""


def _series(pairs, name="X"):
    return pd.Series([v for _, v in pairs], index=pd.DatetimeIndex([d for d, _ in pairs]), dtype=float, name=name)


# ── the loader ────────────────────────────────────────────────────────────────

def test_the_loader_keeps_only_canonical_supported_dates_and_usable_values():
    rows = [
        ("2026-10-19", 18.0),
        ("2026-10-20 10:00:00", 20.0),  # a time of day is dropped, never truncated to its day
        ("2026-10-20T16:00", 30.0),
        ("20261020", 25.0),
        ("2026-02-30", 25.0),
        ("0001-01-01", 25.0),
        ("9999-12-31", 25.0),
        ("2026-10-21", float("nan")),
        ("2026-10-21", float("inf")),
        ("2026-10-21", 2e6),
        ("2026-10-21", "text"),
        ("2026-10-21", None),
        ("2026-10-22", 19.0),
        ("2026-10-22", 19.5),  # a repeated date keeps its last row
    ]
    s = surprise._daily_series(rows, "VIX")
    assert [d.date() for d in s.index] == [date(2026, 10, 19), date(2026, 10, 22)]
    assert list(s) == [18.0, 19.5]


def test_two_stamps_on_one_day_never_make_a_move():
    s = surprise._daily_series([("2026-10-20 10:00:00", 20.0), ("2026-10-20 16:00:00", 30.0)], "VIX", surprise.is_vix_session)
    assert surprise.one_session_moves(s, surprise.is_vix_session).empty


def test_parse_and_ordinal_share_the_supported_range():
    assert parse_source_date("1900-01-01") == date(1900, 1, 1) and parse_source_date("1899-12-31") is None
    assert parse_source_date("2100-12-31") == date(2100, 12, 31) and parse_source_date("2101-01-01") is None
    assert date_from_ordinal(float(date(2026, 10, 21).toordinal())) == date(2026, 10, 21)
    for bad in (None, 739910.5, float("nan"), float(SUPPORTED_DATES[1].toordinal() + 1), True, "739910"):
        assert date_from_ordinal(bad) is None


# ── one-session moves ─────────────────────────────────────────────────────────

def test_a_vix_close_on_a_closed_day_is_quarantined():
    # Memorial Day 2026-05-25: the store has a ^VIX row that day; the move is Fri -> Tue
    rows = [("2026-05-21", 15.0), ("2026-05-22", 16.0), ("2026-05-25", 25.0), ("2026-05-26", 17.0)]
    s = surprise._daily_series(rows, "VIX", surprise.is_vix_session)
    moves = surprise.one_session_moves(s, surprise.is_vix_session)
    assert moves.to_dict() == {pd.Timestamp("2026-05-22"): 1.0, pd.Timestamp("2026-05-26"): 1.0}


def test_a_move_across_a_missing_session_is_dropped():
    s = _series([("2026-10-14", 1.0), ("2026-10-15", 2.0), ("2026-10-19", 9.0), ("2026-10-20", 10.0)])  # no Fri 10-16
    moves = surprise.one_session_moves(s, surprise.is_vix_session)
    assert list(moves.index) == [pd.Timestamp("2026-10-15"), pd.Timestamp("2026-10-20")]


def test_treasury_sessions_follow_the_bond_calendar_and_its_published_exceptions():
    # Good Friday 2025-04-18 had no Treasury observation: Thu -> Mon is one session
    s = _series([("2025-04-17", 4.3), ("2025-04-21", 4.4)])
    assert len(surprise.one_session_moves(s, surprise.is_treasury_session)) == 1
    # Good Friday 2026-04-03 had one (a jobs report): Thu -> Mon without it spans a session
    s = _series([("2026-04-02", 4.3), ("2026-04-06", 4.4)])
    assert surprise.one_session_moves(s, surprise.is_treasury_session).empty
    # Columbus Day: NYSE open, bond market closed
    s = _series([("2026-10-09", 4.1), ("2026-10-13", 4.2)])
    assert len(surprise.one_session_moves(s, surprise.is_treasury_session)) == 1
    assert len(surprise.one_session_moves(s, surprise.is_vix_session)) == 0


def test_treasury_extra_sessions_match_the_stored_series():
    path = ROOT / "data" / "macro_radar.db"
    if not path.exists():
        pytest.skip("no local database")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='desk_series'").fetchone():
            pytest.skip("database predates desk_series")
        dates = {date.fromisoformat(r[0]) for r in conn.execute(
            "SELECT date FROM desk_series WHERE series_id IN ('DGS10', 'DGS2') AND value IS NOT NULL")}
    finally:
        conn.close()
    from api import calendar as cal
    assert {d for d in dates if not cal.is_bond_trading_day(d)} == set(surprise.TREASURY_EXTRA_SESSIONS)


# ── weekly rule and spread ───────────────────────────────────────────────────

def test_a_weekly_change_never_spans_a_missing_week():
    s = _series([("2026-09-25", 1.0), ("2026-10-02", 2.0), ("2026-10-16", 5.0), ("2026-10-21", 6.0)])  # no week of 10-09
    levels, obs = surprise.weekly_levels(s)
    chg = surprise.consecutive_week_change(levels)
    assert chg.to_dict() == {pd.Timestamp("2026-10-02"): 1.0, pd.Timestamp("2026-10-23"): 1.0}
    assert obs[pd.Timestamp("2026-10-23")] == pd.Timestamp("2026-10-21")


def _store(path, *, drop_dgs2_last=False, gap_before_last=False):
    conn = sqlite3.connect(path)
    conn.executescript(DERIVED + ";" + """
        CREATE TABLE raw_series (series_id TEXT, date TEXT, value REAL, fetched_at TEXT);
        CREATE TABLE market_daily (symbol TEXT, date TEXT, close REAL);
        CREATE TABLE asset_prices (symbol TEXT, interval TEXT, date TEXT, close REAL, provider TEXT, volume REAL);
        CREATE TABLE desk_series (series_id TEXT, date TEXT, value REAL, provider TEXT);""")
    from api import calendar as cal
    weekdays = pd.bdate_range("2024-01-01", "2026-10-21")
    nyse = [d for d in weekdays if cal.is_trading_day(d.date())]
    bond = [d for d in weekdays if cal.is_bond_trading_day(d.date())]
    if gap_before_last:
        nyse = nyse[:-2] + nyse[-1:]  # the session before the newest is missing
    conn.executemany("INSERT INTO asset_prices VALUES ('^VIX', '1d', ?, ?, 't', NULL)",
                     [(d.strftime("%Y-%m-%d"), 15.0 + (i % 7) * 0.5) for i, d in enumerate(nyse)])
    conn.executemany("INSERT INTO desk_series VALUES ('DGS10', ?, ?, 'fred')",
                     [(d.strftime("%Y-%m-%d"), 4.0 + (i % 5) * 0.01) for i, d in enumerate(bond)])
    two = bond[:-1] if drop_dgs2_last else bond
    conn.executemany("INSERT INTO desk_series VALUES ('DGS2', ?, ?, 'fred')",
                     [(d.strftime("%Y-%m-%d"), 3.5 + (i % 3) * 0.01) for i, d in enumerate(two)])
    conn.executemany("INSERT INTO market_daily VALUES ('SPY', ?, ?)",
                     [(d.strftime("%Y-%m-%d"), 500.0 + i) for i, d in enumerate(nyse)])
    conn.commit()
    conn.close()


def _run(path, monkeypatch, tmp_path):
    monkeypatch.setattr(surprise, "DB_PATH", path)
    monkeypatch.setattr(surprise, "ROOT", tmp_path)
    surprise.run()
    conn = sqlite3.connect(path)
    try:
        return {(n, d): v for n, d, v in conn.execute("SELECT name, date, value FROM derived_metrics")}
    finally:
        conn.close()


def test_provenance_rows_name_the_observation_each_row_read(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    _store(path, drop_dgs2_last=True)
    got = _run(path, monkeypatch, tmp_path)
    o = lambda iso: float(date.fromisoformat(iso).toordinal())  # noqa: E731
    # the partial week to Wed 2026-10-21, bucketed at Fri 2026-10-23
    assert got[("VIX_weekly_chg_obs", "2026-10-23")] == o("2026-10-21")
    assert got[("DGS10_weekly_chg_obs", "2026-10-23")] == o("2026-10-21")
    assert got[("DGS2_weekly_chg_obs", "2026-10-23")] == o("2026-10-20")
    # the spread reads only dates both legs have: Tue 10-20, and its value is that day's
    assert got[("SPREAD_weekly_chg_obs", "2026-10-23")] == o("2026-10-20")
    conn = sqlite3.connect(path)
    leg = lambda sid, d: conn.execute("SELECT value FROM desk_series WHERE series_id=? AND date=?", (sid, d)).fetchone()[0]  # noqa: E731
    want = (leg("DGS10", "2026-10-20") - leg("DGS2", "2026-10-20")) - (leg("DGS10", "2026-10-16") - leg("DGS2", "2026-10-16"))
    conn.close()
    assert got[("SPREAD_weekly_chg", "2026-10-23")] == pytest.approx(want)
    assert got[("SPY_weekly_ret_obs", "2026-10-23")] == o("2026-10-21")
    assert got[("VIX_daily_newest", "2026-10-21")] == o("2026-10-21")


def test_without_an_eligible_move_for_the_newest_session_no_daily_row_is_current(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    _store(path, gap_before_last=True)
    got = _run(path, monkeypatch, tmp_path)
    assert ("VIX_daily_newest", "2026-10-21") in got
    assert ("VIX_daily_chg", "2026-10-21") not in got  # Mon -> Wed spans Tuesday's missing session
    assert ("VIX_daily_chg", "2026-10-19") in got


# ── what the API serves ──────────────────────────────────────────────────────

def _derived(path, rows):
    conn = sqlite3.connect(path)
    conn.executescript(DERIVED + ";" + ALERTS)
    conn.executemany("INSERT INTO derived_metrics (name, date, value, computed_at) VALUES (?, ?, ?, 'x')", rows)
    conn.commit()
    conn.close()


def _connect_to(path):
    def _c():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    return _c


ORD = lambda iso: float(date.fromisoformat(iso).toordinal())  # noqa: E731


def test_as_of_is_the_stored_observation_never_re_derived(tmp_path):
    path = tmp_path / "d.db"
    _derived(path, [("VIX_weekly_chg_obs", "2026-10-23", ORD("2026-10-21")), ("SPY_weekly_ret_obs", "2026-10-16", 739.5)])
    conn = _connect_to(path)()
    try:
        assert api_db._surprise_as_of(conn, "VIX_weekly_chg_z", "2026-10-23") == "2026-10-21"
        assert api_db._surprise_as_of(conn, "DGS10_weekly_chg_z", "2026-10-23") is None  # an older store
        assert api_db._surprise_as_of(conn, "SPY_weekly_ret_z", "2026-10-16") is None  # not an ordinal
        assert api_db._surprise_as_of(conn, "VIX_daily_chg_z", "2026-10-21") == "2026-10-21"
        assert api_db._surprise_as_of(conn, "UNRATE_weekly_chg_z", "2026-10-23") is None
    finally:
        conn.close()


def test_top_surprises_ranks_only_the_latest_sessions_move_with_its_own_raw(tmp_path, monkeypatch):
    path = tmp_path / "d.db"
    _derived(path, [
        # the newest VIX observation is 10-21, but its move was dropped: 10-19's is history
        ("VIX_daily_chg_z", "2026-10-19", 3.5), ("VIX_daily_chg", "2026-10-19", 4.0),
        ("VIX_daily_newest", "2026-10-21", ORD("2026-10-21")),
        # the 10Y's newest move is current
        ("DGS10_daily_chg_z", "2026-10-20", -1.2), ("DGS10_daily_chg", "2026-10-20", -0.05),
        ("DGS10_daily_newest", "2026-10-20", ORD("2026-10-20")),
        # an older store: no newest row, so the 2Y's move is never treated as current
        ("DGS2_daily_chg_z", "2026-10-20", 2.9), ("DGS2_daily_chg", "2026-10-20", 0.1),
        # a weekly row whose raw column has a newer date must print the raw at its own date
        ("VIX_weekly_chg_z", "2026-10-16", -2.5), ("VIX_weekly_chg", "2026-10-16", 1.0),
        ("VIX_weekly_chg", "2026-10-23", 9.0), ("VIX_weekly_chg_obs", "2026-10-16", ORD("2026-10-16")),
    ])
    monkeypatch.setattr(api_db, "_connect", _connect_to(path))
    rows = {r["metric"]: r for r in api_db.top_surprises(15)}
    assert set(rows) == {"DGS10_daily_chg_z", "VIX_weekly_chg_z"}
    assert rows["DGS10_daily_chg_z"]["as_of"] == "2026-10-20"
    vix = rows["VIX_weekly_chg_z"]
    assert vix["raw_value"] == 1.0 and vix["as_of"] == "2026-10-16"
    assert vix["interpretation"] == "VIX (volatility) rose (+1.0 pts on the week) — 2.5σ below its usual move"


# ── sentences ────────────────────────────────────────────────────────────────

def test_the_direction_word_follows_the_move():
    f = z_interpretation
    # agreeing signs: today's sentence, unchanged
    assert f("VIX_weekly_chg_z", "VIX", 2.6, 4.0) == "VIX surged sharply (+4.0 pts on the week) — 2.6σ move"
    assert f("SPY_weekly_ret_z", "SPY", -1.6, -0.02) == "SPY fell notably (-2.00% on the week) — 1.6σ move"
    # a rise smaller than the usual rise
    assert f("VIX_daily_chg_z", "VIX (daily)", -2.5, 1.0) == "VIX (daily) rose (+1.0 pts on the day) — 2.5σ below its usual move"
    # a fall smaller than the usual fall
    assert f("DGS10_weekly_chg_z", "10Y", 1.2, -0.03) == "10Y fell (-3 bps on the week) — 1.2σ above its usual move"
    assert f("SPY_weekly_ret_z", "SPY", 1.0, 0.0) == "SPY was unchanged (+0.00% on the week) — 1.0σ above its usual move"
    assert f("SPY_weekly_ret_z", "SPY", 1.0, -0.0) == "SPY was unchanged (+0.00% on the week) — 1.0σ above its usual move"
    assert f("DGS10_weekly_chg_z", "10Y", 0.0, -0.0004) == "10Y fell (-0 bps on the week) — at its usual move"
    # no raw move: no direction word
    assert f("VIX_weekly_chg_z", "VIX", 2.6, None) == "VIX: a 2.6σ weekly move above its usual move"
    assert f("VIX_daily_chg_z", "VIX (daily)", -1.0, float("nan")) == "VIX (daily): a 1.0σ one-day move below its usual move"
    # CPI is a level, unchanged
    assert f("CPI_yoy_z", "CPI YoY", 3.9, 3.46) == "CPI runs at 3.46% YoY — a 3.9σ high reading vs its recent range"


def test_the_unemployment_sentence_says_what_the_weekly_difference_measures():
    f = z_interpretation
    assert f("UNRATE_weekly_chg_z", "Unemployment rate", 2.0, 0.2) == (
        "Unemployment rate surged notably (+0.20pp from the previous monthly print) — 2.0σ move")
    # a week with no new print
    assert f("UNRATE_weekly_chg_z", "Unemployment rate", 0.3, 0.0) == (
        "Unemployment rate was unchanged (no change in the monthly print this week) — 0.3σ above its usual move")
    # site audit 2026-12-01 #11: a fall, as the Markets card showed it, names the monthly print, never a weekly reading
    assert f("UNRATE_weekly_chg_z", "Unemployment rate", -1.6, -0.1) == (
        "Unemployment rate fell notably (-0.10pp from the previous monthly print) — 1.6σ move")
    assert "week earlier" not in f("UNRATE_weekly_chg_z", "Unemployment rate", -1.6, -0.1)


def test_the_memo_prints_the_vix_raw_move_from_the_z_rows_date():
    from src import memo
    wide = pd.DataFrame(
        {"VIX_weekly_chg_z": [None, -2.5], "VIX_weekly_chg": [9.0, 1.0]},
        index=pd.DatetimeIndex(["2026-10-23", "2026-10-16"]),
    )
    rows = memo.build_surprise_ranking(wide)
    assert rows[0]["raw_value"] == 1.0
    assert rows[0]["interpretation"] == "VIX (volatility) rose (+1.0 pts on the week) — 2.5σ below its usual move"


# ── alerts ───────────────────────────────────────────────────────────────────

def _alerts_on(path, rows):
    _derived(path, rows)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [(r[2], r[0], r[3]) for r in alerts.build_market_alerts(conn)]
    finally:
        conn.close()


def test_a_weekly_vix_shock_is_dated_by_its_observation_and_needs_a_rise(tmp_path):
    base = [("VIX_weekly_chg_z", "2026-10-23", 3.2), ("VIX_weekly_chg_obs", "2026-10-23", ORD("2026-10-19"))]
    assert _alerts_on(tmp_path / "a.db", base + [("VIX_weekly_chg", "2026-10-23", 6.0)]) == [("VIX_shock", "2026-10-19", "risk")]
    assert _alerts_on(tmp_path / "b.db", base + [("VIX_weekly_chg", "2026-10-23", -0.01)]) == []
    assert _alerts_on(tmp_path / "c.db", base + [("VIX_weekly_chg", "2026-10-23", 0.0)]) == []
    assert _alerts_on(tmp_path / "d.db", base) == []  # no raw move
    # no observation row: never dated by the bucket
    assert _alerts_on(tmp_path / "e.db", [("VIX_weekly_chg_z", "2026-10-23", 3.2), ("VIX_weekly_chg", "2026-10-23", 6.0)]) == []


def test_a_daily_vix_jump_is_the_newest_sessions_rise_only(tmp_path):
    newest = ("VIX_daily_newest", "2026-10-21", ORD("2026-10-21"))
    rise = [("VIX_daily_chg_z", "2026-10-21", 2.4), ("VIX_daily_chg", "2026-10-21", 3.0)]
    assert _alerts_on(tmp_path / "a.db", rise + [newest]) == [("VIX_daily_jump", "2026-10-21", "watch")]
    assert _alerts_on(tmp_path / "b.db", rise) == []  # an older store: not known to be current
    assert _alerts_on(tmp_path / "c.db", rise + [("VIX_daily_newest", "2026-10-22", ORD("2026-10-22"))]) == []
    fall = [("VIX_daily_chg_z", "2026-10-21", 11.1), ("VIX_daily_chg", "2026-10-21", -0.01), newest]
    assert _alerts_on(tmp_path / "d.db", fall) == []


def _spy_alert(path, rows):
    _derived(path, rows)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [(r[0], r[2], r[3], r[4], r[5], r[7]) for r in alerts.build_market_alerts(conn) if r[2] == "SPY_drawdown"]
    finally:
        conn.close()


def test_spy_weekly_alert_names_its_span_never_a_5d_return(tmp_path):
    """SPY_weekly_ret is the W-FRI bucket's newest stored close over the previous week's:
    a partial week reads fewer sessions, a holiday week four. The alert says which closes,
    how many NYSE sessions, whether the week is complete, and is dated by its close."""
    prior = [("SPY_weekly_ret", "2026-10-30", 0.001), ("SPY_weekly_ret_obs", "2026-10-30", ORD("2026-10-30"))]
    # the bucket of Fri Nov 6 read Tue Nov 3: two sessions, week to date
    partial = _spy_alert(tmp_path / "a.db", prior + [("SPY_weekly_ret", "2026-11-06", -0.035),
                                                     ("SPY_weekly_ret_obs", "2026-11-06", ORD("2026-11-03"))])
    assert partial == [("2026-11-03", "SPY_drawdown", "watch", -0.035, -0.03,
                        "SPY return -3.50% over 2 NYSE sessions, from the Fri 2026-10-30 close to the "
                        "Tue 2026-11-03 close (partial week, later sessions not stored) — below -3% watch threshold.")]
    # Good Friday 2026-04-03: the week ends on Thursday, four sessions, complete
    holiday = _spy_alert(tmp_path / "b.db", [("SPY_weekly_ret_obs", "2026-03-27", ORD("2026-03-27")),
                                             ("SPY_weekly_ret", "2026-04-03", -0.08),
                                             ("SPY_weekly_ret_obs", "2026-04-03", ORD("2026-04-02"))])
    assert holiday == [("2026-04-02", "SPY_drawdown", "risk", -0.08, -0.07,
                        "SPY return -8.00% over 4 NYSE sessions, from the Fri 2026-03-27 close to the "
                        "Thu 2026-04-02 close (week complete) — below -7% risk threshold.")]
    # a full five-session week
    full = _spy_alert(tmp_path / "c.db", prior + [("SPY_weekly_ret", "2026-11-06", -0.04),
                                                  ("SPY_weekly_ret_obs", "2026-11-06", ORD("2026-11-06"))])
    assert full[0][0] == "2026-11-06"
    assert "over 5 NYSE sessions, from the Fri 2026-10-30 close to the Fri 2026-11-06 close (week complete)" in full[0][5]
    # a Thursday close of a normal week: Friday is still to come
    thursday = _spy_alert(tmp_path / "d.db", prior + [("SPY_weekly_ret", "2026-11-06", -0.04),
                                                      ("SPY_weekly_ret_obs", "2026-11-06", ORD("2026-11-05"))])
    assert "over 4 NYSE sessions, from the Fri 2026-10-30 close to the Thu 2026-11-05 close (partial week, later sessions not stored)" in thursday[0][5]
    # Thanksgiving 2026-11-26: Friday's half-day is a session, so a Wednesday close is a partial week
    thanks = _spy_alert(tmp_path / "e.db", [("SPY_weekly_ret_obs", "2026-11-20", ORD("2026-11-20")),
                                            ("SPY_weekly_ret", "2026-11-27", -0.04),
                                            ("SPY_weekly_ret_obs", "2026-11-27", ORD("2026-11-25"))])
    assert "over 3 NYSE sessions, from the Fri 2026-11-20 close to the Wed 2026-11-25 close (partial week, later sessions not stored)" in thanks[0][5]
    for got in (partial, holiday, full, thursday, thanks):
        assert "5d" not in got[0][5]


def test_spy_weekly_alert_states_no_count_outside_the_calendars_years(tmp_path):
    # 2028 is past api/calendar's holiday table: Good Friday 2028-04-14 would count as a session
    got = _spy_alert(tmp_path / "a.db", [("SPY_weekly_ret_obs", "2028-04-07", ORD("2028-04-07")),
                                         ("SPY_weekly_ret", "2028-04-14", -0.04),
                                         ("SPY_weekly_ret_obs", "2028-04-14", ORD("2028-04-13"))])
    assert got[0][0] == "2028-04-13"
    assert got[0][5] == ("SPY return -4.00% from the Fri 2028-04-07 close to the Thu 2028-04-13 close "
                         "(NYSE calendar not on file for 2028) — below -3% watch threshold.")


def test_spy_weekly_alert_thresholds_are_unchanged(tmp_path):
    obs = [("SPY_weekly_ret_obs", "2026-10-30", ORD("2026-10-30")), ("SPY_weekly_ret_obs", "2026-11-06", ORD("2026-11-06"))]
    level = lambda name, v: [a[2] for a in _spy_alert(tmp_path / name, obs + [("SPY_weekly_ret", "2026-11-06", v)])]  # noqa: E731
    assert level("a.db", -0.03) == []  # strictly below the line
    assert level("b.db", -0.0301) == ["watch"]
    assert level("c.db", -0.07) == ["watch"]
    assert level("d.db", -0.0701) == ["risk"]
    assert level("e.db", 0.05) == []


def test_spy_weekly_alert_needs_its_observation_date(tmp_path):
    # an older store: no provenance rows, so the only date is the W-FRI label, which runs ahead of
    # a week still under way: not raised, like credit_stress and USD_breakout (review of PR #75,
    # finding 3; it used to be dated 2026-11-06 with "its observation dates are not on file")
    assert _spy_alert(tmp_path / "a.db", [("SPY_weekly_ret", "2026-11-06", -0.05)]) == []
    assert _spy_alert(tmp_path / "c.db", [("SPY_weekly_ret", "2026-11-06", -0.08)]) == []
    # the close is known but no earlier week is: the span is stated without a session count
    first = _spy_alert(tmp_path / "b.db", [("SPY_weekly_ret", "2026-11-06", -0.05),
                                           ("SPY_weekly_ret_obs", "2026-11-06", ORD("2026-11-04"))])
    assert first[0][5] == ("SPY return -5.00% from the previous week's last stored close to the Wed 2026-11-04 "
                           "close (partial week, later sessions not stored) — below -3% watch threshold.")


def test_spy_weekly_alert_end_to_end_from_stored_closes(tmp_path):
    """The weekly rows surprise.build_market_metrics writes from invented daily closes give the
    alert its span: a fall on Mon-Tue of a week still under way is two sessions, not five."""
    from api import calendar as cal
    path = tmp_path / "e.db"
    conn = sqlite3.connect(path)
    conn.executescript(DERIVED + ";" + ALERTS + "; CREATE TABLE market_daily (symbol TEXT, date TEXT, close REAL);")
    days = [d for d in pd.bdate_range("2026-01-02", "2026-11-03") if cal.is_trading_day(d.date())]
    closes = [100.0 + (i % 5) * 0.1 for i in range(len(days))]
    closes[-1] = closes[-3] * 0.95  # Fri Oct 30 -> Tue Nov 3: -5%
    conn.executemany("INSERT INTO market_daily VALUES ('SPY', ?, ?)", [(d.strftime("%Y-%m-%d"), c) for d, c in zip(days, closes)])
    conn.commit()
    surprise.upsert_derived_metrics(conn, surprise.build_market_metrics(conn, ["SPY"]))
    conn.row_factory = sqlite3.Row
    try:
        got = [r for r in alerts.build_market_alerts(conn) if r[2] == "SPY_drawdown"]
    finally:
        conn.close()
    assert [(r[0], r[3]) for r in got] == [("2026-11-03", "watch")]
    assert got[0][4] == pytest.approx(-0.05)
    assert "over 2 NYSE sessions, from the Fri 2026-10-30 close to the Tue 2026-11-03 close (partial week, later sessions not stored)" in got[0][7]


def test_a_stored_jump_is_cleared_when_the_newest_move_is_ineligible(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    _derived(path, [("VIX_daily_chg_z", "2026-10-19", 3.5), ("VIX_daily_chg", "2026-10-19", 4.0),
                    ("VIX_daily_newest", "2026-10-21", ORD("2026-10-21"))])
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO alert_feed (date, alert_type, name, level, value, threshold, direction, message, created_at) "
                 "VALUES ('2026-10-19', 'market', 'VIX_daily_jump', 'risk', 3.5, 3.0, 'above', 'x', 'x')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(alerts, "DB_PATH", path)
    monkeypatch.setattr(alerts, "build_macro_alerts", lambda conn: [])
    alerts.run()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM alert_feed").fetchone()[0] == 0


# ── credit_stress and USD_breakout: dated by the close, never the W-FRI label ──
# Refresh Data #2499 (2026-11-23) and #2501 (2026-11-24) failed validation with
# "alert_feed: max date 2026-11-27 is in the future": the week of Monday 2026-11-23 is
# labelled by Friday 2026-11-27, and credit_stress took that label as its date.

MARKET = "CREATE TABLE market_daily (symbol TEXT NOT NULL, date TEXT NOT NULL, close REAL NOT NULL, UNIQUE(symbol, date))"


def _derived_with_closes(path, rows):
    """_derived, plus a stored close (an invented price) on every date a weekly return's
    provenance names, as the pipeline that wrote those rows would have."""
    _derived(path, rows)
    with sqlite3.connect(path) as conn:
        conn.execute(MARKET)
        sym_dates = {(n.split("_weekly_ret_")[0], date.fromordinal(int(v)).isoformat()) for n, _, v in rows
                     if n.endswith(("_weekly_ret_obs", "_weekly_ret_from"))}
        conn.executemany("INSERT INTO market_daily VALUES (?, ?, 100.0)", sorted(sym_dates))
    conn.close()


def _market_alert(path, rows, name):
    _derived_with_closes(path, rows)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [(r[0], r[3], r[4], r[5], r[7]) for r in alerts.build_market_alerts(conn) if r[2] == name]
    finally:
        conn.close()


def _week(sym, label, ret, obs, frm=None):
    """A weekly return row, its close (`_obs`) and, when given, the close it started from (`_from`)."""
    rows = [(f"{sym}_weekly_ret", label, ret), (f"{sym}_weekly_ret_obs", label, ORD(obs))]
    return rows + ([(f"{sym}_weekly_ret_from", label, ORD(frm))] if frm else [])


PRIOR_WEEK = _week("SPY", "2026-11-20", -0.0856, "2026-11-20") + _week("HYG", "2026-11-20", -0.0079, "2026-11-20")


def test_credit_stress_in_a_week_under_way_is_dated_by_its_close_not_the_coming_friday(tmp_path):
    # the #2501 numbers: Monday's SPY +4.71%, HYG +0.25%, spread -4.46%
    rows = PRIOR_WEEK + _week("SPY", "2026-11-27", 0.04708540117380822, "2026-11-23", "2026-11-20") \
        + _week("HYG", "2026-11-27", 0.002489123640167623, "2026-11-23", "2026-11-20")
    got = _market_alert(tmp_path / "a.db", rows, "credit_stress")
    assert len(got) == 1
    when, level, value, threshold, message = got[0]
    assert (when, level, threshold) == ("2026-11-23", "watch", -0.03)
    assert value == pytest.approx(-0.0446, abs=1e-4)
    assert message == ("HYG underperformed SPY by -4.46% over 1 NYSE session, from the Fri 2026-11-20 close to the "
                       "Mon 2026-11-23 close (partial week, later sessions not stored) — credit stress watch.")


def test_credit_stress_threshold_is_unchanged(tmp_path):
    def level(name, spy, hyg):
        rows = PRIOR_WEEK + _week("SPY", "2026-11-27", spy, "2026-11-23", "2026-11-20") \
            + _week("HYG", "2026-11-27", hyg, "2026-11-23", "2026-11-20")
        return [a[1] for a in _market_alert(tmp_path / name, rows, "credit_stress")]
    assert level("a.db", 0.03, 0.0) == []        # -3.00%: strictly below the line only
    assert level("b.db", 0.0301, 0.0) == ["watch"]
    assert level("c.db", 0.0, 0.05) == []        # HYG ahead of SPY


def test_credit_stress_needs_both_returns_over_the_same_closes(tmp_path):
    spy = _week("SPY", "2026-11-27", 0.05, "2026-11-23", "2026-11-20")
    # HYG's newest week is an older bucket
    assert _market_alert(tmp_path / "a.db", PRIOR_WEEK + spy, "credit_stress") == []
    # same bucket, different newest close
    assert _market_alert(tmp_path / "b.db", PRIOR_WEEK + spy + _week("HYG", "2026-11-27", 0.0, "2026-11-24", "2026-11-20"),
                         "credit_stress") == []
    # same bucket and close, different starting close
    assert _market_alert(tmp_path / "c.db", PRIOR_WEEK + spy + _week("HYG", "2026-11-27", 0.0, "2026-11-23", "2026-11-19"),
                         "credit_stress") == []
    # no observation rows (an older store): the only date would be the label, so no alert
    bare = [("SPY_weekly_ret", "2026-11-27", 0.05), ("HYG_weekly_ret", "2026-11-27", 0.0)]
    assert _market_alert(tmp_path / "d.db", bare, "credit_stress") == []


# Review of PR #75, P2: with a week of HYG bars removed, a recompute left that week's provenance
# rows in derived_metrics, the start was inferred from them, and a -5.25% credit_stress said
# both returns started at the Fri 2026-11-20 close although HYG's started at 2026-11-13's.
# Invented prices on the NYSE sessions to Mon 2026-11-23, through the pipeline's own code.

def _closes(spy_monday, hyg):
    """(symbol, date, close) rows: SPY 100 and HYG 50 on every NYSE session from 2026-04-01,
    SPY `spy_monday` on Mon 2026-11-23, HYG's own closes from 2026-11-16 (`hyg`: date -> close)."""
    from api import calendar as cal
    rows, d = [], date(2026, 4, 1)
    while d <= date(2026, 11, 23):
        if cal.is_trading_day(d):
            iso = d.isoformat()
            rows.append(("SPY", iso, spy_monday if iso == "2026-11-23" else 100.0))
            if iso < "2026-11-16":
                rows.append(("HYG", iso, 50.0))
        d = date.fromordinal(d.toordinal() + 1)
    return rows + [("HYG", iso, c) for iso, c in hyg.items()]


def _refresh(conn):
    """One full refresh's market metrics: computed and upserted as the pipeline does."""
    surprise.upsert_derived_metrics(conn, surprise.build_market_metrics(conn, ["SPY", "HYG"]))


def _market_store(path, closes):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DERIVED + ";" + ALERTS + ";" + MARKET)
    conn.executemany("INSERT INTO market_daily VALUES (?, ?, ?)", closes)
    conn.commit()
    return conn


def _credit(conn):
    return [(r[0], round(r[4], 4), r[7]) for r in alerts.build_market_alerts(conn) if r[2] == "credit_stress"]


HYG_WEEK = {"2026-11-16": 48.0, "2026-11-17": 48.0, "2026-11-18": 48.0, "2026-11-19": 48.0, "2026-11-20": 48.0}


def test_each_weekly_return_stores_the_close_it_started_from(tmp_path):
    conn = _market_store(tmp_path / "a.db", _closes(105.0, {**HYG_WEEK, "2026-11-23": 48.0}))
    try:
        _refresh(conn)
        at = lambda name: date_from_ordinal(alerts._derived_at(conn, name, "2026-11-27"))  # noqa: E731
        assert [at("SPY_weekly_ret_from"), at("SPY_weekly_ret_obs")] == [date(2026, 11, 20), date(2026, 11, 23)]
        assert [at("HYG_weekly_ret_from"), at("HYG_weekly_ret_obs")] == [date(2026, 11, 20), date(2026, 11, 23)]
        # the real comparison still raises: SPY +5%, HYG flat over the same two closes
        assert _credit(conn) == [("2026-11-23", -0.05,
                                  "HYG underperformed SPY by -5.00% over 1 NYSE session, from the Fri 2026-11-20 close "
                                  "to the Mon 2026-11-23 close (partial week, later sessions not stored) — "
                                  "credit stress watch.")]
    finally:
        conn.close()


def test_credit_stress_is_not_raised_when_a_removed_week_left_its_provenance_behind(tmp_path):
    # first refresh: every bar; SPY +5%, HYG +5.21% from Friday's 48: no alert
    conn = _market_store(tmp_path / "a.db", _closes(105.0, {**HYG_WEEK, "2026-11-23": 50.5}))
    try:
        _refresh(conn)
        assert _credit(conn) == []
        # HYG's bars for the week of 2026-11-20 disappear; the recompute leaves that week's rows
        conn.execute("DELETE FROM market_daily WHERE symbol = 'HYG' AND date BETWEEN '2026-11-16' AND '2026-11-20'")
        _refresh(conn)
        assert alerts._derived_at(conn, "HYG_weekly_ret_obs", "2026-11-20") is not None  # the stale row is there
        # HYG +1% from 2026-11-13 against SPY +5% from 2026-11-20: different spans, no comparison
        assert _credit(conn) == []
        assert date_from_ordinal(alerts._derived_at(conn, "HYG_weekly_ret_from", "2026-11-27")) == date(2026, 11, 13)
    finally:
        conn.close()


def test_credit_stress_is_not_raised_on_a_close_no_longer_stored(tmp_path):
    # first refresh raises it (SPY +5%, HYG flat from Friday); then HYG's Monday bar is removed,
    # so HYG's newest bucket rows are an earlier run's, over a close that is gone
    conn = _market_store(tmp_path / "a.db", _closes(105.0, {**HYG_WEEK, "2026-11-23": 48.0}))
    try:
        _refresh(conn)
        assert len(_credit(conn)) == 1
        conn.execute("DELETE FROM market_daily WHERE symbol = 'HYG' AND date = '2026-11-23'")
        _refresh(conn)
        assert _credit(conn) == []
    finally:
        conn.close()


def test_credit_stress_never_matches_two_missing_starting_closes(tmp_path):
    # both returns end at the same close but neither has a stored start (and no earlier row):
    # two unknowns are not a match
    rows = _week("SPY", "2026-11-27", 0.05, "2026-11-23") + _week("HYG", "2026-11-27", 0.0, "2026-11-23")
    assert _market_alert(tmp_path / "a.db", rows, "credit_stress") == []


def test_usd_breakout_is_dated_by_its_close_not_the_coming_friday(tmp_path):
    rows = _week("UUP", "2026-11-20", 0.004, "2026-11-20") + _week("UUP", "2026-11-27", 0.02, "2026-11-24") \
        + [("UUP_weekly_ret_z", "2026-11-27", 2.4)]
    got = _market_alert(tmp_path / "a.db", rows, "USD_breakout")
    assert got == [("2026-11-24", "watch", 2.4, 2.0,
                    "UUP weekly return z-score=2.40 over 2 NYSE sessions, from the Fri 2026-11-20 close to the "
                    "Tue 2026-11-24 close (partial week, later sessions not stored) — USD breakout watch.")]
    # thresholds unchanged
    at_line = _week("UUP", "2026-11-27", 0.02, "2026-11-24") + [("UUP_weekly_ret_z", "2026-11-27", 2.0)]
    assert _market_alert(tmp_path / "b.db", at_line, "USD_breakout") == []
    # no observation row: never dated by the bucket
    assert _market_alert(tmp_path / "c.db", [("UUP_weekly_ret_z", "2026-11-27", 2.4)], "USD_breakout") == []


def test_no_market_alert_is_dated_after_the_close_it_read(tmp_path):
    """Every market alert a Monday-of-the-week store can raise is dated on or before Monday,
    so validate_db's future-date check cannot fail on a W-FRI label again."""
    week = lambda sym, ret: _week(sym, "2026-11-27", ret, "2026-11-23", "2026-11-20")  # noqa: E731
    rows = (PRIOR_WEEK + _week("UUP", "2026-11-20", 0.004, "2026-11-20")
            + week("SPY", -0.08) + week("HYG", -0.12) + week("UUP", 0.03)
            + [("UUP_weekly_ret_z", "2026-11-27", 2.5),
               ("VIX_weekly_chg_z", "2026-11-27", 3.5), ("VIX_weekly_chg", "2026-11-27", 8.0),
               ("VIX_weekly_chg_obs", "2026-11-27", ORD("2026-11-23"))])
    _derived_with_closes(tmp_path / "a.db", rows)
    conn = sqlite3.connect(tmp_path / "a.db")
    conn.row_factory = sqlite3.Row
    try:
        got = {r[2]: r[0] for r in alerts.build_market_alerts(conn)}
    finally:
        conn.close()
    assert got == {"SPY_drawdown": "2026-11-23", "credit_stress": "2026-11-23",
                   "VIX_shock": "2026-11-23", "USD_breakout": "2026-11-23"}


def test_spy_drawdown_without_its_observation_row_is_not_dated_by_the_coming_friday(tmp_path):
    """Review of PR #75, finding 3: a qualifying SPY drop in the week of Monday 2026-11-23 whose
    SPY_weekly_ret_obs row is missing fell back to the week's label, Friday 2026-11-27, the date
    validate_db failed as "in the future" in Refresh Data #2499/#2501. It is not raised, and
    nothing else in the store is dated after Monday."""
    rows = (PRIOR_WEEK + _week("UUP", "2026-11-20", 0.004, "2026-11-20")
            + [("SPY_weekly_ret", "2026-11-27", -0.08)]  # SPY's return, without its _obs / _from rows
            + _week("UUP", "2026-11-27", 0.03, "2026-11-23", "2026-11-20")
            + [("UUP_weekly_ret_z", "2026-11-27", 2.5),
               ("VIX_weekly_chg_z", "2026-11-27", 3.5), ("VIX_weekly_chg", "2026-11-27", 8.0),
               ("VIX_weekly_chg_obs", "2026-11-27", ORD("2026-11-23"))])
    _derived_with_closes(tmp_path / "a.db", rows)
    conn = sqlite3.connect(tmp_path / "a.db")
    conn.row_factory = sqlite3.Row
    try:
        got = [(r[2], r[0]) for r in alerts.build_market_alerts(conn)]
    finally:
        conn.close()
    assert "SPY_drawdown" not in {name for name, _ in got}
    assert all(when <= "2026-11-23" for _, when in got), got
    assert sorted(got) == [("USD_breakout", "2026-11-23"), ("VIX_shock", "2026-11-23")]

"""api/db.py — read-only data access for the local Macro Radar API.

Mirrors the read-only URI pattern used by the chat agent
(src/analytics/chat.py:_ro_conn) but is fully self-contained: no src.config
import (avoids the FRED_API_KEY requirement) and no anthropic import.

Connections (2026-09-06): one read-only connection per worker thread, reused
across requests and reopened only when the file underneath changes (the
bootstrap swap, `make sync-data`), so the service still tolerates the DB
being replaced and concurrent WAL writes — without the open/close churn that
deadlocked the worker pool under a burst of concurrent requests (independent
technical review, P0-1: 39 threads parked in SQLite's unix-VFS mutex). Call
sites keep their `with closing(_connect())` shape; `close()` on the reused
connection is a no-op and the real close happens on swap or thread exit.
Thread exit (verifier V-51): each thread's connection lives in a
`_ThreadConnection`, a context manager its thread's locals hold, which closes
it when the thread ends. Before it, an exited thread's connection was left for
the garbage collector, closed by whichever thread next ran a collection; inside
a SQLite call on the same in-memory copy, that close waited for good.

Generations (fix/prelaunch-1): when the API's worker has published one, reads
go to its in-memory copy of the file instead (src/analytics/dbpath.py), the
same copy every derived result was computed from, so a swapped file never
shows through here before the results built from it are ready.
"""

from __future__ import annotations

import os
import logging
import sqlite3
import threading
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.analytics import dbpath

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "macro_radar.db"


log = logging.getLogger("mrr.db")


class DBUnavailable(RuntimeError):
    """Raised when the SQLite file is missing or cannot be opened read-only."""


class NotStored(LookupError):
    """A database that predates a stored input (allocation's asset price
    histories, fix/prelaunch-1): answered in plain words, never downloaded."""


def db_present() -> bool:
    return DB_PATH.exists()


class _ReusedConnection(sqlite3.Connection):
    """A thread-owned connection whose public close() is a no-op."""

    def close(self) -> None:  # noqa: D401 — deliberate no-op, see module docstring
        return None

    def really_close(self) -> None:
        super().close()


class _ThreadConnection:
    """One thread's connection and what it reads (a generation's uri, or the
    file's key and path). Its thread's locals are its only owner, so when the
    thread exits it goes with them and its exit closes the connection, in that
    thread and outside any SQLite call (verifier V-51)."""

    __slots__ = ("conn", "gen", "key", "path")

    def __init__(self) -> None:
        self.conn: _ReusedConnection | None = None
        self.gen: str | None = None
        self.key: tuple | None = None
        self.path: str | None = None

    def close(self) -> None:
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.really_close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> "_ThreadConnection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.__exit__(None, None, None)


_local = threading.local()


def _slot() -> _ThreadConnection:
    slot = getattr(_local, "slot", None)
    if slot is None:
        slot = _local.slot = _ThreadConnection()
    return slot


def _file_key(path: Path) -> tuple[int, int, int]:
    st = os.stat(path)
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _drop_local() -> None:
    _slot().close()


def _connect() -> sqlite3.Connection:
    slot = _slot()
    gen = dbpath.generation_for(DB_PATH)
    if gen is not None:
        conn = slot.conn
        if conn is not None and slot.gen == gen.uri:
            return conn
        _drop_local()
        conn = dbpath.open_generation(gen, factory=_ReusedConnection)
        if conn is None:
            # gen's copy was released (a request pinned to it outlived two
            # publishes): read the generation being served now instead.
            served = dbpath.served_for(DB_PATH)
            if served is not None and served is not gen:
                gen, conn = served, dbpath.open_generation(served, factory=_ReusedConnection)
        if conn is not None:
            conn.row_factory = sqlite3.Row
            slot.conn, slot.gen, slot.key, slot.path = conn, gen.uri, None, None  # the uri is unique per worker and generation
            return conn
    if not DB_PATH.exists():
        log.warning("database not found at %s", DB_PATH)
        raise DBUnavailable("The database is not available on this server.")
    key = _file_key(DB_PATH)
    conn = slot.conn
    if conn is not None and slot.gen is None and slot.key == key and slot.path == str(DB_PATH):
        return conn
    _drop_local()
    slot.gen = None
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, factory=_ReusedConnection)
    except sqlite3.Error as exc:
        log.warning("database at %s cannot be opened read-only: %s", DB_PATH, exc)
        raise DBUnavailable("The database could not be opened on this server.") from exc
    conn.row_factory = sqlite3.Row
    slot.conn, slot.key, slot.path = conn, key, str(DB_PATH)
    return conn


def reset_connections_for_tests() -> None:
    _drop_local()
    slot = _slot()
    slot.key = None
    slot.gen = None


def latest_regime() -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT date, label, confidence, growth_trend, inflation_trend, "
            "prob_goldilocks, prob_overheating, prob_stagflation, prob_recession "
            "FROM regimes ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def latest_signals() -> dict | None:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT date, signal_name, value, triggered FROM signals "
            "WHERE date = (SELECT MAX(date) FROM signals) ORDER BY signal_name"
        ).fetchall()
    if not rows:
        return None
    return {
        "date": rows[0]["date"],
        "signals": [
            {
                "signal_name": r["signal_name"],
                "value": r["value"],
                "triggered": bool(r["triggered"]),
            }
            for r in rows
        ],
    }


def list_series() -> list[str]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT DISTINCT series_id FROM raw_series ORDER BY series_id"
        ).fetchall()
    return [r["series_id"] for r in rows]


# A stored value that is not a finite number (text in a row, or ±Infinity, which
# SQLite keeps as a real) is skipped by the two Atlas series routes, so each
# series answers its newest finite row under that row's own date: text once made
# the response's float field raise and the whole list answer 500, and an infinity
# answered 200 with value null against the float schema (outside review,
# 2026-12-07). Every row a refresh writes is finite, so on a sound file this
# changes nothing. The bound is the largest double. Only those routes filter
# (``finite_only=True``): /api/freshness, the Regime Lab blocks and the Desk
# pipeline inventory read each series' newest stored date whatever its value,
# because they report when a series was last written, not what it says (second
# outside review of the fix, 2026-12-07).
_NUMERIC = "typeof(value) IN ('real', 'integer') AND abs(value) <= 1.7976931348623157e308"


def latest_series_all(*, finite_only: bool = False) -> list[dict]:
    keep = f"WHERE {_NUMERIC} " if finite_only else ""
    keep_r = f"WHERE {_NUMERIC.replace('value', 'r.value')} " if finite_only else ""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT r.series_id, r.date, r.value FROM raw_series r "
            f"JOIN (SELECT series_id, MAX(date) AS md FROM raw_series {keep}GROUP BY series_id) m "
            "  ON r.series_id = m.series_id AND r.date = m.md "
            f"{keep_r}"
            "ORDER BY r.series_id"
        ).fetchall()
    return [dict(r) for r in rows]


def latest_series_one(series_id: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT series_id, date, value FROM raw_series "
            f"WHERE series_id = ? AND {_NUMERIC} ORDER BY date DESC LIMIT 1",
            (series_id,),
        ).fetchone()
    return dict(row) if row else None


# ── React-migration endpoints (/api/*) ────────────────────────────────────────
# Queries mirror the Streamlit dashboard loaders (dashboard/app.py:query_df,
# dashboard/components/db_helpers.py, events_tab.load_news) so the React client
# sees the same rows the current UI renders.

_REGIME_COLS = (
    "date, label, confidence, growth_trend, inflation_trend, "
    "prob_goldilocks, prob_overheating, prob_stagflation, prob_recession"
)

# Symbol universes copied from dashboard/components/db_helpers.py.
WATCHLIST_SYMBOLS = ["SPY", "QQQ", "IWM", "TLT", "HYG", "LQD", "UUP", "GLD", "USO"]
INTRADAY_SYMBOLS = ["SPY", "QQQ"]

# Signal trigger definitions — threshold + direction per signal_name, matching
# src/config.py:36–41 and the comparisons in src/signals.py. Kept as a constant
# because api/ deliberately never imports src.config (it must run without
# FRED_API_KEY); tests/test_api.py::test_signal_defs_match_src_config AST-parses
# src/config.py so any drift fails the suite instead of silently lying.
SIGNAL_DEFS: dict[str, dict] = {
    "yield_curve_inversion": {"threshold": 0.0, "direction": "below"},
    "unemployment_spike": {"threshold": 0.3, "direction": "above"},
    "cpi_hot": {"threshold": 4.0, "direction": "above"},
    "cpi_cold": {"threshold": 1.0, "direction": "below"},
    "vix_spike": {"threshold": 30.0, "direction": "above"},
}

# FRED credit series (src/config.py:CREDIT_SERIES) + the 10Y yield. Values in
# raw_series are stored as percent; ×100 for bps.
CREDIT_OAS_SERIES = [
    ("BAMLC0A0CM", "IG"),
    ("BAMLH0A0HYM2", "HY"),
    ("BAMLH0A1HYBB", "BB"),
    ("BAMLH0A2HYB", "B"),
    ("BAMLH0A3HYC", "CCC"),
    ("DGS10", "UST10Y"),
]

_HORIZON_ORDER = {"1M": 0, "3M": 1, "6M": 2, "12M": 3}

# What's Priced metric registry — (group, derived_metrics base name, label,
# unit), mirroring dashboard/components/whats_priced.py::METRIC_GROUPS.
PRICED_METRICS = [
    ("Policy rate proxies", "FEDFUNDS", "Fed Funds", "%"),
    ("Policy rate proxies", "SOFR", "SOFR", "%"),
    ("Inflation breakevens", "T5YIE", "5Y breakeven", "%"),
    ("Inflation breakevens", "T10YIE", "10Y breakeven", "%"),
    ("Real yields (TIPS)", "DFII5", "5Y real yield", "%"),
    ("Real yields (TIPS)", "DFII10", "10Y real yield", "%"),
]

# Surprise z-score registry — (z metric, raw metric, label), mirroring
# dashboard/components/db_helpers.py::_Z_LABELS / _Z_TO_RAW.
SURPRISE_Z_METRICS = [
    ("SPY_weekly_ret_z", "SPY_weekly_ret", "SPY weekly return"),
    ("QQQ_weekly_ret_z", "QQQ_weekly_ret", "QQQ weekly return"),
    ("IWM_weekly_ret_z", "IWM_weekly_ret", "IWM weekly return"),
    ("TLT_weekly_ret_z", "TLT_weekly_ret", "TLT (20Y Treasury)"),
    ("HYG_weekly_ret_z", "HYG_weekly_ret", "HYG (HY Credit)"),
    ("LQD_weekly_ret_z", "LQD_weekly_ret", "LQD (IG Credit)"),
    ("GLD_weekly_ret_z", "GLD_weekly_ret", "GLD (Gold)"),
    ("UUP_weekly_ret_z", "UUP_weekly_ret", "UUP (USD)"),
    ("USO_weekly_ret_z", "USO_weekly_ret", "USO (Oil)"),
    ("DGS10_weekly_chg_z", "DGS10_weekly_chg", "10Y Treasury yield"),
    ("DGS2_weekly_chg_z", "DGS2_weekly_chg", "2Y Treasury yield"),
    ("SPREAD_weekly_chg_z", "SPREAD_weekly_chg", "10Y–2Y Yield Spread"),
    ("UNRATE_weekly_chg_z", "UNRATE_weekly_chg", "Unemployment rate"),
    ("CPI_yoy_z", "CPI_yoy", "CPI YoY"),
    ("VIX_weekly_chg_z", "VIX_weekly_chg", "VIX (volatility)"),
    # one-session moves from the daily stores (src/analytics/surprise.build_daily_metrics)
    ("VIX_daily_chg_z", "VIX_daily_chg", "VIX (daily)"),
    ("DGS10_daily_chg_z", "DGS10_daily_chg", "10Y Treasury yield (daily)"),
    ("DGS2_daily_chg_z", "DGS2_daily_chg", "2Y Treasury yield (daily)"),
]

def _surprise_cadence(z_name: str) -> str:
    """daily: one session; weekly: a W-FRI week; monthly: the latest monthly
    print, carried forward into each week (src.utils.format.MONTHLY_Z_METRICS)."""
    from src.utils.format import MONTHLY_Z_METRICS

    if "_daily_" in z_name:
        return "daily"
    return "monthly" if z_name in MONTHLY_Z_METRICS else "weekly"


def _metric_at(conn: sqlite3.Connection, name: str, date: str) -> float | None:
    """One derived_metrics value at one date, None when absent."""
    row = conn.execute("SELECT value FROM derived_metrics WHERE name = ? AND date = ?", (name, date)).fetchone()
    return row["value"] if row else None


def _surprise_as_of(conn: sqlite3.Connection, z_name: str, date: str) -> str | None:
    """The observation a surprise row was computed from, as the computation
    wrote it (src/analytics/surprise: `<raw metric>_obs` beside a weekly row; a
    daily row is dated by its own session). Never re-derived from the daily
    stores. None for a monthly print and for a store that predates the rows."""
    from src.analytics.surprise_dates import date_from_ordinal

    cadence = _surprise_cadence(z_name)
    if cadence == "daily":
        return date
    if cadence == "monthly":
        return None
    obs = date_from_ordinal(_metric_at(conn, f"{z_name.removesuffix('_z')}_obs", date))
    return obs.isoformat() if obs else None


def _cpi_is_current(conn: sqlite3.Connection, date: str) -> bool:
    """The CPI YoY row is the newest print's unless `CPI_yoy_newest` (the week
    carrying the newest print, written by the same run) is dated later: then the
    newest print has no year-earlier month and the row is an older print's. A
    store without the marker predates the same-month rule and is served as before."""
    newest = _latest_metric(conn, "CPI_yoy_newest")
    return not newest or newest["date"] <= date


def _daily_is_current(conn: sqlite3.Connection, z_name: str, date: str) -> bool:
    """A daily move is the latest session's only when it is dated by the newest
    observation its series had (`<SERIES>_daily_newest`, written by the same
    run); without that row (an older store) it is never treated as current."""
    newest = _latest_metric(conn, f"{z_name.split('_', 1)[0]}_daily_newest")
    return bool(newest) and newest["date"] == date


def _latest_metric(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Most recent row for one derived_metrics name (value is NOT NULL by
    schema, so this matches the dashboard's per-column dropna().iloc[0])."""
    return conn.execute(
        "SELECT date, value FROM derived_metrics WHERE name = ? "
        "ORDER BY date DESC LIMIT 1",
        (name,),
    ).fetchone()


def priced_metrics() -> list[dict]:
    """What's Priced — policy proxies, breakevens, real yields written to
    derived_metrics by src/analytics/priced.py, each from its own most-recent
    date (per-name latest, mirroring db_helpers.get_derived_latest).

    `date` is the run that wrote the level (priced.py keys it to the run
    date). fix/freshness 4: `observation_month` ("YYYY-MM") is the month of
    the observation itself: the month-over-month row is dated by it
    (priced.py writes it at the series' own latest month), else the series'
    source watermark."""
    out: list[dict] = []
    with closing(_connect()) as conn:
        marks = (
            {r["source"]: r["last_obs"] for r in conn.execute("SELECT source, last_obs FROM source_watermarks WHERE source LIKE 'fred:%'")}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_watermarks'").fetchone()
            else {}
        )
        for group, base, label, unit in PRICED_METRICS:
            val = _latest_metric(conn, f"{base}_latest")
            if not val:
                continue
            chg = _latest_metric(conn, f"{base}_mom_chg")
            observed = (chg["date"] if chg else None) or marks.get(f"fred:{base}")
            out.append(
                {
                    "group": group,
                    "metric": base,
                    "label": label,
                    "unit": unit,
                    "date": val["date"],
                    "value": val["value"],
                    "mom_chg": chg["value"] if chg else None,
                    "observation_month": str(observed)[:7] if observed else None,
                }
            )
    return out


def top_surprises(top_n: int) -> list[dict]:
    """Top-|z| weekly and one-day surprises from derived_metrics, mirroring
    db_helpers.build_surprises_df (each z from its own most-recent date, its raw
    move at the same date; a daily row only when it is the latest session's).
    Phrasing comes from src.utils.format.z_interpretation — a standalone
    module (no src.config import), so the API, dashboard, and memo all speak
    the same sentence."""
    from src.utils.format import z_interpretation

    rows: list[dict] = []
    with closing(_connect()) as conn:
        for z_name, raw_name, label in SURPRISE_Z_METRICS:
            z = _latest_metric(conn, z_name)
            if not z:
                continue
            if "_daily_" in z_name and not _daily_is_current(conn, z_name, z["date"]):
                continue  # an older session's move, not the latest session's the panel promises
            if z_name == "CPI_yoy_z" and not _cpi_is_current(conn, z["date"]):
                continue  # an older print's YoY: the newest print has no year-earlier month
            # the raw move at the z row's own date, so the sentence never pairs two dates
            raw_val = _metric_at(conn, raw_name, z["date"])
            rows.append(
                {
                    "metric": z_name,
                    "label": label,
                    "date": z["date"],
                    "cadence": _surprise_cadence(z_name),
                    "as_of": _surprise_as_of(conn, z_name, z["date"]),
                    "z_score": z["value"],
                    "raw_value": raw_val,
                    "interpretation": z_interpretation(z_name, label, z["value"], raw_val),
                }
            )
    rows.sort(key=lambda r: abs(r["z_score"]), reverse=True)
    return rows[:top_n]


def _distance_pct(value: float, threshold: float, direction: str) -> float:
    """Threshold-proximity fill %, the exact shared_styles.py gauge formula
    (both zero-value branches included). 100 means at or past the trigger."""
    if direction == "above":
        fill = (value / threshold * 100.0) if threshold != 0 else (100.0 if value > 0 else 0.0)
    else:
        if value <= threshold:
            fill = 100.0
        elif value != 0:
            fill = threshold / value * 100.0
        else:
            fill = 0.0
    return max(0.0, min(100.0, fill))


def _signal_status(triggered: bool, distance_pct: float) -> str:
    """Closed vocabulary: Clear / Watch / Triggered. The stored `triggered`
    flag owns Triggered (one number, one truth — the old client-side ≥75%
    rule could label an untriggered signal Triggered); distance owns the rest."""
    if triggered:
        return "Triggered"
    return "Watch" if distance_pct >= 50.0 else "Clear"


def latest_signals_full() -> dict | None:
    """Latest row PER SIGNAL for /api/signals/latest — the carry-forward rule:
    a monthly signal keeps reporting its most recent print (with its true
    as-of date) between releases instead of dropping out at the max common
    date. A signal with any history never comes back empty. Threshold,
    direction, distance-to-trigger, and status are computed here so clients
    never mirror config."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT s.signal_name, s.date, s.value, s.triggered FROM signals s "
            "JOIN (SELECT signal_name, MAX(date) AS md FROM signals GROUP BY signal_name) m "
            "  ON s.signal_name = m.signal_name AND s.date = m.md "
            "ORDER BY s.signal_name"
        ).fetchall()
    if not rows:
        return None
    signals: list[dict] = []
    for r in rows:
        d = SIGNAL_DEFS.get(r["signal_name"])
        triggered = bool(r["triggered"])
        distance = (
            _distance_pct(r["value"], d["threshold"], d["direction"]) if d else None
        )
        signals.append(
            {
                "signal_name": r["signal_name"],
                "date": r["date"],
                "value": r["value"],
                "triggered": triggered,
                "threshold": d["threshold"] if d else None,
                "direction": d["direction"] if d else None,
                "distance_pct": distance,
                "status": (
                    _signal_status(triggered, distance)
                    if distance is not None
                    else ("Triggered" if triggered else None)
                ),
            }
        )
    return {"date": max(r["date"] for r in rows), "signals": signals}


def regime_history(start: str | None, end: str | None, limit: int | None) -> list[dict]:
    sql = f"SELECT {_REGIME_COLS} FROM regimes"
    clauses, params = [], []
    if start:
        clauses.append("date >= ?")
        params.append(start)
    if end:
        clauses.append("date <= ?")
        params.append(end)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY date"
    if limit:
        # keep the most recent `limit` rows while returning ascending order
        sql = f"SELECT * FROM ({sql.replace('ORDER BY date', 'ORDER BY date DESC')} LIMIT ?) ORDER BY date"
        params.append(limit)
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def alert_feed(level: str | None, alert_type: str | None, limit: int) -> list[dict]:
    sql = (
        "SELECT id, date, alert_type, name, level, value, threshold, direction, "
        "message, created_at FROM alert_feed"
    )
    clauses, params = [], []
    if level:
        clauses.append("level = ?")
        params.append(level)
    if alert_type:
        clauses.append("alert_type = ?")
        params.append(alert_type)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(limit)
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def news_feed(
    hours: int,
    category: str | None,
    min_significance: float | None,
    limit: int,
    ticker: str | None = None,
) -> list[dict]:
    # published_at mixes formats in the DB ("2026-08-06T08:17:15+00:00" vs
    # "2026-07-30 02:08:34") while datetime('now', ...) yields the space form —
    # lexicographic 'T' > ' ' let same-day rows leak past the window boundary
    # (a "30h ago" row inside a 24H filter, found live; same family as the
    # intraday `since` fix). Normalize to "YYYY-MM-DD HH:MM:SS" for comparison.
    sql = (
        "SELECT id, headline, summary, url, source, category, published_at, fetched_at, "
        "market_impact, deal_size, sector_relevance, time_sensitivity, regime_relevance, "
        "overall_significance, regime_interpretation, perplexity_research, ticker "
        "FROM news_feed "
        "WHERE replace(substr(published_at, 1, 19), 'T', ' ') >= datetime('now', ?)"
    )
    params: list = [f"-{hours} hours"]
    if category:
        sql += " AND category = ?"
        params.append(category)
    if min_significance is not None:
        sql += " AND overall_significance >= ?"
        params.append(min_significance)
    if ticker:
        sql += " AND upper(ticker) = ?"
        params.append(ticker.strip().upper())
    sql += " ORDER BY overall_significance DESC, published_at DESC LIMIT ?"
    params.append(limit)
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


_NEWS_COLS = (
    "id, headline, summary, url, source, category, published_at, fetched_at, "
    "market_impact, deal_size, sector_relevance, time_sensitivity, regime_relevance, "
    "overall_significance, regime_interpretation, perplexity_research, ticker"
)


def news_latest(category: str | None, limit: int) -> list[dict]:
    """Latest-available fallback (mirrors events_tab.load_latest_news): when the
    recency-windowed feed is empty, the client shows the most recent stored
    headlines with their dates instead of a zero screen."""
    sql = f"SELECT {_NEWS_COLS} FROM news_feed"
    params: list = []
    if category:
        sql += " WHERE category = ?"
        params.append(category)
    sql += " ORDER BY published_at DESC LIMIT ?"
    params.append(limit)
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def _calendar_sql(conn: sqlite3.Connection, include_earnings: bool) -> tuple[str, str]:
    """SELECT … FROM event_calendar plus the default kind filter (B5,
    2026-09-19). Large-cap earnings rows (kind 'earnings', written by
    src/events/earnings.py) stay out unless asked for: the News hero and the
    Dashboard's three-row card show the first upcoming rows whatever their
    importance. A database from before the migration has no symbol/kind
    columns (and so no earnings rows); both read as NULL."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(event_calendar)")}
    symbol = "symbol" if "symbol" in cols else "NULL AS symbol"
    kind = "kind" if "kind" in cols else "NULL AS kind"
    select = f"SELECT id, event_name, event_datetime, importance, source, {symbol}, {kind} FROM event_calendar"
    no_earnings = "" if include_earnings or "kind" not in cols else " AND COALESCE(kind, '') <> 'earnings'"
    return select, no_earnings


def calendar_recent(limit: int, include_earnings: bool = False) -> list[dict]:
    """Most recent PAST events, newest first — the calendar's latest-available
    fallback for when the upcoming window is empty (the DB snapshot's
    event_calendar can lag the source CSV)."""
    with closing(_connect()) as conn:
        select, no_earnings = _calendar_sql(conn, include_earnings)
        rows = conn.execute(
            f"{select} "
            f"WHERE event_datetime < strftime('%Y-%m-%dT%H:%M:%SZ', 'now'){no_earnings} "
            "ORDER BY event_datetime DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def market_daily(symbols: list[str], days: int) -> list[dict]:
    """OHLCV bars plus trailing returns (1d/5-row/21-row pct changes, matching
    the pandas pct_change(1/5/21) computation in db_helpers.load_market_daily)."""
    placeholders = ",".join("?" for _ in symbols)
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT symbol, date, open, high, low, close, volume, vwap "
            f"FROM market_daily WHERE symbol IN ({placeholders}) "
            f"AND date >= date('now', ?) ORDER BY symbol, date",
            [*symbols, f"-{days} days"],
        ).fetchall()
    out: list[dict] = []
    prev_closes: dict[str, list[float]] = {}
    for r in rows:
        d = dict(r)
        closes = prev_closes.setdefault(d["symbol"], [])
        for key, lag in (("ret_1d", 1), ("ret_1w", 5), ("ret_1m", 21)):
            if len(closes) >= lag and closes[-lag]:
                d[key] = (d["close"] / closes[-lag] - 1.0) * 100.0
            else:
                d[key] = None
        closes.append(d["close"])
        out.append(d)
    return out


def market_intraday(symbols: list[str], since: str | None) -> list[dict]:
    placeholders = ",".join("?" for _ in symbols)
    sql = (
        f"SELECT symbol, ts, close, volume FROM market_intraday "
        f"WHERE symbol IN ({placeholders})"
    )
    params: list = [*symbols]
    if since:
        # Stored ts is naive "YYYY-MM-DD HH:MM:SS" (ET session bars). An ISO
        # "T"/"Z" since-value compares wrong lexicographically on the SAME
        # calendar day (" " < "T" drops every same-day row — found live when
        # the intraday chart came up empty), so normalize to the stored shape.
        sql += " AND ts >= ?"
        params.append(since.replace("T", " ").replace("Z", ""))
    sql += " ORDER BY symbol, ts"
    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def event_calendar(days: int, include_earnings: bool = False) -> list[dict]:
    """Upcoming events in [now, now + days], mirroring get_upcoming_events()."""
    with closing(_connect()) as conn:
        select, no_earnings = _calendar_sql(conn, include_earnings)
        rows = conn.execute(
            f"{select} "
            "WHERE event_datetime >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
            f"AND event_datetime <= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?){no_earnings} "
            "ORDER BY event_datetime ASC",
            (f"+{days} days",),
        ).fetchall()
    return [dict(r) for r in rows]


def backtests() -> list[dict]:
    """backtest_results pivoted long→wide: one row per (test_name, cohort,
    horizon) with metric columns, mirroring db_helpers.pivot_backtest.
    `return_basis` is the row's stored basis ("total_return"), or None where
    the column is absent or NULL: rows computed before the total-return
    switch, whose basis was never recorded."""
    with closing(_connect()) as conn:
        has_basis = "return_basis" in {r[1] for r in conn.execute("PRAGMA table_info(backtest_results)")}
        basis = "return_basis" if has_basis else "NULL AS return_basis"
        rows = conn.execute(
            f"SELECT test_name, cohort, horizon, metric, value, computed_at, {basis} "
            "FROM backtest_results ORDER BY test_name, cohort, horizon, metric"
        ).fetchall()
    grouped: dict[tuple, dict] = {}
    for r in rows:
        key = (r["test_name"], r["cohort"], r["horizon"])
        rec = grouped.setdefault(
            key,
            {
                "test_name": r["test_name"],
                "cohort": r["cohort"],
                "horizon": r["horizon"],
                "avg_return": None,
                "median_return": None,
                "hit_rate": None,
                "n": None,
                "computed_at": r["computed_at"],
                "return_basis": r["return_basis"],
            },
        )
        if rec["return_basis"] != r["return_basis"]:
            rec["return_basis"] = None  # rows of one cell disagree: never claim a basis
        if r["metric"] in ("avg_return", "median_return", "hit_rate", "n"):
            rec[r["metric"]] = r["value"]
    return sorted(
        grouped.values(),
        key=lambda x: (x["test_name"], x["cohort"], _HORIZON_ORDER.get(x["horizon"], 99)),
    )


# fix/freshness 2: raw_series keeps one row per month for a FRED daily series
# (the newest in-month value, dated the 1st), so a 7-day lookback on it always
# reached the previous month's row: the 10Y "1W" of +49 bp was the change since
# Aug 31, the true week +28 bp. desk_series holds DGS10 and the HY OAS by
# observation date, so those two read a real week (the newest observation at or
# before seven calendar days earlier, at most WEEK_MAX_GAP_DAYS back) and a
# daily history; every other series reads its change against the previous
# month's row and says so ("vs <month> month-end").
WEEK_MAX_GAP_DAYS = 10


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _oas_daily(conn: sqlite3.Connection, series_id: str, days: int, newest_watermark: str | None) -> dict | None:
    """The series from desk_series (true observation dates), or None when the
    store does not hold it, holds nothing in the window, or trails the
    month-stamped row's own newest observation (a failed desk step must never
    serve an older number than raw_series).

    Codex R-05: the rows are read through the Desk's own reader,
    ``event_study.load_level`` (only rows a committed refresh wrote, none dated
    after the as-of or after its run's New York date, ISO dates, numeric
    values) and ``event_study.validate_values`` (finite values), so the latest
    value, the comparison value and the sparkline never use a row the Desk
    refuses. Codex R-06: without the source watermark nothing shows the desk
    row is not behind raw_series, so the month-stamped row is read instead."""
    if not newest_watermark:
        return None
    # Lazy: the Desk engine loads pandas, which `import api.main` must not (CLAUDE.md).
    from api import provenance
    from src.desk import event_study as es
    from src.desk import series as registry

    spec = next((d for d in registry.SERIES if d.series_id == series_id and d.table == "desk_series"), None)
    if spec is None:
        return None
    try:
        level = es.load_level(conn, spec)
    except (es.NotStored, provenance.SchemaCheckFailed):
        return None
    level, _bad, _why = es.validate_values(level, spec)
    level = level.dropna()
    if level.empty:
        return None
    obs = [(ts.strftime("%Y-%m-%d"), float(v)) for ts, v in level.items()]
    newest_date, newest_value = obs[-1]
    if newest_date < newest_watermark:
        return None
    window_start = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()  # SQLite's date('now', -N days)
    history = [{"date": d, "value": v} for d, v in obs if d >= window_start]
    if not history:
        return None
    newest_day = date.fromisoformat(newest_date)
    latest_ok = (newest_day - timedelta(days=7)).isoformat()
    earliest_ok = (newest_day - timedelta(days=WEEK_MAX_GAP_DAYS)).isoformat()
    prior = next(((d, v) for d, v in reversed(obs) if earliest_ok <= d <= latest_ok), None)
    return {
        "date": newest_date,
        "value": newest_value,
        "change_bps": (newest_value - prior[1]) * 100.0 if prior else None,
        "change_basis": "1w" if prior else None,
        "change_from": prior[0] if prior else None,
        "history": history,
        "history_basis": "daily",
    }


def _oas_monthly(conn: sqlite3.Connection, series_id: str, days: int, newest_watermark: str | None) -> dict | None:
    """The month-stamped raw_series rows: the change is against the previous
    month's row (that month's newest value, its month-end), and the as-of date
    is the newest observation's own (source_watermarks) when it falls in the
    newest row's month, else the month stamp."""
    rows = conn.execute(
        "SELECT date, value FROM raw_series WHERE series_id = ? "
        "AND date >= date('now', ?) AND value IS NOT NULL ORDER BY date",
        (series_id, f"-{days} days"),
    ).fetchall()
    if not rows:
        return None
    latest = rows[-1]
    prior = conn.execute(
        "SELECT date, value FROM raw_series WHERE series_id = ? AND date < ? AND value IS NOT NULL ORDER BY date DESC LIMIT 1",
        (series_id, latest["date"]),
    ).fetchone()
    as_of = newest_watermark if newest_watermark and newest_watermark[:7] == latest["date"][:7] else latest["date"]
    return {
        "date": as_of,
        "value": latest["value"],
        "change_bps": (latest["value"] - prior["value"]) * 100.0 if prior else None,
        "change_basis": "month_end" if prior else None,
        "change_from": prior["date"][:7] if prior else None,
        "history": rows,
        "history_basis": "monthly",
    }


def _rate_entry(series_id: str, label: str, read: dict) -> dict:
    """One served rate or spread: the value in percent and bps, the change with its basis, the history."""
    return {
        "series_id": series_id,
        "label": label,
        "date": read["date"],
        "value_pct": read["value"],
        "value_bps": read["value"] * 100.0,
        "change_bps": read["change_bps"],
        "change_basis": read["change_basis"],
        "change_from": read["change_from"],
        "change_1w_bps": read["change_bps"] if read["change_basis"] == "1w" else None,
        "history": [{"date": r["date"], "value": r["value"]} for r in read["history"]],
        "history_basis": read["history_basis"],
    }


def credit_oas(days: int) -> dict:
    """Latest OAS (pct + bps) with its change and a history window for
    sparklines, for the five BAML series plus the 10Y UST yield.

    The change carries its basis (fix/freshness 2): ``change_basis`` "1w" is a
    true seven-calendar-day change from desk_series (``change_from`` the prior
    observation's date); "month_end" is against the previous month's
    month-stamped row (``change_from`` that month, "YYYY-MM").
    ``change_1w_bps`` is kept for older readers and is set only on a true week.

    fix/freshness 8: ``ust30y`` is the 30Y Treasury (FRED DGS30), its own field
    so no Credit chart draws it, read through the same path and the Desk's
    eligibility rules as the 10Y. raw_series does not hold DGS30, so its source
    watermark is the Desk writer's (``desk:DGS30``); without one, or with
    nothing eligible, the field is null."""
    series_out: list[dict] = []
    as_of: str | None = None
    ust30y: dict | None = None
    with closing(_connect()) as conn:
        desk = _has_table(conn, "desk_series")
        marks = (
            {r["source"]: r["last_obs"] for r in conn.execute(
                "SELECT source, last_obs FROM source_watermarks WHERE source LIKE 'fred:%' OR source LIKE 'desk:%'")}
            if _has_table(conn, "source_watermarks")
            else {}
        )
        for series_id, label in CREDIT_OAS_SERIES:
            mark = marks.get(f"fred:{series_id}")
            read = (_oas_daily(conn, series_id, days, mark) if desk else None) or _oas_monthly(conn, series_id, days, mark)
            if read is None:
                continue
            series_out.append(_rate_entry(series_id, label, read))
            if label != "UST10Y":
                as_of = max(as_of, read["date"]) if as_of else read["date"]
        if desk:
            read30 = _oas_daily(conn, "DGS30", days, marks.get("fred:DGS30") or marks.get("desk:DGS30"))
            if read30 is not None:
                ust30y = _rate_entry("DGS30", "UST30Y", read30)
    return {"as_of": as_of, "series": series_out, "ust30y": ust30y}


def watermarks() -> dict | None:
    """source_watermarks rows keyed by source (B6, 2026-09-18), or None when the
    table does not exist yet (an older database): freshness then keeps its
    legacy verdicts instead of failing."""
    with closing(_connect()) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_watermarks'").fetchone():
            return None
        rows = conn.execute("SELECT source, last_obs, last_value, advanced_at, checked_at, status, detail FROM source_watermarks").fetchall()
    return {r["source"]: dict(r) for r in rows}


# Per generation (fix/prelaunch-1): a published generation is an immutable
# in-memory copy, so its stored maxima cannot change until the next one; the
# memo is keyed on the generation's uri (unique per worker and generation),
# which moves with the database file key. The worker fills it while it builds
# a generation, so no request computes it; the newest few are kept, because a
# request pinned to the previous generation still reads that one's.
_freshness_memo: dict[str, dict] = {}
_FRESHNESS_MEMO_SLOTS = 3


def _desk_as_of() -> str:
    """The as-of the Desk's freshness reads up to: the generation's (the New York
    date its copy was staged, api/worker.Generation.as_of), else today in New York."""
    gen = dbpath.generation_for(DB_PATH)
    as_of = getattr(gen, "as_of", None) if gen is not None else None
    if as_of:
        return str(as_of)[:10]
    from api import calendar as cal
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).astimezone(cal.NY).date().isoformat()


def freshness() -> dict:
    """Latest data timestamps per feed — for the shell's data-freshness line."""
    gen = dbpath.generation_for(DB_PATH)
    if gen is not None:
        hit = _freshness_memo.get(gen.uri)
        if hit is not None:
            return dict(hit)
    out = _freshness_uncached()
    if gen is not None:
        _freshness_memo[gen.uri] = dict(out)
        while len(_freshness_memo) > _FRESHNESS_MEMO_SLOTS:
            _freshness_memo.pop(next(iter(_freshness_memo)), None)
    return out


def _freshness_uncached() -> dict:
    queries = {
        "regimes_date": "SELECT MAX(date) FROM regimes",
        "signals_date": "SELECT MAX(date) FROM signals",
        "market_daily_date": "SELECT MAX(date) FROM market_daily",
        "market_intraday_ts": "SELECT MAX(ts) FROM market_intraday",
        "news_published_at": "SELECT MAX(published_at) FROM news_feed",
        "raw_series_date": "SELECT MAX(date) FROM raw_series",
    }
    out: dict = {}
    with closing(_connect()) as conn:
        for key, sql in queries.items():
            out[key] = conn.execute(sql).fetchone()[0]
        # Allocation's stored price histories (fix/prelaunch-1): every daily
        # series is at least this current; None on a database without them.
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_prices'").fetchone()
        out["asset_prices_date"] = conn.execute(
            "SELECT MIN(mx) FROM (SELECT MAX(date) AS mx FROM asset_prices WHERE interval = '1d' GROUP BY symbol)"
        ).fetchone()[0] if has else None
        # The Desk's daily series (desk/event-study): the oldest newest
        # observation across the stored series; None before the table exists.
        has_desk = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_series'").fetchone()
        # verifier V-27: over the rows the Desk's reader keeps (api/freshness.desk_readable_sql),
        # up to the generation's as-of, never the raw MAX: a junk date that sorts last made a
        # series read "not stored yet" and turned the drawer's tier-1 verdict stale
        from api import freshness as freshness_mod

        # Codex R-14, R-15: and, in a store with provenance, only rows a committed refresh wrote,
        # dated on or before its New York date (api/provenance.py)
        from api import provenance

        # Per series (desk/integration): the Data Pipeline inventory lists each
        # desk_series series with its own as-of. desk_series stores true
        # observation dates, never month stamps. None before the table exists.
        out["desk_series_latest"] = dict(conn.execute(*freshness_mod.desk_latest_query(
            _desk_as_of(), provenance.is_migrated(conn))).fetchall()) if has_desk else None
        # the oldest of those newest observations
        out["desk_series_date"] = min(out["desk_series_latest"].values(), default=None) if has_desk else None
        # desk/cap-weight: the oldest share-count read among the rows the basket reads (Codex R-05: never a row it
        # sets aside, one dated after the generation's as-of among them), and how many rows are stored; None before
        # the table exists, or with no row the basket reads
        has_counts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='share_counts'").fetchone()
        try:
            out["share_counts_as_of"] = conn.execute(
                f"SELECT MIN(as_of) FROM share_counts WHERE {freshness_mod.SHARE_COUNTS_READABLE_SQL}", (_desk_as_of(),)
            ).fetchone()[0] if has_counts else None
            out["share_counts_rows"] = conn.execute("SELECT COUNT(*) FROM share_counts").fetchone()[0] if has_counts else 0
        except sqlite3.Error:  # an advisory table that cannot be read reads as not stored, never as an error
            out["share_counts_as_of"] = None
        # Codex S-05: the dated release calendar the monthly prints are due on ({} without event_calendar)
        out["release_times"] = freshness_mod.release_times(conn)
    return out

"""
src/analytics/alerts.py — Generate macro and market alerts into alert_feed.

Does NOT import src.config (avoids FRED_API_KEY EnvironmentError).

Run:
    python -m src.analytics.alerts

Reads:  signals (macro signal history), derived_metrics (weekly z-scores/returns)
Writes: alert_feed

Macro signal severity:
    yield_curve_inversion: severity = abs(min(spread, 0))
    vix_spike:             severity = max(vix_value - 30, 0)
    cpi_hot:               severity = max(cpi_value - 4, 0)
    cpi_cold:              severity = max(1 - cpi_value, 0)
    unemployment_spike:    severity = max(unrate_chg - 0.3, 0)

Alert levels:
    "info":  triggered, low severity, duration < 3 months
    "watch": severity >= threshold_low  OR  duration >= 3 months
    "risk":  severity >= threshold_high OR  duration >= 6 months

Market alerts (from derived_metrics):
    SPY_drawdown:   SPY_weekly_ret < -7% → risk; < -3% → watch. The return runs from the
                    previous W-FRI week's last stored close to the newest stored close of
                    its week (SPY_weekly_ret_obs), so a week still under way covers only its
                    sessions so far; the row is dated by that close, and the message names both
                    closes, the NYSE sessions between them and whether the week is complete (only
                    where api/calendar knows the year); no observation row → not raised
    credit_stress:  HYG_weekly_ret - SPY_weekly_ret < -3% → watch, only when both returns are
                    the same W-FRI week over the same two closes, as stored with each return
                    (_weekly_ret_from, _weekly_ret_obs) and still in market_daily; dated by that
                    close and the message names the span like SPY_drawdown's (no rows → not raised)
    VIX_shock:     VIX_weekly_chg_z > 3 → risk; > 2 → watch (week-over-week, daily closes),
                    only when the VIX rose that week; dated by VIX_weekly_chg_obs
    VIX_daily_jump: VIX_daily_chg_z > 3 → risk; > 2 → watch (one session, dated by it),
                    only when the VIX rose and only for the newest session's move
    USD_breakout:   UUP_weekly_ret_z > 2 → watch; dated by UUP_weekly_ret_obs, with its span
                    (no observation row → not raised)

Weekly market alerts are dated by an observed close, not by the W-FRI bucket label: a week
still under way is labelled by its coming Friday, and validate_db fails a future-dated row.
Without the observation row a weekly alert is not raised (SPY_drawdown included since the
review of PR #75, finding 3: it fell back to the label).

Re-runs: replace every alert_feed row (no UNIQUE constraint); a run with no
alerts leaves the feed empty.
"""
import logging
import math
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from api import calendar as cal  # stdlib only, the NYSE calendar src/analytics/surprise.py reads
from src.analytics.surprise_dates import date_from_ordinal
from src.utils.memo_clock import memo_clock

ROOT    = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "macro_radar.db"

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ── Severity configuration per signal ─────────────────────────────────────────

SIGNAL_CFG = {
    "yield_curve_inversion": {
        "severity_fn":    lambda v: abs(min(v, 0.0)),
        "threshold_low":  0.2,
        "threshold_high": 1.0,
    },
    "vix_spike": {
        "severity_fn":    lambda v: max(v - 30.0, 0.0),
        "threshold_low":  5.0,
        "threshold_high": 15.0,
    },
    "cpi_hot": {
        "severity_fn":    lambda v: max(v - 4.0, 0.0),
        "threshold_low":  1.0,
        "threshold_high": 3.0,
    },
    "cpi_cold": {
        "severity_fn":    lambda v: max(1.0 - v, 0.0),
        "threshold_low":  0.5,
        "threshold_high": 1.0,
    },
    "unemployment_spike": {
        "severity_fn":    lambda v: max(v - 0.3, 0.0),
        "threshold_low":  0.2,
        "threshold_high": 0.5,
    },
}


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
    except BaseException:
        conn.close()  # never left open when its setup fails (Codex R-33)
        raise
    return conn


# ── Helpers ────────────────────────────────────────────────────────────────────

def _compute_duration_months(sdf: pd.DataFrame) -> int:
    """
    Count consecutive months at the tail of sdf where triggered=1.
    sdf must have columns: date, triggered. Sorted descending before counting.
    """
    s = sdf.sort_values("date", ascending=False).reset_index(drop=True)
    count = 0
    for _, row in s.iterrows():
        if int(row["triggered"]) == 1:
            count += 1
        else:
            break
    return count


def _compute_level(severity: float, duration_months: int, cfg: dict) -> str:
    if severity >= cfg["threshold_high"] or duration_months >= 6:
        return "risk"
    if severity >= cfg["threshold_low"] or duration_months >= 3:
        return "watch"
    return "info"


def _get_latest_derived(conn: sqlite3.Connection, name: str):
    """Return (value, date_str) for the most recent derived_metric by name, or (None, None)."""
    row = conn.execute(
        "SELECT value, date FROM derived_metrics WHERE name=? ORDER BY date DESC LIMIT 1",
        (name,),
    ).fetchone()
    if row:
        return float(row["value"]), row["date"]
    return None, None


def _derived_at(conn: sqlite3.Connection, name: str, date_str: str | None) -> float | None:
    """One derived_metric's value at one date, or None."""
    if date_str is None:
        return None
    row = conn.execute("SELECT value FROM derived_metrics WHERE name=? AND date=?", (name, date_str)).fetchone()
    return float(row["value"]) if row else None


def _vix_rise(conn: sqlite3.Connection, raw_name: str, date_str: str | None) -> float | None:
    """The raw VIX change at the z-score's own date when it is a finite rise,
    else None: a z-score above its line after a run of falls can belong to a fall."""
    raw = _derived_at(conn, raw_name, date_str)
    if raw is None:
        logger.warning("[alerts] %s missing at %s: no VIX alert.", raw_name, date_str)
        return None
    return raw if math.isfinite(raw) and raw > 0 else None


def _obs_before(conn: sqlite3.Connection, name: str, date_str: str) -> date | None:
    """The observation date of the newest provenance row dated before `date_str`, or None."""
    row = conn.execute(
        "SELECT value FROM derived_metrics WHERE name=? AND date<? ORDER BY date DESC LIMIT 1",
        (name, date_str),
    ).fetchone()
    return date_from_ordinal(float(row["value"])) if row else None


def _session_day(d: date) -> str:
    return d.strftime("%a %Y-%m-%d")


def weekly_return_period(conn: sqlite3.Connection, sym: str, week: str) -> tuple[date | None, str]:
    """(the close a `{sym}_weekly_ret` row read, the phrase saying what span it covers).

    The row labelled by W-FRI bucket `week` compares the newest stored close of that week
    (`{sym}_weekly_ret_obs`) with the previous weekly row's close, so it is a five-session
    return only for a complete five-session week: the phrase names both closes, counts the
    NYSE sessions between them, and says "partial week, later sessions not stored" while its week
    has NYSE sessions after that close (outside api/calendar's years it states neither).
    Without an observation row the close is None and the phrase says the dates are not on file.
    Every phrase with a close says "to the <Day> YYYY-MM-DD close": the web alert drawer
    (web/src/screens/shell/alert-copy.ts, spyObservedClose) reads that phrase to tell an observed
    close from a W-FRI label, so keep it when rewording."""
    end = date_from_ordinal(_derived_at(conn, f"{sym}_weekly_ret_obs", week))
    if end is None:
        logger.warning("[alerts] %s_weekly_ret_obs missing at %s: period not stated.", sym, week)
        return None, f"for the W-FRI week labelled {week} (its observation dates are not on file)"
    # the starting close the return was computed from (`{sym}_weekly_ret_from`); a store written
    # before that row existed falls back to the previous provenance row
    start = date_from_ordinal(_derived_at(conn, f"{sym}_weekly_ret_from", week))
    if start is None:
        start = _obs_before(conn, f"{sym}_weekly_ret_obs", week)
    known = start is not None and start < end
    since = f"the {_session_day(start)} close" if known else "the previous week's last stored close"
    span = f"from {since} to the {_session_day(end)} close"
    week_end = date.fromisoformat(week)
    first = start if known else end
    unknown = [y for y in range(first.year, week_end.year + 1) if not cal.calendar_known(date(y, 1, 1))]
    if unknown:
        # outside api/calendar's holiday table a holiday would count as a session: state no count or status
        logger.warning("[alerts] NYSE calendar unknown for %s: session count and week status not stated.", unknown)
        return end, f"{span} (NYSE calendar not on file for {unknown[0]})"
    to_come = any(cal.is_trading_day(end + timedelta(days=k)) for k in range(1, (week_end - end).days + 1))
    status = "partial week, later sessions not stored" if to_come else "week complete"
    if not known:
        return end, f"{span} ({status})"
    n = sum(cal.is_trading_day(start + timedelta(days=k)) for k in range(1, (end - start).days + 1))
    return end, f"over {n} NYSE session{'' if n == 1 else 's'}, {span} ({status})"


def _stored_close(conn: sqlite3.Connection, sym: str, d: date) -> bool:
    """Whether market_daily still holds sym's close on d."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_daily'").fetchone() is None:
        return False
    return conn.execute("SELECT 1 FROM market_daily WHERE symbol=? AND date=?", (sym, d.isoformat())).fetchone() is not None


def _shared_weekly_span(conn: sqlite3.Connection, spy_week: str | None,
                        hyg_week: str | None) -> tuple[date, str] | None:
    """(the close, the span phrase) when SPY's and HYG's newest weekly returns are the same
    W-FRI week and were computed over the same two closes, else None (logged): a spread of
    two returns over different sessions measures nothing, and without observation rows the
    only date is the bucket label, which runs ahead of a week still under way.

    Both ends are the ones stored with each return (`_weekly_ret_from`, `_weekly_ret_obs`),
    never inferred from an older provenance row, which can outlive the bars it described; a
    missing end on either side is a mismatch, never a match; and both closes must still be in
    market_daily for both symbols, so a row left by an earlier run over a bar since removed
    is not compared (review of PR #75, P2)."""
    if spy_week is None or spy_week != hyg_week:
        logger.warning("[alerts] SPY and HYG weekly returns are different weeks (%s, %s): credit_stress not raised.",
                       spy_week, hyg_week)
        return None
    ends = {}
    for sym in ("SPY", "HYG"):
        start = date_from_ordinal(_derived_at(conn, f"{sym}_weekly_ret_from", spy_week))
        end = date_from_ordinal(_derived_at(conn, f"{sym}_weekly_ret_obs", spy_week))
        ends[sym] = (start, end)
    (spy_start, spy_end), (hyg_start, hyg_end) = ends["SPY"], ends["HYG"]
    if None in (spy_start, spy_end, hyg_start, hyg_end) or (spy_start, spy_end) != (hyg_start, hyg_end):
        logger.warning("[alerts] SPY and HYG weekly returns do not read the same stored closes (SPY %s-%s, HYG %s-%s): "
                       "credit_stress not raised.", spy_start, spy_end, hyg_start, hyg_end)
        return None
    gone = [f"{sym} {d}" for sym in ("SPY", "HYG") for d in (spy_start, spy_end) if not _stored_close(conn, sym, d)]
    if gone:
        logger.warning("[alerts] closes behind the weekly returns are no longer stored (%s): credit_stress not raised.",
                       ", ".join(gone))
        return None
    close, period = weekly_return_period(conn, "SPY", spy_week)
    return (close, period) if close is not None else None


# How many months back to look for recently-triggered (but currently inactive) signals.
LOOKBACK_MONTHS = 6

# ── Macro alerts ──────────────────────────────────────────────────────────────

def build_macro_alerts(conn: sqlite3.Connection) -> list:
    """
    Build alert_feed rows from macro signals table.

    For each signal:
    - If triggered at its own most-recent data date → current alert.
    - If not currently triggered, look back LOOKBACK_MONTHS months: if the signal
      fired within that window, emit a "recently triggered" alert using the most
      recent triggered row so the Alerts tab is never silently empty in normal markets.
    """
    rows_out = []
    created_at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()

    all_signals = pd.read_sql_query(
        "SELECT date, signal_name, value, triggered FROM signals ORDER BY date, signal_name",
        conn,
    )
    if all_signals.empty:
        logger.warning("[alerts] signals table is empty.")
        return rows_out

    all_signals = all_signals.assign(date=pd.to_datetime(all_signals["date"]))

    for signal_name, cfg in SIGNAL_CFG.items():
        sdf = all_signals[all_signals["signal_name"] == signal_name].sort_values("date")
        if sdf.empty:
            logger.warning("[alerts] Signal '%s' not found in DB.", signal_name)
            continue

        # Use the signal's own latest date, not the global max across all signals.
        signal_latest_date = sdf["date"].max()
        latest_row = sdf[sdf["date"] == signal_latest_date].iloc[0]
        val       = float(latest_row["value"])
        triggered = int(latest_row["triggered"])
        alert_date = signal_latest_date

        if triggered == 0:
            # Check for recent triggers within the lookback window.
            cutoff = signal_latest_date - pd.DateOffset(months=LOOKBACK_MONTHS)
            recent = sdf[(sdf["date"] >= cutoff) & (sdf["triggered"] == 1)]
            if recent.empty:
                continue  # no recent activity — skip entirely
            # Use the most recent past trigger for severity/level calculation.
            past_row   = recent.sort_values("date").iloc[-1]
            val        = float(past_row["value"])
            alert_date = past_row["date"]

        severity = cfg["severity_fn"](val)
        duration = _compute_duration_months(sdf)
        level    = _compute_level(severity, duration, cfg)

        currently_active = bool(int(latest_row["triggered"]) == 1)
        status_note = "" if currently_active else f" (last triggered {alert_date.strftime('%Y-%m')})"
        message = (
            f"{signal_name.replace('_', ' ').title()} triggered{status_note}. "
            f"Value={val:.2f}, severity={severity:.2f}, "
            f"duration={duration}mo, level={level.upper()}."
        )
        rows_out.append((
            alert_date.strftime("%Y-%m-%d"),
            "macro_signal",
            signal_name,
            level,
            val,
            None,   # threshold is multi-factor, not a single number
            "above" if val > 0 else "below",
            message,
            created_at,
        ))
        logger.info("[alerts] Macro alert: %s [%s]%s", signal_name, level.upper(),
                    "" if currently_active else " (recently triggered)")

    return rows_out


# ── Market alerts ─────────────────────────────────────────────────────────────

def build_market_alerts(conn: sqlite3.Connection) -> list:
    """
    Build alert_feed rows from derived_metrics weekly returns and z-scores.
    """
    rows_out = []
    created_at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()

    def _add(date_str, name, level, value, threshold, direction, message):
        rows_out.append((
            date_str or memo_clock().strftime("%Y-%m-%d"),   # the content clock (CS-2)
            "market",
            name,
            level,
            value,
            threshold,
            direction,
            message,
            created_at,
        ))
        logger.info("[alerts] Market alert: %s [%s]", name, level.upper())

    # SPY drawdown: the W-FRI weekly return (a week still under way included), dated by
    # the close it read and described by the span it covers, never as a 5-day return.
    # Without SPY_weekly_ret_obs the only date is the W-FRI label, which runs ahead of a week
    # still under way (validate_db fails it, as Refresh Data #2499/#2501 did on credit_stress),
    # so it is not raised, like credit_stress and USD_breakout (review of PR #75, finding 3)
    spy_ret, spy_date = _get_latest_derived(conn, "SPY_weekly_ret")
    if spy_ret is not None and spy_ret < -0.03:
        close, period = weekly_return_period(conn, "SPY", spy_date)
        if close is None:
            logger.warning("[alerts] SPY_weekly_ret_obs missing at %s: SPY_drawdown not raised.", spy_date)
        elif spy_ret < -0.07:
            _add(close.isoformat(), "SPY_drawdown", "risk", spy_ret, -0.07, "below",
                 f"SPY return {spy_ret:.2%} {period} — below -7% risk threshold.")
        else:
            _add(close.isoformat(), "SPY_drawdown", "watch", spy_ret, -0.03, "below",
                 f"SPY return {spy_ret:.2%} {period} — below -3% watch threshold.")

    # Credit stress: HYG underperforms SPY. Raised only when both returns cover the same
    # sessions, and dated by the close they read, never by the W-FRI bucket: a week still
    # under way is labelled by a Friday that has not happened yet (Refresh Data #2499/#2501
    # failed validation on credit_stress dated 2026-11-27 from Monday 2026-11-23's closes)
    hyg_ret, hyg_week = _get_latest_derived(conn, "HYG_weekly_ret")
    if spy_ret is not None and hyg_ret is not None:
        spread = hyg_ret - spy_ret
        if spread < -0.03:
            span = _shared_weekly_span(conn, spy_date, hyg_week)
            if span is not None:
                close, period = span
                _add(close.isoformat(), "credit_stress", "watch", spread, -0.03, "below",
                     f"HYG underperformed SPY by {spread:.2%} {period} — credit stress watch.")

    # VIX shock: a weekly change far outside its range, raised only for a rise
    # and dated by the session the week's level came from, never by the W-FRI bucket
    vix_z, vix_week = _get_latest_derived(conn, "VIX_weekly_chg_z")
    if vix_z is not None and vix_z > 2.0:
        rise = _vix_rise(conn, "VIX_weekly_chg", vix_week)
        obs = date_from_ordinal(_derived_at(conn, "VIX_weekly_chg_obs", vix_week))
        if obs is None:
            logger.warning("[alerts] VIX_weekly_chg_obs missing at %s: VIX_shock not raised.", vix_week)
        elif rise is not None:
            level, threshold = ("risk", 3.0) if vix_z > 3.0 else ("watch", 2.0)
            _add(obs.isoformat(), "VIX_shock", level, vix_z, threshold, "above",
                 f"VIX weekly z-score={vix_z:.2f} — above {threshold:.1f} {level} threshold.")

    # VIX one-session jump: only the latest session's own move, and only a rise
    vix_dz, vix_day = _get_latest_derived(conn, "VIX_daily_chg_z")
    if vix_dz is not None and vix_dz > 2.0:
        _, newest_day = _get_latest_derived(conn, "VIX_daily_newest")
        rise = _vix_rise(conn, "VIX_daily_chg", vix_day)
        if newest_day != vix_day:
            logger.info("[alerts] VIX_daily_chg_z %s is not the newest session's move: VIX_daily_jump not raised.", vix_day)
        elif rise is not None:
            level, threshold = ("risk", 3.0) if vix_dz > 3.0 else ("watch", 2.0)
            _add(vix_day, "VIX_daily_jump", level, vix_dz, threshold, "above",
                 f"VIX one-day change ({rise:+.2f} pts) z-score={vix_dz:.2f} — above {threshold:.1f} {level} threshold.")

    # USD breakout: dated by the close the week's return read, never by the W-FRI bucket
    uup_z, uup_week = _get_latest_derived(conn, "UUP_weekly_ret_z")
    if uup_z is not None and uup_z > 2.0:
        close, period = weekly_return_period(conn, "UUP", uup_week)
        if close is None:
            logger.warning("[alerts] UUP_weekly_ret_obs missing at %s: USD_breakout not raised.", uup_week)
        else:
            _add(close.isoformat(), "USD_breakout", "watch", uup_z, 2.0, "above",
                 f"UUP weekly return z-score={uup_z:.2f} {period} — USD breakout watch.")

    return rows_out


# ── DB writer ─────────────────────────────────────────────────────────────────

def upsert_alert_feed(conn: sqlite3.Connection, rows: list) -> int:
    """
    Clear all alert_feed rows and reinsert. Table is fully recomputed each run,
    so we truncate rather than delete only today's rows (which would leave stale
    past-dated macro alerts accumulating on each daily refresh). An empty result
    empties the table: once every trigger clears, no alert from an earlier run
    may stay on screen as current.
    """
    conn.execute("DELETE FROM alert_feed")
    conn.executemany(
        """
        INSERT INTO alert_feed
            (date, alert_type, name, level, value, threshold, direction, message, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return len(rows)


# ── Orchestrator ──────────────────────────────────────────────────────────────

def run() -> None:
    conn = _get_conn()
    try:
        macro_rows  = build_macro_alerts(conn)
        market_rows = build_market_alerts(conn)
        all_rows    = macro_rows + market_rows

        n = upsert_alert_feed(conn, all_rows)
        if not all_rows:
            logger.info("[alerts] No alerts generated (no triggered signals or threshold breaches); alert_feed cleared.")
        else:
            logger.info("[alerts] Done. %d alert_feed rows written.", n)

        print(f"\n--- Alert Feed ({len(all_rows)} alerts) ---")
        for row in all_rows:
            date_str, atype, name, level, val, thr, direction, msg, _ = row
            val_str = f"{val:.4f}" if val is not None else "N/A"
            print(
                f"  [{level.upper():5s}] {name:30s}  val={val_str:10s}  {msg[:80]}"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    run()

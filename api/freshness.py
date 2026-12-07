"""api/freshness.py — source-aware freshness verdicts (2026-09-06).

One place decides what "current" means per feed, because every feed has a
different clock: EODHD ticks are sub-minute during a session, FRED daily
series post next business day, monthly macro prints follow the BLS / Fed
release calendar, and the regime engine can only be as fresh as its slowest
complete input. Verdict vocabulary matches web/src/screens/shared/freshness.ts
(current / delayed / stale / unavailable / reference); the reason string is
what the shell prints, so it stays a plain sentence.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from api import calendar as cal
from api import provenance

# Monthly regime inputs and their publication rule: (series, release-day-of-
# month after which last month's print is expected). UNRATE is the Employment
# Situation (first Friday); CPI ~10th–15th; INDPRO mid-month (G.17).
MONTHLY_INPUTS: dict[str, dict[str, Any]] = {
    "INDPRO": {"label": "Industrial production", "rule": "day", "day": 18, "release_et": "09:15",
               "event": "Industrial Production (G.17)"},
    "CPIAUCSL": {"label": "CPI (all items)", "rule": "day", "day": 15, "event": "CPI Release"},
    "UNRATE": {"label": "Unemployment rate", "rule": "first_friday", "event": "Jobs Report (NFP)"},
}
DAILY_INPUTS = ["DGS10", "DGS2", "VIXCLS"]
NEWS_SLA_MIN_WEEKDAY = 90
NEWS_SLA_MIN_OFFHOURS = 6 * 60

# ── Per-series state (B3, 2026-09-18) ──────────────────────────────────────
# One vocabulary for every number on screen, beside the four-word SLA verdict:
#   live      streaming during the session (delay_min 0)
#   delayed   a quote or bar N minutes old (delay_min = N)
#   close     the newest stored close or print that is due (cycles_behind 0
#             for markets and monthly prints; FRED daily within DAILY_TOLERANCE business days)
#   stale     behind the newest expected publication (cycles_behind says by how many)
#   fallback  a stated default, not data
#   unknown   the as-of cannot be established (no true observation date yet,
#             a feed still connecting, a seeded snapshot)
# Spec: docs/redesign-v2/FRESHNESS_CONTRACT.md. The registry mirrors the FRED
# series fetched by src/config.py (parity pinned by tests/test_freshness_state.py);
# api/ never imports src.config.
SERIES_REGISTRY: dict[str, dict[str, Any]] = {
    "DGS10": {"label": "10-year Treasury yield", "cadence": "daily", "calendar": "bond"},
    "DGS2": {"label": "2-year Treasury yield", "cadence": "daily", "calendar": "bond"},
    "VIXCLS": {"label": "VIX close (CBOE)", "cadence": "daily", "calendar": "nyse"},
    "BAMLH0A0HYM2": {"label": "High-yield OAS", "cadence": "daily", "calendar": "bond"},
    "BAMLC0A0CM": {"label": "Investment-grade OAS", "cadence": "daily", "calendar": "bond"},
    "BAMLH0A1HYBB": {"label": "BB OAS", "cadence": "daily", "calendar": "bond"},
    "BAMLH0A2HYB": {"label": "Single-B OAS", "cadence": "daily", "calendar": "bond"},
    "BAMLH0A3HYC": {"label": "CCC OAS", "cadence": "daily", "calendar": "bond"},
    "T10YIE": {"label": "10-year breakeven inflation", "cadence": "daily", "calendar": "bond"},
    "T5YIE": {"label": "5-year breakeven inflation", "cadence": "daily", "calendar": "bond"},
    "DFII10": {"label": "10-year TIPS yield", "cadence": "daily", "calendar": "bond"},
    "DFII5": {"label": "5-year TIPS yield", "cadence": "daily", "calendar": "bond"},
    "SOFR": {"label": "SOFR", "cadence": "daily", "calendar": "bond"},
    "INDPRO": {"label": "Industrial production", "cadence": "monthly", "rule": "day", "day": 18, "release_et": "09:15",
               "event": "Industrial Production (G.17)"},
    "CPIAUCSL": {"label": "CPI (all items)", "cadence": "monthly", "rule": "day", "day": 15, "event": "CPI Release"},
    "UNRATE": {"label": "Unemployment rate", "cadence": "monthly", "rule": "first_friday", "event": "Jobs Report (NFP)"},
    "FEDFUNDS": {"label": "Fed funds (effective, monthly)", "cadence": "monthly", "rule": "day", "day": 3},
    "USREC": {"label": "NBER recession indicator", "cadence": "monthly", "rule": "day", "day": 3},
    "USSLIND": {"label": "Leading index", "cadence": "monthly", "discontinued": True},
    # Recession model revision (plan v2, 2026-12-02): FRED's monthly averages, posted early in the
    # following month like FEDFUNDS, and the Federal Reserve Board's excess bond premium (not FRED;
    # src/fetch_ebp.py stores it as raw_series "EBP"). The Board posts each month with a lag of one to
    # two months, so the premium is current while it is at most three months behind the current
    # month, the same rule under which the model keeps reading it (recession.EBP_MAX_LAG_MONTHS).
    "GS10": {"label": "10-year Treasury (monthly average)", "cadence": "monthly", "rule": "day", "day": 3},
    "TB3MS": {"label": "3-month Treasury bill (monthly average)", "cadence": "monthly", "rule": "day", "day": 3},
    "BAA": {"label": "Moody's Baa yield (monthly average)", "cadence": "monthly", "rule": "day", "day": 3},
    "EBP": {"label": "Excess bond premium (Federal Reserve Board)", "cadence": "monthly", "expected_lag_months": 3},
}
# FRED daily: current within 3 business days of the newest print due (FRED posts a day or more after the
# close; owner's item 7, desk/fill-compute: "a FRED daily series 1–3 business days behind is current").
DAILY_TOLERANCE = 3
# fix/site-audit D7: a monthly print is due at its release time on its release day (08:30 ET for the BLS
# prints, the G.17 at 09:15 for INDPRO: `release_et`), plus RELEASE_BUFFER for FRED to post it; the
# expected month used to flip at midnight New York time, so a print read one release behind for the
# hours before it could exist.
DEFAULT_RELEASE_ET = "08:30"
RELEASE_BUFFER = timedelta(minutes=60)
# Stored intraday bars in the session (D7): within the drawer's 20-minute window on time, past it late,
# past an hour stale; in the first 30 minutes after the open the previous session's closing bar is on time.
# Codex S-05: a series with an `event` is due at its dated release in the event calendar (events/calendar.csv,
# loaded into event_calendar by the refresh), passed in as db_fresh["release_times"] {event_name: [UTC ISO, …]};
# a month the calendar does not date, or a store without the table, keeps the approximate day rule above.
# Release-aware freshness (Max, 2026-11-04): INDPRO is dated by the Fed's G.17 rows too; its day-18 rule is the
# fallback for a month the calendar does not date.
RELEASE_EVENTS = ("CPI Release", "Jobs Report (NFP)", "Industrial Production (G.17)")
INTRADAY_ON_TIME_MIN = 20
# fix/site-audit D-c: a stored daily row within the D4 grace (the previous session's close, before the full refresh's
# 06:00 UTC deadline) is on schedule. Its verdict stays "delayed" (the four-word contract overall, validate_db and
# the smoke check read); the drawer prints this word in the neutral tone in its place.
GRACE_WORD = "Awaiting daily refresh"
# Release-aware freshness (Max, 2026-11-04; design F): a monthly input one release behind, from its dated release
# plus RELEASE_BUFFER until close_grace_until(the release's New York date), is the normal wait for the full
# refresh, not an alarm. Its per-series state is "delayed" with late false (neutral) and this word; the SLA
# verdict stays "delayed" and its row carries the word. Past the deadline it is stale, as before. A failed
# refresh publishes nothing, so before the deadline the store cannot tell it from a refresh still to run; the
# reason says so. Never said: that FRED has not posted (a watermark records when a read completed, not when it
# was sent, so it cannot establish that; Codex DR-03, DR-04).
AWAITING_WORD = "Released, awaiting refresh"
INTRADAY_LATE_MIN = 60
OPENING_GRACE_MIN = 30


def close_grace_until(session: date) -> datetime:
    """When a session's exchange closes are due in the store: 06:00 UTC on the
    calendar day after it, the full refresh's deadline (its 00:23 UTC run
    after the US close, with room for GitHub's queue). `assess` judges
    market_daily, asset_prices and desk_series against it, and the Desk's
    stale rule reads the same deadline (api/desk_v2.close_grace,
    fix/site-audit D4)."""
    return datetime.combine(session + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=6)
# desk/cap-weight: the preset baskets' share counts, read from Yahoo by every full refresh. A count is a
# quarterly figure read again each day, so the stored reads are current while the oldest is at most a
# week old, and stale after. A per-series state only: never an `sla` feed, never in `overall`, never
# judged by validate_db (the table is advisory there).
SHARE_COUNTS_TOLERANCE_DAYS = 7
SHARE_COUNTS_LABEL = "Share counts (stored)"
SHARE_COUNTS_MISSING = "Share counts are not stored in this database yet; the next full refresh reads them from Yahoo."
SHARE_COUNTS_NONE_READABLE = ("No stored share count can be read (the basket sets each aside, with why); the next full refresh "
                              "reads them from Yahoo again.")
# The code points of Python's str.isspace(), the whitespace str.strip() removes (pinned to it by
# tests/test_validate_db.py), for SQLite's trim(): round 2, R2-04, SQLite's one-argument trim() removes spaces only,
# so a tab-only source read as stored here and as none to the basket's reader.
STRIP_WHITESPACE = (9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, 8192, 8193, 8194, 8195, 8196, 8197, 8198,
                    8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288)
_BLANK = "char(" + ", ".join(map(str, STRIP_WHITESPACE)) + ")"
# desk/cap-weight (Codex R-05): a stored share-count row the basket reads (api/desk_basket._count_problem), in SQL,
# bound to a New York date (`?`): a symbol that is not blank (as str.strip() reads it), a count that is a positive
# finite number, a YYYY-MM-DD read date no later than that date (SQLite's date() normalizes '2026-02-30', so
# `date(d) = d` holds only for a real day), and a source that is not blank. Never NULL, so `NOT (...)` counts
# exactly the rows the basket sets aside (scripts/validate_db.py).
SHARE_COUNTS_READABLE_SQL = (
    f"(typeof(symbol) = 'text' AND trim(symbol, {_BLANK}) <> '' "
    "AND typeof(shares_outstanding) IN ('real', 'integer') AND shares_outstanding > 0 AND shares_outstanding < 1e308 "
    "AND typeof(as_of) = 'text' AND COALESCE(date(as_of) = as_of, 0) AND as_of <= ? "
    f"AND typeof(source) = 'text' AND trim(source, {_BLANK}) <> '')"
)


def _state(sid: str, label: str, kind: str, cadence: str, as_of: str | None, state: str, *, delay_min: int | None = None,
           cycles_behind: int | None = None, discontinued: bool = False, reason: str = "", late: bool | None = None,
           word: str | None = None) -> dict:
    """`late` (fix/site-audit D7) is the server's judgement of a delayed state against the source's
    expected lag: false within it (the screen reads neutral), true past it (amber); null for every
    other state. `word` (release-aware freshness) is a delayed state's own word for the screen in place
    of "Delayed" (AWAITING_WORD); null otherwise."""
    return {"id": sid, "label": label, "kind": kind, "cadence": cadence, "as_of": as_of, "state": state,
            "delay_min": delay_min, "cycles_behind": cycles_behind, "stale": state == "stale",
            "discontinued": discontinued, "reason": reason, "late": late if state == "delayed" else None,
            "word": word if state == "delayed" else None}


def share_counts_state(as_of: str | None, *, today_ny: date, watermark: dict | None = None, stored_rows: int | None = None) -> dict:
    """desk/cap-weight: the state of the stored share counts, dated by the
    oldest read among the rows the basket reads (`share_counts_as_of`, the New
    York date the full refresh read it; Codex R-05: never a row it sets aside,
    such as one dated after today). `cycles_behind` counts the days since the
    read beyond the day before today; the state is stale once the oldest read
    is more than SHARE_COUNTS_TOLERANCE_DAYS old. With rows stored
    (`stored_rows`) but none the basket reads, or a read dated after today,
    the counts are unavailable (`unknown`), never current."""
    d = _parse_date(as_of)
    if d is None:
        return _state("share_counts", SHARE_COUNTS_LABEL, "derived", "daily", None, "unknown",
                      reason=SHARE_COUNTS_NONE_READABLE if stored_rows else SHARE_COUNTS_MISSING)
    if d > today_ny:
        return _state("share_counts", SHARE_COUNTS_LABEL, "derived", "daily", d.isoformat(), "unknown",
                      reason=f"The stored share counts are dated {d.isoformat()}, after today ({today_ny.isoformat()}); the basket "
                             "sets such a count aside until the next full refresh reads it again.")
    age = (today_ny - d).days
    detail = (watermark or {}).get("detail")
    src = f" Last read: {detail}." if detail else ""
    state = "close" if age <= SHARE_COUNTS_TOLERANCE_DAYS else "stale"
    reason = (f"The preset baskets' share counts were read from Yahoo on {d.isoformat()}; every full refresh reads them again."
              if state == "close" else
              f"The oldest stored share count was read from Yahoo on {d.isoformat()}, {age} days ago; the full refresh "
              "reads them each day.") + src
    return _state("share_counts", SHARE_COUNTS_LABEL, "derived", "daily", d.isoformat(), state, cycles_behind=max(0, age - 1),
                  reason=reason)


def release_times(conn) -> dict[str, list[str]]:
    """The dated releases of RELEASE_EVENTS in the store's event_calendar (UTC ISO strings, ascending);
    {} without the table or its two columns. Read by api/db.freshness and scripts/validate_db.py for
    `assess` (Codex S-05)."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_calendar'").fetchone() is None:
        return {}
    if not {"event_name", "event_datetime"} <= {r[1] for r in conn.execute("PRAGMA table_info(event_calendar)")}:
        return {}
    out: dict[str, list[str]] = {e: [] for e in RELEASE_EVENTS}
    marks = ",".join("?" for _ in RELEASE_EVENTS)
    for name, at in conn.execute(f"SELECT event_name, event_datetime FROM event_calendar WHERE event_name IN ({marks}) "
                                 "AND event_datetime IS NOT NULL ORDER BY event_datetime", RELEASE_EVENTS):
        if str(at) not in out[name]:
            out[name].append(str(at))
    return out


def _dated_release(meta: dict, year: int, month: int, releases: dict | None) -> datetime | None:
    """The series' dated release in that New York month, from the event calendar; None when not dated."""
    event = meta.get("event")
    for at in (releases or {}).get(event, []) if event else []:
        t = _parse_dt(at)
        if t is not None:
            ny = t.astimezone(cal.NY)
            if (ny.year, ny.month) == (year, month):
                return t
    return None


def _released(meta: dict, when: date | datetime, releases: dict | None = None) -> bool:
    """Whether this month's print of a monthly series is out at `when` (D7): at its dated release in the
    event calendar plus RELEASE_BUFFER (Codex S-05), else after its approximate release day, or on it
    from its release time in New York (`release_et`, DEFAULT_RELEASE_ET) plus RELEASE_BUFFER. A bare
    date is the whole day, so the print is out on its release day."""
    if isinstance(when, datetime):
        ny = when.astimezone(cal.NY)
        today = ny.date()
    else:
        ny, today = None, when
    dated = _dated_release(meta, today.year, today.month, releases)
    if dated is not None:
        if ny is None:
            return today >= dated.astimezone(cal.NY).date()
        return when >= dated + RELEASE_BUFFER
    if meta.get("rule") == "first_friday":
        day = cal.first_friday(today.year, today.month)
    else:
        day = date(today.year, today.month, int(meta.get("day", 15)))
    if today != day or ny is None:
        return today >= day
    hh, mm = (int(x) for x in str(meta.get("release_et", DEFAULT_RELEASE_ET)).split(":"))
    return ny >= datetime.combine(day, time(hh, mm), tzinfo=cal.NY) + RELEASE_BUFFER


def awaiting_refresh(sid: str, exp_month: date, now: datetime | None, releases: dict | None,
                     watermark: dict | None = None, attempts: dict | None = None,
                     newest_check: datetime | None = None) -> dict | None:
    """The neutral wait (design F) for a monthly input whose newest print due is `exp_month` and whose store
    holds the month before it: {"released_at", "due_at", "grace_until"} when the print's dated release R (the
    event calendar's row in New York month exp_month + 1) has passed by RELEASE_BUFFER and `now` is before
    close_grace_until(R's New York date); else None. None, too, for a series outside MONTHLY_INPUTS, a month
    the calendar does not date (Codex DR-02: an approximate day is no evidence of a release), a `now` with no
    clock, and a watermark whose status records a failed check (anything but ok or revised).

    F-3 (design F3): inside that window the refresh-attempt status decides (api/refresh_status.decide,
    `attempts` = api/bootstrap.refresh_attempts(), `newest_check` = the store's newest fred:<id>
    `checked_at`). The result's "outcome" is "waiting" (the neutral word) or "failed" (a relevant refresh
    failed, was cancelled or stopped reporting: stale, with that said); a status that cannot vouch for
    the time since the release (missing, unreadable, not read recently, older than the store, not
    covering it, overdue) returns None, so the caller keeps today's stale state."""
    meta = MONTHLY_INPUTS.get(sid)
    if meta is None or not meta.get("event") or not isinstance(now, datetime) or now.tzinfo is None:
        return None
    status = (watermark or {}).get("status")
    if status is not None and status not in ("ok", "revised"):
        return None
    month = cal.month_add(exp_month, 1)
    released = _dated_release(meta, month.year, month.month, releases)
    if released is None:
        return None
    due = released + RELEASE_BUFFER
    grace = close_grace_until(released.astimezone(cal.NY).date())
    if not (due <= now < grace):
        return None
    from api import refresh_status as rs

    verdict = rs.decide(attempts, released_at=released, now=now, newest_check=newest_check)
    if verdict["outcome"] not in ("waiting", "failed"):
        return None
    return {"released_at": released, "due_at": due, "grace_until": grace, "outcome": verdict["outcome"],
            "why": verdict["why"], "attempt": verdict["attempt"]}


def newest_fred_check(watermarks: dict | None) -> datetime | None:
    """The newest `checked_at` among the store's fred:<id> watermarks: when the full refresh behind the
    served database last read FRED (F-3: a refresh status older than this has lost a run)."""
    stamps = [_parse_dt((w or {}).get("checked_at")) for k, w in (watermarks or {}).items() if str(k).startswith("fred:")]
    stamps = [t for t in stamps if t is not None]
    return max(stamps) if stamps else None


def _day(t: datetime) -> str:
    return f"{t.strftime('%b')} {t.day}"


def _awaiting_reason(label: str, exp_month: date, wait: dict) -> str:
    r = wait["released_at"].astimezone(cal.NY)
    g = wait["grace_until"].astimezone(timezone.utc)
    return (f"{label} for {exp_month.strftime('%b %Y')} was scheduled for release {_day(r)} at {r.strftime('%H:%M')} ET "
            f"(official calendar) and is not stored yet; the full refresh has until 06:00 UTC {_day(g)} to store it, "
            "after which it reads stale. A failed refresh normally shows here within about 10 minutes; one that stops "
            "reporting turns this stale within an hour of starting, and one whose status never arrives is caught at "
            "the 06:00 UTC deadline.")


def _failed_reason(label: str, exp_month: date, stored_month: date, wait: dict) -> str:
    r = wait["released_at"].astimezone(cal.NY)
    started = _parse_dt((wait.get("attempt") or {}).get("started_at"))
    run = (f"the full refresh that started {_day(started.astimezone(cal.NY))} {started.astimezone(cal.NY).strftime('%H:%M')} ET "
           if started else "the full refresh ")
    return (f"{label} for {exp_month.strftime('%b %Y')} was scheduled for release {_day(r)} at {r.strftime('%H:%M')} ET "
            f"(official calendar) and is not stored: {run}{wait['why']}. The newest stored print is "
            f"{stored_month.strftime('%b %Y')}.")


def _expected_month_for(meta: dict, when: date | datetime, releases: dict | None = None) -> date:
    today = when.astimezone(cal.NY).date() if isinstance(when, datetime) else when
    if "expected_lag_months" in meta:  # a fixed lag, no release day (the Board's EBP file)
        return cal.month_add(date(today.year, today.month, 1), -int(meta["expected_lag_months"]))
    return cal.month_add(date(today.year, today.month, 1), -1 if _released(meta, when, releases) else -2)


def _daily_expected_and_lag(d: date, today_ny: date, rates: bool) -> tuple[date, int]:
    is_td = cal.is_bond_trading_day if rates else cal.is_trading_day
    prev_td = cal.previous_bond_trading_day if rates else cal.previous_trading_day
    between = cal.bond_business_days_between if rates else cal.business_days_between
    exp = prev_td(today_ny + timedelta(days=1)) if not is_td(today_ny) else prev_td(today_ny)
    return exp, between(d, exp)


def fred_series_state(sid: str, *, today_ny: date, stored_date: str | None, watermark: dict | None,
                      now: datetime | None = None, releases: dict | None = None, awaiting: bool = False,
                      attempts: dict | None = None, newest_check: datetime | None = None) -> dict:
    """State of one FRED series. Daily series need a watermark (their stored
    rows are month-stamped); monthly prints are dated by month either way.
    `awaiting` (design F) opts in to the neutral wait for a monthly input one
    release behind (`awaiting_refresh`); `assess` passes it, the Desk Pipeline
    does not (its vocabulary reads "delayed" as current), so it keeps today's
    states."""
    meta = SERIES_REGISTRY.get(sid) or {"label": sid, "cadence": "monthly", "rule": "day", "day": 15}
    label, cadence = meta["label"], meta["cadence"]
    obs = (watermark or {}).get("last_obs")
    if meta.get("discontinued"):
        as_of = obs or stored_date
        if not as_of:
            return _state(sid, label, "fred", cadence, None, "unknown", discontinued=True, reason=f"{label} has no stored observations.")
        return _state(sid, label, "fred", cadence, as_of[:10], "close", cycles_behind=0, discontinued=True,
                      reason=f"{label} is discontinued at the source; {as_of[:10]} is its final value, kept as historical data.")
    if cadence == "daily":
        d = _parse_date(obs)
        if d is None:
            return _state(sid, label, "fred", cadence, None, "unknown",
                          reason=f"{label}: the true observation date is not recorded yet (stored rows are month-stamped).")
        exp, lag = _daily_expected_and_lag(d, today_ny, meta.get("calendar") == "bond")
        state = "close" if lag <= DAILY_TOLERANCE else "stale"
        reason = (f"{label} observed {d.isoformat()}, the newest print due." if lag == 0
                  else f"{label} observed {d.isoformat()}; {lag} business day(s) behind the {exp.isoformat()} print.")
        return _state(sid, label, "fred", cadence, d.isoformat(), state, cycles_behind=lag, reason=reason)
    d = _parse_date(obs or stored_date)
    if d is None:
        return _state(sid, label, "fred", cadence, None, "unknown", reason=f"{label} has no stored observations.")
    month = date(d.year, d.month, 1)
    exp = _expected_month_for(meta, now or today_ny, releases)
    cycles = max(0, (exp.year - month.year) * 12 + exp.month - month.month)
    if awaiting and cycles == 1:
        wait = awaiting_refresh(sid, exp, now, releases, watermark, attempts, newest_check)
        if wait is not None and wait["outcome"] == "waiting":
            return _state(sid, label, "fred", cadence, month.isoformat(), "delayed", cycles_behind=1, late=False,
                          word=AWAITING_WORD, reason=_awaiting_reason(label, exp, wait))
        if wait is not None and wait["outcome"] == "failed":
            return _state(sid, label, "fred", cadence, month.isoformat(), "stale", cycles_behind=1,
                          reason=_failed_reason(label, exp, month, wait))
    reason = (f"{label} for {month.strftime('%b %Y')} is the newest print due." if cycles == 0
              else f"{label}: {cycles} release(s) behind; {exp.strftime('%b %Y')} is due.")
    return _state(sid, label, "fred", cadence, month.isoformat(), "close" if cycles == 0 else "stale", cycles_behind=cycles, reason=reason)


# The Desk's daily series the full refresh stores (src/desk/series.fetched at
# REFRESH_TIER), mirrored here because this module stays stdlib + api/
# (scripts/validate_db.py runs it on the lean installs; tests/test_workflows.py
# pins it). tests/test_desk_api.py pins the mirror to the registry. Rates and
# spreads follow the bond calendar, everything else the NYSE's (desk/integration).
# `tier` is the registry's: the drawer's verdict and scripts/validate_db.py judge
# tier 1 and report tier 2 without judging it (desk/hardening, 2026-09-23).
DESK_REFRESH_SERIES: dict[str, dict] = {
    "DGS10": {"label": "10Y Treasury", "kind": "fred", "calendar": "bond", "tier": 1},
    "DGS2": {"label": "2Y Treasury", "kind": "fred", "calendar": "bond", "tier": 1},
    "T10Y2Y": {"label": "2s10s curve", "kind": "fred", "calendar": "bond", "tier": 1},
    "BAMLH0A0HYM2": {"label": "US HY OAS", "kind": "fred", "calendar": "bond", "tier": 1},
    "DGS3MO": {"label": "3M Treasury", "kind": "fred", "calendar": "bond", "tier": 1},
    "DGS5": {"label": "5Y Treasury", "kind": "fred", "calendar": "bond", "tier": 1},
    "DGS30": {"label": "30Y Treasury", "kind": "fred", "calendar": "bond", "tier": 1},
    "DCOILWTICO": {"label": "WTI crude", "kind": "fred", "calendar": "nyse", "tier": 2},
    "^NDX": {"label": "Nasdaq 100", "kind": "market", "calendar": "nyse", "tier": 2},
    "DX-Y.NYB": {"label": "US Dollar Index", "kind": "market", "calendar": "nyse", "tier": 2},
    "JPY=X": {"label": "USD/JPY", "kind": "market", "calendar": "nyse", "tier": 2},
}
# A Desk series its source publishes less often than daily: current within
# `tolerance` business days rather than DAILY_TOLERANCE. EIA publishes the WTI
# spot series weekly (FRED DCOILWTICO): on 2026-09-22 after the close the newest
# print was 2026-09-15, five business days back, the usual gap before a release.
# The registry declares each WTI print known at 13:00 ET on the eighth business
# day after its date (review R-01), so the newest print due is at most eight
# business days back: the tolerance is that rule's, stated in the row's reason.
DESK_SLOW_PUBLICATION: dict[str, dict] = {
    "DCOILWTICO": {"tolerance": 8, "published": "EIA publishes it weekly and each print is taken as known "
                                                 "at 13:00 ET on the eighth business day after its date"},
}


# A stored Desk row the engine's reader keeps (src/desk/event_study.load_level): its date
# ISO-shaped text naming a real day on or after the floor (verifiers V-22, V-26), its value
# a number (V-14). Freshness reads the newest date among such rows, never the raw MAX
# (verifier V-27: a junk date that sorts last made a series read "not stored yet"). The
# floor is pinned equal to the engine's DATE_FLOOR by tests/test_desk_api.py; the registry's
# earliest declared start is 1962.
DESK_DATE_FLOOR = "1900-01-01"


def desk_readable_sql(date_col: str = "date", value_col: str = "value") -> str:
    """SQL for a stored Desk row the reader keeps (before its as-of cut). SQLite's
    date() returns NULL for '1999-99-99' and normalizes '2010-02-30', so
    `date(d) = d` holds only for YYYY-MM-DD text naming a real day."""
    return (f"(typeof({date_col}) = 'text' AND COALESCE(date({date_col}) = {date_col}, 0) "
            f"AND {date_col} >= '{DESK_DATE_FLOOR}' AND typeof({value_col}) IN ('real', 'integer'))")


# Codex R-14, R-15 (desk/hardening): which stored rows the Desk's reader keeps is decided by
# provenance (api/provenance.py), no longer by the `advanced_at` watermark (verifier V-34): in a
# migrated store, a row a committed refresh wrote, dated on or before that run's New York date.
def desk_latest_query(as_of: str, migrated: bool) -> tuple[str, list]:
    """SQL and parameters for each desk_series series' newest row the reader keeps (V-27):
    readable, dated on or before `as_of`, and in a migrated store written by a committed run
    and dated on or before its New York date."""
    readable = desk_readable_sql("d.date", "d.value")
    if not migrated:
        return (f"SELECT d.series_id, MAX(d.date) FROM desk_series d WHERE {readable} AND d.date <= ? "
                "GROUP BY d.series_id", [as_of])
    return (f"SELECT d.series_id, MAX(d.date) FROM desk_series d {provenance.COMMITTED_JOIN} "
            f"WHERE {readable} AND d.date <= ? AND r.run_id IS NOT NULL AND d.date <= r.as_of GROUP BY d.series_id", [as_of])


def desk_refresh_specs() -> list[dict]:
    """The series the drawer's desk_series verdict reads, in registry order."""
    return [{"id": sid, **meta, **DESK_SLOW_PUBLICATION.get(sid, {})} for sid, meta in DESK_REFRESH_SERIES.items()]


def desk_series_states(*, stored: dict[str, str] | None, specs: list[dict], watermarks: dict | None,
                       now: datetime | None = None) -> list[dict]:
    """One state per series of the Desk's daily history, `desk_series`
    (desk/integration: the event-study report's §10 follow-up, a desk_series
    row in the Data Pipeline inventory). `specs` lists the series in order
    (id, label, kind, calendar), the ones the full refresh stores first;
    `stored` maps series_id to its newest stored date, None when the database
    has no desk_series table yet. The table stores true observation dates, so
    the newest stored date is the as-of, judged by the FRED daily rule above
    (current within DAILY_TOLERANCE business days of the newest print due, on
    the bond calendar for rates and spreads). The writer's per-series watermark
    (`desk:<id>`) adds what the last refresh saw: a failed fetch, or a source
    serving less history than the registry declares. A spec may carry its own
    `tolerance` and `published` sentence (DESK_SLOW_PUBLICATION: WTI is
    published weekly)."""
    now = now or datetime.now(timezone.utc)
    today_ny = now.astimezone(cal.NY).date()
    out: list[dict] = []
    for spec in specs:
        sid, label, kind = spec["id"], spec["label"], spec["kind"]
        rid = f"desk:{sid}"
        wm = (watermarks or {}).get(rid) or {}
        d = _parse_date((stored or {}).get(sid))
        if stored is None:
            out.append(_state(rid, label, kind, "daily", None, "unknown",
                              reason=f"{label} is awaiting the first full refresh: this database has no desk_series table yet, and that refresh stores it."))
            continue
        if d is None:
            why = (f"The last full refresh could not fetch {label} ({wm.get('detail')}); nothing is stored yet."
                   if wm.get("status") == "error" else f"{label} is not stored yet; the next full refresh stores it.")
            out.append(_state(rid, label, kind, "daily", None, "unknown", reason=why))
            continue
        exp, lag = _daily_expected_and_lag(d, today_ny, spec.get("calendar") == "bond")
        tolerance = int(spec.get("tolerance", DAILY_TOLERANCE))
        state = "close" if lag <= tolerance else "stale"
        reason = (f"{label} observed {d.isoformat()}, the newest print due." if lag == 0
                  else f"{label} observed {d.isoformat()}; {lag} business day(s) behind the {exp.isoformat()} print.")
        if spec.get("published"):
            reason += f" {spec['published']}, so a print up to {tolerance} business days old is current."
        if wm.get("status") == "short":
            reason += f" The source serves less history than the registry declares ({wm.get('detail')})."
        elif wm.get("status") == "error":
            reason += f" The last full refresh could not fetch it ({wm.get('detail')}); the stored rows stand."
        elif wm.get("status") == "excluded":  # desk/hardening review R-03
            reason += f" The last full refresh excluded rows dated after it ({wm.get('detail')})."
        out.append(_state(rid, label, kind, "daily", d.isoformat(), state, cycles_behind=lag, reason=reason))
    return out


def _parse_dt(s: str | None, naive_tz=timezone.utc) -> datetime | None:
    """Parse a stored stamp. Stamps without an offset are taken as `naive_tz`
    — UTC by default; the intraday pipeline stamps Eastern wall time
    (`2026-09-04 15:55:00`), so its caller passes America/New_York."""
    if not s:
        return None
    txt = str(s).strip().replace("T", " ").replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            d = datetime.strptime(txt, fmt)
            return d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=naive_tz).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _parse_date(s: str | None) -> date | None:
    d = _parse_dt(s)
    return d.date() if d else None


def expected_month(series: str, when: date | datetime, releases: dict | None = None) -> date:
    """First day of the latest month whose print should be public at `when` (a datetime: from the
    release time, D7; a bare date: the whole day), on the dated release calendar when given (S-05)."""
    return _expected_month_for(MONTHLY_INPUTS[series], when, releases)


def _verdict(kind: str, latest: str | None, expected: str | None, ok: bool, delayed_ok: bool, reason: str) -> dict:
    if latest is None:
        v = "unavailable"
    elif ok:
        v = "current"
    elif delayed_ok:
        v = "delayed"
    else:
        v = "stale"
    return {"feed": kind, "latest": latest, "expected": expected, "verdict": v, "reason": reason}


def intraday_in_session(mi: datetime | None, now: datetime, today_ny: date) -> tuple[str, int | None]:
    """fix/site-audit D7: the stored intraday bars during the session, judged once for the drawer's
    verdict and the per-series state: ("on_time", age) within INTRADAY_ON_TIME_MIN; ("opening", age)
    when, in the first OPENING_GRACE_MIN after the open, the newest bar is the previous session's
    close (the first bars land a few minutes after 09:30); ("late", age) up to INTRADAY_LATE_MIN;
    else ("stale", age). The per-series state used to read every bar amber, a 1-minute-old one too."""
    if mi is None:
        return "stale", None
    age = max(0, int((now - mi).total_seconds() // 60))
    if age <= INTRADAY_ON_TIME_MIN:
        return "on_time", age
    sb = cal.session_bounds(today_ny)
    if sb is not None and now < sb[0] + timedelta(minutes=OPENING_GRACE_MIN):
        pb = cal.session_bounds(cal.previous_trading_day(today_ny))
        if pb is not None and mi >= pb[1] - timedelta(minutes=15):
            return "opening", age
    return ("late", age) if age <= INTRADAY_LATE_MIN else ("stale", age)


def assess(
    *,
    db_fresh: dict,
    series_latest: list[dict],
    relay: dict | None,
    bootstrap: dict | None,
    now: datetime | None = None,
    watermarks: dict | None = None,
    attempts: dict | None = None,
) -> dict:
    """`attempts` (F-3) is api/bootstrap.refresh_attempts(); without it a monthly print one release
    behind keeps today's stale state (no neutral wait). `watermarks` (B6, 2026-09-18) maps source → the source_watermarks row
    (true last observation, advanced_at, checked_at). raw_series stores daily
    FRED series month-stamped, so without watermarks the FRED daily verdicts
    measure lag from the 1st of the month (the legacy path, kept for older
    databases); with them, from the real observation date, and a series that
    is checked but stops advancing is reported stale with the reason."""
    now = now or datetime.now(timezone.utc)
    today_ny = now.astimezone(cal.NY).date()
    releases = db_fresh.get("release_times")  # Codex S-05: the dated release calendar, when the store has one
    session = cal.session_state(now)
    last_session = date.fromisoformat(session["last_completed_session"])
    by_series = {str(r.get("series_id")): r for r in series_latest}
    rows: list[dict] = []

    # ── market_daily: last completed session by 06:00 UTC next day ─────────
    md = _parse_date(db_fresh.get("market_daily_date"))
    exp_md = last_session
    grace_until = close_grace_until(last_session)
    ok = md is not None and md >= exp_md
    within_grace = md is not None and md >= cal.previous_trading_day(exp_md) and now < grace_until
    lag = cal.business_days_between(md, exp_md) if md else None
    rows.append(_verdict("market_daily", db_fresh.get("market_daily_date"), exp_md.isoformat(), ok, within_grace, "Stored closes include the last completed session." if ok else (f"Last completed session {exp_md.isoformat()} not yet stored; the daily refresh has until 06:00 UTC." if within_grace else f"Stored closes end {md.isoformat() if md else 'never'}; {lag} session(s) behind {exp_md.isoformat()}." if md else "No stored closes.")))
    if not ok and within_grace:
        rows[-1]["word"] = GRACE_WORD

    # ── asset_prices: allocation's stored price histories (fix/prelaunch-1) ──
    # Written by the full refresh, judged like market_daily against the last
    # completed session. Not a regime input, so never part of `overall`.
    # Present only when the caller reports the table's date (api/db.freshness,
    # validate_db); None there means the database predates the table.
    ap_known = "asset_prices_date" in db_fresh
    ap = _parse_date(db_fresh.get("asset_prices_date")) if ap_known else None
    ap_detail = ((watermarks or {}).get("asset_prices") or {}).get("detail")
    ap_src = f" Providers: {ap_detail}." if ap_detail else ""
    ap_missing = "Asset price histories are not stored in this database yet; the next full refresh stores them."
    if ap_known:
        ap_ok = ap is not None and ap >= exp_md
        ap_grace = ap is not None and ap >= cal.previous_trading_day(exp_md) and now < grace_until
        ap_lag = cal.business_days_between(ap, exp_md) if ap else None
        if ap is None:
            ap_reason = ap_missing
        elif ap_ok:
            ap_reason = f"Stored histories include the last completed session ({exp_md.isoformat()})." + ap_src
        elif ap_grace:
            ap_reason = f"Last completed session {exp_md.isoformat()} not yet stored; the full refresh has until 06:00 UTC." + ap_src
        else:
            ap_reason = f"Stored histories end {ap.isoformat()}; {ap_lag} session(s) behind {exp_md.isoformat()}." + ap_src
        rows.append(_verdict("asset_prices", db_fresh.get("asset_prices_date"), exp_md.isoformat(), ap_ok, ap_grace, ap_reason))
        if not ap_ok and ap_grace:
            rows[-1]["word"] = GRACE_WORD

    # ── desk_series: the Desk's daily series (desk/event-study, 2026-09-21) ──
    # Not a regime input, never in `overall`. With the per-series maxima
    # (api/db.freshness and validate_db both report them since desk/integration,
    # verifier V-06) the verdict is the inventory's own per-series rule over the
    # series the full refresh stores: the bond calendar for rates and spreads,
    # so the day after a bond-market holiday is not "behind", and a tier-2
    # series fetched by hand never pins it. Without them, the table-wide rule:
    # the oldest newest observation at least the session before the last
    # completed one (FRED posts next day).
    ds_known = "desk_series_date" in db_fresh
    if ds_known and "desk_series_latest" in db_fresh:
        by_id = db_fresh.get("desk_series_latest")
        ds_detail = ((watermarks or {}).get("desk_series") or {}).get("detail")
        ds_src = f" Series: {ds_detail}." if ds_detail else ""
        if by_id is None:
            rows.append(_verdict("desk_series", None, None, False, False,
                                 "The Desk's daily series are not stored in this database yet; the next full refresh stores them."))
        else:
            # desk/hardening: tier 1 decides the verdict; a tier-2 series behind
            # is named in the reason and never turns it (validate_db judges
            # this verdict in full mode, and tier 2 must never block a publish).
            specs = desk_refresh_specs()
            states = desk_series_states(stored=by_id, specs=specs, watermarks=watermarks, now=now)
            judged = [s for s, spec in zip(states, specs) if spec.get("tier", 1) <= 1]
            behind = [s for s in judged if s["state"] != "close"]
            reported = [s for s, spec in zip(states, specs) if spec.get("tier", 1) > 1 and s["state"] != "close"]
            dated = [s["as_of"] for s in judged if s["as_of"]]
            reason = ("Every tier-1 series the full refresh stores includes its newest print due (FRED posts next day)." + ds_src if not behind
                      else "Behind: " + " ".join(s["reason"] for s in behind))
            if reported:
                reason += " Tier 2, reported and not judged: " + " ".join(s["reason"] for s in reported)
            rows.append(_verdict("desk_series", min(dated) if dated else None, None, not behind, False, reason))
    elif ds_known:
        ds = _parse_date(db_fresh.get("desk_series_date"))
        ds_detail = ((watermarks or {}).get("desk_series") or {}).get("detail")
        ds_src = f" Series: {ds_detail}." if ds_detail else ""
        exp_ds = cal.previous_trading_day(exp_md)
        ds_ok = ds is not None and ds >= exp_ds
        ds_grace = ds is not None and ds >= cal.previous_trading_day(exp_ds) and now < grace_until
        ds_lag = cal.business_days_between(ds, exp_ds) if ds else None
        if ds is None:
            ds_reason = "The Desk's daily series are not stored in this database yet; the next full refresh stores them."
        elif ds_ok:
            ds_reason = f"Stored Desk series include {exp_ds.isoformat()} (FRED posts next day)." + ds_src
        elif ds_grace:
            ds_reason = f"Observation for {exp_ds.isoformat()} not yet stored; the full refresh has until 06:00 UTC." + ds_src
        else:
            ds_reason = f"Stored Desk series end {ds.isoformat()}; {ds_lag} session(s) behind {exp_ds.isoformat()}." + ds_src
        rows.append(_verdict("desk_series", db_fresh.get("desk_series_date"), exp_ds.isoformat(), ds_ok, ds_grace, ds_reason))
        if not ds_ok and ds_grace:
            rows[-1]["word"] = GRACE_WORD

    # ── market_intraday: 20 min in session, else last session close ─────────
    mi = _parse_dt(db_fresh.get("market_intraday_ts"), naive_tz=cal.NY)  # pipeline stamps ET wall time
    opening_word = None
    if session["is_open"]:
        # D7: one rule with the per-series state (intraday_in_session); the opening grace, where
        # yesterday's closing bar stands until the first bars land, is on time, no longer "delayed".
        status, _age = intraday_in_session(mi, now, today_ny)
        ok, delayed_ok = status in ("on_time", "opening"), status == "late"
        reason = ("Intraday bars are within 20 minutes." if status == "on_time"
                  else "The session opened under 30 minutes ago; the previous session's closing bar stands until the first bars land." if status == "opening"
                  else "Intraday bars are older than 20 minutes during the session." if delayed_ok
                  else "Intraday bars have stopped arriving during the session.")
        exp = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        opening_word = "Awaiting opening bars" if status == "opening" else None
    else:
        b = cal.session_bounds(last_session)
        close = b[1] if b else now
        ok = mi is not None and mi >= close - timedelta(minutes=15)
        delayed_ok = mi is not None and mi.date() >= cal.previous_trading_day(last_session)
        reason = "Intraday bars run to the last completed session's close." if ok else ("Intraday bars stop before the last completed session's close." if delayed_ok else "Intraday bars are more than one session behind.")
        exp = close.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows.append(_verdict("market_intraday", db_fresh.get("market_intraday_ts"), exp, ok, delayed_ok, reason))
    if opening_word:
        # D7 follow-up: the drawer shows this word in the neutral tone in place of the verdict, which stays
        # "current" (the four-word contract `overall` and validate_db read).
        rows[-1]["word"] = opening_word

    # ── news: 90 min on weekdays in US hours, 6 h otherwise ─────────────────
    np_ = _parse_dt(db_fresh.get("news_published_at"))
    ny_now = now.astimezone(cal.NY)
    business_hours = ny_now.weekday() < 5 and 6 <= ny_now.hour < 22
    sla = NEWS_SLA_MIN_WEEKDAY if business_hours else NEWS_SLA_MIN_OFFHOURS
    ok = np_ is not None and now - np_ <= timedelta(minutes=sla)
    delayed_ok = np_ is not None and now - np_ <= timedelta(hours=24)
    rows.append(_verdict("news", db_fresh.get("news_published_at"), (now - timedelta(minutes=sla)).strftime("%Y-%m-%dT%H:%M:%SZ"), ok, delayed_ok, f"Newest stored headline is within the {sla}-minute window." if ok else (f"Newest stored headline is older than {sla} minutes ({'US business hours' if business_hours else 'off-hours window'})." if delayed_ok else "No headline stored in the last 24 hours; the news pipeline is not running.")))

    # ── FRED daily series: within DAILY_TOLERANCE business days of the last business day ──
    # Treasury yields (DGS*) follow the bond-market calendar: no print exists
    # for Columbus Day or Veterans Day, so those days never count as missed.
    daily_rows = []
    for sid in DAILY_INPUTS:
        rates = sid.startswith("DGS")
        is_td = cal.is_bond_trading_day if rates else cal.is_trading_day
        prev_td = cal.previous_bond_trading_day if rates else cal.previous_trading_day
        between = cal.bond_business_days_between if rates else cal.business_days_between
        exp = prev_td(today_ny + timedelta(days=1)) if not is_td(today_ny) else prev_td(today_ny)
        if watermarks is None:
            r = by_series.get(sid)
            d = _parse_date(r.get("date")) if r else None
            lag = between(d, exp) if d else None
            ok = d is not None and lag is not None and lag <= DAILY_TOLERANCE
            delayed_ok = d is not None and lag is not None and lag <= 5
            daily_rows.append(_verdict(f"fred:{sid}", r.get("date") if r else None, exp.isoformat(), ok, delayed_ok, f"{sid} is {lag} business day(s) behind the last business day (FRED posts next day)." if d else f"{sid} has no stored observations."))
            continue
        wm = watermarks.get(f"fred:{sid}") or {}
        d = _parse_date(wm.get("last_obs"))
        if d is None:
            daily_rows.append(_verdict(f"fred:{sid}", None, exp.isoformat(), False, False, f"{sid}: observation date not recorded yet; the refresh that writes source watermarks has not run."))
            continue
        lag = between(d, exp)
        ok, delayed_ok = lag <= DAILY_TOLERANCE, lag <= 5
        checked = _parse_dt(wm.get("checked_at"))
        if ok:
            reason = f"{sid} observed {d.isoformat()}; {lag} business day(s) behind {exp.isoformat()} (FRED posts next day)."
        elif checked is not None and now - checked <= timedelta(hours=36):
            reason = f"{sid}: fetched {checked.strftime('%Y-%m-%d %H:%M')}Z, no new observation since {d.isoformat()} ({lag} business day(s) behind {exp.isoformat()})."
        else:
            seen = checked.strftime('%Y-%m-%d') if checked else "never"
            reason = f"{sid}: not checked since {seen}; the refresh has missed cycles (newest observation {d.isoformat()}, {lag} business day(s) behind)."
        daily_rows.append(_verdict(f"fred:{sid}", d.isoformat(), exp.isoformat(), ok, delayed_ok, reason))
    rows.extend(daily_rows)

    # ── monthly regime inputs: publication calendar ─────────────────────────
    inputs = []
    blockers = []
    for sid, meta in MONTHLY_INPUTS.items():
        r = by_series.get(sid)
        d = _parse_date(r.get("date")) if r else None
        exp = expected_month(sid, now, releases)
        latest_month = date(d.year, d.month, 1) if d else None
        ok = latest_month is not None and latest_month >= exp
        delayed_ok = latest_month is not None and latest_month >= cal.month_add(exp, -1)
        row = _verdict(f"fred:{sid}", r.get("date") if r else None, exp.isoformat(), ok, delayed_ok, f"{meta['label']} for {exp.strftime('%b %Y')} is the latest print due by today." if ok else (f"{meta['label']} print for {exp.strftime('%b %Y')} is published but not stored yet." if delayed_ok else f"{meta['label']} is more than one release behind."))
        # design F: within the neutral wait the verdict stays "delayed" (overall, validate_db, the smoke check) and the
        # drawer prints the word in the neutral tone in its place, as GRACE_WORD does for the daily closes.
        if (not ok and delayed_ok and latest_month == cal.month_add(exp, -1)
                and ((awaiting_refresh(sid, exp, now, releases, (watermarks or {}).get(f"fred:{sid}"), attempts,
                                       newest_fred_check(watermarks)) or {}).get("outcome") == "waiting")):
            row["word"] = AWAITING_WORD
        rows.append(row)
        inputs.append({"series": sid, "label": meta["label"], "latest_month": latest_month.isoformat() if latest_month else None, "expected_month": exp.isoformat(), "verdict": row["verdict"]})

    # ── regime: latest complete common feature month ────────────────────────
    reg = _parse_date(db_fresh.get("regimes_date"))
    reg_month = date(reg.year, reg.month, 1) if reg else None
    available_months = [date.fromisoformat(i["latest_month"]) for i in inputs if i["latest_month"]]
    for sid in DAILY_INPUTS:
        r = by_series.get(sid)
        if watermarks is not None:
            d = _parse_date((watermarks.get(f"fred:{sid}") or {}).get("last_obs"))
        else:
            d = _parse_date(r.get("date")) if r else None
        if d:
            # A daily series counts for a month once its last trading day is in
            # (FRED daily series end on business days, not calendar days).
            last_td = cal.previous_trading_day(_month_end(d) + timedelta(days=1))
            complete = date(d.year, d.month, 1) if d >= last_td else cal.month_add(date(d.year, d.month, 1), -1)
            available_months.append(complete)
    common_month = min(available_months) if available_months else None
    expected_regime_month = min(expected_month(s, now, releases) for s in MONTHLY_INPUTS)
    # Blockers: every monthly input whose latest stored month is the common
    # (slowest) month explains why the regime cannot advance. The cause is
    # either the publication calendar (nothing newer exists yet) or a print
    # that is public but not stored (the refresh is behind).
    for i in inputs:
        lm = date.fromisoformat(i["latest_month"]) if i["latest_month"] else None
        exp_m = date.fromisoformat(i["expected_month"])
        if lm is None:
            blockers.append({**{k: i[k] for k in ("series", "label", "latest_month", "expected_month")}, "cause": "no observations stored"})
        elif common_month is not None and lm <= common_month:
            cause = "publication calendar" if lm >= exp_m else "print published but not stored — refresh needed"
            blockers.append({**{k: i[k] for k in ("series", "label", "latest_month", "expected_month")}, "cause": cause})
    reg_ok = reg_month is not None and reg_month >= expected_regime_month
    reg_delayed = reg_month is not None and reg_month >= cal.month_add(expected_regime_month, -1)
    reg_reason = (
        f"Regime month {reg_month.strftime('%b %Y')} is the latest complete common feature month." if reg_ok and reg_month
        else (f"Regime month {reg_month.strftime('%b %Y')}; {expected_regime_month.strftime('%b %Y')} is due — see blockers." if reg_month else "No regime rows.")
    )
    rows.append(_verdict("regime", db_fresh.get("regimes_date"), expected_regime_month.isoformat(), reg_ok, reg_delayed, reg_reason))
    sig = _parse_date(db_fresh.get("signals_date"))
    sig_month = date(sig.year, sig.month, 1) if sig else None
    sig_ok = sig_month is not None and sig_month >= expected_regime_month
    sig_delayed = sig_month is not None and sig_month >= cal.month_add(expected_regime_month, -1)
    rows.append(_verdict("signals", db_fresh.get("signals_date"), expected_regime_month.isoformat(), sig_ok, sig_delayed, "Signals follow the regime month." if sig_ok else (f"Signals month {sig_month.strftime('%b %Y')} is one cycle behind." if sig_delayed and sig_month else ("Signals are more than one cycle behind." if sig_month else "No signal rows."))))

    # ── live relay (EODHD) ──────────────────────────────────────────────────
    if relay:
        feeds = relay.get("feeds", {})
        stale = relay.get("feed_stale", {})
        us_state = feeds.get("us")
        if not relay.get("token_configured"):
            rows.append(_verdict("live_quotes", None, None, False, False, "EODHD_API_TOKEN is not configured on this server; quotes are stored closes only."))
        else:
            live_ok = us_state == "open" and not stale.get("us") and session["is_open"]
            delayed_ok = us_state in ("open", "connecting", "closed") and not session["is_open"]
            # BH2: the US feed dates itself from the last US quote, not from the
            # arrival of any frame on that socket (acks and heartbeats land at
            # the weekend too). Older payloads without tick stamps fall back.
            last = (relay.get("feed_last_tick_at") or {}).get("us") or (relay.get("feed_last_frame_at") or {}).get("us")
            rows.append(_verdict("live_quotes", last, None, live_ok, delayed_ok or (us_state == "open" and not session["is_open"]), "EODHD US feed is open and ticking." if live_ok else ("US session is closed; the last tick stands as the closing print." if not session["is_open"] else f"US feed state is {us_state}; ticks are not arriving." )))
        vix_state = feeds.get("vix")
        vix_late = bool(stale.get("vix"))  # D7: three polls missed at the poll's cadence (api/stream.py)
        rows.append(_verdict("vix_delayed", (relay.get("feed_last_frame_at") or {}).get("vix"), None, vix_state == "rest" and not vix_late,
                             vix_state == "rest" or vix_state in ("closed",),
                             ("The VIX poll is late: no answer for three polls at its cadence." if vix_late else "VIX polls the delayed REST quote every 60 s in the US session and every 30 minutes outside it (15–20 min delay by source).") if vix_state == "rest" else "VIX poll is not running."))

    # A stamp ahead of the clock is a fault (runner clock, parser), not freshness.
    horizon = now + timedelta(days=2)
    for r in rows:
        stamp = _parse_dt(r["latest"]) if r["latest"] else None
        if stamp is not None and stamp > horizon:
            r["verdict"] = "unavailable"
            r["reason"] = f"Future-dated stamp {r['latest']} (clock or parse fault); not trusted."

    # ── per-series states (B3) ──────────────────────────────────────────────
    series: list[dict] = []
    for sid in SERIES_REGISTRY:
        stored = by_series.get(sid)
        series.append(fred_series_state(sid, today_ny=today_ny, stored_date=stored.get("date") if stored else None,
                                        watermark=(watermarks or {}).get(f"fred:{sid}"), now=now, releases=releases,
                                        awaiting=True, attempts=attempts, newest_check=newest_fred_check(watermarks)))
    md_str = md.isoformat() if md else None
    md_cycles = cal.business_days_between(md, exp_md) if md else None
    # D7 follow-up: within the D4 grace (the previous session's close, before the full refresh's deadline) the
    # stored close is on time, "Close · <T-1>" in the neutral tone, as the drawer's verdict says "delayed".
    md_on_time = md is not None and (md >= exp_md or within_grace)
    series.append(_state("market_daily", "Daily closes (stored)", "market", "daily", md_str,
                         "unknown" if md is None else ("close" if md_on_time else "stale"), cycles_behind=0 if md_on_time else md_cycles,
                         reason="No stored closes." if md is None else (f"Stored provider close of {md_str}, the last completed session." if md >= exp_md
                                else f"Stored provider close of {md_str}; the last completed session ({exp_md.isoformat()}) is stored by the full refresh, which has until 06:00 UTC." if within_grace
                                else f"Newest stored close {md_str} is {md_cycles} session(s) older than the last completed session ({exp_md.isoformat()}).")))
    if mi is None:
        series.append(_state("market_intraday", "Intraday bars (stored)", "market", "5min", None, "unknown", reason="No stored intraday bars."))
    else:
        mi_et = mi.astimezone(cal.NY).strftime("%Y-%m-%d %H:%M:%S")
        if session["is_open"]:
            status, age = intraday_in_session(mi, now, today_ny)
            if status == "opening":
                series.append(_state("market_intraday", "Intraday bars (stored)", "market", "5min", mi_et, "close", cycles_behind=0,
                                     reason="The session opened under 30 minutes ago; the newest bar is the previous session's close."))
            elif status in ("on_time", "late"):
                series.append(_state("market_intraday", "Intraday bars (stored)", "market", "5min", mi_et, "delayed",
                                     delay_min=age, cycles_behind=0, late=status == "late",
                                     reason=f"Newest bar {mi_et} ET, {age} min old" + ("." if status == "on_time" else f", past the {INTRADAY_ON_TIME_MIN}-minute window.")))
            else:
                series.append(_state("market_intraday", "Intraday bars (stored)", "market", "5min", mi_et, "stale", delay_min=age,
                                     reason=f"Bars stopped arriving {age} min ago during the session."))
        else:
            b = cal.session_bounds(last_session)
            closed_ok = b is not None and mi >= b[1] - timedelta(minutes=15)
            series.append(_state("market_intraday", "Intraday bars (stored)", "market", "5min", mi_et, "close" if closed_ok else "stale",
                                 cycles_behind=0 if closed_ok else 1,
                                 reason="Bars run to the last completed session's close." if closed_ok else "Bars stop before the last completed session's close."))
    if ap_known:
        ap_str = ap.isoformat() if ap else None
        ap_cycles = cal.business_days_between(ap, exp_md) if ap else None
        if ap is None:
            series.append(_state("asset_prices", "Asset price histories (stored)", "market", "daily", None, "unknown", reason=ap_missing))
        elif ap >= exp_md:
            series.append(_state("asset_prices", "Asset price histories (stored)", "market", "daily", ap_str, "close", cycles_behind=0,
                                 reason=f"Allocation's price histories run to {ap_str}, the last completed session." + ap_src))
        elif ap_grace:  # D7 follow-up: within the D4 grace, on time ("Close · <T-1>"), as the drawer says "delayed"
            series.append(_state("asset_prices", "Asset price histories (stored)", "market", "daily", ap_str, "close", cycles_behind=0,
                                 reason=f"Allocation's price histories run to {ap_str}; the last completed session ({exp_md.isoformat()}) "
                                        "is stored by the full refresh, which has until 06:00 UTC." + ap_src))
        else:
            series.append(_state("asset_prices", "Asset price histories (stored)", "market", "daily", ap_str, "stale", cycles_behind=ap_cycles,
                                 reason=f"Allocation's price histories end {ap_str}, {ap_cycles} session(s) older than the last completed session ({exp_md.isoformat()})." + ap_src))
    # desk/cap-weight: present only when the caller reports the oldest stored read (api/db.freshness, validate_db)
    if "share_counts_as_of" in db_fresh:
        series.append(share_counts_state(db_fresh.get("share_counts_as_of"), today_ny=today_ny,
                                         watermark=(watermarks or {}).get("share_counts"),
                                         stored_rows=db_fresh.get("share_counts_rows")))
    if relay:
        feeds = relay.get("feeds", {})
        us, vix = feeds.get("us"), feeds.get("vix")
        last_us = (relay.get("feed_last_tick_at") or {}).get("us") or (relay.get("feed_last_frame_at") or {}).get("us")
        if not relay.get("token_configured") or us is None:
            st, why = "unknown", "The live relay is not configured on this server; quotes are stored closes."
        elif us == "connecting":
            st, why = "unknown", "The live feed is still connecting; freshness is unknown until the first tick."
        elif not session["is_open"]:
            st, why = "close", "US session is closed; the last tick stands as the closing print."
        elif us == "open" and not (relay.get("feed_stale") or {}).get("us"):
            st, why = "live", "Streaming during the session."
        else:
            st, why = "stale", f"US feed state is {us}; ticks are not arriving."
        series.append(_state("live_quotes", "Live quotes (EODHD relay)", "live", "tick", last_us, st, delay_min=0 if st == "live" else None, reason=why))
        if vix == "rest":
            # D7: the 15-minute delay is the source's, expected; amber only when the poll itself is late.
            vix_late = bool((relay.get("feed_stale") or {}).get("vix"))
            series.append(_state("vix_delayed", "VIX (delayed poll)", "live", "60s", (relay.get("feed_last_frame_at") or {}).get("vix"),
                                 "delayed", delay_min=15, late=vix_late,
                                 reason="The VIX poll is late: no answer for three polls at its cadence." if vix_late
                                 else "VIX polls the delayed REST quote every 60 s in the US session and every 30 minutes outside it (15-20 min delay by source)."))
        else:
            series.append(_state("vix_delayed", "VIX (delayed poll)", "live", "60s", None, "unknown",
                                 reason="The VIX poll is connecting." if vix == "connecting" else "The VIX poll is not running."))

    model_feeds = {"regime", "signals", "market_daily"} | {f"fred:{s}" for s in list(MONTHLY_INPUTS) + DAILY_INPUTS}
    order = {"current": 0, "delayed": 1, "stale": 2, "unavailable": 3}
    worst = max((order[r["verdict"]] for r in rows if r["feed"] in model_feeds), default=0)
    overall = ["current", "delayed", "stale", "unavailable"][worst]

    return {
        **{k: db_fresh.get(k) for k in ("regimes_date", "signals_date", "market_daily_date", "market_intraday_ts", "news_published_at", "raw_series_date")},
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall": overall,
        "session": session,
        "sla": rows,
        "series": series,
        "regime": {
            "latest_month": reg_month.isoformat() if reg_month else None,
            "expected_month": expected_regime_month.isoformat(),
            "common_feature_month": common_month.isoformat() if common_month else None,
            "inputs": inputs,
            "blockers": blockers,
        },
        "bootstrap": bootstrap or {},
        "relay": {k: relay.get(k) for k in ("feeds", "feed_stale", "degraded", "degraded_reasons", "token_configured") if relay and k in relay} if relay else None,
    }


def _month_end(d: date) -> date:
    return cal.month_add(date(d.year, d.month, 1), 1) - timedelta(days=1)

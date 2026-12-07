"""src/fetch_ebp.py — the Federal Reserve Board's excess bond premium (EBP).

Recession model revision (plan v2, approved by the owner 2026-12-02): the model
reads the Gilchrist–Zakrajšek excess bond premium, which the Board publishes as
one CSV (columns date, gz_spread, ebp, est_prob; monthly from 1973-01) beside
its FEDS Note. It is not on FRED.

The Board re-estimates the whole history every month, so the stored history is
replaced whole, never merged: a merge would keep months from an older estimate
beside months from a newer one. The replacement happens only after the new file
passes every check below, inside one transaction, so a bad or partial download
leaves the stored history exactly as it was. A failed download or check is
recorded in source_watermarks (source "board:EBP") with the reason; the refresh
goes on, and the recession model falls back to its all-FRED version once the
stored months are too old (src/analytics/recession.py, EBP_MAX_LAG_MONTHS).

Stdlib only, like src/watermarks.py.
"""

from __future__ import annotations

import csv
import io
import math
import sqlite3
import urllib.request
from datetime import date, datetime, timezone

from src import watermarks

EBP_URL = "https://www.federalreserve.gov/econres/notes/feds-notes/ebp_csv.csv"
SERIES_ID = "EBP"
WATERMARK = "board:EBP"
# The Board's server refuses Python's default user agent (HTTP 403).
USER_AGENT = "macro-regime-radar/1.0 (monthly refresh)"
REQUIRED_COLUMNS = ("date", "ebp")
FIRST_MONTH_BY = "1973-01-01"   # the model's sample needs the premium from 1973-01
MIN_ROWS = 600                  # 1973-01 to 2026-10 is 646 months
# A file whose newest month is more than this many months before the current
# month is stale; it is not stored over the history it would replace (the
# model's own staleness rule uses the same number).
MAX_LAG_MONTHS = 3
TIMEOUT_S = 60


class EbpFileError(ValueError):
    """The downloaded file fails a check; the message says which."""


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def parse(text: str, *, today: date | None = None) -> list[tuple[str, float]]:
    """The file's (YYYY-MM-01, ebp) rows, oldest first, after every check:
    the columns are present; every date is the first of a month, unique and
    consecutive (no month missing); every value is finite; the history starts
    by FIRST_MONTH_BY, has at least MIN_ROWS months, and its newest month is
    at most MAX_LAG_MONTHS before the current month. Raises EbpFileError."""
    today = today or date.today()
    reader = csv.DictReader(io.StringIO(text))
    cols = [c.strip() for c in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED_COLUMNS if c not in cols]
    if missing:
        raise EbpFileError(f"missing column(s) {', '.join(missing)}; the file has {', '.join(cols) or 'no header'}")
    rows: list[tuple[str, float]] = []
    for i, raw in enumerate(reader, start=2):
        rec = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        try:
            d = datetime.strptime(rec["date"], "%Y-%m-%d").date()
        except ValueError:
            raise EbpFileError(f"line {i}: date {rec['date']!r} is not YYYY-MM-DD") from None
        if d.day != 1:
            raise EbpFileError(f"line {i}: date {d.isoformat()} is not the first of a month")
        try:
            v = float(rec["ebp"])
        except ValueError:
            raise EbpFileError(f"line {i}: ebp {rec['ebp']!r} is not a number") from None
        if not math.isfinite(v):
            raise EbpFileError(f"line {i}: ebp {rec['ebp']!r} is not finite")
        rows.append((d.isoformat(), v))
    if len(rows) < MIN_ROWS:
        raise EbpFileError(f"{len(rows)} rows; at least {MIN_ROWS} expected")
    rows.sort()
    dates = [date.fromisoformat(d) for d, _ in rows]
    for prev, cur in zip(dates, dates[1:]):
        step = _months_between(prev, cur)
        if step == 0:
            raise EbpFileError(f"month {cur.isoformat()[:7]} appears twice")
        if step != 1:
            raise EbpFileError(f"months missing between {prev.isoformat()[:7]} and {cur.isoformat()[:7]}")
    if rows[0][0] > FIRST_MONTH_BY:
        raise EbpFileError(f"starts {rows[0][0][:7]}; the model needs it from {FIRST_MONTH_BY[:7]}")
    lag = _months_between(dates[-1], date(today.year, today.month, 1))
    if lag > MAX_LAG_MONTHS:
        raise EbpFileError(f"newest month {rows[-1][0][:7]} is {lag} months before {today.strftime('%Y-%m')} "
                           f"(more than {MAX_LAG_MONTHS})")
    if lag < 0:
        raise EbpFileError(f"newest month {rows[-1][0][:7]} is after the current month")
    return rows


def download(url: str = EBP_URL, timeout: float = TIMEOUT_S) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URL)
        return resp.read().decode("utf-8-sig")


def store(conn: sqlite3.Connection, rows: list[tuple[str, float]], *, now: datetime | None = None) -> None:
    """Replace the stored EBP history with `rows` and record the watermark, in
    one transaction (the caller's connection; committed here)."""
    fetched_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    try:
        conn.execute("DELETE FROM raw_series WHERE series_id = ?", (SERIES_ID,))
        conn.executemany(
            "INSERT INTO raw_series (series_id, date, value, fetched_at) VALUES (?, ?, ?, ?)",
            [(SERIES_ID, d, v, fetched_at) for d, v in rows],
        )
        watermarks.record(conn, WATERMARK, rows[-1][0], rows[-1][1], now=now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def refresh(conn: sqlite3.Connection, *, fetch=download, today: date | None = None,
            now: datetime | None = None) -> dict:
    """Download, check and store the premium. Never raises: a failure keeps
    the stored history, records the reason in the watermark and is returned
    as {"ok": False, "reason": ...}."""
    try:
        rows = parse(fetch(), today=today)
    except Exception as exc:  # network, HTTP, decoding or a failed check
        reason = f"{type(exc).__name__}: {exc}"
        try:
            watermarks.record(conn, WATERMARK, None, status="error", detail=reason[:500], now=now)
            conn.commit()
        except Exception:
            conn.rollback()
        return {"ok": False, "reason": reason}
    store(conn, rows, now=now)
    return {"ok": True, "rows": len(rows), "first": rows[0][0], "last": rows[-1][0]}


def main() -> int:
    from src.utils.db import get_connection

    conn = get_connection()
    try:
        out = refresh(conn)
    finally:
        conn.close()
    if out["ok"]:
        print(f"[ebp] stored {out['rows']} months, {out['first'][:7]} to {out['last'][:7]}.")
    else:
        print(f"[ebp] WARNING: excess bond premium not updated ({out['reason']}); the stored history is kept.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

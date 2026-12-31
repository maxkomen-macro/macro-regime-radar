"""api/sector_moves.py — the Markets sector heatmap's moves (worker item `sector_moves`).

The Markets screen's heatmap once read the four sector ETFs the daily tape
stores in `market_daily` (XLF, XLE, XLI, XLK). All eleven SPDR sector ETFs are
in `asset_prices`, stored by the full refresh for the Desk (desk/fill-etf), so
this item serves each one's newest moves from there, rebuilt with every
generation (no compute on the request path).

It reads through the Desk's ETF store (`api/desk_items_etf.Store`: the
engine's `load_level`, nothing after the generation's as-of, every series
aligned on the XNYS session calendar, a session without a valid close a gap
that is never filled). Rules:

- `as_of` is the newest XNYS session on which any of the eleven holds a close.
  Every move is read on that one session, so all tiles describe the same day.
- One-day move: close(as_of) / close(previous session) − 1, in percent, on the
  adjusted closes `asset_prices` stores (simple return, the unit the tiles
  printed before). Null with the reason when either close is missing.
- One-week move: close(as_of) / close(five sessions earlier) − 1, the same way
  (the five-row lag `/api/market/daily` uses, here on the session calendar).
- Every served move carries the closes and dates it was computed from, so a
  number on screen can be traced to two stored rows; every null move carries
  its own reason (`reason_1d`, `reason_1w`), one per horizon (review F2).
- A stored series with no valid close (none of its rows a finite, positive
  close on an XNYS session) says so for both horizons, whether or not any
  other sector sets the session. That includes a symbol whose stored rows
  the engine's reader sets aside before alignment (a value that is not a
  number, a malformed date: `load_level` then answers NotStored), counted
  here from the table itself (re-check F2a); "not stored in this database"
  only when the table holds no row of it.

Stdlib at import; the store pulls numpy, pandas and the engine at the point of
use. The connection is closed in a `finally`.
"""

from __future__ import annotations

from typing import Any

SOURCE = "asset_prices"
WEEK_SESSIONS = 5


def _move(store: Any, key: str, t: int, back: int) -> dict:
    """close(t) / close(t − back) − 1 in percent, with the closes and dates it reads, or null with why."""
    i = t - back
    a, b = store.close(key, t), store.close(key, i)
    out = {"from_date": store.iso[i] if i >= 0 else None, "from_close": b, "ret": None, "reason": None}
    if a is None or b is None:
        out["reason"] = store.gap_reason(key, t if a is None else i)
        return out
    out["ret"] = (a / b - 1.0) * 100.0
    return out


def _stored_rows(conn: Any, symbols: list[str]) -> dict[str, int]:
    """The daily rows `asset_prices` holds for each symbol, whatever their
    values (re-check F2a); empty without the table or without symbols."""
    if not symbols or not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'asset_prices'").fetchone():
        return {}
    marks = ",".join("?" * len(symbols))
    return dict(conn.execute(f"SELECT symbol, COUNT(*) FROM asset_prices WHERE interval = '1d' AND symbol IN ({marks}) "
                             "GROUP BY symbol", symbols).fetchall())


def sector_moves(ctx: dict | None = None) -> dict:
    """The sector_moves item: each of the eleven sector ETFs' newest one-day and
    one-week moves on one session, in the registry's order."""
    from api.desk_items_etf import SECTOR_KEYS, Store, no_valid_close, provider_words
    from api.desk_items_macro import _connect
    from src.desk import event_study as es
    from src.desk import series as registry

    cutoff = es.resolve_as_of(None, es.DB_PATH)
    conn = _connect()
    try:
        store = Store(conn, list(SECTOR_KEYS), cutoff)
        stored_rows = _stored_rows(conn, [registry.get(k).series_id for k in store.missing])
    finally:
        conn.close()
    newest = [i for k in SECTOR_KEYS if (i := store.newest(k)) is not None]
    t = max(newest) if newest else None
    rows = []
    for tick, name, _short, _group in registry.SECTOR_ETFS:
        key = tick.lower()
        row: dict[str, Any] = {"symbol": tick, "name": name, "date": None, "close": None,
                               "providers": [], "ret_1d": None, "prev_date": None, "prev_close": None,
                               "ret_1w": None, "week_date": None, "week_close": None,
                               "reason_1d": None, "reason_1w": None}
        if not store.has(key) and stored_rows.get(tick, 0):
            n = stored_rows[tick]
            row["reason_1d"] = row["reason_1w"] = (
                f"no valid close among its {n} stored {'row' if n == 1 else 'rows'} (each must be a finite, positive close on an XNYS session)")
        elif not store.has(key):
            row["reason_1d"] = row["reason_1w"] = "not stored in this database"
        elif store.newest(key) is None or t is None:
            row["reason_1d"] = row["reason_1w"] = no_valid_close(store, key)
        else:
            day, week = _move(store, key, t, 1), _move(store, key, t, WEEK_SESSIONS)
            close = store.close(key, t)
            row.update({"date": store.iso[t] if close is not None else None, "close": close,
                        "providers": provider_words(store.providers_of([key])),
                        "ret_1d": day["ret"], "prev_date": day["from_date"], "prev_close": day["from_close"],
                        "ret_1w": week["ret"], "week_date": week["from_date"], "week_close": week["from_close"],
                        "reason_1d": day["reason"], "reason_1w": week["reason"]})
        rows.append(row)
    return {
        "as_of": store.iso[t] if t is not None else None,
        "source": SOURCE,
        "providers": provider_words(store.providers_of(SECTOR_KEYS)),
        "sectors": rows,
    }

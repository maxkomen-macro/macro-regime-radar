"""Market-data orchestration, FRED never routed here (2026-09-06).

On-demand symbol lookups (search, profile, candles, corporate actions,
options, ticks) are EODHD only: the API process never calls Yahoo
(fix/prelaunch-1). When EODHD cannot answer, the caller gets a typed,
disclosed error ({detail, kind, provider, retryable}) instead of a silent
second source. Yahoo survives in exactly one place, daily_history(...,
allow_yahoo=True), which only the refresh pipeline calls to store
allocation's price histories, and which says in its envelope which provider
supplied each series.

Every function returns a normalized envelope carrying provider, fetched_at,
market timestamp, live/delayed, fallback_used and fallback_reason. A series
never mixes providers, retries are bounded in the client, caches are keyed
single-flight with TTL and size limits, and nothing here writes to SQLite.
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from api import calendar as cal
from api.providers import eodhd as eod
from api.providers import finnhub as fh
from api.providers import quota
from api.providers import entitlements
from api.providers import yf
from api.providers.cache import KeyedTTLCache
from api.providers.errors import (
    EmptyResult,
    MalformedResponse,
    MissingToken,
    ProviderError,
    RateLimited,
    Unauthorized,
    UnknownSymbol,
    UnsupportedInstrument,
)
from api.providers.symbols import Instrument, SymbolError, from_eodhd_hit, parse

log = logging.getLogger("mrr.providers.market")

# ── configuration ─────────────────────────────────────────────────────────────


def _load_token() -> str | None:
    """EODHD_API_TOKEN from the environment, else the repo-root .env (the same
    rule api/stream.py uses). Never logged, never returned to a client."""
    tok = os.environ.get("EODHD_API_TOKEN")
    if tok:
        return tok.strip() or None
    env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    try:
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line.startswith("EODHD_API_TOKEN=") and not line.startswith("#"):
                return line.split("=", 1)[1].strip().strip("\"'") or None
    except OSError:
        pass
    return None


_client: eod.EodhdClient | None = None


def client() -> eod.EodhdClient:
    global _client
    if _client is None:
        _client = eod.EodhdClient(_load_token())
    return _client


def set_client_for_tests(c: eod.EodhdClient | None) -> None:
    global _client
    _client = c
    clear_caches()


# Upstream concurrency ceiling: the FastAPI worker pool must never be eaten by
# provider round trips. Non-blocking acquire → callers get RateLimited fast.
_slots = threading.BoundedSemaphore(int(os.environ.get("PROVIDER_MAX_CONCURRENCY", "8")))


def _with_slot(fn: Callable[[], Any]) -> Any:
    if not _slots.acquire(blocking=False):
        raise RateLimited("api", "The market-data layer is busy; retry in a moment.")
    try:
        return fn()
    finally:
        _slots.release()


# ── caches (bounded, single-flight) ───────────────────────────────────────────

_search_cache = KeyedTTLCache(3600.0, 256)
_identity_cache = KeyedTTLCache(24 * 3600.0, 512)
_profile_cache = KeyedTTLCache(45.0, 256)
_candles_cache = KeyedTTLCache(900.0, 512)
_actions_cache = KeyedTTLCache(6 * 3600.0, 256)
_exp_cache = KeyedTTLCache(3600.0, 128)
_chain_cache = KeyedTTLCache(900.0, 256)
_ticks_cache = KeyedTTLCache(30.0, 64)
# Fundamentals change at most once a day; the quote beside them refreshes
# every 45 s, so they get their own long-lived cache (launch-1). A failure is
# remembered only briefly, so an outage does not blank the panel for half a day.
FUNDAMENTALS_TTL = 12 * 3600.0
FUNDAMENTALS_RETRY_TTL = 300.0
_fundamentals_cache = KeyedTTLCache(FUNDAMENTALS_TTL, 512)
RANGE_TTL = {"1D": 60.0, "5D": 120.0, "1M": 300.0}
_RANGE_TTL = RANGE_TTL
# The profile's two EODHD calls (delayed quote, identity from the search
# index) run side by side (fix/prelaunch-1, 4d); created on first use.
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mrr-provider")
        return _pool


def clear_caches() -> None:
    for c in (_search_cache, _identity_cache, _profile_cache, _candles_cache, _actions_cache, _exp_cache, _chain_cache, _ticks_cache, _fundamentals_cache, _daily_cache, _prev_close_cache, _split_factor_cache):
        c.clear()
    # the Options Finder's (design F3): its chain windows
    _window_cache.clear()
    # desk/basket-study (P1a): the basket study's daily closes since 1995
    _study_cache.clear()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts_iso(unix_seconds: float | int | None) -> str | None:
    if unix_seconds is None:
        return None
    return datetime.fromtimestamp(float(unix_seconds), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _f(x: Any) -> float | None:
    if x is None or x == "":
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


# ── candle ranges ─────────────────────────────────────────────────────────────

RANGES: dict[str, dict[str, Any]] = {
    "1D": {"kind": "intraday", "interval": "5m", "lookback_days": 4, "yf": ("1d", "5m"), "session_only": True},
    "5D": {"kind": "intraday", "interval": "5m", "lookback_days": 9, "yf": ("5d", "15m")},
    "1M": {"kind": "intraday", "interval": "1h", "lookback_days": 32, "yf": ("1mo", "1h")},
    "6M": {"kind": "eod", "period": "d", "lookback_days": 183, "yf": ("6mo", "1d")},
    "1Y": {"kind": "eod", "period": "d", "lookback_days": 366, "yf": ("1y", "1d")},
    # desk/books: two years of daily bars, so a 200-day average has history across a one-year
    # chart (Basket & Hedge), and desk/usability's Technicals for any US stock (the 1-year return,
    # RSI). Completed sessions only, cached per ticker per New York session.
    "2Y": {"kind": "eod", "period": "d", "lookback_days": 731, "yf": ("2y", "1d")},
    "5Y": {"kind": "eod", "period": "w", "lookback_days": 1830, "yf": ("5y", "1wk")},
    "MAX": {"kind": "eod", "period": "m", "lookback_days": None, "yf": ("max", "1mo")},
}
INTERVAL_LABEL = {"d": "1d", "w": "1wk", "m": "1mo"}


def _eodhd_candles(inst: Instrument, range_key: str) -> tuple[list[dict], str]:
    spec = RANGES[range_key]
    c = client()
    if spec["kind"] == "eod":
        today = datetime.now(timezone.utc).date()
        from_ = (today - timedelta(days=spec["lookback_days"])).isoformat() if spec["lookback_days"] else None
        rows = c.eod(inst.eodhd, from_=from_, to=today.isoformat(), period=spec["period"])
        bars: list[dict] = []
        for r in rows:
            close = _f(r.get("close"))
            date = r.get("date")
            if close is None or not date:
                continue
            adj = _f(r.get("adjusted_close"))
            factor = (adj / close) if (adj and close) else 1.0

            def a(v: Any) -> float | None:
                x = _f(v)
                return round(x * factor, 6) if x is not None else None

            bars.append(
                {
                    "ts": f"{date}T00:00:00Z",
                    "open": a(r.get("open")),
                    "high": a(r.get("high")),
                    "low": a(r.get("low")),
                    "close": round(close * factor, 6),
                    "volume": _f(r.get("volume")),
                    # EODHD's own close, unadjusted: with the day's volume, the dollars traded that
                    # day (Basket & Hedge's liquidity). Not part of the served candle shape.
                    "close_raw": close,
                    # Whether EODHD served an adjusted close for the bar; without one the bar's prices are
                    # its raw ones (Codex R-07: the basket never reads such a bar). Not served either.
                    "adjusted": adj is not None and adj > 0,
                }
            )
        return bars, INTERVAL_LABEL[spec["period"]]
    now = int(datetime.now(timezone.utc).timestamp())
    from_ts = now - spec["lookback_days"] * 86400
    rows = c.intraday(inst.eodhd, interval=spec["interval"], from_ts=from_ts, to_ts=now)
    bars = []
    for r in rows:
        close = _f(r.get("close"))
        ts = r.get("timestamp")
        if close is None or ts is None:
            continue
        bars.append(
            {
                "ts": _ts_iso(ts),
                "open": _f(r.get("open")),
                "high": _f(r.get("high")),
                "low": _f(r.get("low")),
                "close": close,
                "volume": _f(r.get("volume")),
            }
        )
    if spec.get("session_only") and bars:
        last_day = bars[-1]["ts"][:10]
        bars = [b for b in bars if b["ts"][:10] == last_day]
    return bars, spec["interval"]


def _candles_compute(inst: Instrument, range_key: str) -> dict:
    """One EODHD fetch of a candle series. EODHD's failure is the answer,
    typed: the API never calls Yahoo (fix/prelaunch-1)."""
    family = "intraday" if RANGES[range_key]["kind"] == "intraday" else "historical"
    blocked = entitlements.is_blocked(family)
    if blocked is not None:
        raise Unauthorized(eod.PROVIDER, blocked.reason, status=blocked.status)
    try:
        bars, interval = _with_slot(lambda: _eodhd_candles(inst, range_key))
    except ProviderError as exc:
        if exc.kind in ("unauthorized", "missing_token"):
            entitlements.record_live(family, False, exc.status, f"{exc.kind}: {exc.public}")
        if exc.kind == "unknown_symbol":
            raise UnknownSymbol("api", f"No listing found for '{inst.canonical}' on EODHD.", status=exc.status, detail=repr(exc)) from exc
        raise
    entitlements.record_live(family, True, 200, "ok")
    if not bars:
        raise EmptyResult(eod.PROVIDER, f"EODHD holds no {range_key} bars for {inst.canonical}.")
    return _series(inst, range_key, bars, interval, eod.PROVIDER, None, None)


def candles(symbol: str, range_key: str) -> dict:
    """OHLCV bars for one symbol over a named range, from EODHD."""
    if range_key not in RANGES:
        raise KeyError(range_key)
    if range_key == DAILY_RANGE:
        return daily_bars(symbol)
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    ttl = RANGE_TTL.get(range_key, 900.0)
    return _candles_cache.get(f"{inst.canonical}:{range_key}", lambda: _candles_compute(inst, range_key), ttl=ttl)


# ── two years of daily bars, per ticker per session (desk/books) ──────────────

DAILY_RANGE = "2Y"
# One entry per ticker per completed New York session: a new session is a new key. An answer
# whose newest bar is older than that session (EODHD has not posted the close yet) is asked
# again after DAILY_RETRY_S instead of standing for the day.
DAILY_TTL = 36 * 3600.0
DAILY_RETRY_S = 900.0
_daily_cache = KeyedTTLCache(DAILY_TTL, 512)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def last_session() -> str:
    """The most recent New York session whose close is past (api/calendar)."""
    from api.calendar import last_completed_session

    return last_completed_session(_utcnow()).isoformat()


def _daily_compute(inst: Instrument, session: str) -> dict:
    s = _candles_compute(inst, DAILY_RANGE)
    # Completed sessions only (the B6 rule the stored bars follow): a bar dated after the last
    # completed session is a session still trading.
    bars = [b for b in s["bars"] if b["ts"][:10] <= session]
    if not bars:
        raise EmptyResult(eod.PROVIDER, f"EODHD holds no completed daily bars for {inst.canonical}.")
    return {**s, "bars": bars, "count": len(bars), "market_ts": bars[-1]["ts"], "session": session}


def daily_bars(symbol: str) -> dict:
    """Two years of split- and dividend-adjusted daily bars with volume, through the last
    completed session, from EODHD, cached per ticker per session. Each bar also carries
    `close_raw`, EODHD's unadjusted close (the route's candle shape leaves it out)."""
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    session = last_session()
    key = f"{inst.canonical}:{DAILY_RANGE}:{session}"
    # An answer still missing the session's close, or its adjusted close (a bar the basket leaves out, Codex
    # S-05), is asked again after DAILY_RETRY_S; the decision and the refresh happen under the key's own
    # single-flight lock (Codex R-13), so concurrent requests make one call.
    return _daily_cache.get(key, lambda: _daily_compute(inst, session),
                            stale=lambda v, age: _last_adjusted_bar(v["bars"]) < session and age > DAILY_RETRY_S)


def _last_adjusted_bar(bars: list[dict]) -> str:
    """The newest bar's date that carries an adjusted close ("" when none does)."""
    return next((b["ts"][:10] for b in reversed(bars) if b.get("adjusted") is True), "")


# desk/basket-study (P1a): the basket event study reads each name's daily closes from this date, the same
# end-of-day request as the two-year range (one API call per request, whatever the span), kept apart from
# the two-year cache and compact (arrays, never bar dicts): a name's thirty years are ~8,000 rows.
STUDY_HISTORY_FROM = "1995-01-01"
_study_cache = KeyedTTLCache(DAILY_TTL, 64)


def _study_compute(inst: Instrument, session: str) -> dict:
    import numpy as np

    blocked = entitlements.is_blocked("historical")
    if blocked is not None:
        raise Unauthorized(eod.PROVIDER, blocked.reason, status=blocked.status)
    try:
        rows = _with_slot(lambda: client().eod(inst.eodhd, from_=STUDY_HISTORY_FROM, to=session, period="d"))
    except ProviderError as exc:
        if exc.kind in ("unauthorized", "missing_token"):
            entitlements.record_live("historical", False, exc.status, f"{exc.kind}: {exc.public}")
        if exc.kind == "unknown_symbol":
            raise UnknownSymbol("api", f"No listing found for '{inst.canonical}' on EODHD.", status=exc.status, detail=repr(exc)) from exc
        raise
    entitlements.record_live("historical", True, 200, "ok")
    dates, adjusted, raw = [], [], []
    for r in rows:
        d, close = r.get("date"), _f(r.get("close"))
        if not d or close is None or str(d)[:10] > session:  # completed sessions only (the B6 rule)
            continue
        adj = _f(r.get("adjusted_close"))
        dates.append(str(d)[:10])
        # the two-year bars' arithmetic exactly (close × adjusted/close, to six places), so the two indices agree
        adjusted.append(round(close * (adj / close), 6) if adj is not None and adj > 0 and close else np.nan)
        raw.append(close)
    if not dates:
        raise EmptyResult(eod.PROVIDER, f"EODHD holds no completed daily bars for {inst.canonical} since {STUDY_HISTORY_FROM}.")
    # The newest session with an adjusted close: the last one the basket can price (Codex S-04). EODHD can post a
    # session's bar before its adjusted close, so the newest bar's date alone does not say the answer is complete.
    usable = next((d for d, a in zip(reversed(dates), reversed(adjusted)) if a == a), None)
    return {"symbol": inst.canonical, "provider": eod.PROVIDER, "session": session, "from": STUDY_HISTORY_FROM,
            "dates": np.array(dates, dtype="datetime64[D]"), "adjusted": np.array(adjusted, dtype=float),
            "close_raw": np.array(raw, dtype=float), "last_adjusted": usable}


def daily_closes_since_1995(symbol: str) -> dict:
    """desk/basket-study (P1a): one name's daily closes from STUDY_HISTORY_FROM through the last completed
    New York session, from EODHD, cached per ticker per session like daily_bars: `dates` (datetime64[D],
    ascending as served), `adjusted` (split- and dividend-adjusted close, NaN where EODHD served none) and
    `close_raw` (EODHD's own close). Never Yahoo."""
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    session = last_session()
    key = f"{inst.canonical}:since:{STUDY_HISTORY_FROM}:{session}"
    # An answer whose newest adjusted close precedes the session (the close, or its adjustment, not posted yet) is
    # asked again after DAILY_RETRY_S, under the key's single-flight lock as daily_bars.
    return _study_cache.get(key, lambda: _study_compute(inst, session),
                            stale=lambda v, age: (v.get("last_adjusted") or "") < session and age > DAILY_RETRY_S)


def refresh_candles(symbol: str, range_key: str, margin_s: float) -> bool:
    """Prefetch (fix/prelaunch-1, 4d): fetch one candle series into the cache
    when it is missing or within margin_s of expiring, so a visitor's request
    for a fixed symbol finds it warm. True when it fetched."""
    inst = parse(symbol)
    key = f"{inst.canonical}:{range_key}"
    age = _candles_cache.age(key)
    if age is not None and age < RANGE_TTL.get(range_key, 900.0) - margin_s:
        return False
    _candles_cache.put(key, _candles_compute(inst, range_key))
    return True


def daily_history(eodhd_code: str | None, yahoo_code: str, start: str, end: str | None = None, *, allow_yahoo: bool = False) -> dict:
    """Full daily adjusted-close history for one series, for the refresh
    pipeline's stored histories (src/market_data/asset_history.py): EODHD
    first where it carries the instrument, Yahoo only when the caller allows
    it, one provider per series, the envelope saying which. `volume` maps a
    row's date to the shares traded that session, as the same provider serves
    it (desk/fill-etf); a date it serves none for is absent. The API never
    calls this."""
    primary_err: ProviderError
    if eodhd_code is None:
        primary_err = UnsupportedInstrument(eod.PROVIDER, f"EODHD does not carry {yahoo_code}.")
    elif entitlements.is_blocked("historical") is not None:
        primary_err = Unauthorized(eod.PROVIDER, "Historical prices are not in the EODHD plan on this server.")
    else:
        try:
            raw = client().eod(eodhd_code, from_=start, to=end, period="d")
            rows = []
            volume: dict[str, float] = {}
            for r in raw:
                d = r.get("date")
                adj = _f(r.get("adjusted_close"))
                if adj is None:
                    adj = _f(r.get("close"))
                if d and adj is not None and adj > 0:
                    rows.append((str(d)[:10], adj))
                    vol = _f(r.get("volume"))
                    if vol is not None and vol >= 0:
                        volume[str(d)[:10]] = vol
            if not rows:
                raise EmptyResult(eod.PROVIDER, f"EODHD holds no daily history for {eodhd_code}.")
            return {"provider": eod.PROVIDER, "fallback_used": False, "fallback_reason": None, "rows": rows, "volume": volume}
        except ProviderError as exc:
            primary_err = exc
    if not allow_yahoo:
        raise primary_err
    rows = yf.daily_closes(yahoo_code, start, end)
    if not rows:
        raise EmptyResult(yf.PROVIDER, f"No daily history for {yahoo_code} from either provider.")
    return {"provider": yf.PROVIDER, "fallback_used": True, "fallback_reason": primary_err.kind, "rows": list(rows),
            "volume": dict(getattr(rows, "volume", None) or {})}


def _series(inst: Instrument, range_key: str, bars: list[dict], interval: str, provider: str, fallback_used: bool | None, reason: str | None) -> dict:
    return {
        "symbol": inst.canonical,
        "provider": provider,
        "fallback_used": bool(fallback_used),
        "fallback_reason": reason,
        "fetched_at": _now_iso(),
        "market_ts": bars[-1]["ts"] if bars else None,
        "delayed": True,  # REST history is never a live feed
        "interval": interval,
        "range": range_key,
        "exchange": inst.exchange,
        "timezone": "America/New_York" if inst.exchange == "US" else ("UTC" if inst.kind in ("crypto", "forex") else None),
        "adjustment": "split_dividend_adjusted",
        "count": len(bars),
        "bars": bars,
    }


# ── search ────────────────────────────────────────────────────────────────────

_TYPE_WORDS = {"Common Stock": "Equity", "ETF": "ETF", "FUND": "Fund", "Index": "Index", "Currency": "FX", "Crypto": "Crypto"}


# The Desk's instrument search (desk/usability): priceable US listings only.
US_TYPES = ("Equity", "ETF")
SCOPES = ("all", "us")


def search(q: str, limit: int = 10, scope: str = "all") -> dict:
    """Listings matching `q`, US and primary listings first. `scope="us"`
    (the Desk's instrument search) asks EODHD for US listings only and keeps
    equities and ETFs, primary listings first: every hit is priceable from
    US daily history."""
    if scope not in SCOPES:
        raise ValueError(f"unknown search scope {scope!r}")
    query = q.strip()
    key = query.lower()
    us = scope == "us"

    def compute() -> dict:
        primary_err: ProviderError | None = None
        if entitlements.is_blocked("search") is None:
            try:
                # A US-only search asks for more rows than it keeps: funds, bonds and the like are dropped below.
                rows = _with_slot(lambda: client().search(query, limit=max(limit * 2, 20), exchange="US") if us else client().search(query, limit=max(limit, 10)))
                entitlements.record_live("search", True, 200, "ok")
                hits = []
                for r in rows:
                    code, exch = r.get("Code"), r.get("Exchange")
                    if not code:
                        continue
                    try:
                        canon = from_eodhd_hit(str(code), exch)
                    except SymbolError:
                        continue
                    hits.append(
                        {
                            "symbol": canon,
                            "name": r.get("Name") or canon,
                            "exchange": exch,
                            "type": _TYPE_WORDS.get(str(r.get("Type")), r.get("Type")),
                            "sector": None,
                            "country": r.get("Country"),
                            "currency": r.get("Currency"),
                            "primary": bool(r.get("isPrimary", True)),
                        }
                    )
                if us:
                    hits = [h for h in hits if h["exchange"] == "US" and h["type"] in US_TYPES]
                # Desk relevance: US listings and primary listings first.
                hits.sort(key=lambda h: (h["exchange"] != "US", not h["primary"]))
                return {"provider": eod.PROVIDER, "fallback_used": False, "fallback_reason": None, "fetched_at": _now_iso(), "hits": hits[:limit]}
            except ProviderError as exc:
                primary_err = exc
                if exc.kind in ("unauthorized", "missing_token"):
                    entitlements.record_live("search", False, exc.status, f"{exc.kind}: {exc.public}")
        else:
            primary_err = Unauthorized(eod.PROVIDER, "Symbol search is not in the EODHD plan on this server.")
        # The API never calls Yahoo (fix/prelaunch-1): EODHD's error is the answer.
        assert primary_err is not None
        raise primary_err

    return _search_cache.get(f"{key}:{limit}" + (":us" if us else ""), compute)


def _identity(inst: Instrument) -> dict:
    """Name / type / country / currency for one listing via the search index
    (the real-time endpoint carries prices only). Cached a day."""

    def compute() -> dict:
        code = inst.eodhd.split(".")[0]
        try:
            rows = _with_slot(lambda: client().search(code, limit=10, exchange=None if inst.kind != "equity" else inst.exchange))
        except ProviderError:
            return {}
        for r in rows:
            if str(r.get("Code", "")).upper() == code and (inst.kind != "equity" or str(r.get("Exchange", "")).upper() == inst.exchange):
                return {"name": r.get("Name"), "type": _TYPE_WORDS.get(str(r.get("Type")), r.get("Type")), "country": r.get("Country"), "currency": r.get("Currency")}
        return {}

    return _identity_cache.get(inst.canonical, compute)


# ── fundamentals (Finnhub; EODHD's plan has none) ─────────────────────────────


# Types the EODHD identity names that have no company behind them.
_NOT_A_COMPANY = {"ETF", "Fund", "Index", "FX", "Crypto", "Mutual Fund"}


class _NotCached(Exception):
    """Raised through the cache so a local refusal is never stored."""


def _fundamentals(inst: Instrument, type_word: str | None = None) -> tuple[dict, str]:
    """The panel's fundamentals for one listing and what they are: "ok" filled
    from Finnhub; "not_covered" nobody publishes company fundamentals for it;
    "other_listing" Finnhub only has another listing of the company (loop 2);
    "not_configured" this server has no Finnhub key; "unavailable" the source
    did not answer this time. Never raises: a fundamentals outage must not
    take the quote down, and it must not tell a visitor that NVDA is not a
    company (loop 1)."""
    if inst.kind != "equity" or inst.exchange != "US" or (type_word or "") in _NOT_A_COMPANY:
        return {}, "not_covered"  # crypto, FX, indices, funds and foreign lines

    def compute() -> dict:
        try:
            fields = fh.fundamentals(inst.eodhd.split(".")[0])
        except fh.LocalThrottle as exc:
            # Nothing was sent, so nothing was learned: do not remember it.
            raise _NotCached() from exc
        except fh.OtherListing:
            return {"ok": True, "fields": {}, "status": "other_listing"}
        except ProviderError as exc:
            if exc.kind == "missing_token":
                return {"ok": True, "fields": {}, "status": "not_configured"}
            log.info("finnhub fundamentals %s: %s", inst.canonical, exc.kind)
            return {"ok": False, "fields": {}, "status": "unavailable"}
        except Exception as exc:  # noqa: BLE001 — never break a quote
            log.warning("finnhub fundamentals %s failed: %s", inst.canonical, type(exc).__name__)
            return {"ok": False, "fields": {}, "status": "unavailable"}
        return {"ok": True, "fields": fields, "status": "ok" if fields else "not_covered"}

    try:
        entry = _fundamentals_cache.get(inst.canonical, compute)
        if not entry["ok"]:
            # Re-read the same entry against the short window: a failure older
            # than FUNDAMENTALS_RETRY_TTL is recomputed, a fresh one is not.
            entry = _fundamentals_cache.get(inst.canonical, compute, ttl=FUNDAMENTALS_RETRY_TTL)
    except _NotCached:
        return {}, "unavailable"
    return entry["fields"], entry["status"]


# ── previous regular-session close (fix/after-close-day-change) ───────────────
# EODHD's delayed real-time row for a US listing, once it is stamped at or
# after the session's regular close, can carry a previousClose (and so a
# change / change_p) that is not the prior session's close: on Dec 1 2026 the
# 16:00 ET rows of SPY, QQQ, TSLA and others read a previousClose within a few
# tenths of a percent of that day's own close, so the tape showed about 0% on
# days that moved 1–3%. A row stamped inside the session carries the right
# one. For a close-stamped row the day change is therefore taken against
# EODHD's own daily bar for the session before: its raw close (a dividend going
# ex stays in the day change, as in previousClose), put on the session's share
# basis for any split in between (Codex S-01).

_prev_close_cache = KeyedTTLCache(12 * 3600.0, 512)


def us_row_after_close(ts: float | None) -> bool:
    """Whether a US real-time row stamped `ts` (epoch seconds) is stamped at or
    after its own New York session's regular close (early closes included), or
    on a day with no session: the rows whose previousClose is not trusted."""
    if ts is None:
        return False
    day = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(cal.NY).date()
    bounds = cal.session_bounds(day)
    return bounds is None or ts >= bounds[1].timestamp()


def _split_ratio(text: Any) -> float | None:
    """EODHD's split text ("10.000000/1.000000", or a bare number) as new
    shares per old share; None when it does not parse to a finite positive."""
    txt = str(text or "")
    num, sep, den = txt.partition("/")
    ratio = ((_f(num) or 0.0) / (_f(den) or 0.0)) if sep and _f(den) else _f(txt)
    return ratio if ratio is not None and math.isfinite(ratio) and ratio > 0 else None


_split_factor_cache = KeyedTTLCache(12 * 3600.0, 512)

# Review 4: the one shape a split date may take, matched against the whole
# string (ASCII digits only) before anything parses it. A plain date, or a
# timestamp on it: "T" or a space, HH:MM[:SS[.ffffff]], then optionally "Z"
# or ±HH:MM. Every hour is 00-23 and every minute and second 00-59 in the
# pattern itself. datetime.fromisoformat alone is no validator: Python 3.13
# took "…\x00junk" and printed a bogus split's +105%, and it reads an offset
# of "+00:60" as +01:00 (Codex S-08).
_HH = r"(?:[01]\d|2[0-3])"
_MS = r"[0-5]\d"
_SPLIT_DATE = re.compile(
    rf"(\d{{4}}-\d{{2}}-\d{{2}})(?:[T ]{_HH}:{_MS}(?::{_MS}(?:\.\d{{1,6}})?)?(?:Z|[+-]{_HH}:{_MS})?)?",
    re.ASCII,
)


def _split_day(value: object) -> date | None:
    """A split entry's date as a real calendar date, or None. The whole string
    must match _SPLIT_DATE, and the date (and any time) must be real: an
    impossible date (review 2: "2026-11-31" compared as text read as in
    window), junk after the date (review 3) or a hidden NUL (review 4) all
    read as malformed, never as a split or as none."""
    if not isinstance(value, str):
        return None
    m = _SPLIT_DATE.fullmatch(value)
    if m is None:
        return None
    try:
        day = date.fromisoformat(m.group(1))
        if len(value) > 10:
            datetime.fromisoformat(value.replace("Z", "+00:00"))  # the time must be real too
    except ValueError:
        return None
    return day


def split_factor(eodhd_code: str, session: date) -> float | None:
    """New shares per old share across every split EODHD lists as effective
    after the trading session before `session`, up to and including `session`
    (1.0 when none): a close of the prior session divided by it is on
    `session`'s share basis (Codex S-01, S-02). None when a listed split does
    not parse (the basis cannot be established). Cached 12 h when found.
    Raises ProviderError like any EODHD call."""
    prior = cal.previous_trading_day(session)
    key = f"{eodhd_code.upper()}|{prior.isoformat()}|{session.isoformat()}"
    hit, age = _split_factor_cache.peek(key), _split_factor_cache.age(key)
    if hit is not None and age is not None and age <= _split_factor_cache.ttl:
        return hit
    splits = _with_slot(lambda: client().splits(eodhd_code, from_=(prior + timedelta(days=1)).isoformat(), strict=True))
    factor = 1.0
    for sp in splits:
        day = _split_day(sp.get("date"))
        if day is None:
            # Independent review P2-b: an undated entry may be the split in
            # question; it is no basis for "none", and nothing is cached.
            # Review 2: nor is an impossible date (2026-11-31, 2026-13-01).
            raise MalformedResponse(eod.PROVIDER, "EODHD splits came back without a valid date.")
        if not (prior < day <= session):
            continue
        ratio = _split_ratio(sp.get("split"))
        if ratio is None:
            return None
        factor *= ratio
    if not (math.isfinite(factor) and factor > 0):
        return None
    _split_factor_cache.put(key, factor)
    return factor


def previous_close(eodhd_code: str, session: date) -> float | None:
    """The close of the trading session before `session` on `session`'s share
    basis: EODHD's daily bar for exactly that session (raw `close`, so a
    dividend going ex on `session` stays in the day change, as in
    previousClose), divided by `split_factor` (Codex S-01: a split day must not
    read as a −50% or +100% day). None when EODHD has no bar dated that session
    or a listed split does not parse. Only a found close is cached (12 h): a
    miss is asked again next time. Raises ProviderError like any EODHD call
    (the split read included: without it the basis cannot be established)."""
    prior = cal.previous_trading_day(session)
    key = f"{eodhd_code.upper()}|{prior.isoformat()}|{session.isoformat()}"
    hit, age = _prev_close_cache.peek(key), _prev_close_cache.age(key)
    if hit is not None and age is not None and age <= _prev_close_cache.ttl:
        return hit
    rows = _with_slot(lambda: client().eod(eodhd_code, from_=(prior - timedelta(days=7)).isoformat(), to=prior.isoformat(), period="d"))
    close = None
    for r in rows:
        if not isinstance(r, dict):
            continue  # independent review P2-b: a null in the list is no bar, never a 500
        if str(r.get("date") or "")[:10] == prior.isoformat():
            c = _f(r.get("close"))
            if c is not None and c > 0:
                close = c
            break
    if close is None:
        return None
    factor = split_factor(eodhd_code, session)
    if factor is None:
        return None
    close = close / factor
    if not (math.isfinite(close) and close > 0):
        return None
    _prev_close_cache.put(key, close)
    return close


def _us_day_change(inst: Instrument, row: dict, last: float) -> tuple[float | None, float | None]:
    """(previous close, day change %) for a profile row: EODHD's own inside the
    session; for a US row stamped at or after the close, against the prior
    session's daily close (None, None when that cannot be read)."""
    ts = _f(row.get("timestamp"))
    if not inst.is_us_equity or not us_row_after_close(ts):
        return _f(row.get("previousClose")), _f(row.get("change_p"))
    session = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(cal.NY).date()  # type: ignore[arg-type]
    if not cal.is_trading_day(session):
        return None, None
    try:
        prev = previous_close(inst.eodhd, session)
    except ProviderError as exc:
        log.warning("previous close for %s unavailable: %s", inst.canonical, exc.kind)
        return None, None
    if prev is None:
        return None, None
    dc = (last - prev) / prev * 100.0
    return prev, (round(dc, 4) if math.isfinite(dc) else None)


# ── profile (quote + fundamentals) ────────────────────────────────────────────


def profile(symbol: str) -> dict:
    """Delayed quote plus identity for one listing from EODHD, with company
    fundamentals from Finnhub (launch-1). The two EODHD calls (the real-time
    quote and the search-index identity) run concurrently (fix/prelaunch-1,
    4d). The API never fills anything from Yahoo."""
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc

    def compute() -> dict:
        if entitlements.is_blocked("realtime") is not None:
            raise Unauthorized(eod.PROVIDER, "Delayed quotes are not in the EODHD plan on this server.")
        c = client()
        if not c.token:
            raise MissingToken(eod.PROVIDER, "EODHD is not configured on this server.")
        ident_future = _executor().submit(_identity, inst)
        try:
            rows = _with_slot(lambda: c.realtime(inst.eodhd))
        except ProviderError as exc:
            if exc.kind in ("unauthorized", "missing_token"):
                entitlements.record_live("realtime", False, exc.status, f"{exc.kind}: {exc.public}")
            raise
        row = rows[0] if rows else {}
        last = _f(row.get("close"))
        if last is None or str(row.get("code", "")).upper() != inst.eodhd.upper():
            raise UnknownSymbol(eod.PROVIDER, f"EODHD has no quote for '{inst.canonical}'.")
        entitlements.record_live("realtime", True, 200, "ok")
        prev_close, day_change_pct = _us_day_change(inst, row, last)
        try:
            ident = ident_future.result(timeout=c.timeout * (c.max_retries + 1) + 2.0)
        except Exception:  # noqa: BLE001 — identity is decoration; the quote stands without it
            ident = {}
        out = {
            "symbol": inst.canonical,
            "name": ident.get("name") or inst.canonical,
            "exchange": inst.exchange,
            "currency": ident.get("currency") or ("USD" if inst.exchange == "US" else None),
            "quote_type": ident.get("type"),
            "sector": None,
            "industry": None,
            "last": last,
            "prev_close": prev_close,
            "day_change_pct": day_change_pct,
            "day_low": _f(row.get("low")),
            "day_high": _f(row.get("high")),
            "year_low": None,
            "year_high": None,
            "market_cap": None,
            "last_volume": _f(row.get("volume")),
            "avg_volume_3m": None,
            "trailing_pe": None,
            "forward_pe": None,
            "eps_ttm": None,
            "beta": None,
            "dividend_yield": None,
            "price_to_book": None,
            "profit_margin": None,
            "revenue_growth": None,
            "fifty_two_wk_change": None,
            "market_ts": _ts_iso(_f(row.get("timestamp"))),
            "fetched_at": _now_iso(),
            "quote_provider": eod.PROVIDER,
            "delayed": True,
            "delay_note": "EODHD delayed quote (15–20 min for stocks, ~1 min for FX)",
            "fallback_used": False,
            "fallback_reason": None,
            "fundamentals_provider": None,
        }
        # Fundamentals come from Finnhub (launch-1): EODHD's plan has none, and
        # the API never calls Yahoo. Only fields it actually publishes are
        # filled, and the payload names the source on screen.
        fundamentals, status = _fundamentals(inst, ident.get("type"))
        filled = {k: v for k, v in fundamentals.items() if v is not None}
        out.update(filled)
        out["fundamentals_provider"] = fh.PROVIDER if filled else None
        # What the caption says: the named source, or which of the four
        # reasons there is nothing to show (launch-1, loops 1 and 2).
        out["fundamentals_status"] = status if (filled or status != "ok") else "not_covered"
        return out

    return _profile_cache.get(inst.canonical, compute)


# ── corporate actions ─────────────────────────────────────────────────────────


def corporate_actions(symbol: str, years: int = 5) -> dict:
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    if inst.kind != "equity":
        raise UnsupportedInstrument("api", "Splits and dividends apply to listed equities and funds only.")
    from_ = (datetime.now(timezone.utc).date() - timedelta(days=365 * years)).isoformat()

    def compute() -> dict:
        primary_err: ProviderError | None = None
        if entitlements.is_blocked("splits_dividends") is None:
            try:
                c = client()
                splits_raw = _with_slot(lambda: c.splits(inst.eodhd, from_=from_))
                divs_raw = _with_slot(lambda: c.dividends(inst.eodhd, from_=from_))
                entitlements.record_live("splits_dividends", True, 200, "ok")
                splits = []
                for s in splits_raw:
                    txt = str(s.get("split", ""))
                    num, _, den = txt.partition("/")
                    ratio = (_f(num) or 0) / (_f(den) or 1) if den else _f(txt)
                    splits.append({"date": s.get("date"), "ratio": ratio, "text": txt})
                dividends = [
                    {
                        "date": d.get("date"),
                        "value": _f(d.get("value")),
                        "unadjusted_value": _f(d.get("unadjustedValue")),
                        "currency": d.get("currency"),
                        "period": d.get("period"),
                        "declaration_date": d.get("declarationDate"),
                        "record_date": d.get("recordDate"),
                        "payment_date": d.get("paymentDate"),
                    }
                    for d in divs_raw
                ]
                return {"symbol": inst.canonical, "provider": eod.PROVIDER, "fallback_used": False, "fallback_reason": None, "fetched_at": _now_iso(), "from": from_, "splits": splits, "dividends": dividends}
            except ProviderError as exc:
                primary_err = exc
                if exc.kind in ("unauthorized", "missing_token"):
                    entitlements.record_live("splits_dividends", False, exc.status, f"{exc.kind}: {exc.public}")
        else:
            primary_err = Unauthorized(eod.PROVIDER, "Splits and dividends are not in the EODHD plan on this server.")
        # The API never calls Yahoo (fix/prelaunch-1): EODHD's error is the answer.
        raise primary_err

    return _actions_cache.get(f"{inst.canonical}:{years}", compute)


# ── options (EODHD marketplace, end-of-day) ───────────────────────────────────

_OPTION_FIELDS = "contract,underlying_symbol,exp_date,expiration_type,type,strike,bid,bid_date,ask,ask_date,last,midpoint,volume,open_interest,volatility,delta,gamma,theta,vega,rho,moneyness,tradetime,dte"


def _require_options(inst: Instrument) -> str:
    if not inst.is_us_equity:
        raise UnsupportedInstrument("api", "Options data covers US-listed stocks and ETFs only.")
    blocked = entitlements.is_blocked("options")
    if blocked is not None:
        raise Unauthorized(eod.PROVIDER, "Options data is not included in the EODHD plan on this server.", status=blocked.status)
    return inst.eodhd.split(".")[0]


def _as_of(rows: list[dict]) -> str | None:
    stamps = [str(v) for r in rows for v in (r.get("bid_date"), r.get("ask_date"), r.get("tradetime")) if v]
    return max(stamps)[:19].replace("T", " ") if stamps else None


# ── the session end-of-day marks describe (Options Finder F1) ─────────────────

STAMP_YEARS = (2000, 2100)
_STAMP_SLACK = timedelta(minutes=5)


def _parse_stamp(text: Any) -> datetime | None:
    """A quote stamp ("YYYY-MM-DD HH:MM[:SS]", "T" accepted) as a naive datetime, years 2000 to 2100, else None."""
    s = str(text or "").strip().replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return d if STAMP_YEARS[0] <= d.year <= STAMP_YEARS[1] else None
    return None


def eod_session(stamp: Any, now: datetime | None = None) -> str | None:
    """The New York session an end-of-day mark describes, or None.

    EODHD stamps its end-of-day option marks overnight, between the session's close and the next open,
    and does not say whether the stamp is UTC or New York time. A stamp names a session only when, read
    both ways, it falls between one session's close and the next session's open, both readings name the
    same session, the calendar's holiday table covers it, and that session has closed by `now`. An
    intraday mark, a stamp in the band where the two readings disagree, or a stamp in the future names
    none, so nothing is ever labelled a close it is not."""
    from api.calendar import NY, calendar_known, last_completed_session, next_trading_day, session_bounds

    naive = _parse_stamp(stamp)
    if naive is None:
        return None
    now = now or _utcnow()
    try:
        # the UTC reading is the earlier instant: a stamp is in the future when even that one is
        if naive.replace(tzinfo=timezone.utc) > now + _STAMP_SLACK:
            return None
        named: set[date] = set()
        for tz in (timezone.utc, NY):
            t = naive.replace(tzinfo=tz)
            x = last_completed_session(t)
            nxt = next_trading_day(x)
            if not (calendar_known(t.astimezone(NY).date()) and calendar_known(x) and calendar_known(nxt)):
                return None
            closed, opens = session_bounds(x), session_bounds(nxt)
            if closed is None or opens is None or not (closed[1] <= t < opens[0]):
                return None
            named.add(x)
        if len(named) != 1:
            return None
        x = named.pop()
        return x.isoformat() if x <= last_completed_session(now) else None
    except (ValueError, OverflowError):
        return None


def chain_session(rows: list[dict], now: datetime | None = None) -> str | None:
    """The session a set of contracts describes: `eod_session` of the newest parseable bid or ask stamp
    that is not in the future (read as UTC), chosen before any session is read from it."""
    now = now or _utcnow()
    best: datetime | None = None
    for r in rows:
        for s in (_parse_stamp(r.get("bid_date")), _parse_stamp(r.get("ask_date"))):
            if s is not None and s.replace(tzinfo=timezone.utc) <= now + _STAMP_SLACK and (best is None or s > best):
                best = s
    return eod_session(best.strftime("%Y-%m-%d %H:%M:%S"), now) if best is not None else None


# The expirations scan seeks on the expiry date, at most ten pages (Options Finder F1).
EXP_PAGES = 10
EXP_PAGE_LIMIT = 1000


def _exp_date(value: Any) -> date | None:
    try:
        d = date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None
    return d if STAMP_YEARS[0] <= d.year <= STAMP_YEARS[1] else None


def options_expirations(symbol: str) -> dict:
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    underlying = _require_options(inst)

    def compute() -> dict:
        anchor = datetime.now(timezone.utc).date()
        inclusive = False  # set once a page shows the provider's exp_date_from includes its own date
        exps: set[str] = set()
        rows: list[dict] = []
        truncated = False
        recorded = False
        for _ in range(EXP_PAGES):
            frm = anchor.isoformat()
            try:
                d = _with_slot(lambda: client().options_contracts(underlying, exp_date_from=frm, limit=EXP_PAGE_LIMIT, sort="exp_date", fields="exp_date,bid_date,ask_date,tradetime"))
                if not recorded:
                    entitlements.record_live("options", True, 200, "ok")
                    recorded = True
            except ProviderError as exc:
                if exc.kind in ("unauthorized", "missing_token"):
                    entitlements.record_live("options", False, exc.status, f"{exc.kind}: {exc.public}")
                raise
            page = [r.get("attributes", r) for r in d.get("data") or []]
            rows.extend(page)
            exps.update(str(r.get("exp_date")) for r in page if r.get("exp_date"))
            if not (d.get("links") or {}).get("next"):
                truncated = False  # the provider has nothing more past this page
                break
            truncated = True  # stays true when the scan stops below with a next link outstanding
            # the newest expiry on the page; one that is missing, malformed or outside 2000 to 2100 gives
            # no anchor, and a next link with nothing to anchor on is never called complete
            raw = [str(r.get("exp_date"))[:10] for r in page if r.get("exp_date")]
            newest = _exp_date(max(raw)) if raw else None
            if newest is None:
                break
            # Anchor on the newest expiry, right whether the filter is inclusive or exclusive. A page that
            # got no further than its anchor proves the filter inclusive; from then on anchor a day later.
            if newest <= anchor:
                inclusive = True
            nxt = newest + timedelta(days=1) if inclusive else newest
            if nxt.year > STAMP_YEARS[1]:
                break
            anchor = max(nxt, anchor + timedelta(days=1)) if inclusive else nxt
        if not exps:
            raise EmptyResult(eod.PROVIDER, f"No listed options on file for {inst.canonical}.")
        return {"symbol": inst.canonical, "underlying": underlying, "provider": eod.PROVIDER, "as_of": _as_of(rows), "session": chain_session(rows), "cadence": "end_of_day", "fetched_at": _now_iso(), "expirations": sorted(exps), "truncated": truncated}

    return _exp_cache.get(inst.canonical, compute)


def options_chain(symbol: str, *, expiration: str, type_: str | None, strike_from: float | None, strike_to: float | None, page: int, limit: int) -> dict:
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    underlying = _require_options(inst)
    limit = max(1, min(int(limit), 200))
    page = max(0, int(page))
    key = f"{inst.canonical}:{expiration}:{type_ or 'all'}:{strike_from}:{strike_to}:{page}:{limit}"

    def compute() -> dict:
        try:
            d = _with_slot(
                lambda: client().options_contracts(
                    underlying,
                    exp_date_eq=expiration,
                    type_=type_,
                    strike_from=strike_from,
                    strike_to=strike_to,
                    limit=limit,
                    offset=page * limit,
                    sort="strike",
                    fields=_OPTION_FIELDS,
                )
            )
            entitlements.record_live("options", True, 200, "ok")
        except ProviderError as exc:
            if exc.kind in ("unauthorized", "missing_token"):
                entitlements.record_live("options", False, exc.status, f"{exc.kind}: {exc.public}")
            raise
        rows = [r.get("attributes", r) for r in d.get("data") or []]
        contracts = [
            {
                "contract": r.get("contract"),
                "type": r.get("type"),
                "strike": _f(r.get("strike")),
                "exp_date": r.get("exp_date"),
                "expiration_type": r.get("expiration_type"),
                "dte": r.get("dte"),
                "bid": _f(r.get("bid")),
                "ask": _f(r.get("ask")),
                "last": _f(r.get("last")),
                "midpoint": _f(r.get("midpoint")),
                "volume": _f(r.get("volume")),
                "open_interest": _f(r.get("open_interest")),
                "implied_vol": _f(r.get("volatility")),
                "delta": _f(r.get("delta")),
                "gamma": _f(r.get("gamma")),
                "theta": _f(r.get("theta")),
                "vega": _f(r.get("vega")),
                "rho": _f(r.get("rho")),
                "moneyness": _f(r.get("moneyness")),
                "tradetime": r.get("tradetime"),
                "last_quote": (str(r.get("bid_date") or r.get("ask_date") or "")[:19].replace("T", " ") or None),
            }
            for r in rows
        ]
        meta = d.get("meta") or {}
        return {
            "symbol": inst.canonical,
            "underlying": underlying,
            "provider": eod.PROVIDER,
            "cadence": "end_of_day",
            "as_of": _as_of(rows),
            "session": chain_session(rows),
            "fetched_at": _now_iso(),
            "expiration": expiration,
            "type": type_,
            "strike_from": strike_from,
            "strike_to": strike_to,
            "page": page,
            "limit": limit,
            "count": len(contracts),
            "total": meta.get("total"),
            "has_more": bool((d.get("links") or {}).get("next")),
            "contracts": contracts,
        }

    return _chain_cache.get(key, compute)


# ── the Options Finder's chain window (design F3 §3; additive, options_chain is unchanged) ──

WINDOW_REQUESTS = 8
WINDOW_PAGE_LIMIT = 1000
WINDOW_RETRY_S = 900.0
_window_cache = KeyedTTLCache(36 * 3600.0, 256)


def finder_row(r: dict, now: datetime | None = None) -> dict:
    """One provider row as the Finder's engine reads it: exactly options_chain's fields and conversions
    (tests/test_desk_options_api.py feeds one row through both), plus the raw bid and ask stamps and the
    session each names at `now`."""
    now = now or _utcnow()
    return {
        "contract": r.get("contract"),
        "type": r.get("type"),
        "strike": _f(r.get("strike")),
        "exp_date": r.get("exp_date"),
        "expiration_type": r.get("expiration_type"),
        "dte": r.get("dte"),
        "bid": _f(r.get("bid")),
        "ask": _f(r.get("ask")),
        "last": _f(r.get("last")),
        "midpoint": _f(r.get("midpoint")),
        "volume": _f(r.get("volume")),
        "open_interest": _f(r.get("open_interest")),
        "implied_vol": _f(r.get("volatility")),
        "delta": _f(r.get("delta")),
        "gamma": _f(r.get("gamma")),
        "theta": _f(r.get("theta")),
        "vega": _f(r.get("vega")),
        "rho": _f(r.get("rho")),
        "moneyness": _f(r.get("moneyness")),
        "tradetime": r.get("tradetime"),
        "last_quote": (str(r.get("bid_date") or r.get("ask_date") or "")[:19].replace("T", " ") or None),
        "bid_date": r.get("bid_date"),
        "ask_date": r.get("ask_date"),
        "bid_session": eod_session(r.get("bid_date"), now),
        "ask_session": eod_session(r.get("ask_date"), now),
    }


def _contracts(underlying: str, **kw: Any) -> dict:
    try:
        d = _with_slot(lambda: client().options_contracts(underlying, **kw))
        entitlements.record_live("options", True, 200, "ok")
        return d
    except ProviderError as exc:
        if exc.kind in ("unauthorized", "missing_token"):
            entitlements.record_live("options", False, exc.status, f"{exc.kind}: {exc.public}")
        raise


def _scan_window(underlying: str, type_: str, exp_lo: date, exp_hi: date, strike_lo: int, strike_hi: int) -> dict:
    """Every contract of one type in the window, proved complete per expiry (design F3 §3): seek pages
    sorted by expiry, and one exact-expiry fill for the page's last expiry, at most WINDOW_REQUESTS
    requests. Rows are kept only for expiries proven complete."""
    rows: dict[str, dict] = {}
    complete: set[date] = set()
    budget = WINDOW_REQUESTS
    anchor = exp_lo
    inclusive: bool | None = None
    done = False
    base = dict(type_=type_, strike_from=float(strike_lo), strike_to=float(strike_hi), fields=_OPTION_FIELDS)
    while budget > 0:
        budget -= 1
        page_d = _contracts(underlying, exp_date_from=anchor.isoformat(), exp_date_to=exp_hi.isoformat(), sort="exp_date",
                            limit=WINDOW_PAGE_LIMIT, offset=0, **base)
        page = [r.get("attributes", r) for r in page_d.get("data") or []]
        more = bool((page_d.get("links") or {}).get("next"))
        exps = [_exp_date(r.get("exp_date")) for r in page]
        if any(e is None for e in exps) or any(b < a for a, b in zip(exps, exps[1:])) or any(e < anchor for e in exps):
            break  # a provider contradiction: nothing on this page is relied on
        if not page:
            done = not more  # an empty page with a next link has no anchor to read: truncated
            break
        if anchor in complete and inclusive is None:
            inclusive = exps[0] == anchor  # an inclusive filter returns the anchor's own rows first
        for r in page:
            rows.setdefault(str(r.get("contract")), r)
        if not more:
            complete.update(exps)
            done = True
            break
        last = exps[-1]
        complete.update(e for e in exps if e < last)
        if last not in complete:
            if budget <= 0:
                break
            budget -= 1
            fill_d = _contracts(underlying, exp_date_eq=last.isoformat(), sort="strike", limit=WINDOW_PAGE_LIMIT, offset=0, **base)
            fill = [r.get("attributes", r) for r in fill_d.get("data") or []]
            seen_l = {c for c, r in rows.items() if _exp_date(r.get("exp_date")) == last}
            got = {str(r.get("contract")) for r in fill}
            if any(_exp_date(r.get("exp_date")) != last for r in fill) or not seen_l <= got:
                break  # an empty or partial fill contradicts the page
            for r in fill:
                rows.setdefault(str(r.get("contract")), r)
            if (fill_d.get("links") or {}).get("next"):
                break  # over a page of one type in one expiry's strike window
            complete.add(last)
        anchor = last + timedelta(days=1) if inclusive else last
    kept = [r for r in rows.values() if done or _exp_date(r.get("exp_date")) in complete]
    return {"raw": kept, "truncated": not done, "complete_through": max(complete).isoformat() if complete else None,
            "requests": WINDOW_REQUESTS - budget}


def _window_stale(key_session: str) -> Callable[[Any, float], bool]:
    """An entry whose quotes name no session, or an older one than the key's, is asked again after 900 s
    (the overnight publication, a weekend, an empty window); the session is read at the request's clock."""
    def stale(value: Any, age: float) -> bool:
        if age < WINDOW_RETRY_S:
            return False
        c = chain_session(value["raw"])
        return c is None or c < key_session
    return stale


def options_window(symbol: str, type_: str, exp_lo: date, exp_hi: date, strike_lo: int, strike_hi: int) -> dict:
    """The Options Finder's windowed chain (design F3 §3): rows in the Finder's engine shape with the
    sessions their stamps name at this request's clock, the chain session, whether the scan was cut short
    (`truncated`, with `complete_through`), and the marketplace requests this answer used (0 from the cache).
    Cached per window and session for 36 hours; never served to the lens."""
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    underlying = _require_options(inst)
    if type_ not in ("call", "put"):
        raise ValueError("type must be call or put")
    session = last_session()
    key = f"{inst.canonical}:{type_}:{exp_lo.isoformat()}:{exp_hi.isoformat()}:{int(strike_lo)}:{int(strike_hi)}:{session}"
    fresh = []

    def compute() -> dict:
        fresh.append(True)
        return _scan_window(underlying, type_, exp_lo, exp_hi, int(strike_lo), int(strike_hi))

    v = _window_cache.get(key, compute, stale=_window_stale(session))
    now = _utcnow()
    return {"symbol": inst.canonical, "rows": [finder_row(r, now) for r in v["raw"]], "chain_session": chain_session(v["raw"], now),
            "truncated": v["truncated"], "complete_through": v["complete_through"], "requests": v["requests"] if fresh else 0}


def options_probe(symbol: str, type_: str, exp_lo: date, exp_hi: date) -> dict:
    """One page of a type's contracts in an expiry range at any strike, stamps only (design F3 §2 step 5):
    whether any contract expires in the range, and the session its stamps name. Cached as the window is."""
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    underlying = _require_options(inst)
    session = last_session()
    key = f"probe:{inst.canonical}:{type_}:{exp_lo.isoformat()}:{exp_hi.isoformat()}:{session}"
    fresh = []

    def compute() -> dict:
        fresh.append(True)
        d = _contracts(underlying, type_=type_, exp_date_from=exp_lo.isoformat(), exp_date_to=exp_hi.isoformat(),
                       sort="exp_date", limit=WINDOW_PAGE_LIMIT, offset=0, fields="exp_date,bid_date,ask_date")
        raw = [r.get("attributes", r) for r in d.get("data") or []]
        return {"raw": raw, "more": bool((d.get("links") or {}).get("next"))}

    v = _window_cache.get(key, compute, stale=_window_stale(session))
    return {"rows": len(v["raw"]), "more": v["more"], "chain_session": chain_session(v["raw"]), "requests": 1 if fresh else 0}


# ── bounded tick requests (aggregated, never persisted) ───────────────────────


def recent_trades(symbol: str, *, minutes: int, limit: int) -> dict:
    try:
        inst = parse(symbol)
    except SymbolError as exc:
        raise UnknownSymbol("api", str(exc)) from exc
    if not inst.is_us_equity:
        raise UnsupportedInstrument("api", "Tick data covers US equities only.")
    blocked = entitlements.is_blocked("ticks")
    if blocked is not None:
        raise Unauthorized(eod.PROVIDER, "Tick data is not included in the EODHD plan on this server.", status=blocked.status)
    minutes = max(1, min(int(minutes), 30))
    limit = max(1, min(int(limit), 5000))
    code = inst.eodhd.split(".")[0]

    def compute() -> dict:
        now = int(datetime.now(timezone.utc).timestamp())
        from_ts = now - minutes * 60
        try:
            d = _with_slot(lambda: client().ticks(code, from_ts=from_ts, to_ts=now, limit=limit))
            entitlements.record_live("ticks", True, 200, "ok")
        except ProviderError as exc:
            if exc.kind in ("unauthorized", "missing_token"):
                entitlements.record_live("ticks", False, exc.status, f"{exc.kind}: {exc.public}")
            raise
        ts_list = d.get("ts") or []
        px = d.get("price") or []
        sh = d.get("shares") or []
        buckets: dict[str, dict] = {}
        last_ts: str | None = None
        for i, ts_ms in enumerate(ts_list):
            t = _f(ts_ms)
            p = _f(px[i]) if i < len(px) else None
            if t is None or p is None:
                continue
            sec = t / 1000.0  # ticks arrive in milliseconds; requests are in seconds
            minute = datetime.fromtimestamp(sec, tz=timezone.utc).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
            v = _f(sh[i]) if i < len(sh) else 0.0
            b = buckets.get(minute)
            if b is None:
                buckets[minute] = {"ts": minute, "open": p, "high": p, "low": p, "close": p, "volume": v or 0.0, "trades": 1}
            else:
                b["high"] = max(b["high"], p)
                b["low"] = min(b["low"], p)
                b["close"] = p
                b["volume"] += v or 0.0
                b["trades"] += 1
            last_ts = _ts_iso(sec)
        return {
            "symbol": inst.canonical,
            "provider": eod.PROVIDER,
            "fetched_at": _now_iso(),
            "window_from": _ts_iso(from_ts),
            "window_to": _ts_iso(now),
            "last_trade_ts": last_ts,
            "trades": len(ts_list),
            "bars": [buckets[k] for k in sorted(buckets)],
        }

    return _ticks_cache.get(f"{inst.canonical}:{minutes}:{limit}", compute)


# ── status ────────────────────────────────────────────────────────────────────

PRIMARY_MATRIX = {
    "live_us_equity_quotes": ("eodhd websocket", "latest validated stored close"),
    "live_crypto_fx": ("eodhd websocket", "latest validated stored quote"),
    "vix_delayed_quote": ("eodhd rest", "latest validated stored close"),
    # On-demand lookups are EODHD only (fix/prelaunch-1): no second source,
    # a typed and disclosed error instead.
    "daily_candles": ("eodhd eod", None),
    "intraday_candles": ("eodhd intraday", None),
    "symbol_search": ("eodhd search", None),
    "splits_dividends": ("eodhd", None),
    "exchange_hours": ("eodhd exchange-details", "built-in NYSE calendar"),
    # EODHD's plan here has no fundamentals (403 at the probe); Finnhub's
    # free tier publishes them for US listings (launch-1).
    "fundamentals": ("finnhub (free tier, US listings)", None),
    # The refresh pipeline's stored histories: the one place Yahoo remains.
    "allocation_histories": ("eodhd eod (refresh pipeline, stored)", "yfinance (refresh pipeline only, disclosed)"),
    "options": ("eodhd marketplace (end-of-day)", "explicit unavailable state"),
    "ticks": ("eodhd (bounded, only when entitled)", "no fallback"),
    "macro_series": ("FRED", "none"),
    "news": ("Finnhub, NewsAPI, RSS", "stored feed"),
}


def status() -> dict:
    ents = entitlements.snapshot()
    return {
        "generated_at": _now_iso(),
        "eodhd_configured": bool(client().token),
        "finnhub_configured": bool(fh.client().token),
        "primary": {k: {"primary": v[0], "fallback": v[1]} for k, v in PRIMARY_MATRIX.items()},
        "entitlements": ents,
        "cache": {"candles": _candles_cache.size, "search": _search_cache.size, "profile": _profile_cache.size, "options": _chain_cache.size, "options_window": _window_cache.size},
        # What this process has spent at EODHD since it started, in the
        # plan's own units (launch-1): the runbook's daily figure.
        "quota": quota.snapshot(),
        # The plan's daily limit, from EODHD's own /api/user at the probe.
        "plan": entitlements.plan(),
    }

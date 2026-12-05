"""api/stream.py — process-level EODHD market-data relay.

One upstream EODHD WebSocket client per feed (us / crypto / forex) plus a
delayed-quote REST poll for the VIX index (every 60 s in the US session) and a
REST seed sweep for every symbol (every 5 minutes in session), so the tape is
populated off-hours and survives a downed socket. Outside the session both
REST loops slow to every 30 minutes (launch-1); the sockets never slow. Everything rebroadcasts to browsers over a single FastAPI
WebSocket endpoint — the EODHD token stays server-side, never reaching the
client.

Reconnect/backoff runs on both legs: upstream sockets retry with exponential
backoff (1s → 30s cap, slower after auth failures); browsers reconnect
themselves (client-side backoff in web/src/live/quotes.ts).

Hardened 2026-09-06: per-feed last-frame timestamps with stale-tick
detection, a degraded verdict for /api/stream/debug, and bounded dynamic
subscriptions — a browser may ask the relay to watch up to
MAX_DYNAMIC_SYMBOLS extra symbols; the relay subscribes upstream on the
right feed, seeds a delayed REST quote immediately, and unsubscribes once no
client has watched the symbol for DYNAMIC_IDLE_SECONDS.

Message protocol to browsers (JSON):
  {"type": "snapshot", "items": [Quote...], "feeds": {...}, "stale": {...}}  on connect
  {"type": "quotes",   "items": [Quote...]}                   coalesced ticks
  {"type": "status",   "feeds": {feed: state}, "stale": {...}, "degraded": bool}
Browser → relay: {"action": "watch"|"unwatch", "symbols": ["AMZN", ...]}
Quote: {"s", "p", "dc", "dd", "t", "delayed", "src"} — dc/dd are the
day-change % / day-change $. Forex and crypto frames and the VIX index row
carry EODHD's own (dc/dd, change_p/change), passed through. US trade frames
carry only {s, p, c, v, dp, ms, t}, so for a US tick the relay computes them
against the symbol's previous regular-session close, kept from its REST rows
(fix/freshness 1): dd = p − prev_close, dc = dd / prev_close × 100; with no
previous close for the tick's session, dc and dd stay null. A US REST row
stamped at or after its session's regular close gets the same arithmetic
against the previous close of its own session, never EODHD's change_p
(fix/after-close-day-change): such a row can carry a previousClose that is not
the prior session's close (Dec 1 2026: about 0% shown for names that moved
1–3%), so it neither sets the anchor nor prices itself. A US REST row stamped
before the close keeps EODHD's change_p/change as served. The previous
session's anchor is kept past midnight for its closing quote still on the
board. When the relay holds no previous close for a quote's session (a
restart outside the session), it reads that close from EODHD's daily bars,
pacing those reads so visitors' lookups keep a share of the provider budget.
A US tick flagged ms "extended-hours" (or
"closed") never changes the stored quote: the board holds the last
regular-session quote until the next open (decision D1).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import random
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import websockets
from fastapi import WebSocket, WebSocketDisconnect

from api import calendar as cal
from api.providers import eodhd as _eod
from api.providers import market as _market
from api.providers import quota
from api.providers.cache import TokenBucket

log = logging.getLogger("mrr.stream")

# ── Symbol universes (day-1 Markets spec) ─────────────────────────────────────

MACRO_TAPE_US = [
    "SPY", "QQQ", "IWM", "TLT", "IEF", "HYG", "LQD",
    "UUP", "GLD", "SLV", "USO", "CPER", "EEM", "EFA",
]
SINGLE_NAMES_US = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META",
    "TSLA", "AVGO", "TSM", "MU", "AMD", "COIN",
]
US_SYMBOLS = MACRO_TAPE_US + SINGLE_NAMES_US
CRYPTO_SYMBOLS = ["BTC-USD", "ETH-USD"]
FOREX_SYMBOLS = ["EURUSD", "USDJPY"]
VIX_SYMBOL = "VIX"  # index — not streamable; delayed REST poll (60 s in session, 30 min outside)

FEED_SYMBOLS = {"us": US_SYMBOLS, "crypto": CRYPTO_SYMBOLS, "forex": FOREX_SYMBOLS}

# REST real-time endpoint ticker suffixes per feed.
_REST_SUFFIX = {"us": ".US", "crypto": ".CC", "forex": ".FOREX"}

_WS_URL = "wss://ws.eodhistoricaldata.com/ws/{feed}?api_token={token}"
_REST_URL = "https://eodhd.com/api/real-time/{ticker}"

_BROADCAST_INTERVAL = 0.25  # coalesce upstream ticks; browsers paint ≤2×/s on top
_VIX_POLL_SECONDS = 60
_SEED_POLL_SECONDS = 300
_STATUS_INTERVAL = 30  # periodic status frame (stale flags) to browsers
# Outside the US session the delayed-quote endpoints have nothing new to say:
# the tape shows last closes until the opening bell. The REST refreshes drop
# to half-hourly there (launch-1); the WebSocket feeds, which cost no API
# calls, keep running so crypto and FX stay live around the clock.
CLOSED_REST_SECONDS = 1800

MAX_DYNAMIC_SYMBOLS = 20
DYNAMIC_IDLE_SECONDS = 600
# Per browser connection (review P1-3): messages per minute, and how many
# NEW symbols one socket may add per hour — a watch/unwatch loop cannot turn
# into a stream of paid REST seeds.
WS_MESSAGES_PER_MIN = 30
WS_NEW_SYMBOLS_PER_HOUR = 40
STALE_AFTER_SECONDS = {"us": 90.0, "crypto": 120.0, "forex": 120.0}
# EODHD's US market-status flag (`ms`: open | closed | extended-hours). A trade
# printed outside the regular session never moves the board (D1).
US_HOLD_STATES = frozenset({"extended-hours", "closed"})
_SYMBOL_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


def _load_token() -> str | None:
    """EODHD_API_TOKEN from the environment, else the repo-root .env file.
    The value is never logged and never leaves this process."""
    tok = os.environ.get("EODHD_API_TOKEN")
    if tok:
        return tok.strip() or None
    env_path = Path(__file__).resolve().parent.parent / ".env"
    try:
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line.startswith("EODHD_API_TOKEN=") and not line.startswith("#"):
                return line.split("=", 1)[1].strip().strip("\"'") or None
    except OSError:
        pass
    return None


def rest_interval(open_seconds: float, now: datetime | None = None) -> float:
    """How long a REST loop waits before its next call: its own cadence while
    the US session is open, CLOSED_REST_SECONDS outside it (launch-1)."""
    state = cal.session_state(now or datetime.now(timezone.utc))
    return open_seconds if state["is_open"] else CLOSED_REST_SECONDS


def _f(x: Any) -> float | None:
    """EODHD sends numbers as strings in some feeds — parse defensively. A
    non-finite value ("Infinity", "NaN") is no number: it would reach the
    browser as invalid JSON and fail the whole batch (Codex R-03)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# How long a failed or empty daily-bar read of a previous close waits before
# the relay asks again for the same symbol and session (fix/after-close-day-change).
BACKFILL_RETRY_S = 600.0

# Verifier V-1: the backfill and the split check share the provider layer's
# token bucket with visitors' lookups. A cold restart after the close reads one
# daily bar (and a split list) per US symbol, so each read waits until the
# bucket holds this many tokens beyond what the read takes, leaving visitors a
# burst of their own; a read that cannot get them within BUDGET_WAIT_S ends the
# pass, and the next seed pass picks up the rest.
BACKFILL_VISITOR_RESERVE = 10
BUDGET_WAIT_S = 20.0

def _background_read(fn, *args):
    """Run a provider read for the relay's backfill or split check so that it
    takes a token only while BACKFILL_VISITOR_RESERVE stay for visitors,
    checked and taken atomically (review 2). Runs in a worker thread."""
    with _eod.background_reads(BACKFILL_VISITOR_RESERVE):
        return fn(*args)


# Codex R-25: a prior-session REST row anchors the next session only when it
# is that session's regular close: stamped within this many seconds before the
# regular close, up to and including it (early closes included).
CLOSE_EVIDENCE_S = 300


def regular_hours(ts: float) -> bool:
    """Whether an epoch-seconds stamp falls inside its own New York session's
    regular hours, open to close inclusive (early closes included); False on a
    weekend or holiday."""
    b = cal.session_bounds(_ny_day(ts))
    return b is not None and b[0].timestamp() <= ts <= b[1].timestamp()


def target_session(now: datetime) -> date:
    """The US session a previous close is kept FOR: today when today is a
    trading day, else the next one (Codex R-01)."""
    d = now.astimezone(cal.NY).date()
    return d if cal.is_trading_day(d) else cal.next_trading_day(d)


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _ny_day(ts: float) -> date:
    """The New York calendar date of an epoch-seconds stamp: the session a
    US print or REST row belongs to."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(cal.NY).date()


def feed_for_symbol(sym: str) -> str | None:
    """Which upstream feed streams a house-canonical symbol, or None when the
    relay cannot stream it (indices, non-US listings)."""
    s = sym.upper()
    if any(ch not in _SYMBOL_OK for ch in s) or not (1 <= len(s) <= 12):
        return None
    if s.endswith("-USD") and s[:-4].isalpha() and 2 <= len(s) - 4 <= 6:
        return "crypto"
    if len(s) == 6 and s.isalpha() and s[:3] != s[3:] and s[:3] in _FX_CCY and s[3:] in _FX_CCY:
        return "forex"
    if "." in s:
        base, _, exch = s.partition(".")
        return "us" if exch in ("US", "") or (len(exch) == 1 and base.isalpha()) else None
    return "us" if s.replace("-", "").isalnum() else None


_FX_CCY = {"USD", "EUR", "JPY", "GBP", "CHF", "CAD", "AUD", "NZD", "CNY", "CNH", "SEK", "NOK", "MXN", "ZAR", "HKD", "SGD", "KRW", "INR", "BRL"}


def _ws_symbol(sym: str, feed: str) -> str:
    s = sym.upper()
    if feed == "us":
        base, _, _exch = s.partition(".")
        return base  # EODHD US feed takes bare tickers; share classes use "-"
    return s


class QuoteHub:
    """Holds the latest quote per symbol, the browser fanout set, and the
    upstream tasks. One instance per process, started from the app lifespan."""

    def __init__(self) -> None:
        self.token = _load_token()
        self.quotes: dict[str, dict] = {}
        self.feeds: dict[str, str] = {
            "us": "off", "crypto": "off", "forex": "off", "vix": "off",
        }
        self._clients: set[WebSocket] = set()
        self._dirty: set[str] = set()
        self._tasks: list[asyncio.Task] = []
        self._started = False
        self._ws: dict[str, Any] = {}  # live upstream socket per feed
        self._backoff: dict[str, float] = {"us": 1.0, "crypto": 1.0, "forex": 1.0}
        # Dynamic subscriptions: symbol → {"feed", "watchers": set[ws], "last_seen": monotonic}
        self._dynamic: dict[str, dict] = {}
        self._watch_lock = asyncio.Lock()
        # US symbol → (previous regular-session close, the New York date of the
        # session it is the previous close FOR). Kept from REST rows; a US tick
        # reads it only when the tick belongs to that session.
        self._prev_close: dict[str, tuple[float, date]] = {}
        # How each anchor was learned (Codex R-01, R-25): ("a", ts) from a row
        # dated the target session (its previousClose), ("b", ts) from the
        # previous session's row stamped in the last five minutes of its
        # regular hours (its close). An "a" anchor supersedes a "b" one;
        # nothing else sets or overwrites either. ("e", 0.0): read from EODHD's
        # daily bars because no row gave one (fix/after-close-day-change);
        # either row kind replaces it.
        self._prev_close_how: dict[str, tuple[str, float]] = {}
        # The anchor of the session before the target, kept when the target
        # moves on (midnight): the board still holds that session's closing
        # quote, which is priced against it until the next open
        # (fix/after-close-day-change). Same shape as _prev_close.
        self._held_close: dict[str, tuple[float, date]] = {}
        # (symbol, session[, "split"]) → monotonic time of the last daily-bar
        # or split-list read.
        self._backfill_tried: dict[tuple, float] = {}
        # Codex S-02: a (b) anchor is the prior session's close on that
        # session's share basis. Until EODHD's split list is read for the
        # target session it is (symbol, session) in _b_unchecked and prices
        # nothing (Codex S-03); once read, the factor is kept so a re-polled
        # (b) row lands on the same basis.
        self._b_unchecked: set[tuple[str, date]] = set()
        self._b_factor: dict[tuple[str, date], float] = {}
        # Ops counters for /api/stream/debug — how many raw frames each feed
        # delivered, how often it (re)connected, and what got stored/flushed.
        self.stats: dict[str, Any] = {
            "feed_frames": {"us": 0, "crypto": 0, "forex": 0},
            "feed_connects": {"us": 0, "crypto": 0, "forex": 0},
            "feed_last_error": {"us": None, "crypto": None, "forex": None, "vix": None},
            "feed_last_frame_at": {"us": None, "crypto": None, "forex": None, "vix": None},
            # BH2: when a QUOTE last printed on each feed, from the quote's own
            # timestamp — freshness states this on screen, frame arrival cannot.
            "feed_last_tick_at": {"us": None, "crypto": None, "forex": None, "vix": None},
            "feed_last_change_at": {"us": None, "crypto": None, "forex": None, "vix": None},
            "ticks_stored": 0,
            # US prints outside the regular session, held off the board (D1).
            "us_ticks_held": 0,
            # Codex R-04: US REST rows outside their session held against a regular-session quote.
            "us_rest_held": 0,
            # Previous closes read from EODHD's daily bars after a restart (fix/after-close-day-change).
            "us_anchor_backfills": 0,
            # (b) anchors put on the next session's share basis across a split (Codex S-02).
            "us_anchor_split_adjusted": 0,
            # Backfill passes cut short to leave visitors provider budget (verifier V-1).
            "us_anchor_budget_waits": 0,
            "flushes_sent": 0,
            "dynamic_subscribes": 0,
            "dynamic_unsubscribes": 0,
            "dynamic_rejected": 0,
        }
        self._last_frame_mono: dict[str, float | None] = {"us": None, "crypto": None, "forex": None, "vix": None}

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if not self.token:
            log.warning("EODHD_API_TOKEN not set — live stream disabled, feeds stay off")
            return
        for feed in ("us", "crypto", "forex"):
            self._tasks.append(asyncio.create_task(self._run_feed(feed)))
        self._tasks.append(asyncio.create_task(self._vix_loop()))
        self._tasks.append(asyncio.create_task(self._seed_loop()))
        self._tasks.append(asyncio.create_task(self._flush_loop()))
        self._tasks.append(asyncio.create_task(self._status_loop()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        self._tasks.clear()
        self._started = False

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token else text

    # ── stale / degraded verdicts ────────────────────────────────────────────

    def _session_open(self, feed: str, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        if feed == "crypto":
            return True
        if feed == "forex":
            ny = now.astimezone(cal.NY)
            # FX trades Sunday 17:00 ET → Friday 17:00 ET.
            wd, hr = ny.weekday(), ny.hour
            return not (wd == 5 or (wd == 6 and hr < 17) or (wd == 4 and hr >= 17))
        return cal.session_state(now)["is_open"]

    def stale_flags(self, now: datetime | None = None, mono: float | None = None) -> dict[str, bool]:
        """A feed is stale when it claims to be open, its market is trading,
        and no frame has arrived within the feed's allowance. The VIX poll is
        stale after three missed polls at the cadence it is actually on: every
        60 s in session, half-hourly outside it (launch-1 verify loop 1: at the
        closed cadence it read as silent on most nights and weekends)."""
        out: dict[str, bool] = {}
        now = now or datetime.now(timezone.utc)
        mono = time.monotonic() if mono is None else mono
        for feed in ("us", "crypto", "forex"):
            state = self.feeds.get(feed)
            last = self._last_frame_mono.get(feed)
            stale = False
            if state == "open" and self._session_open(feed, now):
                stale = last is None or (mono - last) > STALE_AFTER_SECONDS[feed]
            out[feed] = stale
        vix_last = self._last_frame_mono.get("vix")
        if self.feeds.get("vix") != "rest":
            out["vix"] = False
        elif vix_last is None:
            out["vix"] = True
        else:
            age = mono - vix_last
            # The longer of the cadence now and the cadence when it last
            # polled: just after the bell, a poll from the closed hours is due
            # within half a minute, not overdue.
            polled_at = now - timedelta(seconds=age)
            cadence = max(rest_interval(_VIX_POLL_SECONDS, now), rest_interval(_VIX_POLL_SECONDS, polled_at))
            out["vix"] = age > 3 * cadence
        return out

    def degraded(self) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        if not self.token:
            reasons.append("EODHD_API_TOKEN not configured — relay off; quotes are stored closes")
            return True, reasons
        stale = self.stale_flags()
        for feed in ("us", "crypto", "forex"):
            state = self.feeds.get(feed)
            if state == "auth_failed":
                reasons.append(f"{feed} feed: EODHD rejected the token")
            elif state in ("closed", "connecting") and self._session_open(feed):
                reasons.append(f"{feed} feed is {state} during its trading session")
            elif stale.get(feed):
                reasons.append(f"{feed} feed is open but silent for over {int(STALE_AFTER_SECONDS[feed])} s during its session")
        if self.feeds.get("vix") == "closed":
            reasons.append("VIX delayed poll failing")
        return bool(reasons), reasons

    def debug(self) -> dict:
        """Ops view for /api/stream/debug — symbols and counts only, never a token."""
        is_degraded, reasons = self.degraded()
        dyn_syms = sorted(self._dynamic)
        return {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "token_configured": bool(self.token),
            "feeds": dict(self.feeds),
            "feed_stale": self.stale_flags(),
            "degraded": is_degraded,
            "degraded_reasons": reasons,
            "clients": len(self._clients),
            "symbols_stored": len(self.quotes),
            "reconnect_backoff_s": dict(self._backoff),
            "subscriptions": {
                "fixed": {feed: len(syms) for feed, syms in FEED_SYMBOLS.items()},
                "dynamic": len(dyn_syms),
                "dynamic_max": MAX_DYNAMIC_SYMBOLS,
                "dynamic_symbols": dyn_syms,
                "active_total": sum(len(s) for s in FEED_SYMBOLS.values()) + len(dyn_syms),
            },
            "session": cal.session_state(datetime.now(timezone.utc)),
            **self.stats,
        }

    # ── browser fanout ───────────────────────────────────────────────────────

    def _status_payload(self) -> dict:
        is_degraded, reasons = self.degraded()
        return {"type": "status", "feeds": self.feeds, "stale": self.stale_flags(), "degraded": is_degraded, "degraded_reasons": reasons}

    async def register(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        try:
            is_degraded, reasons = self.degraded()
            await ws.send_text(json.dumps({
                "type": "snapshot",
                "items": list(self.quotes.values()),
                "feeds": self.feeds,
                "stale": self.stale_flags(),
                "degraded": is_degraded,
                "degraded_reasons": reasons,
                "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }))
            budget = {"msgs": TokenBucket(rate=WS_MESSAGES_PER_MIN / 60.0, burst=WS_MESSAGES_PER_MIN), "syms": TokenBucket(rate=WS_NEW_SYMBOLS_PER_HOUR / 3600.0, burst=10)}
            while True:
                raw = await ws.receive_text()
                if len(raw) > 2048 or not budget["msgs"].take():
                    continue  # never parse an oversized frame; drop a chatty client's extras
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    await self._handle_client_message(ws, msg, budget["syms"])
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 — any transport error just drops the client
            pass
        finally:
            self._clients.discard(ws)
            await self._drop_watcher(ws)

    async def _handle_client_message(self, ws: WebSocket, msg: dict, sym_budget: TokenBucket | None = None) -> None:
        action = msg.get("action")
        syms = msg.get("symbols")
        if action not in ("watch", "unwatch") or not isinstance(syms, list):
            return
        syms = [str(s).upper() for s in syms[:MAX_DYNAMIC_SYMBOLS] if isinstance(s, str)]
        if action == "watch":
            for s in syms:
                if not self._is_fixed(s) and s not in self._dynamic and sym_budget is not None and not sym_budget.take():
                    self.stats["dynamic_rejected"] += 1
                    continue
                await self.watch(s, ws)
        else:
            for s in syms:
                await self.unwatch(s, ws)

    async def _send_all(self, payload: dict) -> None:
        if not self._clients:
            return
        text = json.dumps(payload)
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _set_feed(self, feed: str, state: str) -> None:
        if self.feeds.get(feed) != state:
            self.feeds[feed] = state
            self.stats["feed_last_change_at"][feed] = _iso(time.time())
            log.info("feed %s → %s", feed, state)
            await self._send_all(self._status_payload())

    def _mark_frame(self, feed: str) -> None:
        """When a frame last ARRIVED on this socket — connection liveness. Acks,
        heartbeats and crypto prints all count, so this is not a data date."""
        self._last_frame_mono[feed] = time.monotonic()
        self.stats["feed_last_frame_at"][feed] = _iso(time.time())

    def _feed_of(self, sym: str) -> str | None:
        """Which feed a stored quote belongs to. VIX is its own delayed poll, not
        a US print, so it can never date the US feed (BH2)."""
        if sym == VIX_SYMBOL:
            return "vix"
        if sym in US_SYMBOLS:
            return "us"
        if sym in CRYPTO_SYMBOLS:
            return "crypto"
        if sym in FOREX_SYMBOLS:
            return "forex"
        return (self._dynamic.get(sym) or {}).get("feed") or feed_for_symbol(sym)

    def _mark_tick(self, sym: str, t_ms: float | None) -> None:
        """When a QUOTE last printed on this feed, from the quote's own timestamp.
        Never moves backwards, so a late frame cannot rewind the feed's date."""
        feed = self._feed_of(sym)
        if feed is None or t_ms is None:
            return
        # A stamp beyond the horizon is a clock or parse fault, not freshness
        # (the same rule api/freshness.py applies): since the stamp only moves
        # forward, one bad tick would otherwise date the feed into the future
        # for the life of the process.
        if t_ms / 1000.0 > time.time() + 2 * 86400:
            return
        stamp = _iso(t_ms / 1000.0)
        prev = self.stats["feed_last_tick_at"].get(feed)
        if stamp and (prev is None or stamp > prev):
            self.stats["feed_last_tick_at"][feed] = stamp

    def _update(self, sym: str, quote: dict) -> None:
        self.quotes[sym] = quote
        self._dirty.add(sym)
        self.stats["ticks_stored"] += 1
        self._mark_tick(sym, quote.get("t"))

    async def _flush_loop(self) -> None:
        """Coalesced fanout — at most one batch every 250ms."""
        while True:
            await asyncio.sleep(_BROADCAST_INTERVAL)
            if not self._dirty:
                continue
            items = [self.quotes[s] for s in self._dirty if s in self.quotes]
            self._dirty.clear()
            self.stats["flushes_sent"] += 1
            await self._send_all({"type": "quotes", "items": items})

    async def _status_loop(self) -> None:
        """Periodic status (stale flags change without a feed transition) and
        the idle sweep for dynamic subscriptions."""
        last_stale: dict[str, bool] = {}
        while True:
            await asyncio.sleep(_STATUS_INTERVAL)
            try:
                stale = self.stale_flags()
                if stale != last_stale:
                    last_stale = stale
                    await self._send_all(self._status_payload())
                await self._expire_dynamic()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("status loop: %s", self._redact(repr(exc)))

    # ── dynamic subscriptions (bounded) ──────────────────────────────────────

    def _is_fixed(self, sym: str) -> bool:
        return any(sym in syms for syms in FEED_SYMBOLS.values()) or sym == VIX_SYMBOL

    async def watch(self, sym: str, ws: WebSocket | None) -> bool:
        """Ask the relay to stream one more symbol. Returns False when the
        symbol cannot be streamed or the dynamic budget is spent."""
        sym = sym.upper()
        if self._is_fixed(sym):
            return True
        feed = feed_for_symbol(sym)
        if feed is None:
            self.stats["dynamic_rejected"] += 1
            return False
        async with self._watch_lock:
            entry = self._dynamic.get(sym)
            if entry is None:
                if len(self._dynamic) >= MAX_DYNAMIC_SYMBOLS:
                    # Evict the longest-idle unwatched symbol, else refuse.
                    idle = [(e["last_seen"], s) for s, e in self._dynamic.items() if not e["watchers"]]
                    if not idle:
                        self.stats["dynamic_rejected"] += 1
                        return False
                    _, victim = min(idle)
                    await self._unsubscribe_upstream(victim)
                entry = {"feed": feed, "watchers": set(), "last_seen": time.monotonic()}
                self._dynamic[sym] = entry
                await self._subscribe_upstream(sym, feed)
                # The delayed REST seed is a paid call: it shares the provider
                # layer's global bucket, so a burst of new symbols cannot
                # multiply upstream requests.
                if _eod._bucket.take():
                    asyncio.create_task(self._seed_symbols([sym]))
            entry["last_seen"] = time.monotonic()
            if ws is not None:
                entry["watchers"].add(ws)
        return True

    async def unwatch(self, sym: str, ws: WebSocket | None) -> None:
        sym = sym.upper()
        async with self._watch_lock:
            entry = self._dynamic.get(sym)
            if entry is None:
                return
            if ws is not None:
                entry["watchers"].discard(ws)
            entry["last_seen"] = time.monotonic()

    async def _drop_watcher(self, ws: WebSocket) -> None:
        async with self._watch_lock:
            for entry in self._dynamic.values():
                if ws in entry["watchers"]:
                    entry["watchers"].discard(ws)
                    entry["last_seen"] = time.monotonic()

    async def _expire_dynamic(self) -> None:
        now = time.monotonic()
        async with self._watch_lock:
            for sym in [s for s, e in self._dynamic.items() if not e["watchers"] and now - e["last_seen"] > DYNAMIC_IDLE_SECONDS]:
                await self._unsubscribe_upstream(sym)

    async def _subscribe_upstream(self, sym: str, feed: str) -> None:
        ws = self._ws.get(feed)
        if ws is None or self.feeds.get(feed) != "open":
            return  # the feed task re-sends every active symbol on (re)connect
        try:
            await ws.send(json.dumps({"action": "subscribe", "symbols": _ws_symbol(sym, feed)}))
            self.stats["dynamic_subscribes"] += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("dynamic subscribe %s failed: %s", sym, self._redact(repr(exc)))

    async def _unsubscribe_upstream(self, sym: str) -> None:
        entry = self._dynamic.pop(sym, None)
        if entry is None:
            return
        ws = self._ws.get(entry["feed"])
        if ws is not None and self.feeds.get(entry["feed"]) == "open":
            try:
                await ws.send(json.dumps({"action": "unsubscribe", "symbols": _ws_symbol(sym, entry["feed"])}))
                self.stats["dynamic_unsubscribes"] += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("dynamic unsubscribe %s failed: %s", sym, self._redact(repr(exc)))

    def _active_symbols(self, feed: str) -> list[str]:
        fixed = [_ws_symbol(s, feed) for s in FEED_SYMBOLS[feed]]
        dyn = [_ws_symbol(s, feed) for s, e in self._dynamic.items() if e["feed"] == feed]
        return fixed + dyn

    # ── upstream: EODHD WebSocket feeds ──────────────────────────────────────

    async def _run_feed(self, feed: str) -> None:
        url = _WS_URL.format(feed=feed, token=self.token)
        backoff = 1.0
        while True:
            try:
                await self._set_feed(feed, "connecting")
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    self._ws[feed] = ws
                    self.stats["feed_connects"][feed] += 1
                    await ws.send(json.dumps({"action": "subscribe", "symbols": ",".join(self._active_symbols(feed))}))
                    await self._set_feed(feed, "open")
                    async for raw in ws:
                        self.stats["feed_frames"][feed] += 1
                        self._mark_frame(feed)
                        msg = json.loads(raw)
                        if not self._is_auth_error(msg) and backoff != 1.0:
                            # Reset only once EODHD has accepted the subscription
                            # (the 200 ack or a tick). Resetting on socket open let a
                            # refused subscribe (422 symbols limit) reconnect every
                            # second forever.
                            backoff = 1.0
                            self._backoff[feed] = backoff
                        if self._is_auth_error(msg):
                            # EODHD answers the subscribe with a status frame. A
                            # 401/403 is the token; anything else (a per-token
                            # connection limit after a restart, a transient
                            # refusal) is a normal drop that heals on its own.
                            code = msg.get("status_code")
                            note = self._redact(str(msg.get("message", "")))[:120]
                            self.stats["feed_last_error"][feed] = f"status {code}: {note}"
                            if code in (401, 403):
                                await self._set_feed(feed, "auth_failed")
                                log.error("feed %s: EODHD rejected the token (status %s)", feed, code)
                                backoff = 300.0  # retry slowly — a bad token won't heal fast
                            else:
                                log.warning("feed %s: EODHD refused the subscription (status %s: %s)", feed, code, note)
                            break
                        self._handle_tick(feed, msg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — network errors retry forever
                self.stats["feed_last_error"][feed] = self._redact(repr(exc))
                log.warning("feed %s dropped: %s", feed, self._redact(str(exc)))
            finally:
                self._ws.pop(feed, None)
            if self.feeds.get(feed) != "auth_failed":
                await self._set_feed(feed, "closed")
            self._backoff[feed] = backoff
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 30.0) if backoff < 300 else 300.0

    @staticmethod
    def _is_auth_error(msg: dict) -> bool:
        # EODHD acks the subscription with {"status_code": 200, "message": "Authorized"}.
        code = msg.get("status_code")
        return code is not None and code != 200

    def _handle_tick(self, feed: str, msg: dict) -> None:
        sym = msg.get("s")
        if not sym:
            return  # ack / heartbeat frames carry no symbol
        price = _f(msg.get("p"))
        if price is None and feed == "forex":
            # Forex frames carry ask/bid, no trade price — use the midpoint.
            a, b = _f(msg.get("a")), _f(msg.get("b"))
            if a is not None and b is not None:
                price = (a + b) / 2.0
            else:
                price = a if a is not None else b
        if price is None:
            return
        if feed == "us" and msg.get("ms") in US_HOLD_STATES:
            # D1: a pre- or post-market print leaves the regular-session quote
            # standing (and does not date the feed: the board's last print is
            # the regular one).
            self.stats["us_ticks_held"] += 1
            return
        t = _f(msg.get("t"))
        dc, dd = _f(msg.get("dc")), _f(msg.get("dd"))
        if feed == "us" and dc is None:
            dc, dd = self._day_change(sym, price, t)
        self._update(sym, {
            "s": sym,
            "p": price,
            "dc": dc,
            "dd": dd,
            "t": t,
            "delayed": False,
            "src": "ws",
        })

    def _anchor_for(self, sym: str, session: date) -> float | None:
        """The previous regular-session close the relay holds FOR `session`:
        the target anchor, or the one kept from the session before it. A rule
        (b) anchor whose split basis is not yet read prices nothing (Codex
        S-03: across a split it is on the old share basis)."""
        if (sym, session) in self._b_unchecked:
            return None
        for kept in (self._prev_close.get(sym), self._held_close.get(sym)):
            if kept is not None and kept[1] == session:
                return kept[0]
        return None

    def _day_change(self, sym: str, price: float, t_ms: float | None) -> tuple[float | None, float | None]:
        """(dc %, dd $) of a US print against the previous regular-session
        close of the print's own session; (None, None) without one."""
        day = _ny_day(t_ms / 1000.0) if t_ms is not None else datetime.now(timezone.utc).astimezone(cal.NY).date()
        prev = self._anchor_for(sym, day)
        if prev is None:
            return None, None
        dd = price - prev
        dc = dd / prev * 100.0
        if not (math.isfinite(dc) and math.isfinite(dd)):
            return None, None  # Codex R-03: never cache or broadcast a non-finite change
        return round(dc, 4), round(dd, 4)

    def _note_prev_close(self, sym: str, row: dict, ts: float | None, now: datetime | None) -> None:
        """Keep a US symbol's previous regular-session close from its REST row
        (Codex R-01). The anchor is FOR the target session (today if it is a
        trading day, else the next one) and is accepted only from
          (a) a row dated the target session: its previousClose, or
          (b) a row dated the trading session immediately before the target,
              stamped within the last CLOSE_EVIDENCE_S seconds of that
              session's regular hours, up to and including the close (early
              closes included): its close (Codex R-25: only that is evidence
              the row is the session's regular close).
        Any other row (an older session, a pre-market or mid-session or
        after-the-close print of the prior session, a clock fault) sets
        nothing and never overwrites a valid anchor; the anchor then waits for
        a target-session row's previousClose. (a) supersedes (b). A row dated
        the target session but stamped at or after its regular close is not
        (a) evidence (fix/after-close-day-change: its previousClose can be a
        late price of that same session). A new or changed anchor re-prices
        the retained quote of that session (Codex R-02); the anchor it
        replaces, when it was for the session before, is kept for the quote
        of that session still on the board."""
        if ts is None:
            return
        target = target_session(now or datetime.now(timezone.utc))
        row_day = _ny_day(ts)
        if row_day == target:
            if _market.us_row_after_close(ts):
                return  # fix/after-close-day-change: not evidence of the previous close
            how, prev = "a", _f(row.get("previousClose"))
        elif row_day == cal.previous_trading_day(target):
            bounds = cal.session_bounds(row_day)
            close = bounds[1].timestamp() if bounds is not None else None
            if close is None or not (close - CLOSE_EVIDENCE_S <= ts <= close):
                return  # Codex R-25: not evidence of that session's regular close
            how, prev = "b", _f(row.get("close"))
        else:
            return  # an older session, or a clock fault
        if prev is None or prev <= 0:
            return  # Codex R-03: finite (via _f) and positive only
        if how == "b" and (sym, target) in self._b_factor:
            prev = prev / self._b_factor[(sym, target)]  # Codex S-02: the split basis already read
        kept = self._prev_close.get(sym)
        kept_how = self._prev_close_how.get(sym)
        if kept is not None and kept[1] == target and kept_how is not None:
            if kept_how[0] == "a" and how == "b":
                return  # (a) supersedes (b)
            if kept_how[0] == how and ts < kept_how[1]:
                return  # an older row of the same kind never replaces a newer one
        self._prev_close_how[sym] = (how, ts)
        was_held_back = (sym, target) in self._b_unchecked
        if how == "b" and (sym, target) not in self._b_factor:
            self._b_unchecked.add((sym, target))
        else:
            self._b_unchecked.discard((sym, target))
        if kept == (prev, target):
            if was_held_back and (sym, target) not in self._b_unchecked:
                # Independent review P2-a: the same close, now settled by an (a)
                # row, prices the quote it held back (S-03) until now.
                self._reprice(sym)
            return
        if kept is not None and kept[1] < target:
            self._held_close[sym] = kept
        self._prev_close[sym] = (prev, target)
        self._reprice(sym)

    def _reprice(self, sym: str) -> None:
        """Codex R-02: when a symbol's anchor is set or changes, recompute the
        day change of its retained US quote (a WS tick, or a REST row stamped at
        or after its session's close) for that session from the quote's own
        price, keeping its price and timestamp, and send it again."""
        q = self.quotes.get(sym)
        if not q or q.get("src") not in ("ws", "rest") or self._feed_of(sym) != "us":
            return
        price = _f(q.get("p"))
        if price is None or q.get("t") is None:
            return
        if q["src"] == "rest" and not _market.us_row_after_close(q["t"] / 1000.0):
            return  # a row stamped before the close keeps EODHD's own change
        dc, dd = self._day_change(sym, price, q["t"])
        if dc is None or (dc, dd) == (q.get("dc"), q.get("dd")):
            return
        self.quotes[sym] = {**q, "dc": dc, "dd": dd}
        self._dirty.add(sym)

    # ── upstream: REST delayed quotes (VIX + off-hours seed) ─────────────────

    async def _fetch_rest(self, client: httpx.AsyncClient, tickers: list[str]) -> list[dict]:
        """EODHD delayed real-time endpoint; batches via the s= parameter."""
        first, rest = tickers[0], tickers[1:]
        params = {"api_token": self.token, "fmt": "json"}
        if rest:
            params["s"] = ",".join(rest)
        # The relay calls the delayed-quote endpoint directly, so it records
        # its own usage: one API call per ticker in the request (launch-1).
        quota.record(f"/real-time/{first}", family="relay_rest", tickers=len(tickers))
        r = await client.get(_REST_URL.format(ticker=first), params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else [data]

    def _store_rest_quote(self, row: dict, *, delayed: bool, now: datetime | None = None) -> None:
        code = str(row.get("code", ""))
        sym = code.rsplit(".", 1)[0] if "." in code else code
        if not sym:
            return
        price = _f(row.get("close"))
        if price is None:
            return
        ts = _f(row.get("timestamp"))
        live = self.quotes.get(sym)
        if self._feed_of(sym) == "us":
            self._note_prev_close(sym, row, ts, now)
            # Codex R-04: a US row stamped outside its own session's regular
            # hours (pre-market, after the close, a closed day) never replaces
            # a quote from a regular session; it may still seed the anchor
            # above. With no quote yet (a restart after hours) it is stored.
            if live and (ts is None or not regular_hours(ts)) and live.get("t") is not None and regular_hours(live["t"] / 1000.0):
                self.stats["us_rest_held"] += 1
                return
        # Never let a 15-min-delayed REST row clobber a fresher WS tick.
        if live and live.get("src") == "ws" and ts is not None and live.get("t"):
            if live["t"] >= ts * 1000.0:
                return
        if self._feed_of(sym) == "us" and _market.us_row_after_close(ts):
            # fix/after-close-day-change: a row stamped at or after its session's
            # close is priced by the relay's own arithmetic against the previous
            # close of that session, as a US tick is; null without one (the
            # daily-bar backfill then supplies it). A row stamped before the
            # close keeps EODHD's own change, as before (independent review:
            # its previousClose is the right one).
            dc, dd = self._day_change(sym, price, ts * 1000.0)  # type: ignore[operator]
        else:
            dc, dd = _f(row.get("change_p")), _f(row.get("change"))
        self._update(sym, {
            "s": sym,
            "p": price,
            "dc": dc,
            "dd": dd,
            "t": ts * 1000.0 if ts is not None else None,
            "delayed": delayed,
            "src": "rest",
        })

    async def _pace(self, open_seconds: float) -> None:
        """Wait out one REST cycle, re-checking the session every 30 s so the
        opening bell is never more than half a minute away (launch-1)."""
        waited = 0.0
        while True:
            target = rest_interval(open_seconds)
            if waited >= target:
                return
            step = min(30.0, target - waited)
            await asyncio.sleep(step)
            waited += step

    async def _vix_loop(self) -> None:
        async with httpx.AsyncClient() as client:
            while True:
                try:
                    rows = await self._fetch_rest(client, [f"{VIX_SYMBOL}.INDX"])
                    for row in rows:
                        self._store_rest_quote(row, delayed=True)
                    self._mark_frame("vix")
                    await self._set_feed("vix", "rest")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self.stats["feed_last_error"]["vix"] = self._redact(repr(exc))
                    log.warning("VIX poll failed: %s", self._redact(str(exc)))
                    await self._set_feed("vix", "closed")
                await self._pace(_VIX_POLL_SECONDS)

    def _rest_tickers(self, symbols: list[str]) -> list[str]:
        out = []
        for s in symbols:
            feed = self._feed_of(s)
            if feed not in _REST_SUFFIX:  # None, or VIX, which has its own poll
                continue
            base = s if "." in s and feed != "us" else s.partition(".")[0]
            out.append(base + _REST_SUFFIX[feed])
        return out

    async def _seed_symbols(self, symbols: list[str]) -> None:
        tickers = self._rest_tickers(symbols)
        if not tickers or not self.token:
            return
        try:
            async with httpx.AsyncClient() as client:
                for i in range(0, len(tickers), 15):
                    for row in await self._fetch_rest(client, tickers[i : i + 15]):
                        self._store_rest_quote(row, delayed=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("REST seed for %s failed: %s", symbols[:3], self._redact(str(exc)))
        await self._backfill_anchors()

    def _set_backfilled_anchor(self, sym: str, session: date, prev: float, now: datetime | None = None) -> bool:
        """Keep a previous close read from the daily bars FOR `session`, unless
        the relay already holds one for it; re-price the quote of that
        session. The target session's anchor is replaced by any later (a) or
        (b) row; an earlier session's is kept until the target moves on."""
        if not (math.isfinite(prev) and prev > 0) or self._anchor_for(sym, session) is not None:
            return False
        target = target_session(now or datetime.now(timezone.utc))
        slot = self._anchor_slot(sym, session)
        if slot is not None:
            # Codex S-05: a held-back (b) anchor for this session is replaced
            # where it is kept (the target slot when nothing rotated it past
            # midnight), so one session never has two anchors.
            slot[sym] = (prev, session)
            if slot is self._prev_close:
                self._prev_close_how[sym] = ("e", 0.0)
        elif session == target:
            kept = self._prev_close.get(sym)
            if kept is not None and kept[1] < target:
                self._held_close[sym] = kept
            self._prev_close[sym] = (prev, session)
            self._prev_close_how[sym] = ("e", 0.0)
        elif session < target:
            self._held_close[sym] = (prev, session)
        else:
            return False
        # Codex S-04: the daily-bar close is already on the session's share
        # basis, so it settles a pending split check for either slot (a later
        # check would divide it again).
        self._b_unchecked.discard((sym, session))
        self._reprice(sym)
        return True

    async def _backfill_anchors(self, now: datetime | None = None) -> None:
        """fix/after-close-day-change: for each US quote on the board whose
        session has no previous close in the relay (a restart after the close,
        or before the open with the last session's close on the board), read
        the close of the session before it from EODHD's daily bars, once per
        symbol and session (on a failure or a miss, again at the first seed
        pass at least BACKFILL_RETRY_S later). Each read waits for budget
        (`_await_budget`); a pass that cannot get it stops, and the next pass
        asks for the symbols it left."""
        if not self.token:
            return
        mono = time.monotonic()
        for key in [k for k, at in self._backfill_tried.items() if mono - at > 86400.0]:
            self._backfill_tried.pop(key, None)
        if not await self._check_b_splits(mono):
            return  # review 3: a read refused for budget ends the whole pass
        for sym, q in list(self.quotes.items()):
            if self._feed_of(sym) != "us" or q.get("src") not in ("ws", "rest") or q.get("dc") is not None or q.get("t") is None:
                continue
            session = _ny_day(q["t"] / 1000.0)
            if not cal.is_trading_day(session) or self._anchor_for(sym, session) is not None:
                continue
            tried = self._backfill_tried.get((sym, session))
            if tried is not None and mono - tried < BACKFILL_RETRY_S:
                continue
            codes = self._rest_tickers([sym])
            if not codes:
                continue
            # A daily-bar read and, uncached, the split list behind it.
            if not await self._await_budget(2):
                return
            # Review 2: another pass may have started this read while we waited.
            tried = self._backfill_tried.get((sym, session))
            if (tried is not None and mono - tried < BACKFILL_RETRY_S) or self._anchor_for(sym, session) is not None:
                continue
            self._backfill_tried[(sym, session)] = mono
            try:
                prev = await asyncio.to_thread(_background_read, _market.previous_close, codes[0], session)
            except _eod.RateLimited:
                # Refused for budget, not a miss: stop here, ask again next pass.
                self._backfill_tried.pop((sym, session), None)
                self.stats["us_anchor_budget_waits"] += 1
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("previous close for %s (%s) unavailable: %s", sym, session, self._redact(str(exc)))
                continue
            if prev is not None and self._set_backfilled_anchor(sym, session, prev, now):
                self.stats["us_anchor_backfills"] += 1

    async def _await_budget(self, calls: int) -> bool:
        """Verifier V-1: wait (without blocking the loop) until the shared
        bucket can serve `calls` upstream calls and still leave visitors
        BACKFILL_VISITOR_RESERVE tokens. False after BUDGET_WAIT_S."""
        step = 0.2
        waits = max(1, math.ceil(BUDGET_WAIT_S / step))  # counted, not clocked
        while not _eod._bucket.available(calls + BACKFILL_VISITOR_RESERVE):
            if waits <= 0:
                self.stats["us_anchor_budget_waits"] += 1
                return False
            waits -= 1
            await asyncio.sleep(step)
        return True

    def _anchor_slot(self, sym: str, session: date) -> dict[str, tuple[float, date]] | None:
        for slot in (self._prev_close, self._held_close):
            kept = slot.get(sym)
            if kept is not None and kept[1] == session:
                return slot
        return None

    async def _check_b_splits(self, mono: float) -> bool:
        """Codex S-02: a (b) anchor is the prior session's close, on that
        session's share basis. Read EODHD's split list for the session it is
        FOR; across a split, divide the anchor by the split factor and
        re-price the quote. Until the read succeeds the anchor prices nothing
        (Codex S-03, `_anchor_for`). An unreadable split drops the anchor (no
        basis, no number); a failed read keeps it held back and asks again
        after BACKFILL_RETRY_S. Runs right after the REST rows that set it are
        stored, before the backfill reads any daily bar. False when a read could not
        get budget (review 3): the caller's pass ends there."""
        for cutoff_key in [k for k in self._b_factor if k[1] < date.today() - timedelta(days=10)]:
            self._b_factor.pop(cutoff_key, None)
        for sym, session in sorted(self._b_unchecked):
            slot = self._anchor_slot(sym, session)
            if slot is None:
                self._b_unchecked.discard((sym, session))
                continue
            tried = self._backfill_tried.get((sym, session, "split"))
            if tried is not None and mono - tried < BACKFILL_RETRY_S:
                continue
            codes = self._rest_tickers([sym])
            if not codes:
                continue
            if not await self._await_budget(1):
                return False
            tried = self._backfill_tried.get((sym, session, "split"))
            if (tried is not None and mono - tried < BACKFILL_RETRY_S) or (sym, session) not in self._b_unchecked:
                continue  # review 2: started by another pass while we waited, or settled
            self._backfill_tried[(sym, session, "split")] = mono
            try:
                factor = await asyncio.to_thread(_background_read, _market.split_factor, codes[0], session)
            except _eod.RateLimited:
                self._backfill_tried.pop((sym, session, "split"), None)
                self.stats["us_anchor_budget_waits"] += 1
                return False
            except Exception as exc:  # noqa: BLE001
                log.warning("split list for %s (%s) unavailable: %s", sym, session, self._redact(str(exc)))
                continue
            if (sym, session) not in self._b_unchecked or self._anchor_slot(sym, session) is not slot:
                continue  # replaced meanwhile by an (a) row or the target moved on
            self._b_unchecked.discard((sym, session))
            if factor is None:
                slot.pop(sym, None)
                q = self.quotes.get(sym)
                # Review 2: only a change the relay computed rests on this
                # anchor; a REST row stamped before the close carries EODHD's
                # own change and keeps it.
                if (
                    q
                    and q.get("t") is not None
                    and _ny_day(q["t"] / 1000.0) == session
                    and q.get("dc") is not None
                    and not (q.get("src") == "rest" and not _market.us_row_after_close(q["t"] / 1000.0))
                ):
                    self.quotes[sym] = {**q, "dc": None, "dd": None}
                    self._dirty.add(sym)
                continue
            self._b_factor[(sym, session)] = factor
            if factor != 1.0:
                prev, _ = slot[sym]
                slot[sym] = (prev / factor, session)
                self.stats["us_anchor_split_adjusted"] += 1
            self._reprice(sym)  # Codex S-03: the anchor prices from here on
        return True

    async def _seed_loop(self) -> None:
        """Populate every symbol from the delayed REST endpoint at startup,
        then every 5 minutes in the US session and every 30 minutes outside it
        — the tape shows last-close rows off-hours and keeps moving (delayed)
        if a WS feed is down. WS ticks always win (see _store_rest_quote)."""
        while True:
            await self._seed_symbols(US_SYMBOLS + CRYPTO_SYMBOLS + FOREX_SYMBOLS + list(self._dynamic))
            await self._pace(_SEED_POLL_SECONDS)


hub = QuoteHub()

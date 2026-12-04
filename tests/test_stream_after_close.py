"""After-close day change on the US tape and the single-name quote
(fix/after-close-day-change, site audit 2026-12-01 item 1).

EODHD's delayed real-time row for a US listing, once stamped at the regular
close, can carry a previousClose (and change / change_p) that is a late price
of that same session rather than the prior session's close. On Dec 1 2026 the
tape showed about 0% for names that had moved 1–3% from the close until the
next open. The relay now prices every US REST row stamped at or after the
close against its own previous close for the row's session (as it already
priced US ticks; a row stamped before the close keeps EODHD's change), refuses a
close-stamped row as evidence of that close, keeps the previous session's
anchor past midnight for the closing quote still on the board, and after a
restart reads the missing close from EODHD's daily bars. The profile (the
single-name panel's quote after hours) does the same through the daily bars.

All prices are invented (SYN-style round numbers), not market data. Dec 1
2026 is a Tuesday, Nov 30 a Monday; EST is UTC−5, so the regular session is
14:30–21:00 UTC. Nov 27 2026 closes early at 13:00 ET (18:00 UTC).
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime, timezone

import httpx
import pytest

from api import stream
from api.providers import cache as cache_mod
from api.providers import entitlements
from api.providers import eodhd as eod
from api.providers import market
from api.providers.errors import ProviderUnavailable

TOKEN = "tok-not-a-real-token"

TUE = date(2026, 12, 1)
WED = date(2026, 12, 2)
MON_CLOSE = 100.0  # Nov 30 close: the previous close FOR Dec 1
TUE_CLOSE = 102.5  # Dec 1 official close: +2.5%
BAD_PREV = 102.6  # what a close-stamped row reports as previousClose


def _utc(y, m, d, hh, mm=0, ss=0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


IN_SESSION_ROW = _utc(2026, 12, 1, 20, 45)  # 15:45 ET Tue
LAST_TICK = _utc(2026, 12, 1, 20, 59, 58)  # 15:59:58 ET
CLOSE = _utc(2026, 12, 1, 21)  # 16:00:00 ET, the stamp EODHD puts on its after-close rows
EVENING = _utc(2026, 12, 1, 22)  # 17:00 ET Tue
AFTER_MIDNIGHT = _utc(2026, 12, 2, 5, 30)  # 00:30 ET Wed
WED_PRE = _utc(2026, 12, 2, 12)  # 07:00 ET Wed
WED_OPEN_TICK = _utc(2026, 12, 2, 14, 31)  # 09:31 ET Wed


def _hub() -> stream.QuoteHub:
    h = stream.QuoteHub()
    h.token = "sekrit-token-value"
    return h


@pytest.fixture(autouse=True)
def _a_full_provider_bucket(monkeypatch):
    """The backfill and the split check pace on the provider layer's shared
    bucket (verifier V-1): give each test a full one, whatever earlier tests
    drew from it. No refill: some tests drive time.monotonic
    by hand, and a bucket refilling on that clock would run backwards."""
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=1000))


def _row(sym: str, close: float, prev: float, at: datetime) -> dict:
    """An EODHD /real-time row: change and change_p are against its own previousClose."""
    return {
        "code": f"{sym}.US",
        "timestamp": int(at.timestamp()),
        "gmtoffset": 0,
        "close": close,
        "previousClose": prev,
        "change": round(close - prev, 4),
        "change_p": round((close - prev) / prev * 100, 4),
    }


def _tick(sym: str, p: float, at: datetime, ms: str = "open") -> dict:
    return {"s": sym, "p": p, "c": [], "v": 100, "dp": False, "ms": ms, "t": _ms(at)}


def _through_the_session(h: stream.QuoteHub) -> None:
    """The relay up all day: an in-session row (right previousClose), then ticks to 15:59:58."""
    h._store_rest_quote(_row("SPY", 101.0, MON_CLOSE, IN_SESSION_ROW), delayed=True, now=IN_SESSION_ROW)
    h._handle_tick("us", _tick("SPY", 102.4, LAST_TICK))
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.4)


# ── the relay ──────────────────────────────────────────────────────────────


def test_the_close_stamped_row_keeps_the_sessions_day_change_all_evening():
    """The audit's case: the 16:00 row replaces the 15:59 tick with the official
    close, and its day change is the relay's against Monday's close, not
    EODHD's (−0.0975%), on every re-poll of the evening."""
    h = _hub()
    _through_the_session(h)
    for now, prev in ((_utc(2026, 12, 1, 21, 20), BAD_PREV), (EVENING, TUE_CLOSE), (_utc(2026, 12, 1, 23, 30), BAD_PREV)):
        h._store_rest_quote(_row("SPY", TUE_CLOSE, prev, CLOSE), delayed=True, now=now)
        q = h.quotes["SPY"]
        assert (q["p"], q["src"], q["t"]) == (TUE_CLOSE, "rest", _ms(CLOSE))
        assert q["dc"] == pytest.approx(2.5) and q["dd"] == pytest.approx(2.5)
        assert h._prev_close["SPY"] == (MON_CLOSE, TUE)  # the anchor is never taken from those rows


def test_overnight_the_closing_quote_keeps_its_day_change_and_the_open_reads_tuesdays_close():
    h = _hub()
    _through_the_session(h)
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    # After midnight the target is Wednesday: Tuesday's close-stamped row is its (b) evidence,
    # and Monday's close is kept for the Tuesday quote still on the board.
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=AFTER_MIDNIGHT)
    assert h._prev_close["SPY"] == (TUE_CLOSE, WED)
    assert h._held_close["SPY"] == (MON_CLOSE, TUE)
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.5) and h.quotes["SPY"]["p"] == TUE_CLOSE
    # A pre-market row dated Wednesday is held off the board (R-04) and anchors Wednesday (rule a).
    h._store_rest_quote(_row("SPY", 103.0, TUE_CLOSE, WED_PRE), delayed=True, now=WED_PRE)
    assert h.quotes["SPY"]["p"] == TUE_CLOSE and h.quotes["SPY"]["dc"] == pytest.approx(2.5)
    h._handle_tick("us", _tick("SPY", 103.525, WED_OPEN_TICK))
    assert h.quotes["SPY"]["dc"] == pytest.approx(1.0) and h.quotes["SPY"]["dd"] == pytest.approx(1.025)


def test_an_in_session_row_is_priced_exactly_as_eodhd_prices_it():
    """Inside the session the row's own previousClose is the anchor, so the relay's
    arithmetic equals EODHD's change_p (no change for in-session quotes)."""
    h = _hub()
    row = _row("QQQ", 101.37, 99.81, IN_SESSION_ROW)
    h._store_rest_quote(row, delayed=True, now=IN_SESSION_ROW)
    assert h.quotes["QQQ"]["dc"] == pytest.approx(row["change_p"]) and h.quotes["QQQ"]["dd"] == pytest.approx(row["change"])


@pytest.mark.parametrize(
    "row",
    [
        # EODHD's own change and no usable previousClose: main served the numbers, and so does the relay.
        {**_row("QQQ", 101.37, 99.81, IN_SESSION_ROW), "previousClose": None},
        {**_row("QQQ", 101.37, 99.81, IN_SESSION_ROW), "previousClose": "NA"},
        # EODHD's own rounding is kept as served, not recomputed.
        {**_row("QQQ", 101.37, 99.81, IN_SESSION_ROW), "change_p": 1.56, "change": 1.56},
        # A pre-market row (07:00 ET) is passed through as on main too.
        _row("QQQ", 100.5, 99.81, _utc(2026, 12, 1, 12)),
        # No timestamp at all.
        {**_row("QQQ", 101.37, 99.81, IN_SESSION_ROW), "timestamp": None},
    ],
)
def test_review_a_row_stamped_before_the_close_keeps_eodhds_own_change_exactly(row):
    """Independent review (market hours): only a row stamped at or after its
    session's close is re-priced by the relay; any other US row keeps EODHD's
    change_p / change exactly as main served them, even when an anchor is held
    (here a different one, 99.0, so a recomputation would show)."""
    h = _hub()
    h._prev_close["QQQ"] = (99.0, TUE)
    h._prev_close_how["QQQ"] = ("e", 0.0)
    h._store_rest_quote(row, delayed=True, now=IN_SESSION_ROW)
    assert h.quotes["QQQ"]["dc"] == row["change_p"] and h.quotes["QQQ"]["dd"] == row["change"]
    h._reprice("QQQ")
    assert h.quotes["QQQ"]["dc"] == row["change_p"] and h.quotes["QQQ"]["dd"] == row["change"]


def test_an_early_close_row_at_1300_is_not_evidence_of_the_previous_close():
    """Fri Nov 27 2026 closes at 13:00 ET: the 13:00 row does not anchor; a 12:45 row does,
    and the 13:00 quote that follows it is priced against that anchor."""
    friday = date(2026, 11, 27)
    after = _utc(2026, 11, 27, 18, 30)
    h = _hub()
    h._store_rest_quote(_row("SPY", 101.0, 99.0, _utc(2026, 11, 27, 18)), delayed=True, now=after)
    assert "SPY" not in h._prev_close and h.quotes["SPY"]["dc"] is None
    h = _hub()
    h._store_rest_quote(_row("SPY", 100.5, MON_CLOSE, _utc(2026, 11, 27, 17, 45)), delayed=True, now=after)
    h._store_rest_quote(_row("SPY", 101.0, 99.0, _utc(2026, 11, 27, 18)), delayed=True, now=after)
    assert h._prev_close["SPY"] == (MON_CLOSE, friday)
    assert h.quotes["SPY"]["p"] == 101.0 and h.quotes["SPY"]["dc"] == pytest.approx(1.0)


def test_vix_and_crypto_rest_rows_keep_eodhds_own_change():
    h = _hub()
    h._store_rest_quote({"code": "VIX.INDX", "close": 18.0, "previousClose": 20.0, "change": -2.0, "change_p": -10.0, "timestamp": int(CLOSE.timestamp())}, delayed=True, now=EVENING)
    h._store_rest_quote({"code": "BTC-USD.CC", "close": 50_500.0, "previousClose": 50_000.0, "change": 500.0, "change_p": 1.0, "timestamp": int(EVENING.timestamp())}, delayed=True, now=EVENING)
    assert h.quotes["VIX"]["dc"] == pytest.approx(-10.0) and h.quotes["BTC-USD"]["dc"] == pytest.approx(1.0)


class _Bars:
    """Stand-in for market.previous_close: (code, session) → close, or an exception."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.calls: list[tuple[str, date]] = []

    def __call__(self, code: str, session: date):
        self.calls.append((code, session))
        a = self.answers.get((code, session))
        if isinstance(a, Exception):
            raise a
        return a


def test_a_restart_in_the_evening_reads_the_missing_close_from_the_daily_bars(monkeypatch):
    bars = _Bars({("SPY.US", TUE): MON_CLOSE})
    monkeypatch.setattr(stream._market, "previous_close", bars)
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: 1.0)
    h = _hub()
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    assert h.quotes["SPY"]["p"] == TUE_CLOSE
    assert h.quotes["SPY"]["dc"] is None and h.quotes["SPY"]["dd"] is None  # never EODHD's −0.0975%
    assert "SPY" not in h._prev_close
    h._dirty.clear()
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert bars.calls == [("SPY.US", TUE)]
    assert h._prev_close["SPY"] == (MON_CLOSE, TUE) and h._prev_close_how["SPY"] == ("e", 0.0)
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.5) and h.quotes["SPY"]["dd"] == pytest.approx(2.5)
    assert "SPY" in h._dirty and h.stats["us_anchor_backfills"] == 1
    # Priced now: the next seed cycle asks nothing.
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert len(bars.calls) == 1
    # Later rows keep the price: the next close-stamped row is priced against the backfilled close.
    h._store_rest_quote(_row("SPY", TUE_CLOSE, TUE_CLOSE, CLOSE), delayed=True, now=_utc(2026, 12, 1, 23))
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.5)


def test_a_restart_before_the_open_prices_yesterdays_close_and_keeps_todays_anchor(monkeypatch):
    bars = _Bars({("SPY.US", TUE): MON_CLOSE})
    monkeypatch.setattr(stream._market, "previous_close", bars)
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: 1.0)
    h = _hub()
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    assert h._prev_close["SPY"] == (TUE_CLOSE, WED)  # rule (b): Tuesday's close for Wednesday
    assert h.quotes["SPY"]["dc"] is None
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert h._held_close["SPY"] == (MON_CLOSE, TUE) and h._prev_close["SPY"] == (TUE_CLOSE, WED)
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.5)
    h._handle_tick("us", _tick("SPY", 103.525, WED_OPEN_TICK))
    assert h.quotes["SPY"]["dc"] == pytest.approx(1.0)


def test_a_failed_or_empty_daily_bar_read_leaves_the_dash_and_waits_before_asking_again(monkeypatch):
    bars = _Bars({("SPY.US", TUE): ProviderUnavailable("eodhd", "down"), ("QQQ.US", TUE): None})
    monkeypatch.setattr(stream._market, "previous_close", bars)
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: 1.0)
    clock = {"t": 1_000.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["t"])
    h = _hub()
    for sym in ("SPY", "QQQ"):
        h._store_rest_quote(_row(sym, TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert sorted(bars.calls) == [("QQQ.US", TUE), ("SPY.US", TUE)]
    assert h.quotes["SPY"]["dc"] is None and h.quotes["QQQ"]["dc"] is None and h.stats["us_anchor_backfills"] == 0
    clock["t"] += stream.BACKFILL_RETRY_S - 1
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert len(bars.calls) == 2
    clock["t"] += 2
    bars.answers[("SPY.US", TUE)] = MON_CLOSE
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert len(bars.calls) == 4 and h.quotes["SPY"]["dc"] == pytest.approx(2.5) and h.quotes["QQQ"]["dc"] is None


def test_the_backfill_never_overrides_an_anchor_from_the_feed(monkeypatch):
    bars = _Bars({("SPY.US", TUE): 50.0})
    monkeypatch.setattr(stream._market, "previous_close", bars)
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: 1.0)
    h = _hub()
    _through_the_session(h)
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert bars.calls == [] and h._prev_close["SPY"] == (MON_CLOSE, TUE)
    assert h._set_backfilled_anchor("SPY", TUE, 50.0, now=EVENING) is False
    assert h.quotes["SPY"]["dc"] == pytest.approx(2.5)


def test_the_seed_cycle_runs_the_backfill(monkeypatch):
    bars = _Bars({("SPY.US", TUE): MON_CLOSE})
    monkeypatch.setattr(stream._market, "previous_close", bars)
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: 1.0)
    h = _hub()

    async def fake_fetch(_client, tickers):
        return [_row(t.split(".")[0], TUE_CLOSE, BAD_PREV, CLOSE) for t in tickers]

    monkeypatch.setattr(h, "_fetch_rest", fake_fetch)
    monkeypatch.setattr(stream, "target_session", lambda now: TUE)
    asyncio.run(h._seed_symbols(["SPY"]))
    assert bars.calls == [("SPY.US", TUE)] and h.quotes["SPY"]["dc"] == pytest.approx(2.5)


# ── Codex S-02: a (b) anchor across a split ─────────────────────────────────


class _Splits:
    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.calls: list[tuple[str, date]] = []

    def __call__(self, code: str, session: date):
        self.calls.append((code, session))
        a = self.answers.get((code, session), 1.0)
        if isinstance(a, Exception):
            raise a
        return a


def _split_night(monkeypatch, factor) -> tuple[stream.QuoteHub, _Splits]:
    """Codex's repro: Tuesday's close 205 stamped 16:00 is seeded after midnight (rule b
    for Wednesday); Wednesday opens after a 2-for-1 split."""
    splits = _Splits({("SYN.US", WED): factor})
    monkeypatch.setattr(stream._market, "split_factor", splits)
    monkeypatch.setattr(stream._market, "previous_close", lambda code, session: 200.0)
    h = _hub()
    h._dynamic["SYN"] = {"feed": "us", "watchers": set(), "last_seen": 0.0}
    h._store_rest_quote(_row("SYN", 205.0, 205.1, CLOSE), delayed=True, now=AFTER_MIDNIGHT)
    assert h._prev_close["SYN"] == (205.0, WED) and ("SYN", WED) in h._b_unchecked
    return h, splits


def test_s02_a_rule_b_anchor_is_put_on_the_split_basis_before_the_open(monkeypatch):
    h, splits = _split_night(monkeypatch, 2.0)
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert splits.calls == [("SYN.US", WED)]
    assert h._prev_close["SYN"] == (pytest.approx(102.5), WED) and not h._b_unchecked
    assert h.stats["us_anchor_split_adjusted"] == 1
    # Tuesday's own closing quote is priced on Tuesday's basis (held backfill: 200 → +2.5%).
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)
    # A re-polled Tuesday row (rule b) lands on the same basis, with no new read.
    h._store_rest_quote(_row("SYN", 205.0, 205.1, CLOSE), delayed=True, now=WED_PRE)
    assert h._prev_close["SYN"] == (pytest.approx(102.5), WED) and not h._b_unchecked
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert len(splits.calls) == 1
    # Wednesday: a tick at 105.0625 is +2.5%, and so is a close-stamped Wednesday row.
    h._handle_tick("us", _tick("SYN", 105.0625, WED_OPEN_TICK))
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, _utc(2026, 12, 2, 21)), delayed=True, now=_utc(2026, 12, 2, 22))
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)  # not −48.75%


def test_s02_no_split_leaves_the_anchor_and_reads_once(monkeypatch):
    h, splits = _split_night(monkeypatch, 1.0)
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert h._prev_close["SYN"] == (205.0, WED) and h.stats["us_anchor_split_adjusted"] == 0
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert len(splits.calls) == 1


def test_s02_an_unreadable_split_drops_the_anchor(monkeypatch):
    h, _splits = _split_night(monkeypatch, None)
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert "SYN" not in h._prev_close
    h._handle_tick("us", _tick("SYN", 105.0, WED_OPEN_TICK))
    assert h.quotes["SYN"]["dc"] is None


def test_s02_a_failed_split_read_is_asked_again_later_and_an_a_row_settles_it(monkeypatch):
    clock = {"t": 5_000.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["t"])
    h, splits = _split_night(monkeypatch, ProviderUnavailable("eodhd", "down"))
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert ("SYN", WED) in h._b_unchecked and len(splits.calls) == 1
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert len(splits.calls) == 1  # inside the retry window
    # A Wednesday row (rule a) brings EODHD's previousClose: nothing left to check.
    h._store_rest_quote(_row("SYN", 103.0, 102.5, WED_PRE), delayed=True, now=WED_PRE)
    assert h._prev_close["SYN"] == (102.5, WED) and not h._b_unchecked
    clock["t"] += stream.BACKFILL_RETRY_S + 1
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert len(splits.calls) == 1


def test_s03_an_unchecked_rule_b_anchor_prices_nothing_until_its_split_basis_is_read(monkeypatch):
    """Codex S-03: Tuesday closed at 205; Wednesday opens after a 2-for-1 split and the
    split list cannot be read. A tick at 105.0625 is +2.5% on the new basis; priced
    against the unadjusted 205 it would read −48.75%. No number until the basis is read."""
    clock = {"t": 5_000.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["t"])
    h, splits = _split_night(monkeypatch, ProviderUnavailable("eodhd", "down"))
    # Before any read: the anchor is held back.
    assert h._day_change("SYN", 105.0625, _ms(WED_OPEN_TICK)) == (None, None)
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert len(splits.calls) == 1 and ("SYN", WED) in h._b_unchecked
    h._handle_tick("us", _tick("SYN", 105.0625, WED_OPEN_TICK))
    assert h.quotes["SYN"]["dc"] is None and h.quotes["SYN"]["dd"] is None
    # A close-stamped Wednesday REST row is held back too.
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, _utc(2026, 12, 2, 21)), delayed=True, now=_utc(2026, 12, 2, 22))
    assert h.quotes["SYN"]["dc"] is None
    # The split list answers on the retry: the anchor goes to 102.5 and the quote is priced.
    splits.answers[("SYN.US", WED)] = 2.0
    clock["t"] += stream.BACKFILL_RETRY_S + 1
    asyncio.run(h._backfill_anchors(now=_utc(2026, 12, 2, 22)))
    assert len(splits.calls) == 2 and not h._b_unchecked
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5) and h.quotes["SYN"]["dd"] == pytest.approx(2.5625)


def test_s03_a_checked_anchor_with_no_split_prices_the_quote_once_read(monkeypatch):
    """No split: the anchor is released by the read, and the quote held back before it is priced."""
    h, splits = _split_night(monkeypatch, 1.0)
    h._handle_tick("us", _tick("SYN", 207.05, WED_OPEN_TICK))
    assert h.quotes["SYN"]["dc"] is None
    asyncio.run(h._backfill_anchors(now=WED_OPEN_TICK))
    assert splits.calls == [("SYN.US", WED)]
    assert h.quotes["SYN"]["dc"] == pytest.approx(1.0) and h.quotes["SYN"]["dd"] == pytest.approx(2.05)


def test_s04_a_backfill_of_a_held_session_settles_its_split_check(monkeypatch):
    """Codex S-04: Wednesday opens after a 2-for-1 split (Tuesday's close 205 is 102.5
    on the new basis) and the split list keeps failing through Wednesday. After
    midnight the held Wednesday anchor gets the daily-bar close, already on the new
    basis (102.5), so Wednesday's close 105.0625 reads +2.5%; a split read that
    succeeds later must not divide it a second time (51.25 → +105%)."""
    clock = {"t": 5_000.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["t"])
    h, splits = _split_night(monkeypatch, ProviderUnavailable("eodhd", "down"))
    monkeypatch.setattr(stream._market, "previous_close", lambda code, session: {TUE: 200.0, WED: 102.5}[session])
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    assert ("SYN", WED) in h._b_unchecked
    wed_close, thu_after_midnight = _utc(2026, 12, 2, 21), _utc(2026, 12, 3, 5, 30)
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, wed_close), delayed=True, now=_utc(2026, 12, 2, 22))
    assert h.quotes["SYN"]["dc"] is None
    # Thursday 00:30: the re-polled Wednesday row anchors Thursday (rule b); Wednesday's is held.
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, wed_close), delayed=True, now=thu_after_midnight)
    assert h._held_close["SYN"] == (205.0, WED)
    clock["t"] += stream.BACKFILL_RETRY_S + 1
    asyncio.run(h._backfill_anchors(now=thu_after_midnight))
    assert h._held_close["SYN"] == (102.5, WED) and ("SYN", WED) not in h._b_unchecked
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)
    # The split list answers later: nothing left to check for Wednesday, nothing divided twice.
    splits.answers[("SYN.US", WED)] = 2.0
    calls = len(splits.calls)
    clock["t"] += stream.BACKFILL_RETRY_S + 1
    asyncio.run(h._backfill_anchors(now=thu_after_midnight))
    assert ("SYN.US", WED) not in splits.calls[calls:]
    assert h._held_close["SYN"] == (102.5, WED) and h.quotes["SYN"]["dc"] == pytest.approx(2.5)


def test_s05_a_backfill_replaces_the_sessions_anchor_where_it_is_kept_when_nothing_rotated_it(monkeypatch):
    """Codex S-05: as S-04, but no row anchors Thursday overnight, so Wednesday's
    unadjusted 205 is still the target slot's anchor after midnight. The daily-bar
    close 102.5 must replace it there (not sit beside it in the held slot), so the
    Wednesday close reads +2.5%, never −48.75%, and one session has one anchor."""
    clock = {"t": 5_000.0}
    monkeypatch.setattr(stream.time, "monotonic", lambda: clock["t"])
    h, splits = _split_night(monkeypatch, ProviderUnavailable("eodhd", "down"))
    monkeypatch.setattr(stream._market, "previous_close", lambda code, session: {TUE: 200.0, WED: 102.5}[session])
    asyncio.run(h._backfill_anchors(now=AFTER_MIDNIGHT))
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, _utc(2026, 12, 2, 21)), delayed=True, now=_utc(2026, 12, 2, 22))
    assert h.quotes["SYN"]["dc"] is None
    thu_after_midnight = _utc(2026, 12, 3, 5, 30)
    clock["t"] += stream.BACKFILL_RETRY_S + 1
    asyncio.run(h._backfill_anchors(now=thu_after_midnight))
    assert h._prev_close["SYN"] == (102.5, WED) and h._prev_close_how["SYN"] == ("e", 0.0)
    assert h._held_close.get("SYN", (None, None))[1] != WED
    assert ("SYN", WED) not in h._b_unchecked
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)
    # Thursday's first anchor row moves it to the held slot unchanged.
    h._store_rest_quote(_row("SYN", 105.0625, 105.0, _utc(2026, 12, 2, 21)), delayed=True, now=thu_after_midnight)
    assert h._held_close["SYN"] == (102.5, WED) and h.quotes["SYN"]["dc"] == pytest.approx(2.5)


def test_review_p2a_an_a_row_confirming_an_unchecked_anchor_prices_the_tick_already_on_the_board(monkeypatch):
    """Independent review P2-a: Tuesday's close 100 anchors Wednesday (rule b), its
    split read fails, a 09:40 tick at 102 waits with no number; then a delayed
    09:35 row (rule a) confirms the same close. The anchor is now settled, so the
    tick is priced (+2.00%) even though the older row itself is not stored."""
    monkeypatch.setattr(stream._market, "split_factor", _Splits({("SYN.US", WED): ProviderUnavailable("eodhd", "down")}))
    h = _hub()
    h._dynamic["SYN"] = {"feed": "us", "watchers": set(), "last_seen": 0.0}
    h._store_rest_quote(_row("SYN", 100.0, 98.0, CLOSE), delayed=True, now=AFTER_MIDNIGHT)
    asyncio.run(h._check_b_splits(5_000.0))
    assert ("SYN", WED) in h._b_unchecked
    h._handle_tick("us", _tick("SYN", 102.0, _utc(2026, 12, 2, 14, 40)))
    assert h.quotes["SYN"]["dc"] is None
    h._store_rest_quote(_row("SYN", 101.0, 100.0, _utc(2026, 12, 2, 14, 35)), delayed=True, now=_utc(2026, 12, 2, 14, 41))
    assert not h._b_unchecked and h._prev_close_how["SYN"][0] == "a"
    assert h.quotes["SYN"]["p"] == 102.0 and h.quotes["SYN"]["src"] == "ws"
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.0) and h.quotes["SYN"]["dd"] == pytest.approx(2.0)


# ── the single-name quote (profile) ────────────────────────────────────────


@pytest.fixture()
def upstream(monkeypatch):
    calls: list[str] = []
    script: dict[str, tuple[int, object]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.url.params.get("api_token") == TOKEN
        for prefix, (status, body) in script.items():
            if request.url.path.startswith(prefix):
                if isinstance(body, (dict, list)):
                    return httpx.Response(status, json=body, request=request)
                return httpx.Response(status, text=str(body), request=request)
        return httpx.Response(404, json={"message": "not found"}, request=request)

    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=10_000, burst=100_000))
    monkeypatch.setattr(eod.time, "sleep", lambda s: None)
    market.set_client_for_tests(eod.EodhdClient(TOKEN, timeout=1.0, max_retries=0, transport=httpx.MockTransport(handler)))
    entitlements.reset_for_tests()
    monkeypatch.setattr(market.yf, "daily_closes", lambda *a, **k: pytest.fail("yfinance reached from an on-demand lookup"))
    monkeypatch.setitem(sys.modules, "yfinance", None)
    script["/api/search/SYN"] = (200, [{"Code": "SYN", "Exchange": "US", "Name": "Synthetic Co", "Type": "Common Stock", "Country": "USA", "Currency": "USD"}])
    script["/api/splits/SYN.US"] = (200, [])
    yield script, calls
    market.set_client_for_tests(None)
    entitlements.reset_for_tests()


def _bars(*pairs):
    return [{"date": d, "open": c, "high": c, "low": c, "close": c, "adjusted_close": c / 2, "volume": 1} for d, c in pairs]


def test_profile_prices_a_close_stamped_row_against_the_prior_sessions_daily_close(upstream):
    script, calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    # The daily bars already hold Tuesday's own bar: the prior session's (Monday's) raw close is used.
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-27", 98.0), ("2026-11-30", MON_CLOSE), ("2026-12-01", TUE_CLOSE)))
    p = market.profile("SYN")
    assert p["last"] == TUE_CLOSE and p["prev_close"] == MON_CLOSE and p["day_change_pct"] == pytest.approx(2.5)
    assert p["market_ts"] == "2026-12-01T21:00:00Z"
    assert calls.count("/api/eod/SYN.US") == 1
    # The close is cached for the session: the next profile asks the quote again, not the bars.
    market._profile_cache.clear()
    market.profile("SYN")
    assert calls.count("/api/eod/SYN.US") == 1 and calls.count("/api/real-time/SYN.US") == 2


def test_profile_in_session_keeps_eodhds_own_change_and_reads_no_bars(upstream):
    script, calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", 101.0, MON_CLOSE, IN_SESSION_ROW))
    p = market.profile("SYN")
    assert p["prev_close"] == MON_CLOSE and p["day_change_pct"] == pytest.approx(1.0)
    assert "/api/eod/SYN.US" not in calls


@pytest.mark.parametrize("bars_answer", [(200, []), (200, [{"date": "2026-11-27", "close": 98.0}]), (503, "down")])
def test_profile_without_the_prior_close_states_no_change_rather_than_eodhds(upstream, bars_answer):
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = bars_answer
    p = market.profile("SYN")
    assert p["last"] == TUE_CLOSE and p["prev_close"] is None and p["day_change_pct"] is None


# ── Codex S-01: a split between the prior session and the quote's ──────────


def test_profile_on_a_split_day_reads_the_prior_close_on_the_new_share_basis(upstream):
    """A 2-for-1 split effective Tuesday: Monday's raw close 200 is 100 a share on
    Tuesday's basis, so a 102.5 close is +2.5%, not −48.75%."""
    script, calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-27", 196.0), ("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": "2020-06-01", "split": "4.000000/1.000000"}, {"date": "2026-12-01", "split": "2.000000/1.000000"}])
    p = market.profile("SYN")
    assert p["prev_close"] == pytest.approx(MON_CLOSE) and p["day_change_pct"] == pytest.approx(2.5)
    assert "/api/splits/SYN.US" in calls


@pytest.mark.parametrize(
    ("splits", "expected"),
    [
        ([], 200.0),
        ([{"date": "2026-11-30", "split": "2/1"}], 200.0),  # effective on the prior session itself: its bar is already on that basis
        ([{"date": "2026-12-02", "split": "2/1"}], 200.0),  # after the quote's session
        ([{"date": "2026-12-01", "split": "1/4"}], 800.0),  # a 1-for-4 reverse split
        ([{"date": "2026-12-01", "split": "3"}], 200.0 / 3),  # a bare ratio
        ([{"date": "2026-12-01", "split": "garbage"}], None),  # unreadable: no basis, no number
        ([{"date": "2026-12-01", "split": "0/1"}], None),
    ],
)
def test_previous_close_split_basis(upstream, splits, expected):
    script, _calls = upstream
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, splits)
    got = market.previous_close("SYN.US", TUE)
    assert got == (pytest.approx(expected) if expected is not None else None)


def test_profile_without_the_split_list_states_no_change(upstream):
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (503, "down")
    p = market.profile("SYN")
    assert p["prev_close"] is None and p["day_change_pct"] is None


def test_relay_restart_on_a_split_day_reads_the_split_adjusted_close(upstream):
    """The relay's backfill through the real provider path (Codex S-01)."""
    script, _calls = upstream
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": "2026-12-01", "split": "2.000000/1.000000"}])
    h = _hub()
    h._dynamic["SYN"] = {"feed": "us", "watchers": set(), "last_seen": 0.0}
    h._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    assert h.quotes["SYN"]["dc"] is None
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert h._prev_close["SYN"] == (pytest.approx(MON_CLOSE), TUE)
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.5)


@pytest.mark.parametrize(
    "bad_splits",
    [
        {"code": "SYN.US"},  # an object where EODHD answers a list
        [None],
        [{"split": "2.000000/1.000000"}],  # no date: cannot tell whether it falls in the window
        [{"date": None, "split": "2/1"}],
        "not json",
    ],
)
def test_review_p2b_a_malformed_split_list_states_no_change_and_is_not_cached(upstream, bad_splits):
    """Independent review P2-b: an unexpected 200 from the split list never reads as
    "no split" (a 2-for-1 day read −48.75% instead of +2.50%), and is not cached:
    once EODHD answers properly, the profile prices the day on the new basis."""
    script, calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, bad_splits)
    p = market.profile("SYN")
    assert p["last"] == TUE_CLOSE and p["prev_close"] is None and p["day_change_pct"] is None
    with pytest.raises(market.ProviderError):
        market.split_factor("SYN.US", TUE)
    script["/api/splits/SYN.US"] = (200, [{"date": "2026-12-01", "split": "2.000000/1.000000"}])
    market._profile_cache.clear()
    p = market.profile("SYN")
    assert p["prev_close"] == pytest.approx(MON_CLOSE) and p["day_change_pct"] == pytest.approx(2.5)


@pytest.mark.parametrize(
    ("bars", "expected"),
    [
        ([None, {"date": "2026-11-30", "close": MON_CLOSE}], 2.5),
        ([{"date": "2026-11-30", "close": MON_CLOSE}, None, "x"], 2.5),
        ([None], None),
        ([{"date": "2026-11-30", "close": None}], None),
    ],
)
def test_review_p2b_a_daily_bar_list_with_nulls_never_breaks_the_profile(upstream, bars, expected):
    """Independent review P2-b: a null inside EODHD's daily-bar list made the
    profile answer HTTP 500. It is skipped; with no usable bar the change is null."""
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, bars)
    p = market.profile("SYN")
    assert p["last"] == TUE_CLOSE
    if expected is None:
        assert p["prev_close"] is None and p["day_change_pct"] is None
    else:
        assert p["prev_close"] == MON_CLOSE and p["day_change_pct"] == pytest.approx(expected)


def test_s06_the_close_and_split_caches_keep_their_bound(upstream):
    """Codex S-06: previous_close and split_factor store with put(), which kept
    every key (and its lock) past max_entries. 513 symbols leave 512 of each."""
    script, _calls = upstream
    for cache in (market._prev_close_cache, market._split_factor_cache):
        assert cache.max_entries == 512
    for i in range(513):
        script[f"/api/eod/S{i}.US"] = (200, _bars(("2026-11-30", 100.0 + i)))
        script[f"/api/splits/S{i}.US"] = (200, [])
    for i in range(513):
        assert market.previous_close(f"S{i}.US", TUE) == 100.0 + i
    for cache in (market._prev_close_cache, market._split_factor_cache):
        assert cache.size == 512 and len(cache._locks) <= 512
    # The oldest entry went, the newest stayed.
    assert market._prev_close_cache.peek("S0.US|2026-11-30|2026-12-01") is None
    assert market._prev_close_cache.peek("S512.US|2026-11-30|2026-12-01") == 612.0


def test_us_row_after_close_bounds():
    assert market.us_row_after_close(CLOSE.timestamp()) is True
    assert market.us_row_after_close(_utc(2026, 12, 1, 20, 59, 59).timestamp()) is False
    assert market.us_row_after_close(_utc(2026, 11, 27, 18).timestamp()) is True  # early close 13:00 ET
    assert market.us_row_after_close(_utc(2026, 11, 27, 17, 59).timestamp()) is False
    assert market.us_row_after_close(_utc(2026, 11, 28, 15).timestamp()) is True  # a Saturday
    assert market.us_row_after_close(None) is False


# ── verifier V-1: the restart backfill leaves visitors provider budget ─────


def _cold_board(h: stream.QuoteHub, n: int) -> list[str]:
    """A restart in the evening: n US closing rows on the board, no anchors."""
    syms = [f"SY{i:02d}" for i in range(n)]
    for sym in syms:
        h._store_rest_quote(_row(sym, TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    return syms


def test_v1_the_backfill_stops_short_of_the_visitors_reserve(monkeypatch):
    """Each daily-bar read takes two tokens (the bar, the split list behind it)
    from the bucket visitors' lookups share. With no refill, the pass reads
    while that leaves BACKFILL_VISITOR_RESERVE tokens, then stops and leaves
    the rest for the next seed pass, unmarked so it asks them then."""
    bucket = cache_mod.TokenBucket(rate=0.0, burst=20)
    monkeypatch.setattr(eod, "_bucket", bucket)
    monkeypatch.setattr(stream, "BUDGET_WAIT_S", 0.3)
    calls: list[str] = []

    def bars(code, session):
        assert bucket.take(2), "the backfill read past the visitors' reserve"
        calls.append(code)
        return MON_CLOSE

    monkeypatch.setattr(stream._market, "previous_close", bars)
    h = _hub()
    syms = _cold_board(h, 15)
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert len(calls) == (20 - stream.BACKFILL_VISITOR_RESERVE) // 2 == 5
    assert bucket.available(stream.BACKFILL_VISITOR_RESERVE) and not bucket.available(stream.BACKFILL_VISITOR_RESERVE + 1)
    assert h.stats["us_anchor_backfills"] == 5 and h.stats["us_anchor_budget_waits"] == 1
    unread = [s for s in syms if h.quotes[s]["dc"] is None]
    assert len(unread) == 10 and not any((s, TUE) in h._backfill_tried for s in unread)
    # The next pass, with the bucket refilled, prices the rest.
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=40))
    bucket = eod._bucket
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert len(calls) == 15 and all(h.quotes[s]["dc"] == pytest.approx(2.5) for s in syms)


def test_v1_the_split_check_waits_for_budget_and_keeps_the_anchor_held_back(monkeypatch):
    """A rule (b) anchor whose split read cannot get budget stays held back
    (prices nothing) and unmarked, and is read on the next pass."""
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=stream.BACKFILL_VISITOR_RESERVE))
    monkeypatch.setattr(stream, "BUDGET_WAIT_S", 0.3)
    splits = _Splits({("SYN.US", WED): 1.0})
    monkeypatch.setattr(stream._market, "split_factor", splits)
    h = _hub()
    h._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    assert ("SYN", WED) in h._b_unchecked
    asyncio.run(h._check_b_splits(1000.0))
    assert splits.calls == [] and ("SYN", WED) in h._b_unchecked
    assert ("SYN", WED, "split") not in h._backfill_tried and h.stats["us_anchor_budget_waits"] == 1
    h._handle_tick("us", _tick("SYN", 103.525, WED_OPEN_TICK))
    assert h.quotes["SYN"]["dc"] is None  # held back: no number without the split read
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=20))
    asyncio.run(h._check_b_splits(1001.0))
    assert splits.calls == [("SYN.US", WED)] and ("SYN", WED) not in h._b_unchecked
    assert h.quotes["SYN"]["dc"] == pytest.approx(1.0)


# ── independent review, round 2 (on c7a8695) ───────────────────────────────


@pytest.mark.parametrize("bad_day", ["2026-11-31", "2026-13-01", "2026-02-30", "2026-12-01junk"])
def test_review2_an_impossible_split_date_is_malformed_never_a_split_or_none(upstream, bad_day):
    """Review 2, P2: a split dated 2026-11-31 passed the shape check and, compared
    as text, fell inside the window: a bogus 2-for-1 turned +2.50% into +105%.
    2026-13-01 fell outside it and cached "no split", so the corrected record
    never priced the day. Either is a malformed answer: a dash, nothing cached."""
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": bad_day, "split": "2.000000/1.000000"}])
    p = market.profile("SYN")
    assert p["last"] == TUE_CLOSE and p["prev_close"] is None and p["day_change_pct"] is None
    with pytest.raises(market.ProviderError):
        market.split_factor("SYN.US", TUE)
    assert len(market._split_factor_cache._data) == 0 and len(market._prev_close_cache._data) == 0
    script["/api/splits/SYN.US"] = (200, [{"date": "2026-12-01", "split": "2.000000/1.000000"}])
    market._profile_cache.clear()
    p = market.profile("SYN")
    assert p["prev_close"] == pytest.approx(MON_CLOSE) and p["day_change_pct"] == pytest.approx(2.5)


def test_review2_a_failed_split_check_leaves_eodhds_own_change_on_a_pre_close_row(monkeypatch):
    """Review 2, P2: a pre-close REST row carries EODHD's own change (as main).
    An unreadable split for the pending (b) anchor drops the anchor, but must not
    blank a change the relay never computed."""
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: None)
    h = _hub()
    h._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    assert ("SYN", WED) in h._b_unchecked
    pre = {**_row("SYN", 102.0, 100.0, _utc(2026, 12, 2, 15)), "previousClose": None}  # 10:00 ET Wed
    h._store_rest_quote(pre, delayed=True, now=_utc(2026, 12, 2, 15, 1))
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.0) and h.quotes["SYN"]["dd"] == pytest.approx(2.0)
    asyncio.run(h._check_b_splits(1000.0))
    assert "SYN" not in h._prev_close and ("SYN", WED) not in h._b_unchecked
    assert h.quotes["SYN"]["dc"] == pytest.approx(2.0) and h.quotes["SYN"]["dd"] == pytest.approx(2.0)
    # A change the relay computed from that anchor is still withdrawn.
    h2 = _hub()
    h2._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    h2._b_unchecked.discard(("SYN", WED))
    h2._handle_tick("us", _tick("SYN", 103.525, WED_OPEN_TICK))
    assert h2.quotes["SYN"]["dc"] == pytest.approx(1.0)
    h2._b_unchecked.add(("SYN", WED))
    asyncio.run(h2._check_b_splits(1000.0))
    assert h2.quotes["SYN"]["dc"] is None


def test_review2_overlapping_backfills_read_each_symbol_once_and_keep_the_reserve(monkeypatch):
    """Review 2, P2: six overlapping passes for one symbol made 12 upstream calls
    and spent the visitors' reserve. A read already started is not started again,
    and a background read takes a token only while the reserve stays behind,
    atomically, so racing reads cannot spend it either."""
    import threading

    # Start short of budget so every pass waits, then refill: the passes all
    # wake to the same available() and, before the fix, all started the read.
    bucket = cache_mod.TokenBucket(rate=100.0, burst=stream.BACKFILL_VISITOR_RESERVE + 12)
    assert bucket.take(stream.BACKFILL_VISITOR_RESERVE + 12)
    monkeypatch.setattr(eod, "_bucket", bucket)
    calls: list[str] = []
    gate = threading.Event()

    def bars(code, session):
        calls.append(code)
        gate.wait(2.0)  # hold the read open so the passes really overlap
        for _ in range(2):  # the daily bar and the split list behind it
            if not eod._take_token():
                raise eod.RateLimited(eod.PROVIDER, "throttled")
        return MON_CLOSE

    monkeypatch.setattr(stream._market, "previous_close", bars)
    h = _hub()
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)

    async def six():
        tasks = [asyncio.create_task(h._backfill_anchors(now=EVENING)) for _ in range(6)]
        await asyncio.sleep(0.3)
        gate.set()
        await asyncio.gather(*tasks)

    asyncio.run(six())
    assert calls == ["SPY.US"] and h.quotes["SPY"]["dc"] == pytest.approx(2.5)

    # Racing reads for different symbols: the take itself keeps the reserve.
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=stream.BACKFILL_VISITOR_RESERVE + 1))
    with eod.background_reads(keep=stream.BACKFILL_VISITOR_RESERVE):
        assert eod._take_token() and not eod._take_token()
    assert eod._take_token()  # a visitor's call still gets the reserve


def test_review2_a_throttled_background_read_is_asked_again_on_the_next_pass(monkeypatch):
    """A read refused for budget is not a miss: the pass stops, the symbol is
    left unmarked, and the next pass reads it."""
    answers = [eod.RateLimited(eod.PROVIDER, "throttled"), MON_CLOSE]
    calls: list[str] = []

    def bars(code, session):
        calls.append(code)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(stream._market, "previous_close", bars)
    h = _hub()
    h._store_rest_quote(_row("SPY", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=EVENING)
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert h.quotes["SPY"]["dc"] is None and ("SPY", TUE) not in h._backfill_tried
    asyncio.run(h._backfill_anchors(now=EVENING))
    assert calls == ["SPY.US", "SPY.US"] and h.quotes["SPY"]["dc"] == pytest.approx(2.5)


# ── independent review, round 3 (on 20d5ca5c) ───────────────────────────────


@pytest.mark.parametrize("bad_day", ["2026-12-01Tjunk", "2026-12-01 junk", "2026-12-01T25:00:00", "2026-12-01T"])
def test_review3_a_split_timestamp_must_be_whole_and_valid(upstream, bad_day):
    """Review 3, P2: the date part was parsed and anything after "T" or a space
    let through, so "2026-12-01Tjunk" applied a bogus 2-for-1 (+2.50% read +105%)."""
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": bad_day, "split": "2.000000/1.000000"}])
    p = market.profile("SYN")
    assert p["prev_close"] is None and p["day_change_pct"] is None
    with pytest.raises(market.ProviderError):
        market.split_factor("SYN.US", TUE)
    assert len(market._split_factor_cache._data) == 0 and len(market._prev_close_cache._data) == 0


@pytest.mark.parametrize("good_day", ["2026-12-01", "2026-12-01T00:00:00", "2026-12-01 00:00:00.000", "2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00Z"])
def test_review3_a_whole_valid_split_timestamp_still_counts(upstream, good_day):
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": good_day, "split": "2.000000/1.000000"}])
    assert market.split_factor("SYN.US", TUE) == pytest.approx(2.0)
    p = market.profile("SYN")
    assert p["prev_close"] == pytest.approx(MON_CLOSE) and p["day_change_pct"] == pytest.approx(2.5)


def test_review3_a_split_read_refused_for_budget_stops_the_whole_pass(monkeypatch):
    """Review 3, P3: a split read refused for budget stopped only the split
    loop; the same pass then went on to daily-bar reads. Any refusal ends it."""
    split_calls: list[str] = []
    bar_calls: list[str] = []

    def splits(code, session):
        split_calls.append(code)
        raise eod.RateLimited(eod.PROVIDER, "throttled")

    def bars(code, session):
        bar_calls.append(code)
        return MON_CLOSE

    monkeypatch.setattr(stream._market, "split_factor", splits)
    monkeypatch.setattr(stream._market, "previous_close", bars)
    h = _hub()
    h._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    assert ("SYN", WED) in h._b_unchecked and h.quotes["SYN"]["dc"] is None  # also needs Tuesday's close
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert split_calls == ["SYN.US"] and bar_calls == []
    assert ("SYN", WED, "split") not in h._backfill_tried and h.stats["us_anchor_budget_waits"] == 1


def test_review3_a_split_check_that_cannot_get_budget_stops_the_whole_pass(monkeypatch):
    """The same for a split check whose wait for budget runs out."""
    monkeypatch.setattr(eod, "_bucket", cache_mod.TokenBucket(rate=0.0, burst=stream.BACKFILL_VISITOR_RESERVE))
    monkeypatch.setattr(stream, "BUDGET_WAIT_S", 0.3)
    bar_calls: list[str] = []
    monkeypatch.setattr(stream._market, "split_factor", lambda code, session: pytest.fail("read without budget"))
    monkeypatch.setattr(stream._market, "previous_close", lambda code, session: bar_calls.append(code) or MON_CLOSE)
    h = _hub()
    h._store_rest_quote(_row("SYN", TUE_CLOSE, BAD_PREV, CLOSE), delayed=True, now=WED_PRE)
    asyncio.run(h._backfill_anchors(now=WED_PRE))
    assert bar_calls == [] and h.stats["us_anchor_budget_waits"] == 1


# ── independent review, round 4 (on 77ed3ec2) ───────────────────────────────


@pytest.mark.parametrize(
    "bad_day",
    [
        "2026-12-01T00:00:00.123456\x00junk",  # an embedded NUL hid the junk from datetime.fromisoformat
        "2026-12-01\x00",
        "2026-12-01T00:00:00\n",
        "２０２６-12-01",  # non-ASCII digits
        "2026-12-01T00:00:00.1234567",
        "2026-12-01T00:00:00+0000",
        "2026-12-01T00:00:00 +00:00",
        "2026-12-01T00:00:00+00:60",  # Codex S-08: fromisoformat reads this as +01:00
        "2026-12-01T00:00:00+12:99",  # and this as +13:39
        "2026-12-01T00:00:00-23:60",
    ],
)
def test_review4_a_split_date_matches_one_strict_pattern_on_the_whole_string(upstream, bad_day):
    """Review 4, P2: Python 3.13's fromisoformat accepted a NUL followed by
    junk, so a bogus 2-for-1 printed +105%. A split date is now checked against
    one allowlist pattern over the whole string (ASCII only) before any parse."""
    script, _calls = upstream
    script["/api/real-time/SYN.US"] = (200, _row("SYN", TUE_CLOSE, BAD_PREV, CLOSE))
    script["/api/eod/SYN.US"] = (200, _bars(("2026-11-30", 200.0)))
    script["/api/splits/SYN.US"] = (200, [{"date": bad_day, "split": "2.000000/1.000000"}])
    p = market.profile("SYN")
    assert p["prev_close"] is None and p["day_change_pct"] is None
    with pytest.raises(market.ProviderError):
        market.split_factor("SYN.US", TUE)
    assert len(market._split_factor_cache._data) == 0 and len(market._prev_close_cache._data) == 0
    script["/api/splits/SYN.US"] = (200, [{"date": "2026-12-01", "split": "2.000000/1.000000"}])
    market._profile_cache.clear()
    p = market.profile("SYN")
    assert p["prev_close"] == pytest.approx(MON_CLOSE) and p["day_change_pct"] == pytest.approx(2.5)

"""api/desk_pipeline.py — the Desk v2 /pipeline (desk/frame-3-api-b2a;
DESK_FRAME3_SPEC §12.9, docs/desk/FRAME3_API_PLAN.md §1.9 and §7 commit 10).

The Data Pipeline tab lists every stored series a Desk panel reads, grouped:

- the Desk registry series that are available at tier 2 or below
  (src/desk/series.py): read through the engine's reader, so a row is dated
  by the observations the Desk can read;
- the raw_series series a Desk panel reads: INDPRO and CPIAUCSL (the regime),
  GS10, TB3MS, EBP and BAA (what the recession model's inputs are built from,
  BAA for its all-FRED fallback; plan v2, 2026-12-02), USREC (its training
  target) and BAMLC0A0CM (the Macro tab's IG level).

The relay, the intraday bars and the news are no Desk panel's input and are
left out. `desk_pipeline` is the worker item (what depends on the generation:
each row's dates and note, the watermarks); `payload` adds, per response, what
depends on "now" (each row's status, plan §0.5) and the published validation
verdict for the request's own generation (api/bootstrap.validation_for, S-01).

Statuses follow each series' existing freshness policy (plan N9, spec §12.1):
desk_series rows through api/freshness.desk_series_states (close → current,
stale → stale, unknown → missing); ^GSPC, GC=F and ^RUT through the
asset_prices rule of api/freshness.assess applied to the symbol's newest row
(current and delayed → current, stale → stale, absent → missing); raw_series
rows through api/freshness.fred_series_state (the same mapping), and only when
the series has stored rows: a watermark never makes a row with none current
(Codex R-01). A group's
status is the worst of its series: missing, then stale, then current.

Stdlib at import; the engine and the worker are imported at the point of use.
Every connection opened here is closed in a `finally` (verifier V-54).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime
from typing import Any

# The groups, in the tab's order, with each group's series in display order
# (spec §12.9 names no groups; these are session A's fixture's,
# web/src/fixtures/desk/pipeline.json, and FRAME3_DATA_AUDIT.md §1's).
PIPELINE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Rates", ("DGS3MO", "DGS2", "T10Y2Y", "DGS5", "DGS10", "DGS30")),
    ("Credit", ("BAMLH0A0HYM2", "BAMLC0A0CM")),
    ("Equities & vol", ("^GSPC", "^NDX", "^RUT", "^VIX")),
    ("FX & commodities", ("DX-Y.NYB", "JPY=X", "GC=F", "DCOILWTICO")),
    ("Macro (monthly)", ("CPIAUCSL", "INDPRO", "USREC")),
    # the recession model's inputs (plan v2): monthly averages from FRED and the Board's premium
    ("Recession model inputs (monthly)", ("GS10", "TB3MS", "EBP", "BAA")),
    # desk/fill-etf: the ETFs the full refresh stores in asset_prices (src/desk/series.py)
    ("Sector ETFs", ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")),
    ("Equity ETFs", ("SPY", "RSP", "IWM", "QQQ", "SMH", "SOXX", "IGV")),
    ("Bond, gold & dollar ETFs", ("TLT", "IEF", "HYG", "LQD", "GLD", "UUP")),
)
# The raw_series rows (plan §1.9 "the row set"): read from raw_series, labelled
# and dated by api/freshness.SERIES_REGISTRY.
RAW_SERIES_ROWS: tuple[str, ...] = ("INDPRO", "CPIAUCSL", "GS10", "TB3MS", "EBP", "BAA", "USREC", "BAMLC0A0CM")

# S-02: the Desk tabs that read each series, derived from what each tab's served
# values are computed from (spec §12; FRAME3_API_PLAN.md §1), never from a
# fixture. A series feeds a tab when a value the tab shows is computed from its
# stored rows, directly or through a stored result derived from it:
# - the regimes table, from the classifier's two inputs (src/regime.py over
#   src/config.py SERIES growth and inflation), which every event study reads
#   too (each event's K−2 label and the evaluable mask, event_study.regime_at);
# - the recession model (src/analytics/recession.py), whose inputs are
#   api/main.RECESSION_INPUTS and whose training target is USREC.
REGIME_INPUTS: tuple[str, ...] = ("INDPRO", "CPIAUCSL")
RECESSION_MODEL: tuple[str, ...] = ("GS10", "TB3MS", "EBP", "BAA", "USREC")
# Each catalog study's inputs (spec §12.3: shock, condition series, target, as
# registry keys; api/desk_catalog on desk/frame-3-api), and the Ledger's rows
# (spec §8; the two RSI rows read the S&P's closes, desk/fill-compute).
CATALOG_INPUTS: dict[str, tuple[str, ...]] = {
    "gold-2sigma-spx-weak": ("gold", "spx"),
    "golden-cross": ("spx",),
    "death-cross": ("spx",),
    "vix-spike-2sigma-5d": ("vix", "spx"),
    "hy-2sigma-20d": ("hy_oas", "spx"),
    "10y-2sigma-20d": ("us10y", "spx"),
    "dollar-2sigma-20d": ("dxy", "spx"),
    "oil-2sigma-gold": ("wti", "gold"),
    "spx-2sigma-10y": ("spx", "us10y"),
    "spx-20d-2sigma": ("spx",),
    "spx-5d-2sigma": ("spx",),
    "2s10s-2sigma-steepening": ("curve_2s10s", "spx"),
    "oil-2sigma-20d": ("wti", "spx"),
    "rsi-above-70": ("spx",),
    "rsi-below-30": ("spx",),
}
LEDGER_STUDIES: tuple[str, ...] = (
    "2s10s-2sigma-steepening", "dollar-2sigma-20d", "golden-cross", "rsi-below-30", "vix-spike-2sigma-5d",
    "gold-2sigma-spx-weak", "hy-2sigma-20d", "spx-20d-2sigma", "death-cross", "rsi-above-70", "oil-2sigma-20d",
    "spx-5d-2sigma",
)
# /technicals' scored markers and its 20-day z (spec §12.7 signals_allowlist, move_20d_sigma)
TECHNICALS_STUDIES: tuple[str, ...] = ("golden-cross", "death-cross", "rsi-above-70", "rsi-below-30", "spx-20d-2sigma",
                                        "spx-5d-2sigma")
# /overview's data_status contributors (spec §12.1, N9)
DATA_STATUS_SERIES: tuple[str, ...] = ("T10Y2Y", "BAMLH0A0HYM2", "DGS2", "DGS10", "^GSPC", "GC=F", "^VIX")
CURVE_SERIES: tuple[str, ...] = ("DGS3MO", "DGS2", "DGS5", "DGS10", "DGS30")  # /macro curve (api/desk_items_macro.TENORS)
# desk/fill-etf: the ETF blocks (api/desk_items_etf.py), by what each reads
SECTOR_ETFS: tuple[str, ...] = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")
LEADERSHIP_SERIES: tuple[str, ...] = ("SPY", *SECTOR_ETFS)   # /sectors and /technicals' sectors block
BREADTH_SERIES: tuple[str, ...] = ("SPY", *SECTOR_ETFS, "RSP", "IWM")  # /sectors' breadth block
STOCK_BOND_SERIES: tuple[str, ...] = ("SPY", "TLT")                     # /macro's stock_bond block
CORRELATION_SERIES: tuple[str, ...] = ("SPY", "TLT", "IEF", "HYG", "LQD", "GLD", "UUP", "IWM", "QQQ", "^VIX")  # /macro's correlations
# desk/matrix: /macro's matrix (api/desk_items_etf.MATRIX_ASSETS)
MATRIX_SERIES: tuple[str, ...] = ("SPY", "QQQ", "IWM", "SMH", "XLE", "TLT", "IEF", "HYG", "LQD", "GLD", "UUP", "^VIX")
CREDIT_SERIES: tuple[str, ...] = ("BAMLH0A0HYM2", "BAMLC0A0CM")                # /macro credit: HY stored, IG's watermark


def _studies_read(slugs) -> set[str]:
    """The FRED ids and symbols a set of studies reads, the regimes' inputs included."""
    from src.desk import series as registry

    return {registry.get(k).series_id for s in slugs for k in CATALOG_INPUTS[s]} | set(REGIME_INPUTS)


def tab_readers() -> dict[str, set[str]]:
    """Each Desk tab and the series its served values are computed from.
    Basket & Hedge and the Options Finder are served, but they read EODHD on request (their prices, the hedge
    ETFs, the option chain), not these stored rows, so they are not listed here."""
    ledger = _studies_read(LEDGER_STUDIES)
    return {
        # tiles (the K−2 regime, the recession score, the trend, VIX), the Ledger's signals
        # (active_signals, since_last_close), VIX's change and data_status
        "Overview": set(REGIME_INPUTS) | set(RECESSION_MODEL) | {"^GSPC", "^VIX"} | ledger | set(DATA_STATUS_SERIES),
        "Technicals": {"^GSPC"} | _studies_read(TECHNICALS_STUDIES) | set(LEADERSHIP_SERIES),
        "Event Study": _studies_read(CATALOG_INPUTS),
        # the rows, the next prints, the recession score; the stats and the changes read the S&P's and the
        # VIX's months (desk/fill-compute)
        "Regime": set(REGIME_INPUTS) | set(RECESSION_MODEL) | {"^GSPC", "^VIX"},
        "Macro": set(CURVE_SERIES) | set(CREDIT_SERIES) | set(STOCK_BOND_SERIES) | set(CORRELATION_SERIES)
                 | set(MATRIX_SERIES),
        "Sectors": set(LEADERSHIP_SERIES) | set(BREADTH_SERIES),
        "Ledger": ledger,
        "Position Monitor": {"^GSPC", "DGS2", "DGS10"},        # the S&P from /technicals, 2s10s from /macro
    }


TAB_ORDER: tuple[str, ...] = ("Overview", "Technicals", "Event Study", "Regime", "Macro", "Sectors", "Ledger", "Position Monitor")

# A registered series no live tab reads yet says so, in its row's note.
NO_LIVE_READER: dict[str, str] = {
    "^NDX": "No Desk tab reads it: the Nasdaq row on Macro & Correlations reads QQQ, and Basket & Hedge compares a basket with QQQ's daily bars from EODHD, requested when the basket is priced.",
    "^RUT": "No Desk tab reads it: Sectors compares small caps with large through IWM against SPY.",
    "JPY=X": "No Desk tab reads it: the dollar row on Macro & Correlations reads UUP.",
    # desk/fill-etf: stored; the tabs that read them are served by items 4 and 5 (desk/matrix: Macro reads SMH).
    # Basket & Hedge ranks SOXX and IGV as hedge ETFs from EODHD on request, not from these rows.
    **{t: "No Desk tab reads the stored rows: Basket & Hedge ranks it as a hedge ETF from EODHD's daily bars, requested when a basket is priced." for t in ("SOXX", "IGV")},
}


# The Desk's language (DESK_FRAME3_SPEC §1.5, the ban list of
# web/src/screens/desk/desk-language.test.ts) covers every string the API
# prints. The registry's notes are written for the event-study engine; where
# one uses a banned word, /pipeline prints it reworded, the meaning kept.
# Pinned by tests/test_desk_v2_pipeline.py (every served note passes the list).
DESK_WORDING: dict[str, tuple[tuple[str, str], ...]] = {
    "GC=F": (("so entry is always the next session", "so entry is the next session"),),
}


def feeds_of(series_id: str) -> list[str]:
    readers = tab_readers()
    return [tab for tab in TAB_ORDER if series_id in readers[tab]]


# The provider each row declares (R-15): the registry's own source, never the
# stored rows' provider column, so an unstored row names its provider too. The
# strings are the inventory's (api/desk.py; parity pinned by the tests). Kept
# unchanged for compatibility; the page shows `policy` and `stored` (D2) instead.
PROVIDER_DESK_FRED = "FRED (Desk daily history)"
PROVIDER_DESK_MARKET = "EODHD first, Yahoo disclosed fallback (Desk daily history)"

# D2 (2026-11-03, desk-upgrade/APPROVED.md): the intended fallback policy, per
# series, apart from the provider of the observations actually stored. The
# policy is the writer's own rule: api/providers/market.daily_history asks
# EODHD first where it carries the instrument (the registry's `eodhd` code for a
# desk_series market row, src/market_data/asset_history's for an asset_prices
# symbol) and takes Yahoo when EODHD does not answer; with no EODHD code it asks
# Yahoo alone. FRED rows have one source.
POLICY_FRED = "FRED"
POLICY_BOARD = "Federal Reserve Board"
# raw_series series written by a module other than src/fetch_data.py: series id → provider code.
RAW_WRITER_CODE: dict[str, str] = {"EBP": "board"}
POLICY_EODHD_FIRST = "EODHD first, Yahoo fallback"
POLICY_YAHOO_ONLY = "Yahoo only (EODHD does not carry it)"
# The stored provider column's codes in words (api/desk_items_etf.PROVIDER_WORDS, plus FRED);
# a code outside this table is shown as stored, never renamed.
PROVIDER_WORDS = {"fred": "FRED", "yfinance": "Yahoo", "eodhd": "EODHD", "board": "Federal Reserve Board"}
# How a row's stored provider is known: each row's own provider column, or (raw_series, which has
# none) the series' one writer: src/fetch_data.py, which stores FRED observations only, for every
# series but the excess bond premium, which src/fetch_ebp.py stores from the Federal Reserve Board's
# file (recession model revision, plan v2).
BASIS_ROW = "row_provider"
BASIS_WRITER = "table_writer"
STATE_WORD = {"close": "current", "current": "current", "delayed": "current", "stale": "stale"}
ORDER = ("current", "stale", "missing")  # worst last

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _date_or_none(value: Any) -> str | None:
    text = str(value)[:10] if value is not None else ""
    if not _DATE.match(text):
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _ts_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and _TS.match(value) else None


def desk_specs() -> list:
    """The Desk registry series the tab lists: available, tier 2 or below."""
    from src.desk import series as registry

    return [s for s in registry.SERIES if s.available and s.tier <= 2]


def row_ids() -> list[str]:
    return [sid for _, ids in PIPELINE_GROUPS for sid in ids]


# ── The item (per generation) ───────────────────────────────────────────────

def _watermarks(conn: sqlite3.Connection) -> dict[str, dict]:
    from api import provenance

    if not provenance.table_exists(conn, "source_watermarks"):
        return {}
    cols = ("source", "last_obs", "last_value", "advanced_at", "checked_at", "status", "detail")
    return {r[0]: dict(zip(cols, r)) for r in conn.execute(f"SELECT {', '.join(cols)} FROM source_watermarks")}


def _with_reader_note(series_id: str, note: str | None) -> str | None:
    for before, after in DESK_WORDING.get(series_id, ()):
        note = note.replace(before, after) if note else note
    extra = NO_LIVE_READER.get(series_id)
    return note if extra is None else (f"{note} {extra}" if note else extra)


def policy_of(spec) -> str:
    """D2: a registry row's intended fallback policy, by the writer's own rule."""
    if spec.source == "fred":
        return POLICY_FRED
    if spec.source == "asset_prices":
        from src.market_data import asset_history

        code = asset_history._eodhd_code(spec.series_id)
    else:
        code = spec.eodhd
    return POLICY_EODHD_FIRST if code else POLICY_YAHOO_ONLY


def _summary(basis: str, spans: list[tuple[str, int, str, str]]) -> dict | None:
    """The `stored` block from (code, rows, first, last) spans, earliest first;
    `latest` names the provider of the newest observation read."""
    if not spans:
        return None
    spans = sorted(spans, key=lambda s: (s[2], s[3], s[0]))
    newest = max(spans, key=lambda s: (s[3], s[0]))
    return {"basis": basis, "rows": sum(s[1] for s in spans), "latest": PROVIDER_WORDS.get(newest[0], newest[0]),
            "providers": [{"code": c, "name": PROVIDER_WORDS.get(c, c), "rows": n, "first": f, "last": la}
                          for c, n, f, la in spans]}


def stored_providers(conn: sqlite3.Connection, spec, as_of: str) -> dict | None:
    """D2: the providers of exactly the observations the engine's reader reads
    for `spec` as of `as_of` (event_study.load_level's filters: committed rows
    of a store with provenance, not dated after the as-of or the run's day,
    ISO-dated on or after the floor, numeric, a real day), counted and dated
    per provider; None when it reads none. Parity with load_level row for row
    is pinned by tests/test_desk_v2_pipeline.py."""
    from api import provenance
    from src.desk import event_study as es

    if not provenance.table_exists(conn, spec.table):
        return None
    prov = False
    if spec.table == "asset_prices":
        where, arg, col = "FROM asset_prices WHERE symbol = ? AND interval = '1d'", spec.series_id, "close"
    else:
        prov = provenance.is_migrated(conn)
        where = (f"FROM desk_series d {provenance.COMMITTED_JOIN} WHERE d.series_id = ?" if prov
                 else "FROM desk_series WHERE series_id = ?")
        arg, col = spec.series_id, "value"
    committed = " AND r.run_id IS NOT NULL" if prov else ""
    in_run = " AND date <= r.as_of" if prov else ""
    rows = conn.execute(f"SELECT date, provider {where} AND {es.ISO_DATE} AND date <= ?{committed}{in_run} "
                        f"AND typeof({col}) {es.NUMERIC} ORDER BY date", (arg, as_of)).fetchall()
    spans: dict[str, list] = {}
    for d, code in rows:
        try:
            date.fromisoformat(d)  # '2010-02-30' is set aside, as the reader does (V-22)
        except ValueError:
            continue
        code = str(code)
        s = spans.setdefault(code, [code, 0, d, d])
        s[1] += 1
        s[3] = d
    return _summary(BASIS_ROW, [tuple(s) for s in spans.values()])


def _desk_row(conn: sqlite3.Connection, spec, as_of: str) -> dict:
    """A registry row: dated by the engine's reader; an unstored series has
    the engine's not_stored sentence as its note."""
    from api import desk as desk_mod
    from src.desk import event_study as es

    try:
        s = es.load_level(conn, spec, as_of)
        first, last, note = s.index[0].strftime("%Y-%m-%d"), s.index[-1].strftime("%Y-%m-%d"), spec.note
    except es.NotStored as exc:
        first = last = None
        note = str(exc)
    if spec.source == "asset_prices":
        store, provider = "asset_prices", desk_mod.SOURCE_BY_ID["asset_prices"]
    else:
        store, provider = "desk_series", PROVIDER_DESK_FRED if spec.source == "fred" else PROVIDER_DESK_MARKET
    stored = stored_providers(conn, spec, as_of) if last is not None else None
    if last is not None and (stored is None or stored["rows"] != len(s) or stored["providers"][0]["first"] != first
                             or max(p["last"] for p in stored["providers"]) != last):
        # never served: the reader and this count read different rows (a change to one and not the other)
        raise RuntimeError(f"/pipeline: the stored providers of {spec.series_id} disagree with the engine's reader")
    return {"label": spec.label, "id": spec.series_id, "key": spec.key, "provider": provider, "policy": policy_of(spec),
            "stored": stored, "freq": "daily", "first": first, "last": last, "feeds": feeds_of(spec.series_id),
            "note": _with_reader_note(spec.series_id, note), "store": store}


def _raw_row(conn: sqlite3.Connection, sid: str, watermarks: dict, raw_table: bool) -> dict:
    """A raw_series row: its first and last month stamps; a daily series stored
    month-stamped is dated by its watermark's last_obs (S-03). The watermark
    dates stored rows only: with none stored (the series absent, or the table),
    the row is undated and missing whatever the watermark says (Codex R-01)."""
    from api import desk as desk_mod
    from api import freshness as freshness_mod

    meta = freshness_mod.SERIES_REGISTRY[sid]
    n, first, last = 0, None, None
    if raw_table:
        n, lo, hi = conn.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM raw_series WHERE series_id = ?", (sid,)).fetchone()
        first, last = _date_or_none(lo), _date_or_none(hi)
    stamp = last
    if meta["cadence"] == "daily":
        last = _date_or_none((watermarks.get(f"fred:{sid}") or {}).get("last_obs")) if n else None
    # D2: raw_series has no provider column; each series has one writer (src/fetch_data.py, FRED only, or
    # src/fetch_ebp.py for the Board's premium), so the block says so (basis "table_writer") and spans the
    # stored stamps, never the watermark
    code = RAW_WRITER_CODE.get(sid, "fred")
    stored = _summary(BASIS_WRITER, [(code, n, first, stamp)]) if n and first and stamp else None
    provider = desk_mod.SOURCE_BY_ID[sid] if code != "fred" else desk_mod.SOURCE_BY_KIND["fred"]
    return {"label": meta["label"], "id": sid, "key": None, "provider": provider,
            "policy": POLICY_BOARD if code == "board" else POLICY_FRED,
            "stored": stored, "freq": meta["cadence"], "first": first, "last": last, "feeds": feeds_of(sid),
            "note": _with_reader_note(sid, None), "store": "raw_series", "stamp": stamp, "has_rows": n > 0}


def desk_pipeline(ctx: dict) -> dict:
    """The desk_pipeline item: every row's dates, provider, feeds and note; the
    watermarks the statuses read; whether desk_series exists; and the Desk
    store's last refresh (`source_watermarks` row "desk_series", `checked_at`)."""
    from api import db
    from api import freshness as freshness_mod
    from api import provenance
    from src.analytics import dbpath

    from src.desk import event_study as es

    by_id = {s.series_id: s for s in desk_specs()}
    as_of = es.resolve_as_of(None)  # one cutoff for the reader and the provider count of every row
    conn = dbpath.connect_ro(db.DB_PATH)
    try:
        watermarks = _watermarks(conn)
        desk_table = provenance.table_exists(conn, "desk_series")
        raw_table = provenance.table_exists(conn, "raw_series")
        rows = [(_desk_row(conn, by_id[sid], as_of) if sid in by_id else _raw_row(conn, sid, watermarks, raw_table))
                for sid in row_ids()]
        releases = freshness_mod.release_times(conn)  # Codex S-05
    finally:
        conn.close()
    return {"rows": rows, "watermarks": watermarks, "desk_table": desk_table, "release_times": releases,
            "last_refresh_utc": _ts_or_none((watermarks.get("desk_series") or {}).get("checked_at"))}


# ── The payload (per response) ──────────────────────────────────────────────

def statuses(item: dict, now: datetime) -> dict[str, str]:
    """Each row's status as of `now`, by its series' own freshness policy."""
    from api import calendar as cal
    from api import desk as desk_mod
    from api import freshness as freshness_mod

    rows, wm = item["rows"], item["watermarks"]
    out: dict[str, str] = {}
    desk = [r for r in rows if r["store"] == "desk_series"]
    stored = {r["id"]: r["last"] for r in desk if r["last"]} if item["desk_table"] else None
    states = {s["id"][len("desk:"):]: s["state"] for s in freshness_mod.desk_series_states(
        stored=stored, specs=desk_mod.desk_series_specs(stored), watermarks=wm, now=now)}
    today_ny = now.astimezone(cal.NY).date()
    for r in rows:
        if r["store"] == "desk_series":
            state = states.get(r["id"], "unknown")
        elif r["store"] == "asset_prices":
            if r["last"] is None:
                state = "unknown"
            else:
                rep = freshness_mod.assess(db_fresh={"asset_prices_date": r["last"]}, series_latest=[], relay=None,
                                           bootstrap=None, now=now, watermarks=wm)
                state = next(x["verdict"] for x in rep["sla"] if x["feed"] == "asset_prices")
        elif not r["has_rows"]:
            state = "unknown"  # no stored observation: missing, whatever the watermark says (Codex R-01)
        else:
            state = freshness_mod.fred_series_state(r["id"], today_ny=today_ny, stored_date=r["stamp"],
                                                    watermark=wm.get(f"fred:{r['id']}"), now=now,
                                                    releases=item.get("release_times"))["state"]
        out[r["id"]] = STATE_WORD.get(state, "missing")
    return out


def worst(states: list[str]) -> str:
    return max(states, key=ORDER.index) if states else "missing"


ROW_FIELDS = ("label", "id", "key", "provider", "policy", "stored", "freq", "first", "last", "feeds", "status", "note")


def payload(item: dict, now: datetime, validation: str | None) -> dict:
    """§12.9's /pipeline data: the item's rows grouped, with their statuses as
    of `now`, and the verdict published with this generation's file (or null)."""
    status = statuses(item, now)
    by_id = {r["id"]: r for r in item["rows"]}
    groups = []
    for name, ids in PIPELINE_GROUPS:
        series = [{k: (status[sid] if k == "status" else by_id[sid][k]) for k in ROW_FIELDS} for sid in ids]
        groups.append({"name": name, "status": worst([s["status"] for s in series]), "series": series})
    return {"last_refresh_utc": item["last_refresh_utc"], "validation": validation, "groups": groups}

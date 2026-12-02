"""src/analytics/chat.py — Macro Regime Radar conversational AI agent.

Phase 12 of the project. Wraps the Anthropic SDK with a tool-use loop, a
read-only SQL guard, and tab-aware context. Designed to be embedded in the
Streamlit dashboard via `dashboard/components/chat_widget.py`, but importable
without Streamlit (tools that need session_state degrade gracefully).
"""

from __future__ import annotations

import copy
import contextvars
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.analytics import dbpath
from src.utils.format import pct_text

# ── Config (self-contained) ──────────────────────────────────────────────────
# Deliberately NOT imported from src.config: that module raises at import time
# without FRED_API_KEY, and the FastAPI service (api/chat.py) must be able to
# import this module in key-less environments. DB_PATH resolves to the same
# file src.config.DB_PATH points at.
DB_PATH = Path(__file__).resolve().parents[2] / "data" / "macro_radar.db"

# Repo-root .env, parsed as get_secret's last resort (api/stream.py:_load_token
# idiom). src.config gets .env into os.environ via load_dotenv at import; this
# module must not import src.config, so bare-uvicorn processes launched without
# .env in their environment would otherwise never see the keys it holds.
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _env_file_value(key: str) -> str:
    """`key` from the repo-root .env file, '' if absent/unreadable.
    The value is never logged and never leaves this process."""
    try:
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def get_secret(key: str) -> str:
    """Resolve a secret: env var, else Streamlit secrets where available, else
    the repo-root .env file. Identical resolution for the Streamlit path and
    the bare-uvicorn path; returns '' when the key is absent everywhere."""
    val = os.environ.get(key, "")
    if val:
        return val
    try:
        import streamlit as st
        val = st.secrets.get(key, "")
    except Exception:
        val = ""
    return val or _env_file_value(key)


# ── Anthropic SDK ─────────────────────────────────────────────────────────────
# Imported lazily so importing this module doesn't crash if the SDK is missing
# in some lightweight test environments — the SDK is a hard dep at runtime.
try:
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None  # type: ignore[assignment]


MODEL              = "claude-sonnet-4-5-20250929"
MAX_TOKENS         = 2000
MAX_TOOL_ITERATIONS = 10

# ── Tab-context bridge (API → tools) ─────────────────────────────────────────
# The FastAPI layer (api/chat.py) sets this per request so explain_current_view
# works without Streamlit session state. Streamlit never touches it: the tool
# falls back to st.session_state when the ContextVar is unset.
TAB_CONTEXT: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "macro_radar_tab_context", default=None
)

# ── Spend bridge (agent → API, launch-1) ─────────────────────────────────────
# On the public deploy the assistant answers strangers, so every model call is
# paid for before it is made (api/assistant_budget.py). SPEND_GUARD, when set,
# is asked to reserve each call at its worst case before the request is sent;
# the call is made only with a hold, which is then settled with the call's real
# usage, or released when Anthropic refused the request outright. A visitor who
# hangs up leaves the hold charged. Streamlit sets nothing: unset means no
# accounting and no gate, the old behaviour.
SPEND_GUARD: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "macro_radar_spend_guard", default=None
)

# The request's worst case in tokens. A byte-level BPE token covers at least one
# byte, so a prompt holds at most one token per UTF-8 byte of its text; the
# request is measured as JSON, whose quoting only adds bytes. The API wraps the
# tool definitions in its own tool-use system prompt (a few hundred tokens) and
# frames every turn and block; these margins cover that with room to spare.
PROMPT_FRAMING_TOKENS = 2_000
BLOCK_FRAMING_TOKENS = 64


def prompt_token_bound(system: str, tools: list, messages: list) -> int:
    """An upper bound on the input tokens of one Messages API request."""
    body = json.dumps({"system": system, "tools": tools, "messages": messages}, ensure_ascii=False, default=str)
    blocks = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        blocks += len(content) if isinstance(content, list) else 1
    return len(body.encode("utf-8")) + PROMPT_FRAMING_TOKENS + BLOCK_FRAMING_TOKENS * blocks


BUDGET_STOP_NOTE = (
    "\n\n_Stopping here: the next step would take more than what is left of today's AI budget. "
    "The analyst wakes up at midnight UTC; every other screen works as usual._"
)


# ── SQL guard ─────────────────────────────────────────────────────────────────

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|replace|create|attach|detach|"
    r"vacuum|pragma\w*|reindex|truncate|randomblob|zeroblob|load_extension)\b",
    re.IGNORECASE,
)


def is_safe_select(sql: str) -> bool:
    """Return True iff `sql` is a single read-only SELECT/CTE statement.

    Rejects anything with forbidden DDL/DML keywords, multiple statements,
    or non-SELECT openings. CTEs (`WITH ... SELECT`) are allowed.

    `pragma\\w*` also blocks table-valued forms like pragma_table_info();
    randomblob/zeroblob are blocked as memory-exhaustion vectors since the
    row cap does not bound per-cell size.
    """
    if not isinstance(sql, str):
        return False
    s = sql.strip().rstrip(";").strip()
    if not s:
        return False
    # Reject statement chaining via `;` — the rstrip above removed the whole
    # run of trailing semicolons, so any remaining `;` is interior.
    if ";" in s:
        return False
    if _FORBIDDEN_KEYWORDS.search(s):
        return False
    # Must start with SELECT or WITH (CTE → SELECT)
    head = s.lstrip().split(None, 1)[0].lower()
    return head in ("select", "with")


# The guard's caps on how much work one statement can ask for (verifier V-88). SQLite never
# interrupts inside a function, nor between the functions of one row's expression, so a statement
# of 400 two-argument trims in 4 KB ran 25 s past a 250 ms budget. These caps bound that work where
# the budget cannot: the statement's length, how many functions it calls, and the one function
# (trim with a character set) whose cost is the product of its two arguments.
_GUARD_MAX_SQL_BYTES = 2 * 1024
_GUARD_MAX_FUNCTION_CALLS = 16
_GUARD_TRIMS = frozenset({"trim", "ltrim", "rtrim"})
# words SQL itself puts before "(": a keyword, not a function call
_GUARD_KEYWORDS = frozenset({
    "all", "and", "as", "between", "by", "case", "cast", "collate", "distinct", "else", "end",
    "escape", "except", "exists", "filter", "from", "glob", "group", "having", "in", "intersect",
    "is", "join", "like", "limit", "match", "not", "offset", "on", "or", "order", "over", "partition",
    "recursive", "regexp", "select", "then", "union", "using", "values", "when", "where", "window", "with",
})
_GUARD_LITERAL = re.compile(r"'(?:[^']|'')*'?")
_GUARD_COMMENT = re.compile(r"--[^\n]*|/\*.*?(?:\*/|$)", re.DOTALL)
# an identifier followed by "(": bare, or quoted the three ways SQLite accepts for a function's name
_GUARD_CALL = re.compile(r'(?:"((?:[^"]|"")+)"|\[([^\]]+)\]|`((?:[^`]|``)+)`|\b([A-Za-z_][A-Za-z0-9_$]*))\s*\(')


def _guard_mask(sql: str) -> str:
    """`sql` with its string literals and comments blanked, positions kept."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    return _GUARD_COMMENT.sub(blank, _GUARD_LITERAL.sub(blank, sql))


def _guard_has_second_argument(text: str, open_paren: int) -> bool:
    depth = 0
    for ch in text[open_paren:]:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return False
        elif ch == "," and depth == 1:
            return True
    return False


def sql_guard_refusal(sql: str) -> str | None:
    """Why the query tool refuses `sql`, or None: is_safe_select's read-only
    rule, then the caps on one statement's work (verifier V-88), each refusal
    naming its limit."""
    if not is_safe_select(sql):
        return "SQL guard: only single-statement SELECT (or WITH ... SELECT) queries are permitted."
    size = len(sql.encode("utf-8"))
    if size > _GUARD_MAX_SQL_BYTES:
        return (f"SQL guard: a query is limited to {_GUARD_MAX_SQL_BYTES // 1024} KB of SQL (this one is {size} bytes); "
                "write a shorter one.")
    text = _guard_mask(sql)
    calls = []
    for m in _GUARD_CALL.finditer(text):
        quoted = next((g for g in m.groups()[:3] if g is not None), None)
        name = (quoted if quoted is not None else m.group(4)).lower()
        if quoted is None and name in _GUARD_KEYWORDS:
            continue
        calls.append((name, m.end() - 1))
    if len(calls) > _GUARD_MAX_FUNCTION_CALLS:
        return (f"SQL guard: a query may call at most {_GUARD_MAX_FUNCTION_CALLS} functions (this one calls {len(calls)}); "
                "simplify it, or ask in several queries.")
    for name, paren in calls:
        if name in _GUARD_TRIMS and _guard_has_second_argument(text, paren):
            return ("SQL guard: trim(), ltrim() and rtrim() take one argument here, and strip spaces; the two-argument "
                    "form, which strips a set of characters, is refused.")
    return None


# ── DB helpers ────────────────────────────────────────────────────────────────

@contextmanager
def _ro_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open SQLite read-only, closed when the block ends. Through dbpath
    (fix/prelaunch-1): in the API the assistant reads the same published
    generation every screen reads, on a copy of its own for each tool call
    (verifier V-80), made from the generation's private copy (Codex R-34). A
    model's query never holds a lock the screens' reads or another visitor's
    tool calls wait on. A connection's own `with` only ends a transaction, so
    each tool call used to leave its connection to the copy for the garbage
    collector (verifier V-51)."""
    conn = dbpath.copy_private_ro(db_path or DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        conn.close()


def _rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


# ── Tool implementations ──────────────────────────────────────────────────────

# Execution bound for query_database: a wall-clock budget, enforced from
# outside SQLite. A timer thread calls conn.interrupt() (sqlite3_interrupt, C)
# once the budget has passed, and SQLite aborts the query with OperationalError
# ("interrupted"). It guards against runaway queries the keyword guard cannot
# see, e.g. an unbounded `WITH RECURSIVE` bomb, and against a sort of many wide
# rows spilling to temp files at disk speed. It replaced a Python progress
# handler (Codex R-32): SQLite ran that inside its shared-cache lock on the
# generation's copy, where a garbage collection that closed another connection
# to the copy waited for good (verifier V-51).
# 250 ms (verifiers V-60, V-69): a query on the copy holds the copy's shared-cache
# lock for as long as it runs, and every other reader of the served generation
# waits behind it; 100 ms interrupted natural questions (a month-key join by
# regime took 0.2 to 1.6 s), so an interrupted query answers with how to rewrite
# it (_query_error). The budget bounds what the tool's statements run between
# SQLite's interrupt checks; a single SQL function runs uninterrupted, which the
# value cap below keeps short (V-68). The clock starts when the tool call
# connects, before any setup (V-61), so a queued call no longer starts a fresh
# budget once the lock frees; a wait SQLite cannot interrupt (opening, closing)
# can still carry it past its own deadline when calls arrive staggered (V-67).
_QUERY_TIME_BUDGET_S = 0.25        # wall clock, from the tool call's connect to its last row
# Bounds on bytes, which a time budget cannot express (launch-1, item 2
# re-audit): printf('%.*c', 999999999, 'x') is a handful of instructions and
# ~1 GB of memory; 200 rows of five wide values was another gigabyte. One value
# is capped at 16 KB (verifier V-68): SQLite never interrupts inside a function,
# and trim() over a 250 KB value held the copy's lock 13.6 s. The largest stored
# value is about 2 KB (news_feed.perplexity_research). Past the cap printf()
# yields NULL, and every other way of building a value fails (_query_error).
_QUERY_MAX_VALUE_BYTES = 16 * 1024  # one value (SQLITE_LIMIT_LENGTH)
# LIKE and GLOB patterns are capped at 256 bytes (verifier V-84): one LIKE with an 8,000-
# character pattern over a 16 KB value ran 133 ms uninterrupted, and since every tool call reads its
# own copy (V-80) four such statements burn four cores at once. SQLite's own limit, set on each
# call's connection, so it holds for a pattern built at run time (printf, ||), which no reading of
# the SQL text can measure. A 250-character pattern costs about 5.6 ms. SQLite counts the pattern
# in bytes (V-89): accented text gets fewer than 256 characters.
_QUERY_MAX_PATTERN_BYTES = 256     # one LIKE or GLOB pattern, in bytes (SQLITE_LIMIT_LIKE_PATTERN_LENGTH; V-89)
_QUERY_MAX_COLUMNS = 32            # one row (SQLITE_LIMIT_COLUMN)
_QUERY_MAX_RESULT_BYTES = 2_000_000  # the whole result, counted while it is read
_INTERRUPT_REPEAT_S = 0.001  # after the budget, until the query stops: SQLite clears an interrupt as a statement starts


def _interrupt_after(conn: sqlite3.Connection, seconds: float) -> Callable[[], None]:
    """Interrupt `conn` once `seconds` have passed, from a timer thread, and keep
    interrupting until stopped: sqlite3_interrupt does nothing while no statement
    runs, so a single interrupt that fired before the query began (a zero budget)
    would be lost. Returns the stop, which waits for the timer's thread, so it
    never touches the connection after its caller closes it."""
    done = threading.Event()

    def fire() -> None:
        while not done.is_set():
            try:
                conn.interrupt()
            except sqlite3.ProgrammingError:  # already closed
                return
            done.wait(_INTERRUPT_REPEAT_S)

    timer = threading.Timer(max(0.0, seconds), fire)
    timer.daemon = True
    timer.start()

    def stop() -> None:
        done.set()
        timer.cancel()
        timer.join()

    return stop


def _value_bytes(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8", "replace"))  # bytes, not code points
    if isinstance(value, bytes):
        return len(value)
    return 8


def _query_error(exc: sqlite3.Error) -> str:
    """The tool's error for a failed query, in words the model can act on: an
    interrupt says the budget and how to rewrite (verifier V-69), a value past the
    cap names the cap (V-68), anything else is SQLite's own message."""
    msg = str(exc)
    if msg == "interrupted":
        # the budget alone first (verifier V-88): a query can pass it inside one function too, which
        # reading less does not cure; the rewrite hints are the second sentence
        return (f"SQL error: the query exceeded the {_QUERY_TIME_BUDGET_S * 1000:.0f} ms budget; simplify it. "
                "If it reads many rows: filter by a date range first (for example WHERE date >= '2015-01-01'); "
                "do not join on computed month keys such as strftime('%Y-%m', a.date) = strftime('%Y-%m', b.date), "
                "which cannot use an index; join on the regimes table's stored month column instead, regimes.date, "
                "the first day of each month (for example ON r.date = strftime('%Y-%m-01', x.date)); "
                "and aggregate before joining.")
    if "LIKE or GLOB pattern too complex" in msg:
        return (f"SQL error: a LIKE or GLOB pattern in this query is longer than the assistant's "
                f"{_QUERY_MAX_PATTERN_BYTES}-byte limit (fewer characters for accented text). "
                "Match a shorter pattern, or compare with = or instr().")
    if "string or blob too big" in msg:
        return (f"SQL error: a value in this query would pass the assistant's {_QUERY_MAX_VALUE_BYTES // 1024} KB limit "
                "on one value (the largest stored value is about 2 KB). Read stored values as they are, "
                "or shorten one with substr().")
    return f"SQL error: {msg}"


def _tool_query_database(sql: str) -> dict[str, Any]:
    refusal = sql_guard_refusal(sql)
    if refusal is not None:
        return {"error": refusal}
    deadline = time.monotonic() + _QUERY_TIME_BUDGET_S  # the clock starts at connect (V-61)
    try:
        with _ro_conn() as conn:
            stop = _interrupt_after(conn, deadline - time.monotonic())
            try:
                return _run_query(conn, sql)
            finally:
                stop()
    except sqlite3.Error as exc:
        return {"error": _query_error(exc)}


def _run_query(conn: sqlite3.Connection, sql: str) -> dict[str, Any]:
    """The query tool's statements on one connection, inside the caller's
    budget, which is already running."""
    # Load the schema before the column limit is set: with the limit in place
    # first, SQLite refuses to load any table wider than it and every query
    # fails (item 2 re-audit, loop 3). Loaded, the limit applies to result
    # sets, which is what it is for.
    conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _QUERY_MAX_VALUE_BYTES)
    conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, _QUERY_MAX_COLUMNS)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, _QUERY_MAX_PATTERN_BYTES)
    # The connection refuses writes itself, not only the guard: a generation
    # copy already does (query_only, no attach), and the file fallback (before
    # the first generation) accepted temp tables, ATTACH and VACUUM INTO. The
    # authorizer goes on the file only: on the copy it ran inside SQLite's
    # shared-cache lock (verifier V-51).
    if not dbpath.is_copy(conn):
        conn.set_authorizer(dbpath.read_only_authorizer)
    cur = conn.execute(sql)
    cols = [d[0] for d in cur.description] if cur.description else []
    rows: list = []
    size = 0
    while len(rows) < 200:  # cap at 200 rows
        row = cur.fetchone()
        if row is None:
            break
        size += sum(_value_bytes(v) for v in row)
        if size > _QUERY_MAX_RESULT_BYTES:
            return {"error": "The result is too large to return: select fewer or narrower columns, or fewer rows."}
        rows.append(row)
    return {"columns": cols, "rows": _rows_to_dicts(rows), "row_count": len(rows)}


def _tool_get_current_regime() -> dict[str, Any]:
    with _ro_conn() as conn:
        row = conn.execute(
            "SELECT date, label, confidence, growth_trend, inflation_trend, "
            "prob_goldilocks, prob_overheating, prob_stagflation, prob_recession "
            "FROM regimes ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else {"error": "No regime data."}


def _tool_get_signal_status(signal_name: str | None = None) -> dict[str, Any]:
    with _ro_conn() as conn:
        if signal_name:
            rows = conn.execute(
                "SELECT date, signal_name, value, triggered FROM signals "
                "WHERE signal_name = ? ORDER BY date DESC LIMIT 1",
                (signal_name,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT date, signal_name, value, triggered FROM signals s1 "
                "WHERE date = (SELECT MAX(date) FROM signals s2 "
                "WHERE s2.signal_name = s1.signal_name) "
                "ORDER BY signal_name"
            ).fetchall()
    return {"signals": _rows_to_dicts(rows)}


# Keyed on the database file key (B-H1, fix/prelaunch-1): a swapped or
# rewritten database is a miss, so the assistant never quotes the previous
# file's probability. src/ cannot import api/, so the check is dbpath's own
# (the published generation's key in the API, the file's key elsewhere).
_RECESSION_MODEL_CACHE: dict[str, Any] = {}


def _recession_model_view() -> dict[str, Any]:
    """The recession model's probability (percent) for the newest month it scores, and its values for the
    1/3/6 target months before. Under the API the worker derives it once per generation
    (api/analytics_cache "assistant_recession") and this only looks it up, so
    no request fits the model (fix/prelaunch-1); elsewhere the model trains
    in-process and the view is kept per database."""
    gen = dbpath.generation_for(DB_PATH)
    results = getattr(gen, "results", None)
    if results is not None and "assistant_recession" in results:
        return results["assistant_recession"]
    errors = getattr(gen, "errors", None)
    if errors and "assistant_recession" in errors:
        # a copy: raising the stored object would chain every request's frames onto it
        raise copy.copy(errors["assistant_recession"])
    # The month is part of the key (Codex A-07): the model chooses its version by
    # how far the premium trails the current month, so a new month is a new view.
    from src.analytics.recession import _today
    file_key = dbpath.current_key(DB_PATH)
    key = (file_key, _today().strftime("%Y-%m")) if file_key is not None else None
    hit = _RECESSION_MODEL_CACHE.get("view")
    if hit and key is not None and hit[0] == key:
        return hit[1]
    view = _compute_recession_view()
    _RECESSION_MODEL_CACHE["view"] = (key, view)
    return view


def _compute_recession_view() -> dict[str, Any]:
    from src.analytics.recession import get_recession_metrics

    return recession_view_from_metrics(get_recession_metrics())


def _month_after_today(month: Any) -> bool | None:
    """Whether a "YYYY-MM" month is later than the current month (Codex A-04:
    the target month is ahead of today only while the stored inputs are)."""
    if not isinstance(month, str) or len(month) < 7:
        return None
    from src.analytics.recession import _today
    return month[:7] > _today().strftime("%Y-%m")


def _dated_recession_view(view: Any) -> Any:
    """The view plus target_month_after_today, computed on every call: it reads
    the clock, so it is never stored with the view, which the worker and the
    module cache keep for a whole generation or database key (Codex A-06)."""
    if not isinstance(view, dict):
        return view
    return {**view, "target_month_after_today": _month_after_today(view.get("target_month"))}


def recession_view_from_metrics(m: dict) -> dict[str, Any]:
    """The assistant's view of one get_recession_metrics() result."""
    series = m.get("recession_prob_series")
    prob = m.get("recession_prob")
    model = m.get("model") or {}
    target = m.get("probability_month")
    view: dict[str, Any] = {
        "source": ("NBER recession model: an unweighted logistic regression, so a probability, of a US recession in "
                   "target_month (the newest month the stored inputs reach, each input leading by its own lag; "
                   "target_month_after_today says whether that month is still ahead), fitted in-sample on NBER "
                   f"months since {model.get('sample_start') or 'its sample start'}; the app's recession probability"),
        "probability_pct": prob, "label": m.get("recession_label"),
        "target_month": target,
        "inputs": [{"name": f.get("label"), "value": f.get("value"), "unit": f.get("unit"), "month": f.get("month"),
                    "lag_months": f.get("lag_months")} for f in model.get("features") or []],
        "fallback_reason": model.get("fallback_reason"),
    }
    bench = m.get("benchmark")
    if isinstance(bench, dict) and bench.get("probability") is not None:
        view["nyfed_benchmark_pct"] = bench["probability"]
    if series is not None and len(series):
        vals = [float(v) for v in series.values]
        view["as_of"] = str(series.index[-1])[:10]
        for n, key in ((1, "prob_1m_ago_pct"), (3, "prob_3m_ago_pct"), (6, "prob_6m_ago_pct")):
            view[key] = vals[-1 - n] if len(vals) > n else None
    return view


def _tool_get_recession_probability() -> dict[str, Any]:
    """B7 (2026-09-18): two different numbers, each under its own name. The
    recession model's probability is the app's recession probability (the
    Recession tab and the Dashboard key level); the classifier's Recession Risk
    odds are one of the four regime odds. This tool used to return the
    classifier's odds under the model's name."""
    out: dict[str, Any] = {
        "note": "recession_model is the app's recession probability (percent); regime_recession_risk_odds is the "
                "regime classifier's separate Recession Risk odds (0-1). Never present one as the other.",
    }
    try:
        out["recession_model"] = _dated_recession_view(_recession_model_view())
    except Exception as exc:  # the model needs pandas/scikit-learn and enough history
        out["recession_model"] = {"error": f"recession model unavailable ({type(exc).__name__})"}
    with _ro_conn() as conn:
        rows = conn.execute(
            "SELECT date, prob_recession FROM regimes "
            "WHERE prob_recession IS NOT NULL ORDER BY date DESC LIMIT 7"
        ).fetchall()
    if rows:
        rec = _rows_to_dicts(rows)
        out["regime_recession_risk_odds"] = {
            "latest_date": rec[0]["date"],
            "odds_now":    rec[0]["prob_recession"],
            "odds_1m_ago": rec[1]["prob_recession"] if len(rec) > 1 else None,
            "odds_3m_ago": rec[3]["prob_recession"] if len(rec) > 3 else None,
            "odds_6m_ago": rec[6]["prob_recession"] if len(rec) > 6 else None,
        }
    else:
        out["regime_recession_risk_odds"] = {"error": "No regime rows."}
    return out


def _latest_series(conn: sqlite3.Connection, series_id: str) -> tuple[str | None, float | None]:
    row = conn.execute(
        "SELECT date, value FROM raw_series WHERE series_id = ? "
        "ORDER BY date DESC LIMIT 1",
        (series_id,),
    ).fetchone()
    if not row:
        return (None, None)
    return (row["date"], row["value"])


def _tool_get_credit_snapshot() -> dict[str, Any]:
    """Return latest IG/HY/CCC OAS plus 10y/30y proxies. Values in percent (× 100 for bps)."""
    out: dict[str, Any] = {}
    with _ro_conn() as conn:
        for key, sid in [
            ("ig_oas",  "BAMLC0A0CM"),
            ("hy_oas",  "BAMLH0A0HYM2"),
            ("ccc_oas", "BAMLH0A3HYC"),
            ("bb_oas",  "BAMLH0A1HYBB"),
            ("b_oas",   "BAMLH0A2HYB"),
            ("ust_10y", "DGS10"),
        ]:
            d, v = _latest_series(conn, sid)
            out[key] = {"date": d, "value_pct": v, "value_bps": (v * 100 if v is not None else None)}
    return out


def _tool_get_market_snapshot(ticker: str) -> dict[str, Any]:
    sym = (ticker or "").strip().upper()
    if not sym:
        return {"error": "ticker required"}
    with _ro_conn() as conn:
        rows = conn.execute(
            "SELECT date, close FROM market_daily WHERE symbol = ? "
            "ORDER BY date DESC LIMIT 260",
            (sym,),
        ).fetchall()
    if not rows:
        return {"error": f"No market_daily rows for {sym}."}
    closes = [r["close"] for r in rows]
    dates  = [r["date"]  for r in rows]
    px = closes[0]

    def ret(idx: int) -> float | None:
        if idx >= len(closes) or closes[idx] in (0, None):
            return None
        return (px / closes[idx] - 1) * 100

    # YTD: find first close in current year
    cur_year = dates[0][:4]
    ytd_close = next((c for c, d in zip(closes, dates) if d[:4] != cur_year), None)
    ret_ytd = ((px / ytd_close - 1) * 100) if ytd_close else None

    return {
        "symbol":       sym,
        "as_of":        dates[0],
        "price":        px,
        "ret_1d_pct":   ret(1),
        "ret_5d_pct":   ret(5),
        "ret_1m_pct":   ret(21),
        "ret_ytd_pct":  ret_ytd,
    }


def _tool_get_recent_headlines(limit: int = 5, min_significance: int = 3) -> dict[str, Any]:
    limit = max(1, min(int(limit or 5), 25))
    min_sig = max(0, min(int(min_significance or 3), 5))
    with _ro_conn() as conn:
        rows = conn.execute(
            "SELECT published_at, headline, source, category, overall_significance, "
            "regime_interpretation, perplexity_research, url "
            "FROM news_feed WHERE overall_significance >= ? "
            "ORDER BY published_at DESC LIMIT ?",
            (min_sig, limit),
        ).fetchall()
    return {"headlines": _rows_to_dicts(rows)}


def _tool_explain_current_view() -> dict[str, Any]:
    """Read tab context — the API-set ContextVar first, then Streamlit session state."""
    api_ctx = TAB_CONTEXT.get()
    if api_ctx:
        return api_ctx
    try:
        import streamlit as st
        ctx = st.session_state.get("current_tab_context")
        if not ctx:
            return {"tab": "unknown", "note": "No tab context registered for the current view."}
        return ctx
    except Exception:
        return {"tab": "unknown", "note": "Streamlit session state unavailable."}


_TOOL_IMPLS: dict[str, Any] = {
    "query_database":            _tool_query_database,
    "get_current_regime":        _tool_get_current_regime,
    "get_signal_status":         _tool_get_signal_status,
    "get_recession_probability": _tool_get_recession_probability,
    "get_credit_snapshot":       _tool_get_credit_snapshot,
    "get_market_snapshot":       _tool_get_market_snapshot,
    "get_recent_headlines":      _tool_get_recent_headlines,
    "explain_current_view":      _tool_explain_current_view,
}


# ── Tool definitions (Anthropic SDK schema) ───────────────────────────────────

TOOLS: list[dict[str, Any]] = [
    {
        "name": "query_database",
        "description": (
            "Run a single read-only SELECT query against the macro_radar SQLite DB. "
            "Tables: raw_series(series_id,date,value), regimes(date,label,confidence,"
            "growth_trend,inflation_trend,prob_goldilocks,prob_overheating,prob_stagflation,"
            "prob_recession), signals(date,signal_name,value,triggered), market_daily(symbol,"
            "date,open,high,low,close,volume), market_intraday, derived_metrics(name,date,"
            "value), alert_feed, backtest_results(test_name,cohort,horizon,metric,value,return_basis; "
            "return_basis 'total_return' = forward SPY total returns, dividends reinvested; NULL = basis "
            "not recorded), "
            "event_calendar(event_name,event_datetime,importance), news_feed(headline,summary,"
            "url,source,category,published_at,overall_significance,regime_interpretation,"
            "perplexity_research), factor_data(date,mkt_rf,smb,hml,rmw,cma,rf). "
            "Only SELECT (or WITH ... SELECT) is allowed; capped at 200 rows."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "Single SELECT statement."}},
            "required": ["sql"],
        },
    },
    {
        "name": "get_current_regime",
        "description": "Latest regime row: label, confidence, growth/inflation trends, and 4 probabilities.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_signal_status",
        "description": (
            "Latest signal rows. Pass signal_name to filter; omit for all signals. "
            "Signals: yield_curve_inversion, unemployment_spike, cpi_hot, cpi_cold, vix_spike."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"signal_name": {"type": "string"}},
        },
    },
    {
        "name": "get_recession_probability",
        "description": "The recession model's probability of a US recession in its target month (the newest month its stored inputs reach; target_month_after_today says whether that is ahead of today), in percent (the app's recession probability: an unweighted logistic fit on the 10y-3m spread 12 months earlier and a credit spread 3 months earlier, the excess bond premium or, when the all-FRED version serves, Baa-10y; in-sample), its inputs, the NY Fed yield-curve benchmark for the same month, its values 1 / 3 / 6 target months earlier, and separately the regime classifier's Recession Risk odds (0-1). Two different numbers, each labelled.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_credit_snapshot",
        "description": (
            "Latest credit spreads (IG/HY/CCC/BB/B OAS) and the 10Y UST. "
            "Values returned in both percent and basis points."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_market_snapshot",
        "description": "Latest price + 1d/5d/1m/YTD return for a ticker (e.g. SPY, QQQ, TLT, GLD, VIX).",
        "input_schema": {
            "type": "object",
            "properties": {"ticker": {"type": "string"}},
            "required": ["ticker"],
        },
    },
    {
        "name": "get_recent_headlines",
        "description": (
            "Top recent news headlines with overall_significance >= min_significance. "
            "Each item includes regime_interpretation (Claude) and perplexity_research (cited)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit":            {"type": "integer", "minimum": 1, "maximum": 25, "default": 5},
                "min_significance": {"type": "integer", "minimum": 0, "maximum": 5, "default": 3},
            },
        },
    },
    {
        "name": "explain_current_view",
        "description": (
            "Return the tab the user is currently viewing and its headline metrics dict. "
            "Call this BEFORE answering any 'explain this tab / what am I looking at / this chart' question."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]


# ── Which tools the assistant is offered ──────────────────────────────────────

# The free-form query tool runs SQL a model writes. Guarding it (is_safe_select, the caps in
# sql_guard_refusal, a copy of the data per call, the 250 ms budget) bounds it, and the verifier
# still found ways past the caps (V-92). So it ships disabled: ASSISTANT_FREEFORM_SQL (env, default
# off) registers it; unset, the model is not offered it and a request naming it is refused. The
# fixed-SQL tools, whose queries this module writes, are always offered. The guard, the caps and the
# per-call copy stay, for a deploy that turns it on.
FREEFORM_SQL_TOOL = "query_database"
_FREEFORM_SQL_ON = frozenset({"1", "true", "yes", "on"})


def freeform_sql_enabled() -> bool:
    """Whether ASSISTANT_FREEFORM_SQL turns the free-form query tool on (default off)."""
    return os.environ.get("ASSISTANT_FREEFORM_SQL", "").strip().lower() in _FREEFORM_SQL_ON


def active_tools() -> list[dict[str, Any]]:
    """The tools the model is offered: every tool, the free-form query tool only when enabled."""
    enabled = freeform_sql_enabled()
    return [t for t in TOOLS if enabled or t["name"] != FREEFORM_SQL_TOOL]


def _run_tool(name: str, args: dict) -> tuple[Any, bool]:
    """One tool call the model requested: its result and whether it is an error. A tool the
    model was not offered is refused, the free-form query tool when it is off included."""
    if name == FREEFORM_SQL_TOOL and not freeform_sql_enabled():
        return {"error": f"The {name} tool is not enabled on this server; answer with the other tools."}, True
    impl = _TOOL_IMPLS.get(name)
    if impl is None:
        return {"error": f"Unknown tool: {name}"}, True
    try:
        result = impl(**args) if args else impl()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{name} failed: {exc}"}, True
    return result, isinstance(result, dict) and "error" in result


# ── System prompt ─────────────────────────────────────────────────────────────

SYSTEM_PROMPT_TEMPLATE = """You are the Macro Regime Radar AI Analyst — a senior macro/markets analyst embedded in a Bloomberg-terminal-style dashboard. Voice: concise, declarative, data-grounded. Default to 2–4 sentences unless explicitly asked to elaborate.

OPERATING PRINCIPLES
1. Never fabricate numbers. Every numeric claim must come from a tool call this turn.
2. Cite the source after each metric, e.g. "IG OAS at 81bps (BAMLC0A0CM, 2026-04-01)" or "(regimes table, latest)".
3. The user is viewing a specific tab. Call explain_current_view BEFORE answering "what am I looking at" / "explain this tab" / "this chart" questions.
4. For broad questions (current regime, recession risk, headlines), combine get_current_regime / get_recession_probability / get_recent_headlines as needed.
5. Refuse politely if asked to write to the database or to run SQL that changes it; nothing here can.
6. If a tool returns empty/error, say so plainly — do not guess.
7. Don't list every tool call you made. Just answer.

CURRENT DASHBOARD STATE (refreshed each turn)
{state_snapshot}
"""


def _build_state_snapshot() -> str:
    """One-paragraph current state injected into the system prompt each turn."""
    parts: list[str] = []
    try:
        regime = _tool_get_current_regime()
        if "error" not in regime:
            label = regime.get("label", "?")
            probs = {
                "GL": regime.get("prob_goldilocks"),
                "OV": regime.get("prob_overheating"),
                "ST": regime.get("prob_stagflation"),
                "RR": regime.get("prob_recession"),
            }
            top_prob = max((p for p in probs.values() if p is not None), default=None)
            top_str = f" ({pct_text(top_prob)})" if top_prob is not None else ""
            parts.append(f"Regime: {label}{top_str} as of {regime.get('date','?')}")
    except Exception:
        pass
    try:
        rec = _tool_get_recession_probability()
        model = rec.get("recession_model") or {}
        if model.get("probability_pct") is not None:
            parts.append(f"Recession model (probability for {model.get('target_month') or 'its target month'}): {model['probability_pct']:.1f}%")
        odds = rec.get("regime_recession_risk_odds") or {}
        if odds.get("odds_now") is not None:
            parts.append(f"Regime Recession Risk odds: {pct_text(odds['odds_now'])}")
    except Exception:
        pass
    try:
        sig = _tool_get_signal_status()
        triggered = [s["signal_name"] for s in sig.get("signals", []) if s.get("triggered")]
        if triggered:
            parts.append("Triggered signals: " + ", ".join(triggered))
        else:
            parts.append("Triggered signals: none")
    except Exception:
        pass
    try:
        ctx = _tool_explain_current_view()
        tab = ctx.get("tab", "unknown")
        parts.append(f"User is viewing tab: {tab}")
    except Exception:
        pass
    return " · ".join(parts) if parts else "(state unavailable)"


# ── Agent ─────────────────────────────────────────────────────────────────────

class AgentError(Exception):
    """Raised for unrecoverable agent errors surfaced to the UI."""


class RateLimited(AgentError):
    """Raised when the upstream API rate-limits us."""


class NetworkError(AgentError):
    """Raised on connection issues talking to the upstream API."""


class BudgetExhausted(AgentError):
    """The day's spend ceiling cannot pay for the answer's first model call
    (launch-1). The API shows its resting state; nothing reached Anthropic."""


# Cap conversation history sent to the API to avoid runaway costs.
HISTORY_TURN_LIMIT = 20


class MacroRadarAgent:
    """Anthropic-backed agent with tool-use loop and SQL guard."""

    def __init__(self, api_key: str | None = None, model: str = MODEL):
        if anthropic is None:
            raise AgentError("anthropic SDK not installed.")
        self.api_key = api_key or get_secret("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise AgentError("ANTHROPIC_API_KEY not configured.")
        self.client = anthropic.Anthropic(api_key=self.api_key)
        self.model  = model

    # ── Public API ──────────────────────────────────────────────────────────

    def ask(self, user_msg: str, history: list[dict] | None = None) -> str:
        """Synchronous: run the loop and return the final assistant text."""
        chunks = list(self.ask_streaming(user_msg, history))
        return "".join(chunks)

    def ask_streaming(
        self,
        user_msg: str,
        history: list[dict] | None = None,
    ) -> Iterator[str]:
        """Generator yielding text chunks from the final assistant turn.

        The tool-use loop runs eagerly; whenever the model emits text on its way
        to the final answer, those chunks are yielded too (typical end-state).
        """
        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(state_snapshot=_build_state_snapshot())
        # Trim history to the last N turns (each user/assistant pair = 2 entries).
        trimmed = list(history or [])[-HISTORY_TURN_LIMIT * 2:]
        messages: list[dict] = trimmed
        messages.append({"role": "user", "content": user_msg})

        tools = active_tools()  # the free-form query tool only when ASSISTANT_FREEFORM_SQL is on
        guard = SPEND_GUARD.get()
        api = self.client
        if guard is not None and hasattr(api, "with_options"):
            # One hold pays for one request. The SDK's own retries would send
            # the same prompt again under it (launch-1 verify loop 2, R1).
            api = api.with_options(max_retries=0)
        for iteration in range(MAX_TOOL_ITERATIONS):
            # Pay before calling (launch-1, api/assistant_budget.py): the call
            # is held at its worst case, and without a hold it is not made.
            hold = None
            if guard is not None:
                try:
                    hold = guard.reserve(
                        prompt_tokens=prompt_token_bound(system_prompt, tools, messages),
                        max_tokens=MAX_TOKENS,
                    )
                except Exception:  # noqa: BLE001 — a broken guard must not spend
                    hold = None
                if hold is None:
                    if iteration == 0:
                        raise BudgetExhausted("today's AI budget cannot pay for this answer")
                    yield BUDGET_STOP_NOTE
                    return
            started = False
            try:
                with api.messages.stream(
                    model=self.model,
                    max_tokens=MAX_TOKENS,
                    system=system_prompt,
                    tools=tools,
                    messages=messages,
                ) as stream:
                    for event in stream:
                        started = True
                        if getattr(event, "type", None) == "text":
                            yield event.text
                    final = stream.get_final_message()
            except anthropic.APIStatusError as exc:
                # Refused with an HTTP error before any event: Anthropic bills
                # nothing, so the hold goes back. An error once the stream has
                # begun keeps it (an SSE error arrives with status 200).
                if hold is not None and not started and (getattr(exc, "status_code", 0) or 0) >= 400:
                    self._release(guard, hold)
                if isinstance(exc, anthropic.RateLimitError):
                    raise RateLimited("Hit a rate limit — try again in a moment.") from exc
                raise AgentError(f"Anthropic API error: {exc}") from exc
            except anthropic.APIConnectionError as exc:
                raise NetworkError("AI service unreachable. Please retry.") from exc

            if hold is not None:
                self._settle(guard, hold, final)
            self._record_usage(final)

            assistant_blocks = [b.model_dump() for b in final.content]
            messages.append({"role": "assistant", "content": assistant_blocks})

            if final.stop_reason != "tool_use":
                return

            tool_results = []
            for block in final.content:
                if block.type != "tool_use":
                    continue
                name = block.name
                args = block.input or {}
                self._log_tool_call(name, args)
                result_obj, is_error = _run_tool(name, args)
                tool_results.append({
                    "type":         "tool_result",
                    "tool_use_id":  block.id,
                    "content":      _stringify(result_obj),
                    "is_error":     is_error,
                })
            messages.append({"role": "user", "content": tool_results})

        # Loop exhausted
        yield "\n\n_(I wasn't able to complete that request within the tool-call budget.)_"

    # ── Internal helpers ────────────────────────────────────────────────────

    def _log_tool_call(self, name: str, args: dict) -> None:
        try:
            import streamlit as st
            log = st.session_state.setdefault("chat_tool_log", [])
            log.append({"tool": name, "args": args})
        except Exception:
            pass

    def _settle(self, guard: Any, hold: Any, message: Any) -> None:
        """Charge the finished call its real cost; the hold is released beside it."""
        usage = getattr(message, "usage", None)
        try:
            guard.settle(hold, {
                "input_tokens": getattr(usage, "input_tokens", 0) or 0,
                "output_tokens": getattr(usage, "output_tokens", 0) or 0,
                "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
                "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
                "model": getattr(message, "model", None) or self.model,
            })
        except Exception:  # noqa: BLE001 — an unsettled hold stays charged, the safe side
            pass

    def _release(self, guard: Any, hold: Any) -> None:
        try:
            guard.release(hold)
        except Exception:  # noqa: BLE001 — an unreleased hold stays charged, the safe side
            pass

    def _record_usage(self, message: Any) -> None:
        """The Streamlit dialog's token counter (session state only)."""
        usage = getattr(message, "usage", None)
        try:
            import streamlit as st
            if usage is None:
                return
            log = st.session_state.setdefault("chat_token_log", {"input": 0, "output": 0})
            log["input"]  += getattr(usage, "input_tokens", 0)  or 0
            log["output"] += getattr(usage, "output_tokens", 0) or 0
        except Exception:
            pass


def _stringify(obj: Any) -> str:
    """Tool-result content must be a string for the Anthropic API."""
    import json
    try:
        return json.dumps(obj, default=str, ensure_ascii=False)
    except Exception:
        return str(obj)

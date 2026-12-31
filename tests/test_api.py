"""tests/test_api.py — smoke + contract tests for the read-only Macro Radar API.

Runs against the real local SQLite DB in read-only mode (no writes) via FastAPI's
TestClient. Skips gracefully if the DB file is absent (e.g. fresh checkout/CI).
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from api import db
from api.main import app

client = TestClient(app)

pytestmark = pytest.mark.skipif(
    not db.DB_PATH.exists(), reason="macro_radar.db not present"
)


def _ro_conn() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db_present"] is True


def test_regime_latest_matches_db():
    r = client.get("/regime/latest")
    assert r.status_code == 200
    body = r.json()
    for key in (
        "date", "label", "confidence", "growth_trend", "inflation_trend",
        "prob_goldilocks", "prob_overheating", "prob_stagflation", "prob_recession",
    ):
        assert key in body

    conn = _ro_conn()
    row = conn.execute(
        "SELECT date, label FROM regimes ORDER BY date DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert body["date"] == row[0]
    assert body["label"] == row[1]


def test_signals_latest_shape_and_date():
    r = client.get("/signals/latest")
    assert r.status_code == 200
    body = r.json()
    assert "date" in body and isinstance(body["signals"], list)

    conn = _ro_conn()
    max_date = conn.execute("SELECT MAX(date) FROM signals").fetchone()[0]
    conn.close()
    assert body["date"] == max_date
    if body["signals"]:
        s = body["signals"][0]
        assert set(s) == {"signal_name", "value", "triggered"}
        assert isinstance(s["triggered"], bool)


def test_series_catalog_and_latest_all():
    ids = client.get("/series").json()
    assert isinstance(ids, list) and ids

    points = client.get("/series/latest").json()
    assert len(points) == len(ids)
    assert {p["series_id"] for p in points} == set(ids)
    assert set(points[0]) == {"series_id", "date", "value"}


def test_series_one_and_unknown_404():
    ids = client.get("/series").json()
    one = client.get(f"/series/{ids[0]}/latest")
    assert one.status_code == 200
    assert one.json()["series_id"] == ids[0]

    missing = client.get("/series/NOPE_NOT_A_SERIES/latest")
    assert missing.status_code == 404


# ── /api (React-migration) endpoints ─────────────────────────────────────────

def test_api_regime_latest_matches_unprefixed():
    assert client.get("/api/regime/latest").json() == client.get("/regime/latest").json()


def test_api_regime_history_limit_and_order():
    rows = client.get("/api/regime/history", params={"limit": 10}).json()
    assert 0 < len(rows) <= 10
    dates = [r["date"] for r in rows]
    assert dates == sorted(dates)

    conn = _ro_conn()
    latest = conn.execute("SELECT MAX(date) FROM regimes").fetchone()[0]
    conn.close()
    assert dates[-1] == latest  # limit keeps the most recent rows


def test_api_signals_latest_carry_forward():
    """Every signal with any history reports — monthly signals carry their
    last print (with its true as-of date) instead of dropping out at the max
    common date."""
    body = client.get("/api/signals/latest").json()
    conn = _ro_conn()
    n_names = conn.execute(
        "SELECT COUNT(DISTINCT signal_name) FROM signals"
    ).fetchone()[0]
    max_date = conn.execute("SELECT MAX(date) FROM signals").fetchone()[0]
    conn.close()

    assert len(body["signals"]) == n_names, "a signal with history came back empty"
    assert body["date"] == max_date
    names = [s["signal_name"] for s in body["signals"]]
    assert len(names) == len(set(names))
    for s in body["signals"]:
        assert set(s) == {
            "signal_name", "date", "value", "triggered",
            "threshold", "direction", "distance_pct", "status",
        }
        assert s["date"] <= max_date  # carry-forward, never future


def test_api_signals_latest_server_side_fields():
    body = client.get("/api/signals/latest").json()
    for s in body["signals"]:
        if s["signal_name"] not in db.SIGNAL_DEFS:
            continue
        defs = db.SIGNAL_DEFS[s["signal_name"]]
        assert s["threshold"] == defs["threshold"]
        assert s["direction"] == defs["direction"]
        assert 0.0 <= s["distance_pct"] <= 100.0
        assert s["status"] in {"Clear", "Watch", "Triggered"}
        # The stored triggered flag owns "Triggered" — distance alone never does.
        assert (s["status"] == "Triggered") == s["triggered"]
        if not s["triggered"]:
            assert s["status"] == ("Watch" if s["distance_pct"] >= 50.0 else "Clear")
        # Spot-check the gauge formula on the plain above-threshold case.
        if s["direction"] == "above" and s["threshold"] and 0 < s["value"] < s["threshold"]:
            assert abs(s["distance_pct"] - s["value"] / s["threshold"] * 100.0) < 1e-9


_CONFIG_THRESHOLD_CONSTS = {
    "YIELD_CURVE_INVERSION_THRESHOLD": "yield_curve_inversion",
    "UNRATE_SPIKE_THRESHOLD": "unemployment_spike",
    "CPI_HOT_THRESHOLD": "cpi_hot",
    "CPI_COLD_THRESHOLD": "cpi_cold",
    "VIX_SPIKE_THRESHOLD": "vix_spike",
}


def test_signal_defs_match_src_config():
    """api/db.SIGNAL_DEFS is a declared mirror of src/config.py:36–41 (api/
    can't import src.config — FRED key requirement). AST-parse the source so
    threshold drift fails here instead of lying to every client."""
    import ast
    from pathlib import Path

    config_path = Path(__file__).resolve().parent.parent / "src" / "config.py"
    consts: dict[str, object] = {}
    for node in ast.walk(ast.parse(config_path.read_text())):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            try:
                consts[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
    for const_name, signal_name in _CONFIG_THRESHOLD_CONSTS.items():
        assert const_name in consts, f"src/config.py no longer defines {const_name}"
        assert consts[const_name] == db.SIGNAL_DEFS[signal_name]["threshold"], (
            f"{signal_name} threshold drifted from src/config.py::{const_name}"
        )


def test_api_priced_groups_and_units():
    rows = client.get("/api/priced").json()
    assert isinstance(rows, list)
    if rows:
        # fix/freshness 4: observation_month, the observation's own month ("YYYY-MM"), beside the run date.
        assert set(rows[0]) == {"group", "metric", "label", "unit", "date", "value", "mom_chg", "observation_month"}
        for r in rows:
            assert r["observation_month"] is None or (len(r["observation_month"]) == 7 and r["observation_month"] <= r["date"][:7])
        groups = {r["group"] for r in rows}
        assert groups <= {"Policy rate proxies", "Inflation breakevens", "Real yields (TIPS)"}


def test_api_surprises_ranked_by_abs_z():
    rows = client.get("/api/surprises", params={"top_n": 10}).json()
    assert len(rows) <= 10
    zs = [abs(r["z_score"]) for r in rows]
    assert zs == sorted(zs, reverse=True)
    for r in rows:
        assert set(r) == {"metric", "label", "date", "z_score", "raw_value", "interpretation", "cadence", "as_of"}
        assert r["interpretation"]  # the shared desk-note phrasing, never empty
        assert r["cadence"] in {"daily", "weekly", "monthly"}
    from api.db import _surprise_cadence
    assert [_surprise_cadence(m) for m in ("VIX_daily_chg_z", "VIX_weekly_chg_z", "CPI_yoy_z", "UNRATE_weekly_chg_z")] == [
        "daily", "weekly", "monthly", "monthly"]

    bad = client.get("/api/surprises", params={"top_n": 99})
    assert bad.status_code == 422


def test_z_interpretation_no_double_yoy():
    """The CPI level phrase carries '% YoY' as its unit — a label that already
    says YoY must not repeat it ("CPI YoY runs at 3.46% YoY", found live).
    One shared implementation serves the dashboard, memo, and API."""
    from src.utils.format import z_interpretation

    s = z_interpretation("CPI_yoy_z", "CPI YoY", 3.9, 3.46)
    assert s == "CPI runs at 3.46% YoY — a 3.9σ high reading vs its recent range"
    assert s.count("YoY") == 1


def test_api_alerts_shape_only():
    # alert_feed is nearly empty in the real DB — assert shape, not content.
    r = client.get("/api/alerts", params={"limit": 5})
    assert r.status_code == 200
    rows = r.json()
    assert isinstance(rows, list)
    if rows:
        assert {"date", "alert_type", "name", "level", "message"} <= set(rows[0])


def test_api_news_window_no_lexicographic_leak():
    """published_at mixes ISO-'T'/offset and space formats; 'T' > ' ' let
    same-day rows older than the window leak through (a 30h-old row inside a
    24H filter, found live). After normalization every returned row must be
    genuinely inside the window."""
    from datetime import datetime, timedelta, timezone

    hours = 24
    rows = client.get("/api/news", params={"hours": hours, "limit": 500}).json()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    for r in rows:
        stamp = r["published_at"][:19].replace("T", " ")
        parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        assert parsed >= cutoff - timedelta(minutes=2), (
            f"{r['published_at']} leaked past the {hours}h window"
        )


def test_api_news_ordering_and_limit():
    rows = client.get("/api/news", params={"hours": 720, "limit": 20}).json()
    assert len(rows) <= 20
    sigs = [r["overall_significance"] for r in rows]
    assert sigs == sorted(sigs, reverse=True)
    if rows:
        assert rows[0]["headline"]

    bad = client.get("/api/news", params={"hours": "soon"})
    assert bad.status_code == 422


def test_api_market_daily_returns_and_unknown_symbol():
    rows = client.get("/api/market/daily", params={"symbols": "SPY", "days": 60}).json()
    assert rows, "SPY daily bars expected"
    assert all(r["symbol"] == "SPY" for r in rows)
    assert rows[0]["ret_1d"] is None  # no prior row inside the window
    if len(rows) > 1:
        expected = (rows[1]["close"] / rows[0]["close"] - 1.0) * 100.0
        assert abs(rows[1]["ret_1d"] - expected) < 1e-9

    assert client.get("/api/market/daily", params={"symbols": "ZZZZ"}).json() == []


def test_api_market_intraday_shape():
    rows = client.get("/api/market/intraday", params={"symbols": "SPY,QQQ"}).json()
    if rows:
        assert set(rows[0]) == {"symbol", "ts", "close", "volume"}
        ts = [r["ts"] for r in rows if r["symbol"] == rows[0]["symbol"]]
        assert ts == sorted(ts)


def test_api_market_intraday_iso_since_same_day():
    """An ISO 'T…Z' since on the SAME day as stored rows must not drop them —
    stored ts uses a space separator, and ' ' < 'T' lexicographically ate every
    same-day row before the normalization fix (empty intraday chart, live)."""
    conn = _ro_conn()
    max_ts = conn.execute("SELECT MAX(ts) FROM market_intraday").fetchone()[0]
    conn.close()
    if not max_ts:
        pytest.skip("market_intraday empty")
    day = max_ts[:10]
    iso = client.get(
        "/api/market/intraday",
        params={"symbols": "SPY,QQQ", "since": f"{day}T00:00:00Z"},
    ).json()
    plain = client.get(
        "/api/market/intraday",
        params={"symbols": "SPY,QQQ", "since": f"{day} 00:00:00"},
    ).json()
    assert iso, "same-day ISO since returned no rows"
    assert iso == plain


def test_api_calendar_window():
    rows = client.get("/api/calendar", params={"days": 365}).json()
    assert isinstance(rows, list)
    if rows:
        assert {"event_name", "event_datetime", "importance"} <= set(rows[0])
        dts = [r["event_datetime"] for r in rows]
        assert dts == sorted(dts)


def test_api_backtests_pivoted():
    rows = client.get("/api/backtests").json()
    conn = _ro_conn()
    n_groups = conn.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT test_name, cohort, horizon FROM backtest_results)"
    ).fetchone()[0]
    conn.close()
    assert len(rows) == n_groups
    if rows:
        assert {"avg_return", "median_return", "hit_rate", "n"} <= set(rows[0])


def test_api_credit_oas_units():
    body = client.get("/api/credit/oas").json()
    assert body["series"], "credit series expected"
    by_label = {s["label"]: s for s in body["series"]}
    assert "IG" in by_label and "HY" in by_label
    ig = by_label["IG"]
    assert abs(ig["value_bps"] - ig["value_pct"] * 100.0) < 1e-9
    assert ig["history"] and set(ig["history"][0]) == {"date", "value"}


def _dgs30_eligible_in_file() -> str | None:
    """The newest DGS30 observation the Desk's rules allow, read straight from the file with its own SQL (Codex R-30):
    a committed run's row, not after that run's day or today, a finite number, inside the route's 90-day window, and
    not behind the series' watermark. None when there is none."""
    import math
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/New_York")).date()
    with closing(sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_series'").fetchone():
            return None
        mark = c.execute("SELECT last_obs FROM source_watermarks WHERE source IN ('fred:DGS30', 'desk:DGS30') AND last_obs IS NOT NULL "
                         "ORDER BY source = 'fred:DGS30' DESC LIMIT 1").fetchone()
        if not mark:
            return None
        cols = {r[1] for r in c.execute("PRAGMA table_info(desk_series)")}
        runs = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_series_runs'").fetchone()
        if runs and "run_id" in cols:
            rows = c.execute("SELECT d.date, d.value FROM desk_series d JOIN desk_series_runs r ON r.run_id = d.run_id AND r.status = 'committed' "
                             "WHERE d.series_id = 'DGS30' AND d.date <= ? AND d.date <= r.as_of ORDER BY d.date DESC", (today.isoformat(),)).fetchall()
        else:
            rows = c.execute("SELECT date, value FROM desk_series WHERE series_id = 'DGS30' AND date <= ? ORDER BY date DESC", (today.isoformat(),)).fetchall()
    newest = next((d for d, v in rows if isinstance(v, (int, float)) and math.isfinite(v)), None)
    if newest is None or newest < mark[0] or newest < (today - timedelta(days=90)).isoformat():
        return None
    return newest


def test_api_credit_oas_serves_the_30y_as_its_own_field():
    """fix/freshness 8: the 30Y Treasury rides beside series[], never in it (no Credit chart draws it), with a
    true week and its own state in the freshness block (the Desk's DGS30 rule)."""
    body = client.get("/api/credit/oas").json()
    assert "DGS30" not in {s["series_id"] for s in body["series"]}
    u = body["ust30y"]
    # Codex R-30: whether this file holds an eligible DGS30 is read from the file itself, never from the route.
    eligible = _dgs30_eligible_in_file()
    if not eligible:
        assert u is None, "no eligible DGS30 in the file, yet the route served one"
        return
    assert u is not None, "the file holds an eligible DGS30, but the route served ust30y null"
    assert (u["series_id"], u["label"], u["history_basis"]) == ("DGS30", "UST30Y", "daily")
    assert u["date"] == eligible
    assert abs(u["value_bps"] - u["value_pct"] * 100.0) < 1e-9
    if u["change_basis"] == "1w":
        from datetime import date as _date

        assert 7 <= (_date.fromisoformat(u["date"]) - _date.fromisoformat(u["change_from"])).days <= 10
    state = (body.get("freshness") or {}).get("DGS30")
    assert state is not None and state["id"] == "DGS30" and state["as_of"] == u["date"]


def test_api_recession_probability():
    # First call trains the logistic model in-process — slow but bounded.
    r = client.get("/api/recession/probability")
    assert r.status_code == 200
    body = r.json()
    assert body["probability_source"] == "recession_model"
    assert 0.0 <= body["recession_prob"] <= 100.0
    assert body["recession_label"] in {"Low Risk", "Elevated", "High Risk"}
    assert body["recession_prob_series"]
    # Plan v2 (2026-12-02): the served model names its own inputs; current_inputs carries exactly those.
    model = body["model"]
    keys = [f["key"] for f in model["features"]]
    assert model["id"] in {"curve_ebp", "curve_baa"} and keys[0] == "curve_3m"
    assert keys == (["curve_3m", "ebp"] if model["id"] == "curve_ebp" else ["curve_3m", "baa_10y"])
    assert model["fallback"] == (model["id"] == "curve_baa") and (model["fallback_reason"] is None) == (not model["fallback"])
    assert set(body["current_inputs"]) == set(keys)
    assert [f["lag_months"] for f in model["features"]] == [12, 3] and model["weighting"] == "none"
    assert body["band_edges"] == [10.0, 40.0]
    assert body["benchmark"]["target_month"] == body["probability_month"]
    assert 0.0 <= body["benchmark"]["probability"] <= 100.0


def test_api_freshness():
    body = client.get("/api/freshness").json()
    # The six stored maxima are the stable contract; the source-aware report
    # (2026-09-06: overall verdict, session, per-feed SLA rows, regime
    # blockers, snapshot provenance, relay) is additive.
    assert {
        "regimes_date", "signals_date", "market_daily_date",
        "market_intraday_ts", "news_published_at", "raw_series_date",
    } <= set(body)
    assert {"overall", "session", "sla", "regime", "bootstrap"} <= set(body)
    conn = _ro_conn()
    assert body["market_daily_date"] == conn.execute(
        "SELECT MAX(date) FROM market_daily"
    ).fetchone()[0]
    conn.close()


# ── Regime Lab endpoints (night-2) ───────────────────────────────────────────

def test_api_regime_intelligence():
    body = client.get("/api/regime/intelligence").json()
    assert body["conviction"] in {"High", "Medium", "Low"}
    assert body["primary_signal"] in {"Risk-On", "Risk-Off", "Mixed"}
    assert body["narrative"]
    probs = body["regime_probs"]
    assert set(probs) == {"goldilocks", "overheating", "stagflation", "recession_risk"}
    assert abs(sum(probs.values()) - 1.0) < 0.02  # stored softmax, 0–1
    # One truth: the label must match the regimes table's latest row.
    assert body["current_regime"] == client.get("/api/regime/latest").json()["label"]


def test_api_regime_playbooks_static_reference():
    body = client.get("/api/regime/playbooks").json()
    assert set(body) == {"Goldilocks", "Overheating", "Stagflation", "Recession Risk"}
    for regime, pb in body.items():
        assert pb["regime"] == regime
        assert {"overweight", "underweight"} <= set(pb["sector_tilts"])
        assert pb["asset_performance"], "playbook asset performance missing"
        for perf in pb["asset_performance"].values():
            assert set(perf) == {"avg_return", "hit_rate"}
        assert pb["key_risks"] and pb["opportunities"]


def test_api_regime_duration():
    body = client.get("/api/regime/duration").json()
    assert body["status"] in {"Early", "Mid-Cycle", "Extended", "Long in Tooth"}
    assert body["months_in_regime"] > 0
    assert 0 <= body["percentile_duration"] <= 100
    ri = body["risk_indicators"]
    assert set(ri) == {"momentum", "valuation", "sentiment"}
    assert all(0 <= v <= 100 for v in ri.values())
    assert body["current_regime"] == client.get("/api/regime/latest").json()["label"]


def test_api_regime_transitions():
    body = client.get("/api/regime/transitions").json()
    assert 0 <= body["stay_probability_3m"] <= 100
    for horizon in ("transitions_3m", "transitions_6m"):
        items = body[horizon]
        assert items, f"{horizon} empty"
        for t in items:
            assert t["to"] != body["current_regime"]  # self-transition excluded
            assert 0 <= t["probability"] <= 100
    assert body["narrative_3m"] and body["narrative_6m"]


def test_api_regime_analogues():
    rows = client.get("/api/regime/analogues").json()
    assert 0 < len(rows) <= 4
    scores = [r["similarity_score"] for r in rows]
    assert scores == sorted(scores, reverse=True)
    for r in rows:
        assert 0 <= r["similarity_score"] <= 100
        assert r["period"] and r["what_happened"] and r["lessons_for_today"]


def test_api_regime_scenarios_and_run():
    defs = client.get("/api/regime/scenarios").json()
    assert {d["key"] for d in defs} == {
        "covid_replay", "rate_shock", "soft_landing", "stagflation_scare", "credit_crisis",
    }

    run = client.post("/api/regime/scenario", json={"scenario_key": "rate_shock"})
    assert run.status_code == 200
    body = run.json()
    stressed = body["stressed_regime_probs"]
    assert abs(sum(stressed.values()) - 100.0) < 1.5  # renormalized percentages
    assert body["most_likely_regime"]
    # Custom shocks pass through the same math.
    custom = client.post(
        "/api/regime/scenario",
        json={"custom_shocks": {"hy_spread_delta_bps": 300, "vix_delta": 20,
                                "yield_10y_delta_bps": 0, "spx_delta_pct": -20}},
    )
    assert custom.status_code == 200
    assert (
        custom.json()["stressed_regime_probs"]["recession_risk"]
        >= body["current_regime_probs"]["recession_risk"]
    )

    assert client.post("/api/regime/scenario", json={}).status_code == 422
    assert (
        client.post("/api/regime/scenario", json={"scenario_key": "alien_invasion"}).status_code
        == 422
    )
    out_of_bounds = client.post(
        "/api/regime/scenario", json={"custom_shocks": {"hy_spread_delta_bps": 9999}}
    )
    assert out_of_bounds.status_code == 422


# ── Credit metrics (night-2) ─────────────────────────────────────────────────

def test_api_credit_metrics_one_truth_with_oas():
    body = client.get("/api/credit/metrics").json()
    assert body["credit_label"] in {"Normal", "Tight", "Stressed", "Crisis"}
    assert 0 <= body["hy_pct_rank"] <= 100 and 0 <= body["ig_pct_rank"] <= 100
    # Same underlying FRED rows as /api/credit/oas — the two endpoints must
    # report the same latest HY level (one number, one truth).
    oas = client.get("/api/credit/oas").json()
    hy = next(s for s in oas["series"] if s["label"] == "HY")
    assert abs(body["hy_oas"] - hy["value_bps"]) < 1e-6
    # Transition matrix rows are probability distributions.
    for row in body["transition_3m"].values():
        total = sum(row.values())
        assert total == 0.0 or abs(total - 1.0) < 0.01
    assert len(body["hy_sparkline"]) <= 6
    assert body["hy_series"] and set(body["hy_series"][0]) == {"date", "value"}


# ── Recession sensitivity (night-2) ──────────────────────────────────────────

def test_api_recession_scenario_reproduces_baseline():
    """Plan v2: POSTing the served model's own inputs for the scored month
    reproduces the headline (they are exactly what it scored); a body that
    does not name exactly the served features is refused (422); the older
    five-field body is refused too (422, the owner retired it 2026-12-07)."""
    metrics = client.get("/api/recession/probability").json()
    feats = metrics["model"]["features"]
    if any(f["value"] is None for f in feats):
        pytest.skip("model inputs incomplete in this snapshot")
    inputs = {f["key"]: f["value"] for f in feats}
    r = client.post("/api/recession/scenario", json={"inputs": inputs})
    assert r.status_code == 200
    body = r.json()
    assert body["label"] in {"Low Risk", "Elevated", "High Risk"}
    assert abs(body["probability"] - metrics["recession_prob"]) <= 0.05 + 1e-9  # rounded to one place
    assert body["delta_pp"] is not None and abs(body["delta_pp"]) <= 0.1 and "ignored_fields" not in body
    # outside review (2026-12-04): the answer names the fit that scored it, the headline's own
    assert body["fit_id"] and body["fit_id"] == metrics["model"]["fit_id"]
    # moving the curve changes the answer
    steep = client.post("/api/recession/scenario", json={"inputs": {**inputs, "curve_3m": inputs["curve_3m"] + 2.0}}).json()
    assert steep["probability"] != body["probability"]

    first = feats[0]["key"]
    assert client.post("/api/recession/scenario", json={"inputs": {first: 0.0}}).status_code == 422  # missing one
    assert client.post("/api/recession/scenario", json={"inputs": {**inputs, "hy_oas": 3.0}}).status_code == 422  # unknown
    assert client.post("/api/recession/scenario", json={"inputs": {**inputs, first: 1e6}}).status_code == 422  # typo guard

    # the retired body is refused even beside a valid `inputs` (the refusals alone: the next test)
    legacy = {"yield_curve_bps": 50, "unemployment": 4.3, "hy_oas_bps": 300, "indpro_yoy": 1.0, "lei": 0.2}
    assert client.post("/api/recession/scenario", json={**legacy, "inputs": inputs}).status_code == 422


def test_api_recession_scenario_refuses_the_retired_body_whatever_the_model():
    """The owner retired the five-field body (2026-12-07). Post-merge review: these refusals ran only after a
    served headline, so on a store with no model they never ran; they need none. And a number past the float
    range (1e999 parses to infinity) once made the refusal answer 500, because the 422 echoed the body back:
    the scenario route's errors carry type, location and message, never the input."""
    legacy = {"yield_curve_bps": 50, "unemployment": 4.3, "hy_oas_bps": 300, "indpro_yoy": 1.0, "lei": 0.2}
    old = client.post("/api/recession/scenario", json=legacy)
    assert old.status_code == 422
    assert "the recession model changed" in str(old.json()["detail"])
    assert client.post("/api/recession/scenario", json={**legacy, "inputs": {"curve_3m": 0.5}}).status_code == 422
    assert client.post("/api/recession/scenario", json={"unemployment": 4.3}).status_code == 422
    assert client.post("/api/recession/scenario", json={}).status_code == 422

    headers = {"content-type": "application/json"}
    for raw in (
        '{"yield_curve_bps": 50, "unemployment": 4.3, "hy_oas_bps": 300, "indpro_yoy": 1.0, "lei": 0.2, "extra": 1e999}',
        '{"yield_curve_bps": 1e999}',
        '{"inputs": {"curve_3m": 1e999}}',
        '{"inputs": 1e999}',
    ):
        r = client.post("/api/recession/scenario", content=raw, headers=headers)
        assert r.status_code == 422, (raw, r.status_code, r.text[:200])
        detail = r.json()["detail"]
        assert detail and all(set(e) == {"type", "loc", "msg"} for e in detail), detail
    assert "the recession model changed" in str(client.post(
        "/api/recession/scenario", content='{"yield_curve_bps": 1e999}', headers=headers).json()["detail"])
    # an ordinary refusal elsewhere keeps FastAPI's own body; one whose input cannot be written answers 422, not 500
    lbo = client.post("/api/lbo/run", json={"interest_rate": 99.0})
    assert lbo.status_code == 422 and any("input" in e for e in lbo.json()["detail"])
    assert client.post("/api/lbo/run", content='{"interest_rate": 1e999}', headers=headers).status_code == 422


# ── LBO endpoints (night-2) ──────────────────────────────────────────────────

def test_api_lbo_defaults_and_run():
    d = client.get("/api/lbo/defaults").json()
    # B3 (2026-09-18): the fallback flag, component dates and the freshness block join the exact key set.
    assert set(d) == {"fedfunds", "hy_oas_pct", "lbo_all_in_rate", "data_as_of", "status", "is_fallback", "fedfunds_as_of", "hy_oas_as_of", "freshness"}
    assert abs(d["lbo_all_in_rate"] - (d["fedfunds"] + d["hy_oas_pct"])) < 0.02

    req = {
        "ebitda": 100.0, "ebitda_growth_rate": 5.0, "entry_multiple": 8.0,
        "exit_multiple": 9.0, "hold_period": 5, "leverage_ratio": 4.5,
        "interest_rate": d["lbo_all_in_rate"], "amortization_rate": 5.0,
        "mgmt_fee_pct": 1.5,
    }
    r = client.post("/api/lbo/run", json=req)
    assert r.status_code == 200
    body = r.json()
    res = body["result"]
    assert res["viable"] is True
    assert len(res["schedule"]) == 5
    # Single entry/exit cashflow pair ⇒ IRR must equal MOIC^(1/hold) − 1.
    implied = ((res["moic"]) ** (1 / 5) - 1) * 100
    assert abs(res["irr"] - implied) < 0.1

    sens = body["sensitivity"]
    assert sens["entry_multiples"] == [7.0, 7.5, 8.0, 8.5, 9.0]
    assert sens["exit_multiples"] == [8.0, 8.5, 9.0, 9.5, 10.0]
    center = sens["irr_grid"][2][2]
    assert abs(center - res["irr"]) < 1e-9

    # Debt beyond entry EV → honest non-viable result, not a 500.
    broke = client.post("/api/lbo/run", json={**req, "entry_multiple": 3.0, "leverage_ratio": 8.0})
    assert broke.status_code == 200
    assert broke.json()["result"]["viable"] is False
    assert broke.json()["result"]["error_msg"]

    assert client.post("/api/lbo/run", json={**req, "hold_period": 40}).status_code == 422


def test_api_lbo_fee_direction():
    """Transaction fees are a USE of funds: raising them must RAISE the
    sponsor's equity check and LOWER IRR and MOIC. The source model
    originally subtracted fees from the check, so the fee slider flattered
    returns as fees rose (night-2 critique P0, fixed 2026-08-07)."""
    base = {
        "ebitda": 100.0, "ebitda_growth_rate": 5.0, "entry_multiple": 8.0,
        "exit_multiple": 9.0, "hold_period": 5, "leverage_ratio": 4.5,
        "interest_rate": 8.0, "amortization_rate": 5.0, "mgmt_fee_pct": 0.0,
    }
    free = client.post("/api/lbo/run", json=base).json()["result"]
    fee5 = client.post("/api/lbo/run", json={**base, "mgmt_fee_pct": 5.0}).json()["result"]

    assert fee5["entry_equity"] > free["entry_equity"], "fees must grow the equity check"
    assert fee5["irr"] < free["irr"], "fees must cost IRR"
    assert fee5["moic"] < free["moic"], "fees must cost MOIC"
    # Sources = uses: equity check is entry EV + fees − debt, exactly.
    assert abs(fee5["entry_equity"] - (fee5["entry_ev"] * 1.05 - fee5["entry_debt"])) < 0.02
    assert abs(free["entry_equity"] - (free["entry_ev"] - free["entry_debt"])) < 0.02


CREDIT_METRICS_KEYS = {
    "b_1w_change", "b_oas", "b_sparkline", "bb_1w_change", "bb_oas", "bb_sparkline",
    "ccc_1w_change", "ccc_oas", "ccc_sparkline", "ccc_pct_of_distress_line", "ccc_bps_vs_distress_line",
    "credit_label", "credit_label_color", "data_as_of", "hy_1w_change", "hy_ig_ratio", "hy_oas",
    "hy_pct_rank", "hy_series", "hy_sparkline", "ig_1w_change", "ig_oas", "ig_pct_rank", "ig_series",
    "ig_sparkline", "lbo_all_in_cost", "tight_count", "transition_3m", "transition_6m",
    "freshness",  # B3 (2026-09-18): per-series state block
    "transition_obs_3m", "transition_obs_6m",  # B7 (2026-09-18): observations behind each transition row
}


def test_api_credit_distress_line_is_not_a_share():
    """B2 (2026-09-18): CCC OAS measured against the 1,000 bps distress line is
    served under names that say so, never framed as a share of a whole. The
    exact key set pins that the old share-like name is gone; nothing named as a
    share, percentile or probability leaves the API outside [0, 100]."""
    body = client.get("/api/credit/metrics").json()
    assert set(body) == CREDIT_METRICS_KEYS
    ccc = body["ccc_oas"]
    if ccc is not None:
        assert body["ccc_pct_of_distress_line"] == round(ccc / 1000 * 100, 1)
        assert body["ccc_bps_vs_distress_line"] == round(ccc - 1000, 1)
    for key, value in body.items():
        if isinstance(value, (int, float)) and any(t in key for t in ("share", "pct_rank", "prob", "percentile")):
            assert 0 <= value <= 100, (key, value)


def test_api_lbo_rate_reaches_irr():
    """B1 (2026-09-18): the financing rate moves the served IRR, down as the
    rate rises, and the response carries the cash-sweep schedule fields
    (response_model drops undeclared keys, so this also pins the model)."""
    base = {
        "ebitda": 100.0, "ebitda_growth_rate": 5.0, "entry_multiple": 8.0,
        "exit_multiple": 9.0, "hold_period": 5, "leverage_ratio": 4.5,
        "amortization_rate": 5.0, "mgmt_fee_pct": 1.5,
    }
    runs = [client.post("/api/lbo/run", json={**base, "interest_rate": r}).json()["result"] for r in (3.0, 8.6, 20.0)]
    irrs = [r["irr"] for r in runs]
    assert irrs[0] > irrs[1] > irrs[2], f"IRR must fall as the rate rises: {irrs}"
    res = runs[1]
    assert res["cash_for_debt_service_pct"] == 60.0
    assert isinstance(res["notes"], list) and res["exit_cash"] is not None
    row = res["schedule"][0]
    for key in ("cash_available", "interest_paid", "scheduled_amortization", "sweep", "principal_paid",
                "interest_shortfall", "amortization_shortfall", "cash_retained", "cash_balance"):
        assert key in row, key


# ── News & calendar fallbacks (night-2) ──────────────────────────────────────

def test_api_news_latest_fallback_ordering():
    rows = client.get("/api/news/latest", params={"limit": 10}).json()
    assert len(rows) <= 10
    stamps = [r["published_at"] for r in rows]
    assert stamps == sorted(stamps, reverse=True)
    if rows:
        assert rows[0]["headline"]


def test_api_calendar_recent_past_only():
    rows = client.get("/api/calendar/recent", params={"limit": 5}).json()
    assert len(rows) <= 5
    dts = [r["event_datetime"] for r in rows]
    assert dts == sorted(dts, reverse=True)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert all(dt < now for dt in dts)


# ── Allocation (fix/prelaunch-1: computed from stored histories) ─────────────

def test_api_allocation_smoke(monkeypatch, tmp_path):
    """The worker computes allocation from the price histories the full refresh
    stores; the server never downloads them, so there is no offline mode to
    skip (this test used to skip on 502/503 when Yahoo was unreachable). A
    database without the histories answers 503 not_stored in plain words; one
    with them answers 200 with the body below.

    Two legitimate 200 outcomes:
    - populated ``optimizations`` (with ``optimizations_skipped: null``), or
    - ``optimizations: null`` plus an ``optimizations_skipped`` reason dict when
      the current regime's cohort lacks the required history (honest degrade;
      the client renders an empty-state card for it)."""
    from tests.test_generations import _copy, _seed_asset_prices

    repo = db.DB_PATH
    bare = _copy(repo, tmp_path / "bare.db")
    c = sqlite3.connect(bare)
    c.execute("DROP TABLE IF EXISTS asset_prices")  # an older database, before the table existed
    c.commit()
    c.close()
    seeded = _copy(repo, tmp_path / "macro_radar.db")
    _seed_asset_prices(seeded)

    monkeypatch.setattr(db, "DB_PATH", bare)
    db.reset_connections_for_tests()
    none = client.get("/api/allocation")
    assert none.status_code == 503
    assert none.json()["kind"] == "not_stored" and "not stored" in none.json()["detail"]

    monkeypatch.setattr(db, "DB_PATH", seeded)
    db.reset_connections_for_tests()
    r = client.get("/api/allocation")
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body["current_regime"] in {"Goldilocks", "Overheating", "Stagflation", "Recession Risk"}
    assert body["n_months"] > 100
    opts = body["optimizations"]
    if opts is None:
        # Honest degrade: the reason dict must exist and actually explain the skip.
        skipped = body["optimizations_skipped"]
        assert isinstance(skipped, dict)
        assert skipped["regime"] == body["current_regime"]
        assert skipped["required_stats_months"] == 12
        assert skipped["required_cov_months"] == 24
        assert (skipped["stats_months"] < 12) or (skipped["cov_months"] < 24)
        assert isinstance(skipped["window"], str) and skipped["window"]
    else:
        assert body["optimizations_skipped"] is None
        assert {"mvo", "min_var", "risk_parity", "black_litterman", "hrp", "cvar", "herc"} <= set(opts)
        names = opts["asset_names"]
        for key in ("mvo", "min_var", "risk_parity"):
            w = opts[key]["weights"]
            assert len(w) == len(names)
            assert abs(sum(w) - 1.0) < 0.02
        # riskfolio-lib 7.3.0 is installed — CVaR/HERC compute for real
        # (equal-weight fallback only if the import fails).
        assert isinstance(opts["cvar"]["converged"], bool)


# ── Assistant endpoint (Phase-12 port) ───────────────────────────────────────

def test_assistant_guard_identity_no_local_copy():
    """The API dispatch path must use src.analytics.chat's guard — never a copy
    (Aug-17 audit Finding 9). api/chat.py holds no guard symbols of its own, and
    the tool table the agent dispatches through IS the guarded implementation."""
    import api.chat as api_chat
    import src.analytics.chat as chat

    for symbol in ("_FORBIDDEN_KEYWORDS", "is_safe_select", "_tool_query_database"):
        assert not hasattr(api_chat, symbol), f"api.chat must not carry {symbol}"
    assert chat._TOOL_IMPLS["query_database"] is chat._tool_query_database
    assert chat._tool_query_database.__module__ == "src.analytics.chat"


def test_assistant_tool_layer_rejects_hostile_sql():
    """Hostile SQL through the same tool table the endpoint's agent dispatches
    with must come back as a guard error dict — rejected before any DB touch
    (the error string is the guard's, not a sqlite one)."""
    import src.analytics.chat as chat

    query_tool = chat._TOOL_IMPLS["query_database"]
    for sql in (
        "SELECT 1; DROP TABLE regimes",
        "PRAGMA table_info(regimes)",
        "SELECT load_extension('x')",
        "SELECT randomblob(999999999)",
        "INSERT INTO regimes VALUES(1)",
    ):
        result = query_tool(sql)
        assert isinstance(result, dict) and "error" in result, sql
        assert result["error"].startswith("SQL guard:"), sql


def test_assistant_ask_invalid_body_422():
    r = client.post("/api/assistant/ask", json={"history": []})  # no message
    assert r.status_code == 422
    r = client.post("/api/assistant/ask", json={"message": "", "history": []})
    assert r.status_code == 422  # empty message would be a token spend for nothing
    r = client.post(
        "/api/assistant/ask",
        json={"message": "hi", "history": [{"role": "tool", "content": "x"}]},
    )
    assert r.status_code == 422  # role must be user|assistant


def test_assistant_ask_sse_frame_contract(monkeypatch):
    """Pin the SSE frame contract without spending tokens: a stub agent yields
    two chunks; the response must carry both delta frames then the done frame."""
    import api.chat as api_chat

    class _StubAgent:
        def ask_streaming(self, user_msg, history=None):
            yield "Hello "
            yield "world."

    monkeypatch.setattr(api_chat, "_agent", _StubAgent())
    r = client.post(
        "/api/assistant/ask",
        json={"message": "hi", "history": [], "tab_context": {"tab": "Dashboard"}},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    body = r.text
    assert 'data: {"delta": "Hello "}' in body
    assert 'data: {"delta": "world."}' in body
    assert body.rstrip().endswith("event: done\ndata: {}")
    assert "event: error" not in body


# ── Phase 8: SPA serving (deploy readiness) ──────────────────────────────────
# api/main.py mounts web/dist when it exists; API routes keep priority and the
# catch-all serves index.html only for client-side routes.

from pathlib import Path  # noqa: E402 — Phase 8 append block

_WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
_dist_absent = not _WEB_DIST.is_dir()


@pytest.mark.skipif(_dist_absent, reason="web/dist not built")
def test_spa_fallback_serves_index_for_client_routes():
    for path in ("/", "/app/markets", "/kit"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("text/html"), path
        assert '<div id="root">' in r.text, path


def test_unknown_api_path_is_json_404_not_html():
    """Unknown API-ish paths must stay JSON 404s (pre-mount behavior), never
    the SPA shell — with or without dist present."""
    for path in ("/api/nope", "/api/regime/nope", "/health/nope", "/series/x/y/z"):
        r = client.get(path)
        assert r.status_code == 404, path
        assert r.headers["content-type"].startswith("application/json"), path
        assert "detail" in r.json(), path


def test_health_still_json_after_spa_mount():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert set(r.json()) == {"status", "db_present"}


@pytest.mark.skipif(_dist_absent, reason="web/dist not built")
def test_static_asset_served_with_correct_content_type():
    css = next(iter((_WEB_DIST / "assets").glob("*.css")), None)
    assert css is not None, "built bundle has no CSS asset"
    r = client.get(f"/assets/{css.name}")
    assert r.status_code == 200
    assert "text/css" in r.headers["content-type"]

    js = next(iter((_WEB_DIST / "assets").glob("*.js")), None)
    assert js is not None, "built bundle has no JS asset"
    r = client.get(f"/assets/{js.name}")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


# ── launch-1: diagnostics fail closed on a public deploy ─────────────────────
# /api/providers/status and /api/stream/debug describe the relay, the plan and
# the gate counters. They stay open in development; on a deploy (CORS_ORIGINS
# set) they need OPS_ACCESS_KEY, and without one configured they answer 503
# rather than serving ops internals to the internet.

_OPS_PATHS = ("/api/providers/status", "/api/stream/debug")


def test_diagnostics_are_open_in_development(monkeypatch):
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("OPS_ACCESS_KEY", raising=False)
    for path in _OPS_PATHS:
        assert client.get(path).status_code == 200, path


def test_diagnostics_fail_closed_when_a_deploy_configures_no_key(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://radar.example.com")
    monkeypatch.delenv("OPS_ACCESS_KEY", raising=False)
    for path in _OPS_PATHS:
        r = client.get(path)
        assert r.status_code == 503, path
        assert "ops key" in r.json()["detail"].lower(), path


def test_diagnostics_need_the_key_when_one_is_configured(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://radar.example.com")
    monkeypatch.setenv("OPS_ACCESS_KEY", "launch-1-ops")
    for path in _OPS_PATHS:
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers={"X-Ops-Key": "wrong"}).status_code == 401, path
        assert client.get(path, headers={"X-Ops-Key": "launch-1-ops"}).status_code == 200, path


# ── launch-1: the served generation is visible to the browser ────────────────
# A tab open across a database swap used to keep pre-swap values until each
# query's stale time expired (credit and LBO for 30 minutes). The freshness
# payload now names the generation that answered, and the client drops its
# caches when that changes.


def test_freshness_names_the_generation_that_answered():
    # Production never serves traffic before the first pass: /health/ready is
    # 503 `warming` until it completes. Wait for it, as a host's probe does.
    from api import worker as worker_mod

    worker_mod.get_worker().ensure_started()
    assert worker_mod.get_worker().wait_published(1, timeout=120), "no generation was published"
    body = client.get("/api/freshness").json()
    gen = body.get("generation")
    assert gen and isinstance(gen["id"], int) and gen["id"] >= 1
    assert gen["built_at"].endswith("Z")
    assert gen["source"] == "macro_radar.db"  # a name, never a path
    assert "/" not in gen["source"]
    ready = client.get("/health/ready").json()
    assert gen["id"] == ready["worker"]["generation"]

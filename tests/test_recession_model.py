"""tests/test_recession_model.py — the revised recession model (plan v2,
approved by the owner 2026-12-02) and the Board's excess bond premium loader.

Hermetic: every database here is built by tests/desk_macro_store.py (invented
series, invented recession runs) or by hand, and the current date is frozen,
so nothing depends on the published database or the day the suite runs.

Covered:
- the 10y−3m spread's bill conversion and the NY Fed benchmark's formula;
- the primary model (spread at T−12, premium at T−3, unweighted, from 1973-04)
  and every served month it reports;
- each reason the all-FRED version serves in its place, and the cases where
  no model serves at all (no other source is substituted);
- the sensitivity scorer agreeing with the headline on the current inputs;
- src/fetch_ebp.py: every file check, the whole-history replacement and the
  failure path that keeps the stored history.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.analytics import recession as rec
from src import fetch_ebp
from tests import desk_macro_store as store


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def db(tmp_path: Path, monkeypatch) -> Path:
    """The hermetic store (model series through 2026-08, premium through
    2026-06), read by the model through a plain connection."""
    path = store.build(tmp_path / "model.db", regimes=True, desk=False, calendar=False, watermarks=False)

    def conn() -> sqlite3.Connection:
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(rec, "_get_conn", conn)
    return path


def freeze(monkeypatch, day: str) -> None:
    monkeypatch.setattr(rec, "_today", lambda: date.fromisoformat(day))


def edit(path: Path, sql: str, *args) -> None:
    c = sqlite3.connect(path)
    c.execute(sql, args)
    c.commit()
    c.close()


def phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


# ── The spread and the benchmark ─────────────────────────────────────────────

def test_bill_rate_is_converted_to_bond_equivalent_as_the_ny_fed_does():
    got = rec.bond_equivalent(pd.Series([5.00, 0.05, 1.50]))
    # 100·365·d/(360 − 91·d), rounded to two places
    assert got.tolist() == [round(100 * 365 * 0.05 / (360 - 91 * 0.05), 2),
                            round(100 * 365 * 0.0005 / (360 - 91 * 0.0005), 2),
                            round(100 * 365 * 0.015 / (360 - 91 * 0.015), 2)]
    assert got.iloc[0] == 5.13


def test_benchmark_is_the_ny_fed_probit_with_its_published_coefficients():
    assert rec.NYFED_INTERCEPT == -0.5333 and rec.NYFED_SLOPE == -0.6330
    assert rec.nyfed_probability(0.0) == pytest.approx(100 * phi(-0.5333))
    assert rec.nyfed_probability(-1.0) == pytest.approx(100 * phi(-0.5333 + 0.6330))
    s = rec.nyfed_probability(pd.Series([2.0, -0.5]))
    assert s.tolist() == pytest.approx([100 * phi(-0.5333 - 1.266), 100 * phi(-0.5333 + 0.3165)])


def test_band_edges_are_ten_and_forty():
    assert rec.BAND_EDGES == (10.0, 40.0)
    assert rec._classify_prob(9.99)[0] == "Low Risk"
    assert rec._classify_prob(10.0)[0] == "Elevated"
    assert rec._classify_prob(39.99)[0] == "Elevated"
    assert rec._classify_prob(40.0)[0] == "High Risk"


# ── The primary model ────────────────────────────────────────────────────────

def test_primary_model_reads_the_spread_a_year_back_and_the_premium_three_months_back(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    m = rec.get_recession_metrics()
    model = m["model"]
    assert model["id"] == "curve_ebp" and model["fallback"] is False and model["fallback_reason"] is None
    assert model["weighting"] == "none" and model["sample_start"] == "1973-04"
    assert [f["key"] for f in model["features"]] == ["curve_3m", "ebp"]
    assert [f["lag_months"] for f in model["features"]] == [12, 3]
    # Spread stored through 2026-08 (+12 = 2027-08), premium through 2026-06 (+3 = 2026-09): the premium binds.
    assert m["probability_month"] == "2026-09"
    assert m["current_input_months"] == {"curve_3m": "2025-09", "ebp": "2026-06"}
    assert m["inputs_through"] == "2026-06"
    assert m["recession_prob_series"].index[-1] == pd.Timestamp("2026-09-30")
    assert m["recession_prob_series"].index[0] == pd.Timestamp("1973-04-30")
    # The target is served only for stored months, and training ends at the newest one.
    assert m["usrec_series"].index[-1] == pd.Timestamp("2026-08-31")
    assert m["training_window"] == {"start": "1973-04", "end": "2026-08"}
    assert m["band_edges"] == [10.0, 40.0]
    assert m["recession_label"] == rec._classify_prob(m["recession_prob"])[0]

    # The served inputs are the stored values at their lags, the spread on the bond-equivalent bill.
    c = sqlite3.connect(db)
    val = lambda sid, d: c.execute("SELECT value FROM raw_series WHERE series_id=? AND date=?", (sid, d)).fetchone()[0]
    gs10, tb3, ebp = val("GS10", "2025-09-01"), val("TB3MS", "2025-09-01"), val("EBP", "2026-06-01")
    c.close()
    curve = gs10 - rec.bond_equivalent(pd.Series([tb3])).iloc[0]
    assert m["_current_inputs"]["curve_3m"] == pytest.approx(curve)
    assert m["_current_inputs"]["ebp"] == pytest.approx(ebp)

    # The benchmark is the NY Fed probit on the same spread, for the same month.
    assert m["benchmark"]["target_month"] == "2026-09"
    assert m["benchmark"]["probability"] == pytest.approx(100 * phi(-0.5333 - 0.6330 * curve))
    assert m["benchmark"]["series"].index.equals(m["recession_prob_series"].index)


def test_the_fit_is_unweighted_and_the_sensitivity_scorer_reproduces_the_headline(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    fitted = rec.train_recession_model()
    assert fitted is not None and fitted.clf.class_weight is None and fitted.clf.C == 1.0
    m = rec.get_recession_metrics()
    assert rec.score_inputs(fitted, m["_current_inputs"]) == pytest.approx(m["recession_prob"])
    # The base rate is the training sample's share of recession months.
    assert m["model"]["base_rate"] == pytest.approx(100 * m["training_recession_months"] / m["training_n"])


def test_heldout_record_scores_months_the_fit_did_not_see(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    fitted, sel = rec.fit_model(sqlite3.connect(db))
    oos = rec.heldout_scores(sel.training, fitted.features)
    assert oos.notna().all()                        # every training month gets an out-of-sample score
    in_sample = pd.Series(fitted.predict(sel.training), index=sel.training.index)
    assert not np.allclose(oos.to_numpy(), in_sample.to_numpy())
    h = rec.get_recession_metrics()["model"]["heldout"]
    assert 0.5 < h["auc"] <= 1.0 and 0.0 <= h["brier"] < 0.25 and "24 months" in h["method"]


def test_each_recession_is_scored_by_a_fit_without_its_own_window(monkeypatch):
    """Codex A-09: 1980's and 1981–82's 24-month windows overlap. The 1981–82
    fold used to overwrite 1980's scores with a fit that had trained on
    1978–79, inside 1980's window. Overlapping windows are now hidden together,
    and each score comes from a fit that saw none of its own recession's window
    (invented series, the real NBER months of those recessions)."""
    idx = pd.date_range("1973-04-01", "1999-12-01", freq="MS")
    y = pd.Series(0.0, index=idx)
    for a, b in (("1973-12", "1975-03"), ("1980-02", "1980-07"), ("1981-08", "1982-11"), ("1990-08", "1991-03")):
        y[(idx >= pd.Timestamp(a)) & (idx <= pd.Timestamp(b))] = 1.0
    rng = np.random.default_rng(3)
    training = pd.DataFrame({"x": rng.normal(size=len(idx)), "y": y}, index=idx)

    fits: list[pd.DatetimeIndex] = []

    class Tagged:                                   # predicts its own fit number for every row
        def __init__(self, n):
            self.n = n

        def transform(self, X):
            return X

        def predict_proba(self, X):
            return np.column_stack([np.zeros(len(X)), np.full(len(X), float(self.n))])

    def fit(rest, feats):
        fits.append(rest.index)
        return Tagged(len(fits) - 1), Tagged(len(fits) - 1)

    monkeypatch.setattr(rec, "_fit", fit)
    oos = rec.heldout_scores(training, ["x"])
    assert oos.notna().all()
    pad = pd.DateOffset(months=rec.HELDOUT_PAD_MONTHS)
    for a, b in rec._recession_runs(training["y"]):
        window = (idx >= a - pad) & (idx <= b + pad)
        for month in idx[(idx >= a) & (idx <= b)]:
            seen = fits[int(oos[month])]
            assert not seen.isin(idx[window]).any(), (month, a, b)
    assert rec._heldout_windows(training["y"])[1] == (pd.Timestamp("1978-02-01"), pd.Timestamp("1984-11-01"))
    assert "overlap" in rec.HELDOUT_METHOD


def test_a_recession_open_at_the_sample_end_is_hidden_whole(monkeypatch):
    """Codex A-10: a recession USREC still flags in the newest month has no end,
    and was left to the five-year blocks, so the 2020–24 block's fit trained on
    its 2025–26 months. It is now hidden whole, through the sample's end."""
    idx = pd.date_range("1973-04-01", "2026-11-01", freq="MS")
    y = pd.Series(0.0, index=idx)
    for a, b in (("1973-12", "1975-03"), ("1990-08", "1991-03"), ("2024-12", "2026-11")):
        y[(idx >= pd.Timestamp(a)) & (idx <= pd.Timestamp(b))] = 1.0
    training = pd.DataFrame({"x": np.random.default_rng(5).normal(size=len(idx)), "y": y}, index=idx)
    fits: list[pd.DatetimeIndex] = []

    class Tagged:
        def __init__(self, n):
            self.n = n

        def transform(self, X):
            return X

        def predict_proba(self, X):
            return np.column_stack([np.zeros(len(X)), np.full(len(X), float(self.n))])

    def fit(rest, feats):
        fits.append(rest.index)
        return Tagged(len(fits) - 1), Tagged(len(fits) - 1)

    monkeypatch.setattr(rec, "_fit", fit)
    oos = rec.heldout_scores(training, ["x"])
    assert oos.notna().all()
    open_run = idx[idx >= pd.Timestamp("2024-12-01")]
    window = idx[idx >= pd.Timestamp("2022-12-01")]
    for month in open_run:
        assert not fits[int(oos[month])].isin(window).any(), month
    assert rec._heldout_windows(training["y"])[-1] == (pd.Timestamp("2022-12-01"), pd.Timestamp("2028-11-01"))


def test_provenance_matches_the_served_series(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    m = rec.get_recession_metrics()
    p = rec.recession_provenance()
    assert p["probability_month"] == m["probability_month"]
    assert p["feature_months"] == m["current_input_months"]
    assert p["inputs_through"] == m["inputs_through"]
    assert p["model_id"] == "curve_ebp"
    assert p["scoring_index"] == [d.strftime("%Y-%m-%d") for d in m["recession_prob_series"].index]


# ── The fallback and no model ────────────────────────────────────────────────

def test_a_stale_premium_file_hands_over_to_the_all_fred_version(db, monkeypatch):
    # Premium stored through 2026-06; in January 2027 that is seven months behind.
    freeze(monkeypatch, "2027-01-10")
    m = rec.get_recession_metrics()
    model = m["model"]
    assert model["id"] == "curve_baa" and model["fallback"] is True
    assert "last covered Jun 2026" in model["fallback_reason"] and "all-FRED version" in model["fallback_reason"]
    assert [f["key"] for f in model["features"]] == ["curve_3m", "baa_10y"]
    # BAA and GS10 through 2026-08: +3 = 2026-11 binds the scored month.
    assert m["probability_month"] == "2026-11"
    assert m["current_input_months"] == {"curve_3m": "2025-11", "baa_10y": "2026-08"}


def test_three_months_behind_still_serves_the_premium(db, monkeypatch):
    freeze(monkeypatch, "2026-09-30")              # 2026-06 is three months before 2026-09
    assert rec.get_recession_metrics()["model"]["id"] == "curve_ebp"
    freeze(monkeypatch, "2026-10-01")              # four months
    assert rec.get_recession_metrics()["model"]["id"] == "curve_baa"


@pytest.mark.parametrize("sql,args,words", [
    ("DELETE FROM raw_series WHERE series_id = 'EBP'", (), "is not stored"),
    ("DELETE FROM raw_series WHERE series_id = 'EBP' AND date = ?", ("1990-05-01",), "missing 1 month"),
    ("DELETE FROM raw_series WHERE series_id = 'EBP' AND date < ?", ("1974-01-01",), "starts Jan 1974"),
    # Outside review (2026-12-04): a stored value that is not a number once raised before selection, and the
    # model served nothing at all; the all-FRED version now serves and names the month. Outside review
    # (2026-12-07): in the newest row it once vanished, and the premium model scored a month earlier.
    ("UPDATE raw_series SET value = 'n/a' WHERE series_id = 'EBP' AND date = ?", ("1990-05-01",),
     "not a number in May 1990"),
    ("UPDATE raw_series SET value = 'n/a' WHERE series_id = 'EBP' AND date = ?", ("2026-06-01",),
     "not a number in Jun 2026"),
    ("UPDATE raw_series SET value = '' WHERE series_id = 'EBP' AND date = ?", ("2026-06-01",),
     "not a number in Jun 2026"),
])
def test_each_premium_problem_serves_the_fallback_with_its_reason(db, monkeypatch, sql, args, words):
    freeze(monkeypatch, "2026-09-15")
    edit(db, sql, *args)
    model = rec.get_recession_metrics()["model"]
    assert model["id"] == "curve_baa"
    assert words in model["fallback_reason"]


def test_no_model_when_the_spread_cannot_be_built(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    edit(db, "DELETE FROM raw_series WHERE series_id = 'TB3MS'")
    m = rec.get_recession_metrics()
    assert m["recession_prob"] is None and m["model"] is None
    assert "FRED TB3MS" in m["model_unavailable_reason"] and "not stored" in m["model_unavailable_reason"]
    assert rec.train_recession_model() is None
    assert rec.recession_provenance() is None


def test_no_model_when_both_credit_inputs_fail(db, monkeypatch):
    freeze(monkeypatch, "2027-01-10")              # premium stale
    edit(db, "DELETE FROM raw_series WHERE series_id = 'BAA' AND date = ?", "2001-03-01")
    m = rec.get_recession_metrics()
    assert m["model"] is None
    assert "cannot serve either" in m["model_unavailable_reason"] and "FRED BAA" in m["model_unavailable_reason"]


# ── src/fetch_ebp.py ─────────────────────────────────────────────────────────

def ebp_csv(first: str = "1973-01", last: str = "2026-10", *, skip: str | None = None, extra: str = "") -> str:
    """An invented file in the Board's layout (date, gz_spread, ebp, est_prob)."""
    rows = ["date,gz_spread,ebp,est_prob"]
    for i, d in enumerate(pd.date_range(f"{first}-01", f"{last}-01", freq="MS")):
        if skip and d.strftime("%Y-%m") == skip:
            continue
        rows.append(f"{d.strftime('%Y-%m-%d')},{1.5 + 0.001 * i:.4f},{-0.2 + 0.0005 * i:.4f},0.1")
    return "\n".join(rows) + ("\n" + extra if extra else "") + "\n"


TODAY = date(2026, 12, 2)


def test_parse_accepts_the_boards_layout():
    rows = fetch_ebp.parse(ebp_csv(), today=TODAY)
    assert rows[0][0] == "1973-01-01" and rows[-1][0] == "2026-10-01"
    assert len(rows) == 646
    assert rows[0][1] == pytest.approx(-0.2)


@pytest.mark.parametrize("text,words", [
    ("date,gz_spread,est_prob\n1973-01-01,1,0\n", "missing column(s) ebp"),
    (ebp_csv(extra="2026-11-15,1,0.1,0"), "is not the first of a month"),
    (ebp_csv(extra="11/01/2026,1,0.1,0"), "is not YYYY-MM-DD"),
    (ebp_csv(extra="2026-10-01,1,0.1,0"), "appears twice"),
    (ebp_csv(skip="1999-04"), "months missing between 1999-03 and 1999-05"),
    (ebp_csv(extra="2026-11-01,1,nan,0"), "is not finite"),
    (ebp_csv(extra="2026-11-01,1,,0"), "is not a number"),
    (ebp_csv(first="1975-01"), "the model needs it from 1973-01"),
    (ebp_csv(last="2026-08"), "4 months before 2026-12"),
    (ebp_csv(last="2027-01"), "after the current month"),
    ("date,gz_spread,ebp,est_prob\n1973-01-01,1,0.1,0\n", "at least 600 expected"),
])
def test_parse_refuses_a_file_that_fails_a_check(text, words):
    with pytest.raises(fetch_ebp.EbpFileError, match=None) as exc:
        fetch_ebp.parse(text, today=TODAY)
    assert words in str(exc.value)


def raw_db(tmp_path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(tmp_path / "ebp.db")
    c.execute(store.RAW_DDL)
    c.executemany("INSERT INTO raw_series (series_id, date, value, fetched_at) VALUES (?,?,?,?)",
                  [("EBP", "1973-01-01", 9.9, "old"), ("EBP", "1950-01-01", 9.9, "old"), ("GS10", "2026-01-01", 4.0, "old")])
    c.commit()
    return c


def test_store_replaces_the_whole_history_and_records_the_watermark(tmp_path):
    c = raw_db(tmp_path)
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    out = fetch_ebp.refresh(c, fetch=lambda: ebp_csv(), today=TODAY, now=now)
    assert out == {"ok": True, "rows": 646, "first": "1973-01-01", "last": "2026-10-01"}
    got = c.execute("SELECT date, value FROM raw_series WHERE series_id='EBP' ORDER BY date").fetchall()
    assert len(got) == 646 and got[0] == ("1973-01-01", pytest.approx(-0.2))   # the 1950 row is gone, 1973 replaced
    assert c.execute("SELECT value FROM raw_series WHERE series_id='GS10'").fetchone() == (4.0,)  # other series untouched
    wm = c.execute("SELECT last_obs, status FROM source_watermarks WHERE source=?", (fetch_ebp.WATERMARK,)).fetchone()
    assert wm[0].startswith("2026-10-01") and wm[1] == "ok"


@pytest.mark.parametrize("fetch", [
    lambda: (_ for _ in ()).throw(OSError("HTTP Error 403: Forbidden")),
    lambda: ebp_csv(skip="2001-06"),
])
def test_a_failed_download_or_check_keeps_the_stored_history(tmp_path, fetch):
    c = raw_db(tmp_path)
    before = c.execute("SELECT * FROM raw_series ORDER BY id").fetchall()
    out = fetch_ebp.refresh(c, fetch=fetch, today=TODAY)
    assert out["ok"] is False and out["reason"]
    assert c.execute("SELECT * FROM raw_series ORDER BY id").fetchall() == before
    wm = c.execute("SELECT status, detail FROM source_watermarks WHERE source=?", (fetch_ebp.WATERMARK,)).fetchone()
    assert wm[0] == "error" and wm[1] == out["reason"][:500]


def test_a_failure_while_storing_rolls_back(tmp_path, monkeypatch):
    c = raw_db(tmp_path)
    before = c.execute("SELECT * FROM raw_series ORDER BY id").fetchall()

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(fetch_ebp.watermarks, "record", boom)
    with pytest.raises(sqlite3.OperationalError):
        fetch_ebp.store(c, fetch_ebp.parse(ebp_csv(), today=TODAY))
    assert c.execute("SELECT * FROM raw_series ORDER BY id").fetchall() == before


def test_download_sends_a_named_user_agent(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return "﻿date,ebp\n".encode("utf-8")

    def urlopen(req, timeout):
        seen["ua"] = req.get_header("User-agent")
        seen["url"] = req.full_url
        return Resp()

    monkeypatch.setattr(fetch_ebp.urllib.request, "urlopen", urlopen)
    assert fetch_ebp.download() == "date,ebp\n"       # the byte-order mark is dropped
    assert seen["ua"] == fetch_ebp.USER_AGENT and seen["url"] == fetch_ebp.EBP_URL


def test_the_streamlit_tab_names_the_target_month_not_a_twelve_month_window():
    """Codex A-01: the model scores one target month (T−3 and T−12 inputs), so the
    legacy tab's headline and gauge say "recession in <probability_month>", never
    "12-month recession probability", and its base rate is the served one."""
    src = (Path(__file__).resolve().parent.parent / "dashboard" / "components" / "recession_tab.py").read_text()
    assert "12-month recession probability" not in src
    assert "base rate ~15%" not in src and "2008 peak ~89%" not in src
    assert src.count('m.get("probability_month") or "its target month"') >= 2


# ── Codex round 2: the Streamlit cache, the assistant's wording, the tab context ──

class _FakeStreamlit:
    """Enough of Streamlit's caching for the recession tab: each decorated
    function is memoized on its arguments, as Streamlit does; expire_ttl()
    stands for the passing of an hour, dropping only entries cached with a TTL."""

    def __init__(self):
        self._caches: list[tuple[dict, object]] = []

    def _decorator(self, fn=None, *, ttl=None, **_):
        def wrap(f):
            cache: dict = {}
            self._caches.append((cache, ttl))

            def cached(*args):
                if args not in cache:
                    cache[args] = f(*args)
                return cache[args]
            return cached
        return wrap(fn) if fn is not None else wrap

    cache_resource = cache_data = property(lambda self: self._decorator)

    def expire_ttl(self):
        for cache, ttl in self._caches:
            if ttl is not None:
                cache.clear()


def _load_recession_tab(monkeypatch):
    import importlib
    import sys
    import types

    fake = _FakeStreamlit()
    st = types.ModuleType("streamlit")
    st.cache_resource = fake.cache_resource
    st.cache_data = fake.cache_data
    components = types.ModuleType("streamlit.components")
    v1 = types.ModuleType("streamlit.components.v1")
    components.v1 = v1
    st.components = components
    monkeypatch.setitem(sys.modules, "streamlit", st)
    monkeypatch.setitem(sys.modules, "streamlit.components", components)
    monkeypatch.setitem(sys.modules, "streamlit.components.v1", v1)
    monkeypatch.setitem(sys.modules, "altair", types.ModuleType("altair"))
    monkeypatch.delitem(sys.modules, "dashboard.components.recession_tab", raising=False)
    return importlib.import_module("dashboard.components.recession_tab"), fake


def test_the_streamlit_tab_scores_sensitivity_with_the_headlines_model(db, monkeypatch):
    """Codex A-03: the fit was cached for the process while the metrics expired
    hourly, so after the premium went stale the headline came from the all-FRED
    version and the sensitivity panel still scored the premium model
    (KeyError: 'ebp'). They are cached together now, keyed by the database file
    and the current month."""
    monkeypatch.setattr(rec, "DB_PATH", db)
    tab, fake = _load_recession_tab(monkeypatch)

    freeze(monkeypatch, "2026-09-30")
    m, fitted = tab._get_recession_data(), tab._get_trained_model()
    assert m["model"]["id"] == fitted.model_id == "curve_ebp"

    freeze(monkeypatch, "2026-10-01")              # the premium is now four months behind
    fake.expire_ttl()                              # and an hour has passed
    m, fitted = tab._get_recession_data(), tab._get_trained_model()
    assert m["model"]["id"] == fitted.model_id == "curve_baa"
    assert rec.score_inputs(fitted, m["_current_inputs"]) == pytest.approx(m["recession_prob"])

    # A new database file changes the key at once, without waiting for the hour.
    edit(db, "DELETE FROM raw_series WHERE series_id = 'BAA' AND date = ?", "2001-03-01")
    m, fitted = tab._get_recession_data(), tab._get_trained_model()
    assert m["model"] is None and fitted is None


def test_metrics_and_model_come_from_one_fit(db, monkeypatch):
    freeze(monkeypatch, "2026-10-01")
    m, fitted = rec.get_recession_metrics_and_model()
    assert fitted is not None and m["model"]["id"] == fitted.model_id == "curve_baa"
    assert rec.score_inputs(fitted, m["_current_inputs"]) == pytest.approx(m["recession_prob"])
    edit(db, "DELETE FROM raw_series WHERE series_id = 'TB3MS'")
    m, fitted = rec.get_recession_metrics_and_model()
    assert fitted is None and m["recession_prob"] is None


def test_the_assistant_says_whether_the_target_month_is_ahead_of_today(db, monkeypatch):
    """Codex A-04: the target month is ahead of today only while the stored
    inputs are; the assistant's metadata said so unconditionally. Codex A-06:
    the flag reads the clock, so it is computed when the tool answers, never
    stored with the cached view. Codex A-07: the view is cached per database
    and month, because the model's version depends on the month."""
    from src.analytics import chat

    monkeypatch.setattr(chat, "DB_PATH", db)
    monkeypatch.setattr(chat, "_RECESSION_MODEL_CACHE", {})

    def answer() -> dict:
        return chat._tool_get_recession_probability()["recession_model"]

    # Premium through 2026-06: on 30 September it serves, scoring 2026-09 (this month).
    freeze(monkeypatch, "2026-09-30")
    view = answer()
    assert view["target_month"] == "2026-09" and view["target_month_after_today"] is False
    assert view["fallback_reason"] is None
    assert "ahead of today" not in view["source"] and "since 1973-04" in view["source"]
    assert "target_month_after_today" not in chat._RECESSION_MODEL_CACHE["view"][1]
    september = chat._RECESSION_MODEL_CACHE["view"]

    # 1 October, the same database: the premium is four months behind, so the
    # all-FRED version serves (BAA through 2026-08: 2026-11, ahead of today).
    freeze(monkeypatch, "2026-10-01")
    view = answer()
    assert chat._RECESSION_MODEL_CACHE["view"] is not september
    assert view["target_month"] == "2026-11" and view["target_month_after_today"] is True
    assert "all-FRED version" in (view["fallback_reason"] or "")
    assert view["probability_pct"] == pytest.approx(rec.get_recession_metrics()["recession_prob"])

    # The store falls behind: 2026-11 scored in January 2027 is not ahead of today.
    freeze(monkeypatch, "2027-01-10")
    view = answer()
    assert view["target_month"] == "2026-11" and view["target_month_after_today"] is False

    tool = next(t for t in chat.TOOLS if t["name"] == "get_recession_probability")
    assert "(ahead of today)" not in tool["description"]
    assert "Baa-10y" in tool["description"]


def test_the_streamlit_tab_context_names_the_scored_month():
    """Codex A-05: the tab sent its one-month probability to the assistant as
    recession_probability_12m, without the month."""
    src = (Path(__file__).resolve().parent.parent / "dashboard" / "components" / "recession_tab.py").read_text()
    assert "recession_probability_12m" not in src
    assert '"recession_probability_pct": m.get("recession_prob")' in src
    assert '"probability_month":         m.get("probability_month")' in src


# ── One fit per generation (outside review, 2026-12-04) ──────────────────────

def _turning_clock(monkeypatch, first: str, then: str) -> None:
    """A clock that reads `first` once and `then` on every later call: the month turns between two reads."""
    calls = {"n": 0}

    def today() -> date:
        calls["n"] += 1
        return date.fromisoformat(first if calls["n"] == 1 else then)

    monkeypatch.setattr(rec, "_today", today)


def test_the_generations_headline_scorer_and_desk_read_one_fit_across_a_month_turn(db, monkeypatch):
    """The worker's recession items once fitted twice: the headline in September (the premium three months
    behind, so the premium model) and the scenario scorer in October (four behind, so the all-FRED version),
    in one generation. Every item now reads the one fit the `recession` item made."""
    from api import analytics_cache, desk_items_macro

    _turning_clock(monkeypatch, "2026-09-30", "2026-10-01")
    ctx: dict = {}
    ctx["recession"] = analytics_cache._recession(ctx)
    fitted = analytics_cache._recession_model(ctx)
    head = ctx["recession"]["model"]
    assert head["id"] == "curve_ebp" and head["fallback"] is False
    assert fitted is not None and fitted.model_id == head["id"] and fitted.fit_id == head["fit_id"]
    assert rec.score_inputs(fitted, ctx["recession"]["current_inputs"]) == pytest.approx(ctx["recession"]["recession_prob"])
    desk = desk_items_macro.recession_block(ctx)
    assert desk["probability_month"] == ctx["recession"]["probability_month"]
    assert desk["feature_months"] == ctx["recession"]["current_input_months"]
    assert desk["fallback"] is False and desk["fallback_reason"] is None
    # the assistant's view reads the same metrics
    view = analytics_cache._assistant_recession(ctx)
    assert view["probability_pct"] == pytest.approx(ctx["recession"]["recession_prob"])
    # a second, independent fit now reads October and serves the all-FRED version: the items never did
    assert rec.train_recession_model().model_id == "curve_baa"


def test_the_desk_names_the_fallback_and_its_reason(db, monkeypatch):
    from api import analytics_cache, desk_items_macro

    freeze(monkeypatch, "2027-01-10")              # premium seven months behind
    ctx: dict = {}
    ctx["recession"] = analytics_cache._recession(ctx)
    desk = desk_items_macro.recession_block(ctx)
    assert desk["fallback"] is True
    assert desk["fallback_reason"] == ctx["recession"]["model"]["fallback_reason"]
    assert "all-FRED version" in desk["fallback_reason"]


def test_without_a_fit_the_scorer_and_desk_serve_nothing(db, monkeypatch):
    from api import analytics_cache, desk_items_macro

    freeze(monkeypatch, "2026-09-15")
    edit(db, "DELETE FROM raw_series WHERE series_id = 'TB3MS'")
    ctx: dict = {}
    ctx["recession"] = analytics_cache._recession(ctx)
    assert analytics_cache._recession_model(ctx) is None
    assert rec.recession_provenance(ctx["recession_fit"]) is None
    with pytest.raises(Exception):
        desk_items_macro.recession_block(ctx)
    with pytest.raises(RuntimeError):
        analytics_cache._recession_model({})        # never a fit of its own


def test_the_fit_id_names_one_fit(db, monkeypatch):
    freeze(monkeypatch, "2026-09-15")
    a = rec.train_recession_model()
    b = rec.train_recession_model()
    assert a.fit_id == b.fit_id and len(a.fit_id) == 16      # the same data and month: the same id
    freeze(monkeypatch, "2026-10-01")
    c = rec.train_recession_model()
    assert c.model_id == "curve_baa" and c.fit_id != a.fit_id
    freeze(monkeypatch, "2026-09-15")
    edit(db, "UPDATE raw_series SET value = value + 0.5 WHERE series_id = 'GS10' AND date = ?", "2000-01-01")
    assert rec.train_recession_model().fit_id != a.fit_id    # another fit on changed data


def test_a_broken_newest_spread_row_serves_no_model_rather_than_an_older_month(db, monkeypatch):
    """The spread has no substitute: a newest GS10 row that is not a number stops the model and says why,
    where it once dropped out and the headline moved a month back."""
    freeze(monkeypatch, "2026-09-15")
    newest = sqlite3.connect(db).execute("SELECT MAX(date) FROM raw_series WHERE series_id = 'GS10'").fetchone()[0]
    edit(db, "UPDATE raw_series SET value = 'n/a' WHERE series_id = 'GS10' AND date = ?", newest)
    m = rec.get_recession_metrics()
    assert m["model"] is None and m["recession_prob"] is None
    assert "FRED GS10" in m["model_unavailable_reason"] and "not a number" in m["model_unavailable_reason"]


def test_a_revised_scored_input_changes_the_fit_id_even_when_the_coefficients_do_not(db, monkeypatch):
    """Outside review (2026-12-07): raising only the newest premium month by 0.10 pp moved the headline but
    kept the id, because that month lies past the training sample, so a cached scenario delta read against the
    revised headline. The id now names the scored inputs too."""
    freeze(monkeypatch, "2026-09-15")
    head_a, a = rec.get_recession_metrics(with_model=True)
    edit(db, "UPDATE raw_series SET value = value + 0.10 WHERE series_id = 'EBP' AND date = ?", "2026-06-01")
    head_b, b = rec.get_recession_metrics(with_model=True)
    assert b.model_id == a.model_id == "curve_ebp"
    assert head_b["probability_month"] == head_a["probability_month"] == "2026-09"
    np.testing.assert_array_equal(b.clf.coef_, a.clf.coef_)       # the fit itself did not move
    assert head_b["recession_prob"] != head_a["recession_prob"]   # the headline did
    assert b.fit_id != a.fit_id
    assert head_b["model"]["fit_id"] == b.fit_id


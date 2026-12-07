"""
src/analytics/recession.py
Standalone recession risk analytics module.
NO imports from src.config — defines own DB_PATH to avoid FRED_API_KEY requirement.

The model (recession model revision, plan v2, approved by the owner 2026-12-02)
------------------------------------------------------------------------------
A logistic regression (StandardScaler, C=1, unweighted, so its output is a
probability) of the NBER recession indicator (FRED USREC) in target month T on
two inputs, each read at its own lag:

* the 10y−3m Treasury spread at T−12: FRED GS10 minus TB3MS converted from the
  discount basis to a bond-equivalent yield, both monthly averages (the NY Fed's
  definition of the spread);
* the excess bond premium at T−3 (Gilchrist–Zakrajšek, the Federal Reserve
  Board's CSV, stored by src/fetch_ebp.py as raw_series "EBP").

Training months are target months from 1973-04 (the premium starts 1973-01)
through the newest stored USREC month. Every month is scored from 1973-04 to
the newest month whose inputs are stored (T = newest premium month + 3), so the
headline is the probability for that month (ahead of today while the stored
inputs are current), and the served series runs to it.

When the Board's file is not stored, fails a check, holds a value that is not a
number in any month (the newest included), starts after 1973-01 or is
more than EBP_MAX_LAG_MONTHS behind the current month, the all-FRED version
serves in its place: the same spread at T−12 and Moody's Baa minus GS10
(Baa−10y) at T−3, and the served `model` block says so and why. Without the
spread's or the target's history no model is fitted (the API answers 404 and
the page says the model has no data); no other source is substituted.

Beside the model it serves the NY Fed's yield-curve probit for the same months
(published coefficients, the same spread at T−12) as a benchmark, and a
held-out record of the served fit (each recession hidden in turn with 24
months either side, overlapping windows together, the remaining months in
five-year blocks), recomputed
every generation.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from src.analytics import dbpath

# ── Paths ─────────────────────────────────────────────────────────────────────
ROOT    = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "data" / "macro_radar.db"

# ── The model's constants (plan v2, approved 2026-12-02) ─────────────────────
SAMPLE_START = pd.Timestamp("1973-04-01")      # first training and scored target month
BAND_EDGES = (10.0, 40.0)                      # percent: Low < 10 ≤ Elevated < 40 ≤ High Risk
EBP_MAX_LAG_MONTHS = 3                         # premium newer than this many months before now
NYFED_INTERCEPT, NYFED_SLOPE = -0.5333, -0.6330  # the NY Fed's published probit coefficients
EXTEND_MONTHS = 18                             # target months scored past the newest stored input
HELDOUT_PAD_MONTHS = 24
HELDOUT_BLOCK_YEARS = 5
# Outside review (2026-12-04): a retrospective cross-validation on today's stored data, never a real-time
# record. The stored history carries later revisions (the Board revises the whole premium series) and no
# past copy of the store is archived, so a forward-only replay would not be real-time either.
HELDOUT_METHOD = ("Retrospective cross-validation on today's stored data, not a real-time track record: each "
                  "recession hidden in turn with 24 months either side and the model refitted without them "
                  "(recessions whose windows overlap hidden together); the remaining months scored in five-year "
                  "blocks, each refitted without its block. The stored history includes later revisions, so "
                  "real-time accuracy may be lower.")

# Every input the served models read: its label, lag, unit, source, the stored
# series it is built from, the first month the training sample needs from it,
# and the sensitivity slider's range.
FEATURES: dict[str, dict] = {
    "curve_3m": {
        "label": "10y−3m Treasury spread", "lag": 12, "unit": "pp",
        "source": "FRED GS10 − TB3MS (bond-equivalent)", "series_ids": ["GS10", "TB3MS"],
        "slider": {"min": -3.0, "max": 4.0, "step": 0.05},
    },
    "ebp": {
        "label": "Excess bond premium", "lag": 3, "unit": "pp",
        "source": "Federal Reserve Board (Gilchrist–Zakrajšek)", "series_ids": ["EBP"],
        "slider": {"min": -1.5, "max": 3.0, "step": 0.05},
    },
    "baa_10y": {
        "label": "Baa corporate − 10-year Treasury spread", "lag": 3, "unit": "pp",
        "source": "FRED BAA − GS10", "series_ids": ["BAA", "GS10"],
        "slider": {"min": 0.0, "max": 6.0, "step": 0.05},
    },
}
MODELS: dict[str, dict] = {
    "curve_ebp": {"name": "10y−3m spread and excess bond premium", "features": ["curve_3m", "ebp"]},
    "curve_baa": {"name": "10y−3m spread and Baa−10y spread", "features": ["curve_3m", "baa_10y"]},
}
PRIMARY, FALLBACK = "curve_ebp", "curve_baa"
# The stored series the model can read (the freshness block names the ones the served model reads).
MODEL_SERIES = ("GS10", "TB3MS", "EBP", "BAA", "USREC")


def _today() -> date:
    """The current date (a function so tests can freeze it)."""
    return date.today()


def _get_conn() -> sqlite3.Connection:
    # Read-only (B3, 2026-09-18): this module only reads, and a read-write
    # open on a missing path would create an empty database that the API then
    # serves (and bootstrap would skip downloading over).
    conn = dbpath.connect_ro(DB_PATH)  # the published generation in the API (fix/prelaunch-1)
    conn.row_factory = sqlite3.Row
    return conn


def _load_raw(series_id: str, conn: sqlite3.Connection, scale: float = 1.0) -> pd.Series:
    """Load a series from raw_series, return as pd.Series with DatetimeIndex."""
    rows = conn.execute(
        "SELECT date, value FROM raw_series WHERE series_id = ? ORDER BY date",
        (series_id,),
    ).fetchall()
    if not rows:
        return pd.Series(dtype=float)
    df = pd.DataFrame(rows, columns=["date", "value"])
    df = df.assign(date=pd.to_datetime(df["date"]))
    # A stored value that is not a number (text in a row) reads as a blank, never raises: the model's
    # checks then name the gap, and a broken premium falls back to the all-FRED version instead of
    # leaving no model at all (outside review, 2026-12-04).
    values = pd.to_numeric(df.set_index("date")["value"], errors="coerce").astype(float)
    return values * scale


def _to_monthly(s: pd.Series) -> pd.Series:
    """Resample a daily series to month-end."""
    if s.empty:
        return s
    return s.resample("ME").last().dropna()


def _month_start(s: pd.Series) -> pd.Series:
    """One value per month on the month's first day (the stored monthly rows
    already are; this only normalizes the index and drops blanks)."""
    s = s.dropna()
    if s.empty:
        return pd.Series(dtype=float)
    out = s.groupby(s.index.to_period("M")).last()
    out.index = out.index.to_timestamp()
    return out.astype(float)


def _pct_rank(series: pd.Series, current_val: float) -> int:
    """Return 0–100 percentile rank of current_val within series."""
    if series.empty or current_val is None:
        return 50
    arr = series.dropna()
    if len(arr) == 0:
        return 50
    rank = int((arr < current_val).sum() / len(arr) * 100)
    return max(0, min(100, rank))


def _month(ts: pd.Timestamp) -> str:
    return ts.strftime("%Y-%m")


def _month_words(ts: pd.Timestamp) -> str:
    return ts.strftime("%b %Y")


def _months_between(a: pd.Timestamp, b: pd.Timestamp) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def bond_equivalent(tb_discount: pd.Series) -> pd.Series:
    """A 3-month bill's discount-basis rate (percent) as a bond-equivalent
    yield, rounded to two places as the NY Fed does: 100·365·d / (360 − 91·d)
    with d = rate / 100."""
    d = tb_discount / 100.0
    return (100.0 * 365.0 * d / (360.0 - 91.0 * d)).round(2)


def _not_a_number(s: pd.Series) -> pd.Timestamp | None:
    """The newest stored month whose value is not a number (text, a blank),
    or None. Read before `_month_start` drops blanks: a broken newest row once
    vanished there, and the model silently scored a month earlier on the
    premium it still had (outside review, 2026-12-07)."""
    bad = s[~np.isfinite(s.to_numpy(dtype=float))]
    return None if bad.empty else bad.index.max()


def _series_problem(s: pd.Series, need_from: pd.Timestamp, name: str,
                    not_a_number: pd.Timestamp | None = None) -> str | None:
    """Why a monthly series cannot feed the fit, or None: it must be stored,
    every stored row must hold a number, it must start by `need_from`, have
    every month from its first to its newest, and hold finite values."""
    if not_a_number is not None:
        return f"{name} holds a value that is not a number in {_month_words(not_a_number)}"
    if s.empty:
        return f"{name} is not stored"
    if s.index[0] > need_from:
        return f"{name} starts {_month_words(s.index[0])}, after {_month_words(need_from)}"
    if not np.isfinite(s.to_numpy()).all():
        return f"{name} holds a value that is not a number"
    expected = _months_between(s.index[0], s.index[-1]) + 1
    if len(s) != expected:
        return f"{name} is missing {expected - len(s)} month(s) between {_month_words(s.index[0])} and {_month_words(s.index[-1])}"
    return None


# ── Inputs and model selection ───────────────────────────────────────────────

@dataclass
class Selection:
    """The model the stored data supports and the frames it is fitted and
    scored on (no fit yet). `model_id` None when no model can be fitted."""
    model_id: str | None
    reason: str | None                 # why no model, or why the fallback serves
    base: pd.DataFrame = field(default_factory=pd.DataFrame)   # month-start inputs (curve_3m, ebp, baa_10y)
    usrec: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))
    X: pd.DataFrame = field(default_factory=pd.DataFrame)      # target-month frame of the model's features
    scoring: pd.DataFrame = field(default_factory=pd.DataFrame)  # rows with every feature, SAMPLE_START → T_max
    training: pd.DataFrame = field(default_factory=pd.DataFrame)  # scoring rows with the target (column "y")
    series_newest: dict = field(default_factory=dict)          # stored series id → newest month-start


def _select(conn: sqlite3.Connection) -> Selection:
    loaded = {sid: _load_raw(sid, conn) for sid in MODEL_SERIES}
    broken = {sid: _not_a_number(s) for sid, s in loaded.items()}
    raw = {sid: _month_start(s) for sid, s in loaded.items()}
    newest = {sid: s.index[-1] for sid, s in raw.items() if not s.empty}
    curve_from = SAMPLE_START - pd.DateOffset(months=FEATURES["curve_3m"]["lag"])
    credit_from = SAMPLE_START - pd.DateOffset(months=FEATURES["ebp"]["lag"])
    for sid, need, label in (("GS10", curve_from, "FRED GS10"), ("TB3MS", curve_from, "FRED TB3MS"),
                             ("USREC", SAMPLE_START, "FRED USREC")):
        problem = _series_problem(raw[sid], need, label, broken[sid])
        if problem:
            return Selection(None, f"The recession model needs {label} from {_month_words(need)}: {problem}.",
                             series_newest=newest)

    base = pd.DataFrame({
        "curve_3m": raw["GS10"] - bond_equivalent(raw["TB3MS"]),
        "ebp": raw["EBP"],
        "baa_10y": raw["BAA"] - raw["GS10"],
    })
    now = pd.Timestamp(_today()).to_period("M").to_timestamp()
    ebp_problem = _series_problem(raw["EBP"], credit_from, "The Board's excess bond premium file", broken["EBP"])
    if ebp_problem is None and _months_between(raw["EBP"].index[-1], now) > EBP_MAX_LAG_MONTHS:
        ebp_problem = (f"The Board's excess bond premium file last covered {_month_words(raw['EBP'].index[-1])}, "
                       f"more than {EBP_MAX_LAG_MONTHS} months before {_month_words(now)}")
    if ebp_problem is None:
        model_id, reason = PRIMARY, None
    else:
        baa_problem = _series_problem(raw["BAA"], credit_from, "FRED BAA", broken["BAA"])
        if baa_problem:
            return Selection(None, f"{ebp_problem}, and the all-FRED version cannot serve either: {baa_problem}.",
                             series_newest=newest)
        model_id = FALLBACK
        reason = f"{ebp_problem}, so the all-FRED version (the Baa−10y spread in its place) is serving."

    feats = MODELS[model_id]["features"]
    idx = pd.date_range(base.index.min(), base.index.max() + pd.DateOffset(months=EXTEND_MONTHS), freq="MS")
    grid = base.reindex(idx)
    X = pd.DataFrame({f: grid[f].shift(FEATURES[f]["lag"]) for f in feats})
    scoring = X[X.index >= SAMPLE_START].dropna()
    y = raw["USREC"].reindex(scoring.index)
    training = scoring.assign(y=y).dropna()
    if training.empty or training.index[0] != SAMPLE_START or training["y"].sum() == 0:
        return Selection(None, "The recession model's training sample does not start in "
                         f"{_month_words(SAMPLE_START)} or holds no recession month.", series_newest=newest)
    return Selection(model_id, reason, base, raw["USREC"], X, scoring, training, newest)


# ── Fitting ──────────────────────────────────────────────────────────────────

@dataclass
class FittedModel:
    """A served fit: the selection, the scaler and the classifier, and the
    feature order they were fitted on."""
    sel: Selection
    scaler: StandardScaler
    clf: LogisticRegression

    @property
    def model_id(self) -> str:
        return self.sel.model_id  # type: ignore[return-value]

    @property
    def features(self) -> list[str]:
        return list(MODELS[self.model_id]["features"])

    @property
    def fit_id(self) -> str:
        """Names this fit and what it scored: the model, its features, the
        fitted scaler and coefficients, the training sample, the newest scored
        month and every scored input row, so two headlines from different
        inputs never share an id. Every
        surface that reads this generation's fit (the headline, the scenario
        scorer, the Desk) carries it, so a client can tell two fits apart even
        when their headlines round alike."""
        sel = self.sel
        parts = {
            "model": self.model_id,
            "features": self.features,
            "mean": [repr(float(v)) for v in self.scaler.mean_],
            "scale": [repr(float(v)) for v in self.scaler.scale_],
            "coef": [repr(float(v)) for v in self.clf.coef_[0]],
            "intercept": repr(float(self.clf.intercept_[0])),
            "training": [_month(sel.training.index[0]), _month(sel.training.index[-1]), int(len(sel.training))],
            "target": _month(sel.scoring.index[-1]),
            # The scored inputs, every month: a revision that leaves the coefficients alone (a premium month
            # past the training sample) still moves the headline, so it must also change the id, or a cached
            # scenario delta reads against the revised headline (outside review, 2026-12-07).
            "scored": hashlib.sha256(
                sel.scoring.to_csv(float_format="%.17g").encode()).hexdigest(),
        }
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        """Recession probability, 0–1, for rows of the model's features (by name)."""
        p = self.clf.predict_proba(self.scaler.transform(X[self.features].to_numpy(dtype=float)))
        return p[:, list(self.clf.classes_).index(1)]


def _fit(rows: pd.DataFrame, feats: list[str]) -> tuple[StandardScaler, LogisticRegression]:
    scaler = StandardScaler().fit(rows[feats].to_numpy(dtype=float))
    clf = LogisticRegression(C=1.0, max_iter=5000).fit(scaler.transform(rows[feats].to_numpy(dtype=float)),
                                                       rows["y"].to_numpy(dtype=float))
    return scaler, clf


def _recession_runs(y: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """(first, last) month of each run of recession months in a monthly 0/1
    series; a run still open at the end is left out (its end is unknown)."""
    s = y.diff().fillna(0)
    starts = list(y.index[s == 1])
    ends = list(y.index[s == -1] - pd.DateOffset(months=1))
    if len(y) and y.iloc[0] == 1:
        starts = [y.index[0]] + starts
    return list(zip(starts, ends[: len(starts)]))


def _heldout_windows(y: pd.Series) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Each recession's window, HELDOUT_PAD_MONTHS either side, with windows
    that overlap merged into one (Codex A-09: 1980 and 1981–82). A merged
    window is hidden whole, so every recession month is scored by a fit that
    saw none of its own window; a later fold never overwrites an earlier one."""
    pad = pd.DateOffset(months=HELDOUT_PAD_MONTHS)
    runs = _recession_runs(y)
    if len(y) and y.iloc[-1] == 1:
        # Codex A-10: a recession still open at the sample's end is hidden too,
        # through the end, so no five-year block trains on its other months
        zeros = y.index[y == 0]
        runs.append((y.index[0] if len(zeros) == 0 else zeros[-1] + pd.DateOffset(months=1), y.index[-1]))
    merged: list[list[pd.Timestamp]] = []
    for a, b in runs:
        lo, hi = a - pad, b + pad
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return [(lo, hi) for lo, hi in merged]


def heldout_scores(training: pd.DataFrame, feats: list[str]) -> pd.Series:
    """Each training month scored by a fit that did not see it: every recession
    with HELDOUT_PAD_MONTHS either side is hidden in turn (recessions whose
    windows overlap together) and scored by a fit on the rest; the months still
    unscored are scored in HELDOUT_BLOCK_YEARS-year blocks (calendar years
    1955, 1960, …), each by a fit without its block."""
    oos = pd.Series(np.nan, index=training.index)
    for lo, hi in _heldout_windows(training["y"]):
        test = (training.index >= lo) & (training.index <= hi)
        rest = training[~test]
        if rest["y"].sum() == 0:
            continue
        sc, clf = _fit(rest, feats)
        oos[test] = clf.predict_proba(sc.transform(training.loc[test, feats].to_numpy(dtype=float)))[:, 1]
    last_year = int(training.index[-1].year)
    for yr in range(1955, max(2030, last_year + HELDOUT_BLOCK_YEARS), HELDOUT_BLOCK_YEARS):
        block = (training.index.year >= yr) & (training.index.year < yr + HELDOUT_BLOCK_YEARS)
        test = block & oos.isna().to_numpy()
        if not test.any():
            continue
        rest = training[~block]
        if rest["y"].sum() == 0:
            continue
        sc, clf = _fit(rest, feats)
        oos[test] = clf.predict_proba(sc.transform(training.loc[test, feats].to_numpy(dtype=float)))[:, 1]
    return oos


def _heldout_record(training: pd.DataFrame, feats: list[str]) -> dict | None:
    from sklearn.metrics import brier_score_loss, roc_auc_score

    oos = heldout_scores(training, feats)
    ok = oos.notna()
    y = training["y"][ok]
    if ok.sum() == 0 or y.nunique() < 2:
        return None
    return {
        "auc": round(float(roc_auc_score(y, oos[ok])), 3),
        "brier": round(float(brier_score_loss(y, oos[ok])), 4),
        "method": HELDOUT_METHOD,
    }


def fit_model(conn: sqlite3.Connection) -> tuple[FittedModel | None, Selection]:
    sel = _select(conn)
    if sel.model_id is None:
        return None, sel
    scaler, clf = _fit(sel.training, MODELS[sel.model_id]["features"])
    return FittedModel(sel, scaler, clf), sel


def nyfed_probability(curve_3m_lagged: pd.Series | float) -> pd.Series | float:
    """The NY Fed's yield-curve probit, percent: Φ(−0.5333 − 0.6330 · spread),
    the spread read 12 months before the target month."""
    def phi(x: float) -> float:
        return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))
    if isinstance(curve_3m_lagged, pd.Series):
        return curve_3m_lagged.apply(lambda v: 100.0 * phi(NYFED_INTERCEPT + NYFED_SLOPE * float(v)))
    return 100.0 * phi(NYFED_INTERCEPT + NYFED_SLOPE * float(curve_3m_lagged))


# ── Public: train model (the worker's "recession_model" item) ────────────────

def train_recession_model() -> FittedModel | None:
    """A fit on its own selection, for a caller outside the API worker (the
    worker's "recession_model" item is the fit its "recession" item scored
    with, get_recession_metrics(with_model=True)). None without a model."""
    try:
        conn = _get_conn()
        try:
            fitted, _ = fit_model(conn)
        finally:
            conn.close()  # on every path (verifier V-54)
    except Exception:
        return None
    return fitted


def score_inputs(fitted: FittedModel, inputs: dict[str, float]) -> float:
    """Probability (0–100) for one value per feature key, in the feature's unit."""
    row = pd.DataFrame([{f: float(inputs[f]) for f in fitted.features}])
    return float(fitted.predict(row)[0]) * 100.0


def _load_curve_shape() -> dict:
    """Load most-recent yield for each Treasury tenor available in raw_series."""
    TENORS = [
        ("DGS1MO", "1M"), ("DGS3MO", "3M"), ("DGS6MO", "6M"), ("DGS1", "1Y"),
        ("DGS2", "2Y"), ("DGS5", "5Y"), ("DGS10", "10Y"), ("DGS30", "30Y"),
    ]
    result: dict = {}
    try:
        conn = _get_conn()
        try:
            for sid, label in TENORS:
                row = conn.execute(
                    "SELECT value FROM raw_series WHERE series_id = ? AND value IS NOT NULL "
                    "ORDER BY date DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                result[label] = float(row["value"]) if row else None
        finally:
            conn.close()  # on every path (verifier V-54)
    except Exception:
        pass
    return result


def _month_end(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Month-start target months dated on their last day, as the served series
    always were."""
    return idx + pd.offsets.MonthEnd(0)


def _episodes(y: pd.Series) -> list[dict]:
    out: list[dict] = []
    prev: pd.Timestamp | None = None
    for ts, flag in y.items():
        if flag >= 0.5:
            if out and prev is not None and ts == prev + pd.DateOffset(months=1):
                out[-1]["end"] = _month(ts)
            else:
                out.append({"start": _month(ts), "end": _month(ts)})
            prev = ts
    return out


def _model_block(fitted: FittedModel, target: pd.Timestamp, heldout: dict | None) -> dict:
    sel = fitted.sel
    coefs = dict(zip(fitted.features, (float(c) for c in fitted.clf.coef_[0])))
    feats = []
    for f in fitted.features:
        meta = FEATURES[f]
        month = target - pd.DateOffset(months=meta["lag"])
        value = sel.base[f].get(month)
        feats.append({
            "key": f, "label": meta["label"], "lag_months": meta["lag"], "unit": meta["unit"],
            "value": float(value) if value is not None and pd.notna(value) else None,
            "month": _month(month), "coefficient": coefs[f], "source": meta["source"],
            "series_ids": list(meta["series_ids"]), "slider": dict(meta["slider"]),
        })
    return {
        "id": fitted.model_id,
        "fit_id": fitted.fit_id,
        "name": MODELS[fitted.model_id]["name"],
        "fallback": fitted.model_id != PRIMARY,
        "fallback_reason": sel.reason if fitted.model_id != PRIMARY else None,
        "weighting": "none",
        "base_rate": float(sel.training["y"].mean() * 100.0),
        "sample_start": _month(sel.training.index[0]),
        "heldout": heldout,
        "features": feats,
    }


# ── Public: get metrics (the worker's "recession" item) ──────────────────────

def get_recession_metrics(*, with_model: bool = False):
    """
    Compute all recession risk metrics.
    Returns a dict of serializable values (floats, strings, pd.Series).
    With `with_model`, returns (metrics, FittedModel | None) from the one
    selection and fit: the API worker's "recession" item keeps both, so the
    headline, the scenario scorer, the Desk's provenance and the assistant
    read one fit for one month (outside review, 2026-12-04: two fits in one
    generation could straddle a month turn and serve two models).
    """
    metrics, fitted = _metrics_and_fit()
    return (metrics, fitted) if with_model else metrics


def get_recession_metrics_and_model() -> tuple[dict, FittedModel | None]:
    """The metrics and the fit they were scored with, from one selection on one
    connection, for a caller that keeps both (the Streamlit tab's sensitivity
    panel): cached apart, a fallback switch between the two reads left the
    panel scoring a different model from the headline (Codex A-03)."""
    return _metrics_and_fit()


def _metrics_and_fit() -> tuple[dict, FittedModel | None]:
    empty = _empty_metrics()

    try:
        conn = _get_conn()
        try:
            fitted, sel = fit_model(conn)
            dgs10 = _to_monthly(_load_raw("DGS10", conn))
            dgs2 = _to_monthly(_load_raw("DGS2", conn))
            yield_curve_daily = (_load_raw("DGS10", conn) - _load_raw("DGS2", conn)).dropna()
            hy_oas_full = _to_monthly(_load_raw("BAMLH0A0HYM2", conn, scale=100.0))
            reg_rows = conn.execute(
                "SELECT prob_recession FROM regimes ORDER BY date DESC LIMIT 1"
            ).fetchone()
            macro_recession_signal = float(reg_rows["prob_recession"]) * 100.0 if reg_rows else None
        finally:
            conn.close()  # on every path (verifier V-54)
    except Exception:
        return empty, None

    if fitted is None:
        return {**empty, "model_unavailable_reason": sel.reason}, None

    scoring = sel.scoring
    probs = pd.Series(fitted.predict(scoring) * 100.0, index=scoring.index)
    target = probs.index[-1]
    recession_prob = float(probs.iloc[-1])
    recession_label, recession_color = _classify_prob(recession_prob)
    heldout = _heldout_record(sel.training, fitted.features)
    model = _model_block(fitted, target, heldout)
    bench = nyfed_probability(scoring["curve_3m"])

    # ── 2s10s yield curve (the curve panel's own reading, not a model input) ──
    yc_monthly = (dgs10 - dgs2).dropna()
    today = pd.Timestamp(_today())
    if yc_monthly.empty:
        current_spread_bps = yc_pct_rank = None
        is_inverted = None
        inversion_duration = None
    else:
        current_spread_pct = float(yc_monthly.iloc[-1])
        current_spread_bps = current_spread_pct * 100.0
        is_inverted = current_spread_bps < 0.0
        inversion_duration = 0
        if is_inverted:
            for i in range(len(yc_monthly) - 1, -1, -1):
                if yc_monthly.iloc[i] * 100.0 < 0:
                    inversion_duration += 1
                else:
                    break
        yc_30yr = yc_monthly[yc_monthly.index >= today - pd.DateOffset(years=30)]
        yc_pct_rank = _pct_rank(yc_30yr, current_spread_pct)

    # ── Divergence score (HY percentile vs the regime classifier's odds) ──────
    hy_pct_rank = _pct_rank(hy_oas_full, float(hy_oas_full.iloc[-1])) if not hy_oas_full.empty else None
    if macro_recession_signal is not None and hy_pct_rank is not None:
        divergence_score = float(hy_pct_rank) - macro_recession_signal
        if divergence_score > 20:
            divergence_label, divergence_color = "Markets ahead of macro", "#e67e22"
        elif divergence_score < -20:
            divergence_label, divergence_color = "Macro ahead of markets", "#e67e22"
        else:
            divergence_label, divergence_color = "Aligned", "#2ecc71"
    else:
        divergence_score, divergence_label, divergence_color = 0.0, "Aligned", "#2ecc71"

    training = sel.training
    feature_months = {f["key"]: f["month"] for f in model["features"]}
    read_series = sorted({sid for f in fitted.features for sid in FEATURES[f]["series_ids"]})
    newest_input = max(sel.series_newest[sid] for sid in read_series)
    usrec_served = sel.usrec.reindex(scoring.index).dropna()

    return {
        "recession_prob":           recession_prob,
        "probability_month":        _month(target),
        "inputs_through":           max(feature_months.values()),
        "current_input_months":     feature_months,
        "training_window":          {"start": _month(training.index[0]), "end": _month(training.index[-1])},
        "training_n":               int(len(training)),
        "training_recession_months": int((training["y"] >= 0.5).sum()),
        "training_recessions":      _episodes(training["y"]),
        "recession_label":          recession_label,
        "recession_color":          recession_color,
        "yield_curve_spread":       current_spread_bps,
        "yield_curve_pct_rank":     yc_pct_rank,
        "inversion_duration_months": inversion_duration,
        "is_inverted":              is_inverted,
        "divergence_score":         divergence_score,
        "divergence_label":         divergence_label,
        "divergence_color":         divergence_color,
        # Every scored target month from SAMPLE_START to the newest the stored
        # inputs reach (ahead of today while they are current), dated on the month's last day.
        "recession_prob_series":    pd.Series(probs.to_numpy(), index=_month_end(probs.index)),
        "yield_curve_series":       yield_curve_daily,
        "usrec_series":             pd.Series(usrec_served.to_numpy(), index=_month_end(usrec_served.index)),
        "n_training_samples":       int(len(training)),
        "model_features":           fitted.features,
        "feature_coefficients":     {f["key"]: f["coefficient"] for f in model["features"]},
        "data_as_of":               newest_input.strftime("%Y-%m-%d"),
        "curve_shape":              _load_curve_shape(),
        "model":                    model,
        "band_edges":               list(BAND_EDGES),
        "benchmark": {
            "name": "NY Fed yield-curve method",
            "probability": float(bench.iloc[-1]),
            "target_month": _month(target),
            "method": ("A probit on the same 10y−3m spread 12 months earlier, with the NY Fed's published "
                       f"coefficients ({NYFED_INTERCEPT}, {NYFED_SLOPE})."),
            "series": pd.Series(bench.to_numpy(), index=_month_end(bench.index)),
        },
        "_current_inputs":          {f["key"]: f["value"] for f in model["features"]},
    }, fitted


_OWN_SELECTION = object()


def recession_provenance(fitted=_OWN_SELECTION) -> dict | None:
    """Which months the model's latest score is for and was built from
    (desk/frame-3-api, plan N5), by the model's own selection: the scoring rows
    (every target month from SAMPLE_START whose inputs are stored) and the
    training rows (those with the target too). `probability_month` is the last
    scoring row's month; `feature_months` each input's month for it (its own
    lag before); `inputs_through` the newest of those. None when no model can
    be fitted. `scoring_index` is the scoring rows' dates, which equal the
    served `recession_prob_series` (a test pins it).

    Given `fitted` (the generation's fit, or None when it has none), the
    provenance is that fit's own selection, never a second read of the store
    or the clock; called bare, it selects for itself (a caller outside the
    API worker)."""
    if fitted is _OWN_SELECTION:
        conn = _get_conn()
        try:
            sel = _select(conn)
        finally:
            conn.close()  # on every path (verifier V-54)
        fit_id = None
    elif fitted is None:
        return None
    else:
        sel, fit_id = fitted.sel, fitted.fit_id
    if sel.model_id is None or sel.scoring.empty:
        return None
    last = sel.scoring.index[-1]
    months = {f: _month(last - pd.DateOffset(months=FEATURES[f]["lag"])) for f in MODELS[sel.model_id]["features"]}
    return {
        "probability_month": _month(last),
        "inputs_through": max(months.values()),
        "feature_months": months,
        "model_id": sel.model_id,
        "fit_id": fit_id,
        "fallback": sel.model_id != PRIMARY,
        "fallback_reason": sel.reason if sel.model_id != PRIMARY else None,
        "training": {"start": _month(sel.training.index[0]), "end": _month(sel.training.index[-1])},
        "scoring_index": [d.strftime("%Y-%m-%d") for d in _month_end(sel.scoring.index)],
    }


def _classify_prob(p: float) -> tuple[str, str]:
    lo, hi = BAND_EDGES
    if p < lo:
        return "Low Risk", "#2ecc71"
    elif p < hi:
        return "Elevated", "#e67e22"
    else:
        return "High Risk", "#e74c3c"


def _empty_metrics() -> dict:
    return {
        "recession_prob":            None,
        "probability_month":         None,
        "inputs_through":            None,
        "current_input_months":      {},
        "training_window":           None,
        "training_n":                0,
        "training_recession_months": 0,
        "training_recessions":       [],
        "recession_label":           "No data",
        "recession_color":           "#8b949e",
        "yield_curve_spread":        None,
        "yield_curve_pct_rank":      None,
        "inversion_duration_months": None,
        "is_inverted":               None,
        "divergence_score":          None,
        "divergence_label":          "No data",
        "divergence_color":          "#8b949e",
        "recession_prob_series":     pd.Series(dtype=float),
        "yield_curve_series":        pd.Series(dtype=float),
        "usrec_series":              pd.Series(dtype=float),
        "n_training_samples":        0,
        "model_features":            [],
        "feature_coefficients":      {},
        "data_as_of":                "N/A",
        "curve_shape":               {},
        "model":                     None,
        "band_edges":                list(BAND_EDGES),
        "benchmark":                 None,
        "_current_inputs":           {},
    }


def get_recession_probability() -> float:
    """
    Convenience wrapper — return current recession probability (0–100).
    Calls get_recession_metrics() and extracts the probability value.
    """
    return get_recession_metrics().get("recession_prob", 0.0)

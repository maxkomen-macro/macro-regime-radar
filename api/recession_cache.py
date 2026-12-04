"""api/recession_cache.py — the recession model's results, as the API serves them.

src.analytics.recession.get_recession_metrics() trains a LogisticRegression
in-process on every call (there is no model artifact on disk). Since
fix/prelaunch-1 the background worker (api/worker.py) does that once per
database generation, off the request path: the "recession" item holds the
metrics converted here to JSON-serializable point lists, and the
"recession_model" item the fitted model the sensitivity POST scores against:
the same fit the metrics were scored with (one selection, one month).
Both are rebuilt whenever the database file key moves (B-H1), replacing the
15-minute TTL caches that outlived a swap.

Note: this returns the *recession model's* probability
(src/analytics/recession.py), which is a different number from the regime
classifier's `regimes.prob_recession` column.
"""

from __future__ import annotations

import pandas as pd

_SERIES_KEYS = ("recession_prob_series", "yield_curve_series", "usrec_series")


def _series_to_points(s: pd.Series) -> list[dict]:
    return [
        {"date": idx.strftime("%Y-%m-%d"), "value": float(v)}
        for idx, v in s.items()
        if pd.notna(v)
    ]


def _to_jsonable(metrics: dict) -> dict:
    out = {
        "probability_source": "recession_model",  # not regimes.prob_recession
        # The served model's own inputs, by feature key, at the months the
        # headline reads them (recession model revision, plan v2).
        "current_inputs": dict(metrics.get("_current_inputs") or {}),
    }
    for key, value in metrics.items():
        if key.startswith("_"):
            continue
        out[key] = _series_to_points(value) if key in _SERIES_KEYS else value
    bench = out.get("benchmark")
    if isinstance(bench, dict) and isinstance(bench.get("series"), pd.Series):
        out["benchmark"] = {**bench, "series": _series_to_points(bench["series"])}
    return out


def get_cached_recession_metrics() -> dict:
    from api.worker import get_worker

    return get_worker().result("recession")


def peek_baseline_prob() -> float | None:
    """This request's generation's headline probability, for the sensitivity
    POST's delta readout: the same generation the model came from (the request
    is pinned to one), never a retrain. None before the first generation or
    when the model has no data."""
    from api.worker import get_worker

    gen = get_worker().generation()
    data = gen.results.get("recession") if gen is not None else None
    return data.get("recession_prob") if isinstance(data, dict) else None


# ── Sensitivity scoring (against the generation's fitted model) ──────────────
# The worker fits the served model once per generation
# (src.analytics.recession.FittedModel); the POST only scores against it.


def _get_cached_model():
    from api.worker import get_worker

    return get_worker().result("recession_model")


def score_recession_scenario(inputs: dict[str, float]) -> float | None:
    """Probability (0–100) for one value per feature key of the generation's
    fitted model (`model.features[].key`), each in the feature's own unit.
    The row is assembled BY NAME from the fitted feature order, so no reorder
    can swap inputs. None before the first generation or without a model;
    a KeyError names a key the model reads that `inputs` lacks."""
    from src.analytics.recession import score_inputs

    fitted = _get_cached_model()
    if fitted is None:
        return None
    return score_inputs(fitted, inputs)


def served_fit_id() -> str | None:
    """The id of the generation's fit (FittedModel.fit_id), the one
    /api/recession/probability's model block carries; None without a model."""
    fitted = _get_cached_model()
    return None if fitted is None else fitted.fit_id


def served_feature_keys() -> list[str] | None:
    """The keys the generation's fitted model reads, in its order; None
    without a model."""
    fitted = _get_cached_model()
    return None if fitted is None else list(fitted.features)

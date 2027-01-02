"""The scenario templates' history sentences hold to the stored closes.

Site audit 2026-12-01 #14: the COVID replay said "50% drawdown in 1 month"
beside its own SPX -25% shock; the S&P 500 fell about 34% from the Feb 19,
2020 close to the Mar 23 low. The sentence's figures are checked here against
the ^GSPC closes in `asset_prices`, so a reader can trace every number.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing

import pytest

from api import db
from src.analytics.intelligence import SCENARIOS

needs_db = pytest.mark.skipif(not db.DB_PATH.exists(), reason="macro_radar.db not present")

COVID = SCENARIOS["covid_replay"]["what_happened_then"]


def test_the_covid_sentence_names_its_dates_and_no_fifty_percent_fall():
    assert "50%" not in COVID
    assert re.search(r"fell 34% in a month \(Feb 19 to Mar 23, 2020\)", COVID)
    assert "regained its February high by Aug 18" in COVID


@needs_db
def test_the_covid_sentence_matches_the_stored_sp500_closes():
    with closing(sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)) as conn:
        rows = conn.execute(
            "SELECT date, close FROM asset_prices WHERE symbol = '^GSPC' AND interval = '1d' "
            "AND date BETWEEN '2020-01-01' AND '2020-12-31' ORDER BY date"
        ).fetchall()
    if not rows:
        pytest.skip("no stored ^GSPC closes for 2020")
    closes = {d[:10]: c for d, c in rows}
    peak_day = max((d for d in closes if d < "2020-03-01"), key=closes.get)
    trough_day = min(closes, key=closes.get)
    assert (peak_day, trough_day) == ("2020-02-19", "2020-03-23")
    fall = 1 - closes[trough_day] / closes[peak_day]
    assert round(fall * 100) == 34  # not a probability
    regained = next(d for d in sorted(closes) if d > trough_day and closes[d] >= closes[peak_day])
    assert regained == "2020-08-18"

from pathlib import Path
import os
from dotenv import load_dotenv

# ── Paths ──────────────────────────────────────────────────────────────────
PROJECT_ROOT  = Path(__file__).resolve().parent.parent
DATA_DIR      = PROJECT_ROOT / "data"
RAW_DIR       = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
DB_PATH       = DATA_DIR / "macro_radar.db"

# ── FRED API ───────────────────────────────────────────────────────────────
load_dotenv(PROJECT_ROOT / ".env")
FRED_API_KEY = os.getenv("FRED_API_KEY")

if not FRED_API_KEY:
    raise EnvironmentError("FRED_API_KEY not found in environment or .env file")

# ── FRED Series IDs ────────────────────────────────────────────────────────
SERIES = {
    "growth":       "INDPRO",    # Industrial Production Index (monthly)
    "inflation":    "CPIAUCSL",  # CPI All Urban Consumers (monthly)
    "yield_10y":    "DGS10",     # 10-Year Treasury Constant Maturity Rate (daily)
    "yield_2y":     "DGS2",      # 2-Year Treasury Constant Maturity Rate (daily)
    "unemployment": "UNRATE",    # Unemployment Rate (monthly)
    "vix":          "VIXCLS",    # CBOE Volatility Index (daily → resampled monthly)
}

# ── Fetch window ───────────────────────────────────────────────────────────
LOOKBACK_YEARS = 30

# ── Regime thresholds ─────────────────────────────────────────────────────
ROLLING_WINDOW = 3  # months for trend computation

# ── Signal thresholds ─────────────────────────────────────────────────────
YIELD_CURVE_INVERSION_THRESHOLD = 0.0   # spread < 0 triggers
UNRATE_SPIKE_THRESHOLD          = 0.3   # pp rise over 3 months
UNRATE_SPIKE_WINDOW             = 3     # months
CPI_HOT_THRESHOLD               = 4.0  # YoY %
CPI_COLD_THRESHOLD              = 1.0  # YoY %
VIX_SPIKE_THRESHOLD             = 30.0

# ── Extended FRED Series (Priced Metrics / Trader Pack) ────────────────────
PRICED_SERIES = {
    "fedfunds":      "FEDFUNDS",   # Federal Funds Effective Rate (monthly)
    "sofr":          "SOFR",       # Secured Overnight Financing Rate (daily→monthly)
    "breakeven_5y":  "T5YIE",      # 5-Year Breakeven Inflation Rate (daily→monthly)
    "breakeven_10y": "T10YIE",     # 10-Year Breakeven Inflation Rate (daily→monthly)
    "tips_5y":       "DFII5",      # 5-Year TIPS Yield (daily→monthly)
    "tips_10y":      "DFII10",     # 10-Year TIPS Yield (daily→monthly)
}
SERIES.update(PRICED_SERIES)   # fetch_all_series() picks these up automatically

# ── Credit Spread Series (BAML / ICE BofA OAS indices) ─────────────────────
CREDIT_SERIES = {
    "baml_hy_oas":  "BAMLH0A0HYM2",   # ICE BofA US HY Index OAS (daily, bps)
    "baml_ig_oas":  "BAMLC0A0CM",     # ICE BofA US Corporate Index OAS (daily, bps)
    "baml_ccc_oas": "BAMLH0A3HYC",    # ICE BofA CCC & Lower Rated OAS
    "baml_bb_oas":  "BAMLH0A1HYBB",   # ICE BofA BB US HY Index OAS
    "baml_b_oas":   "BAMLH0A2HYB",    # ICE BofA Single-B US HY Index OAS
}
SERIES.update(CREDIT_SERIES)

# ── Recession Risk Series ───────────────────────────────────────────────────
RECESSION_SERIES = {
    "usrec": "USREC",    # NBER recession indicator (0/1, monthly): the recession model's training target
    "lei":   "USSLIND",  # Philadelphia Fed Leading Index for the US (monthly), discontinued after Feb 2020; kept for the staleness check only
    # Recession model revision (plan v2, approved by the owner 2026-12-02): the 10y-3m spread is the
    # NY Fed's definition, GS10 minus the bond-equivalent TB3MS, both monthly averages (not the daily
    # DGS series every other screen reads); BAA - GS10 is the all-FRED credit input the model falls
    # back to when the Board's excess bond premium file is missing, invalid or stale.
    "gs10_monthly": "GS10",   # 10-Year Treasury Constant Maturity, monthly average
    "tb3ms":        "TB3MS",  # 3-Month Treasury Bill secondary market rate (discount basis), monthly average
    "baa":          "BAA",    # Moody's Seasoned Baa Corporate Bond Yield, monthly average
}
SERIES.update(RECESSION_SERIES)

# Not FRED, so never merged into SERIES: the Federal Reserve Board's excess bond premium, stored as
# raw_series "EBP" by src/fetch_ebp.py (main.py runs it after the FRED fetch). Listed here so the
# freshness registry's parity with this file (tests/test_freshness_state.py) covers it.
BOARD_SERIES = {"ebp": "EBP"}

# The recession model trains on target months from 1973-04 (the excess bond premium starts
# 1973-01; the spread is read 12 months earlier), so these series are fetched from a fixed
# start, not the rolling LOOKBACK_YEARS window that would move their first month forward
# every year. The store keeps older rows either way (the upsert never deletes).
HISTORY_START = {
    "USREC": "1959-01-01",
    "GS10":  "1959-01-01",
    "TB3MS": "1959-01-01",
    "BAA":   "1959-01-01",
}

# ── Polygon API (optional — no raise) ──────────────────────────────────────
POLYGON_API_KEY             = os.getenv("POLYGON_API_KEY")
MARKET_DAILY_BACKFILL_YEARS = int(os.getenv("MARKET_DAILY_BACKFILL_YEARS", "10"))


# ── Secret helper (Streamlit Cloud → st.secrets, CI/local → os.environ) ───────
def get_secret(key: str) -> str:
    try:
        import streamlit as st
        return st.secrets.get(key, os.environ.get(key, ""))
    except Exception:
        return os.environ.get(key, "")


# ── News & AI API keys (Phase 11) ──────────────────────────────────────────────
FINNHUB_API_KEY    = get_secret("FINNHUB_API_KEY")
NEWS_API_KEY       = get_secret("NEWS_API_KEY")
ANTHROPIC_API_KEY  = get_secret("ANTHROPIC_API_KEY")
PERPLEXITY_API_KEY = get_secret("PERPLEXITY_API_KEY")

# ── Output paths ───────────────────────────────────────────────────────────
OUTPUT_DIR         = PROJECT_ROOT / "output"
PLAYBOOK_JSON_PATH = OUTPUT_DIR / "playbook.json"

import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent


def _load_secrets_toml() -> None:
    """Copy keys from .streamlit/secrets.toml into os.environ if unset.

    Lets `python main.py` run in a fresh terminal without manual `export`
    commands. CI-provided env vars win — we only fill missing keys.
    """
    try:
        import tomllib
    except ImportError:
        return
    path = PROJECT_ROOT / ".streamlit" / "secrets.toml"
    if not path.exists():
        return
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except Exception:
        return
    for key in (
        "FINNHUB_API_KEY", "NEWS_API_KEY",
        "ANTHROPIC_API_KEY", "PERPLEXITY_API_KEY",
        "FRED_API_KEY", "POLYGON_API_KEY",
    ):
        val = data.get(key)
        if isinstance(val, str) and val and not os.environ.get(key):
            os.environ[key] = val


# Load local secrets BEFORE importing src.config (which asserts FRED_API_KEY).
_load_secrets_toml()
load_dotenv(PROJECT_ROOT / ".env")

from src.database    import init_db
from src.db_helpers  import ensure_news_table
from src.migrate     import run_migration
from src.fetch_data  import fetch_all_series
from src import regime
from src import signals
from src.config import DB_PATH


# The one-time rename of monthly GS10/GS2 rows to DGS10/DGS2 (`_migrate_gs_series`) ran
# on every refresh until the recession model revision (plan v2, 2026-12-02): the model now
# stores FRED's monthly GS10 under its own id, which that rename would have folded into the
# daily DGS10 history (or failed on the primary key). The store has held no GS10/GS2 rows
# since the rename first ran, so removing it changes no stored row.


def main():
    print("=" * 60)
    print("  Macro Regime Radar")
    print("=" * 60)

    print("\n[1/5] Initializing database...")
    init_db()
    ensure_news_table()
    run_migration()

    print("\n[2/5] Fetching data from FRED...")
    series_dict = fetch_all_series()

    # The recession model's excess bond premium (Federal Reserve Board, not FRED). A failure
    # keeps the stored history and is recorded in source_watermarks; the refresh goes on.
    from src.fetch_ebp import refresh as refresh_ebp
    from src.utils.db import get_connection
    conn = get_connection()
    try:
        ebp = refresh_ebp(conn)
    finally:
        conn.close()
    if ebp["ok"]:
        print(f"[ebp] Stored {ebp['rows']} months of the excess bond premium, {ebp['first'][:7]} to {ebp['last'][:7]}.")
    else:
        print(f"[ebp] WARNING: excess bond premium not updated ({ebp['reason']}); the stored history is kept.", file=sys.stderr)

    print("\n[3/5] Computing regime classifications...")
    regime_df = regime.run(series_dict)

    print("\n[4/5] Detecting macro signals...")
    signals.run(series_dict)

    print("\n[5/5] Refreshing news feed...")
    from src.analytics.news import fetch_and_store_news
    try:
        n = fetch_and_store_news(str(DB_PATH), {
            "finnhub_key":    os.environ.get("FINNHUB_API_KEY", ""),
            "newsapi_key":    os.environ.get("NEWS_API_KEY", ""),
            "anthropic_key":  os.environ.get("ANTHROPIC_API_KEY", ""),
            "perplexity_key": os.environ.get("PERPLEXITY_API_KEY", ""),
        })
        print(f"[news] Stored {n} new headlines.")
    except Exception as exc:
        print(f"[news] WARNING: news refresh failed: {exc}", file=sys.stderr)

    latest = regime_df.iloc[-1]
    print("\n" + "=" * 60)
    print(f"  Current Regime:    {latest['label']}")
    print(f"  Confidence:        {latest['confidence']:.1%}")
    print(f"  As of:             {latest['date']}")
    print("=" * 60)


if __name__ == "__main__":
    main()

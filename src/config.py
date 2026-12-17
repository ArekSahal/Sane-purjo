"""Central place for reading secrets and connection settings from the environment.

Values are loaded from a `.env` file at the repository root (see `.env.example`)
or from the real process environment. Nothing secret should ever be hardcoded.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# Load the repo-root .env regardless of which directory a script is run from.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def require_env(name):
    """Return an environment variable or fail with a helpful message."""
    value = os.getenv(name)
    if not value:
        raise RuntimeError(
            f"Missing environment variable {name}. "
            "Copy .env.example to .env and fill it in."
        )
    return value


_supabase_client = None


def get_supabase_client():
    """Create (once) and return a Supabase client from SUPABASE_URL / SUPABASE_KEY."""
    global _supabase_client
    if _supabase_client is None:
        from supabase import create_client

        _supabase_client = create_client(
            require_env("SUPABASE_URL"), require_env("SUPABASE_KEY")
        )
    return _supabase_client


_binance_client = None


def get_binance_client():
    """Binance client used for historical market data in backtests.

    Public kline data does not need keys, so BINANCE_API_KEY / BINANCE_API_SECRET
    are optional here. BINANCE_TLD defaults to "us" (binance.us), matching the
    original behaviour.
    """
    global _binance_client
    if _binance_client is None:
        from binance import Client

        _binance_client = Client(
            os.getenv("BINANCE_API_KEY"),
            os.getenv("BINANCE_API_SECRET"),
            tld=os.getenv("BINANCE_TLD", "us"),
        )
    return _binance_client


def get_postgres_dsn():
    """Connection string for the legacy Postgres database used by visualisation.py."""
    return require_env("POSTGRES_DSN")

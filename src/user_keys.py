"""Per-user Binance credentials, read from environment variables.

Add users by listing their ids in MAD_PURJO_USERS (comma separated), then set
for each id (upper-cased):
    <ID>_NAME, <ID>_BINANCE_API_KEY, <ID>_BINANCE_API_SECRET
Example: MAD_PURJO_USERS=user1 with USER1_NAME, USER1_BINANCE_API_KEY, ...
"""
import os

import config  # noqa: F401  (loads .env)


def get_available_users():
    """Return a list of configured user ids that have Binance keys set."""
    ids = [u.strip() for u in os.getenv("MAD_PURJO_USERS", "").split(",") if u.strip()]
    return [u for u in ids if get_user_config(u)]


def get_user_config(user_id):
    """Get configuration for a specific user, or None if keys are missing."""
    prefix = user_id.upper()
    api_key = os.getenv(f"{prefix}_BINANCE_API_KEY")
    secret = os.getenv(f"{prefix}_BINANCE_API_SECRET")
    if not api_key or not secret:
        return None
    return {
        "name": os.getenv(f"{prefix}_NAME", user_id),
        "binance_api_key": api_key,
        "binance_secret_key": secret,
    }

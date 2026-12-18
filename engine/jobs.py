"""Scheduled work for the app, run by GitHub Actions (.github/workflows/app-jobs.yml).

    python -m engine.jobs daily     # every strategy + every paper portfolio
    python -m engine.jobs process   # only new strategies and new paper portfolios

For each strategy it downloads prices, re-runs the backtest up to the latest
close, stores the results and today's recommendation, then moves every paper
portfolio that follows the strategy.

Needs SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (the service role key
bypasses row level security, so it only lives in GitHub secrets).
"""

import argparse
import logging
import os
import sys
import traceback
from datetime import datetime, timezone

import pandas as pd

from .data import fetch_closes, fetch_shares, fx_rate, today_utc
from .runner import StrategyDataError, paper_step, run_strategy
from .spec import MARKETS, SpecError, benchmark_for, uses_market_cap, validate_spec, warmup_bars

log = logging.getLogger("engine.jobs")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json_safe(value):
    """NaN is not valid JSON; store it as null."""
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


class SupabaseDB:
    """The few queries the jobs need."""

    def __init__(self, client=None):
        if client is None:
            from supabase import create_client

            url = os.environ["SUPABASE_URL"]
            key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
            client = create_client(url, key)
        self.c = client

    def strategies(self, mode):
        q = self.c.table("strategies").select("id,user_id,name,spec,status,market")
        if mode == "process":
            q = q.eq("status", "pending")
        return q.execute().data or []

    def strategies_by_id(self, ids):
        if not ids:
            return []
        return self.c.table("strategies").select("id,user_id,name,spec,status,market").in_("id", list(ids)).execute().data or []

    def portfolios(self, mode):
        q = self.c.table("paper_portfolios").select("*")
        q = q.eq("status", "pending") if mode == "process" else q.in_("status", ["pending", "active"])
        return q.execute().data or []

    def update_strategy(self, sid, fields):
        self.c.table("strategies").update(_json_safe(fields)).eq("id", sid).execute()

    def upsert_recommendation(self, row):
        self.c.table("recommendations").upsert(_json_safe(row), on_conflict="strategy_id,as_of").execute()

    def update_portfolio(self, pid, fields):
        self.c.table("paper_portfolios").update(_json_safe(fields)).eq("id", pid).execute()

    def insert_trades(self, rows):
        if rows:
            self.c.table("paper_trades").insert(_json_safe(rows)).execute()

    def upsert_snapshot(self, row):
        self.c.table("paper_snapshots").upsert(_json_safe(row), on_conflict="portfolio_id,date").execute()


def run_jobs(db, mode="daily", fetch=fetch_closes, fx=fx_rate, today=None, fetch_share_counts=fetch_shares):
    today = pd.Timestamp(today) if today is not None else today_utc()
    portfolios = db.portfolios(mode)
    strategies = {s["id"]: s for s in db.strategies(mode)}
    wanted = {p["strategy_id"] for p in portfolios if p.get("strategy_id")} - set(strategies)
    strategies.update({s["id"]: s for s in db.strategies_by_id(wanted)})
    summary = {"strategies_ok": 0, "strategies_failed": 0, "portfolios_updated": 0, "portfolios_failed": 0}

    # 1. Validate specs.
    specs = {}
    for sid, s in strategies.items():
        try:
            specs[sid] = validate_spec(s["spec"])
        except SpecError as exc:
            db.update_strategy(sid, {"status": "error", "error": f"The rules can't be run: {exc}", "last_run_at": _now()})
            summary["strategies_failed"] += 1

    # 2. Download prices once per market.
    by_market = {}
    for sid, spec in specs.items():
        m = by_market.setdefault(spec["market"], {"tickers": set(), "start": today, "cap_tickers": set()})
        m["tickers"].update(spec["universe"])
        if uses_market_cap(spec):
            m["cap_tickers"].update(spec["universe"])
        m["tickers"].add(benchmark_for(spec))
        start = today - pd.DateOffset(years=spec["backtest_years"]) - pd.Timedelta(days=int(warmup_bars(spec) * 1.6) + 10)
        m["start"] = min(m["start"], start)
    prices = {}
    for market, m in by_market.items():
        try:
            prices[market] = fetch(market, sorted(m["tickers"]), m["start"], today=today)
        except Exception as exc:  # noqa: BLE001 - one market failing must not stop the others
            log.error("Price download failed for %s: %s", market, exc)
            prices[market] = exc
    shares = {}
    for market, m in by_market.items():
        if m["cap_tickers"]:
            try:
                shares[market] = fetch_share_counts(market, sorted(m["cap_tickers"]), m["start"])
            except Exception as exc:  # noqa: BLE001 - strategies then report missing share counts
                log.error("Share-count download failed for %s: %s", market, exc)

    # 3. Run every strategy.
    runs = {}
    for sid, spec in specs.items():
        s = strategies[sid]
        data = prices.get(spec["market"])
        try:
            if isinstance(data, Exception) or data is None or data.empty:
                raise StrategyDataError(f"Could not download {MARKETS[spec['market']]['label']} prices right now.")
            bench_symbol = benchmark_for(spec)
            bench = data[bench_symbol] if bench_symbol in data.columns else None
            run = run_strategy(spec, data, bench, today=today, shares=shares.get(spec["market"]))
        except Exception as exc:  # noqa: BLE001
            log.warning("Strategy %s failed: %s", sid, exc)
            if not isinstance(exc, (StrategyDataError, SpecError)):
                traceback.print_exc()
            fields = {"error": str(exc), "last_run_at": _now()}
            if s.get("status") != "ready":  # keep showing old results if a daily refresh fails
                fields["status"] = "error"
            db.update_strategy(sid, fields)
            summary["strategies_failed"] += 1
            continue
        runs[sid] = run
        rec = run["recommendation"]
        db.update_strategy(sid, {
            "status": "ready", "error": None, "last_run_at": _now(),
            "backtest": {k: run[k] for k in ("metrics", "equity_curve", "benchmark_symbol", "benchmark_metrics",
                                             "benchmark_curve", "backtest_start", "backtest_end", "warnings",
                                             "recent_trades")},
            "recommendation": rec,
        })
        db.upsert_recommendation({"strategy_id": sid, "user_id": s["user_id"], **rec})
        summary["strategies_ok"] += 1

    # 4. Move paper portfolios.
    fx_cache = {}
    for p in portfolios:
        run = runs.get(p.get("strategy_id"))
        if run is None:
            continue
        spec = specs[p["strategy_id"]]
        native = MARKETS[spec["market"]]["currency"]
        try:
            key = (native, p["currency"])
            if key not in fx_cache:
                fx_cache[key] = fx(native, p["currency"])
            step = paper_step({**p, "market": spec["market"]}, run, fx_cache[key])
            if step is None:
                continue
            updates, trades, snapshot = step
            db.insert_trades([{**t, "portfolio_id": p["id"], "user_id": p["user_id"]} for t in trades])
            db.update_portfolio(p["id"], {**updates, "error": None})
            db.upsert_snapshot({**snapshot, "portfolio_id": p["id"], "user_id": p["user_id"]})
            summary["portfolios_updated"] += 1
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            db.update_portfolio(p["id"], {"error": str(exc)})
            summary["portfolios_failed"] += 1
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["daily", "process"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    summary = run_jobs(SupabaseDB(), args.mode)
    print(summary)
    return 1 if summary["strategies_ok"] == 0 and summary["strategies_failed"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())

"""No-code strategy builder: pick assets and a rule template, backtest it against buy-and-hold."""
import os
from datetime import datetime

from flask import Blueprint, jsonify, request, send_from_directory

from strategy_templates import TEMPLATES, run_strategy_backtest

builder = Blueprint("builder", __name__)

MAX_ASSETS = 20
MAX_YEARS = 25

# GUESS: a starter list so people don't need to know ticker symbols. Any Yahoo Finance symbol works.
SUGGESTED_ASSETS = [
    {"ticker": "SPY", "name": "S&P 500 ETF"},
    {"ticker": "QQQ", "name": "Nasdaq-100 ETF"},
    {"ticker": "VT", "name": "Total World Stock ETF"},
    {"ticker": "TLT", "name": "20+ Year Treasury ETF"},
    {"ticker": "GLD", "name": "Gold ETF"},
    {"ticker": "AAPL", "name": "Apple"},
    {"ticker": "MSFT", "name": "Microsoft"},
    {"ticker": "GOOGL", "name": "Alphabet"},
    {"ticker": "AMZN", "name": "Amazon"},
    {"ticker": "NVDA", "name": "Nvidia"},
    {"ticker": "BTC-USD", "name": "Bitcoin"},
    {"ticker": "ETH-USD", "name": "Ethereum"},
]


def _demo_mode():
    return os.getenv("MAD_PURJO_DEMO_DATA", "").lower() in ("1", "true", "yes")


@builder.route("/builder")
def builder_page():
    return send_from_directory("static", "builder.html")


@builder.route("/api/strategy-templates", methods=["GET"])
def list_templates():
    templates = [
        {"key": key, "name": t["name"], "description": t["description"], "params": t["params"]}
        for key, t in TEMPLATES.items()
    ]
    return jsonify({"templates": templates, "suggested_assets": SUGGESTED_ASSETS, "demo_data": _demo_mode()})


def _parse_request(body):
    template = body.get("template")
    if template not in TEMPLATES:
        raise ValueError("Choose a strategy template.")
    assets = body.get("assets") or []
    if not isinstance(assets, list):
        raise ValueError("Assets must be a list of ticker symbols.")
    assets = [str(a).strip().upper() for a in assets if str(a).strip()]
    if len(assets) > MAX_ASSETS:
        raise ValueError(f"Pick at most {MAX_ASSETS} assets.")

    params = {}
    raw = body.get("params") or {}
    for spec in TEMPLATES[template]["params"]:
        value = raw.get(spec["key"])
        if value in (None, ""):
            continue
        if spec["type"] == "int":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{spec['label']} must be a whole number.")
            if "min" in spec and value < spec["min"]:
                raise ValueError(f"{spec['label']} must be at least {spec['min']}.")
        elif spec["type"] == "choice":
            if value not in spec["choices"]:
                raise ValueError(f"{spec['label']} must be one of {', '.join(spec['choices'])}.")
        elif spec["type"] == "weights":
            if not isinstance(value, dict):
                raise ValueError("Weights must map each asset to a percentage.")
            try:
                value = {str(k).strip().upper(): float(v) for k, v in value.items() if v not in (None, "")}
            except (TypeError, ValueError):
                raise ValueError("Weights must be numbers.")
            if any(v < 0 for v in value.values()):
                raise ValueError("Weights can't be negative.")
            value = {k: v for k, v in value.items() if k in assets and v > 0}
            if not value:
                continue  # fall back to equal weights
        params[spec["key"]] = value

    try:
        start = datetime.strptime(body.get("start_date", ""), "%Y-%m-%d")
        end = datetime.strptime(body.get("end_date", ""), "%Y-%m-%d")
    except ValueError:
        raise ValueError("Dates must look like 2020-01-31.")
    if end <= start:
        raise ValueError("The end date must be after the start date.")
    if (end - start).days > MAX_YEARS * 366:
        raise ValueError(f"Keep the period under {MAX_YEARS} years.")
    if end > datetime.now():
        raise ValueError("The end date can't be in the future.")

    try:
        capital = float(body.get("initial_capital") or 10000)
    except (TypeError, ValueError):
        raise ValueError("Starting capital must be a number.")
    if capital <= 0:
        raise ValueError("Starting capital must be more than zero.")
    return template, assets, params, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"), capital


@builder.route("/api/backtests", methods=["POST"])
def run_backtest():
    body = request.get_json(silent=True) or {}
    try:
        template, assets, params, start, end, capital = _parse_request(body)
        provider_factory = None
        if _demo_mode():
            from demo_data import FakeProvider
            provider_factory = lambda tickers, s, e: FakeProvider(tickers, s, e)
        result = run_strategy_backtest(template, assets, params, start, end,
                                       initial_capital=capital, provider_factory=provider_factory)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # data download failures etc.
        return jsonify({"error": f"The backtest failed: {e}"}), 500
    result["demo_data"] = _demo_mode()
    result["template_name"] = TEMPLATES[template]["name"]
    return jsonify(result)

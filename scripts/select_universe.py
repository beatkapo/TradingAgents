#!/usr/bin/env python3
"""Propose the frozen paper-trading universe.

For each target sector, rank liquid S&P 500 candidates by their median daily
dollar volume (close * volume) over the last 60 trading sessions and keep the
leader. Optionally verify each winner is tradable on Alpaca PAPER when the
ALPACA_PAPER_API_KEY / ALPACA_PAPER_SECRET_KEY env vars are set.

The output is a proposal: the list is frozen only after the user approves it.

Usage:
    python3 scripts/select_universe.py [--sessions 60] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
from decimal import Decimal

import requests
import yfinance as yf

PAPER_BASE_URL = "https://paper-api.alpaca.markets"

# Large, liquid S&P 500 names per target sector. Candidates, not the result.
CANDIDATES = {
    "Information Technology": ["AAPL", "MSFT", "NVDA", "AVGO", "ORCL"],
    "Health Care": ["LLY", "UNH", "JNJ", "ABBV", "MRK"],
    "Financials": ["JPM", "V", "MA", "BAC", "WFC"],
    "Consumer Staples": ["WMT", "COST", "PG", "KO", "PEP"],
    "Industrials": ["GE", "CAT", "RTX", "BA", "HON"],
}


def median_dollar_volume(symbol: str, sessions: int) -> Decimal | None:
    history = yf.Ticker(symbol).history(period=f"{sessions * 2}d")
    if history.empty:
        return None
    dollar_volume = (history["Close"] * history["Volume"]).tail(sessions)
    if dollar_volume.empty:
        return None
    return Decimal(str(dollar_volume.median()))


def paper_tradable(symbol: str) -> bool | None:
    key = os.environ.get("ALPACA_PAPER_API_KEY")
    secret = os.environ.get("ALPACA_PAPER_SECRET_KEY")
    if not key or not secret:
        return None
    response = requests.get(
        f"{PAPER_BASE_URL}/v2/assets/{symbol}",
        headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
        timeout=20,
    )
    if response.status_code != 200:
        return False
    asset = response.json()
    return bool(asset.get("status") == "active" and asset.get("tradable"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sessions", type=int, default=60)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    proposal: dict[str, dict] = {}
    for sector, symbols in CANDIDATES.items():
        ranked: list[tuple[str, Decimal]] = []
        for symbol in symbols:
            median = median_dollar_volume(symbol, args.sessions)
            if median is not None:
                ranked.append((symbol, median))
        ranked.sort(key=lambda item: item[1], reverse=True)
        if not ranked:
            continue
        winner, volume = ranked[0]
        proposal[sector] = {
            "symbol": winner,
            "median_daily_dollar_volume": f"${volume:,.0f}",
            "paper_tradable": paper_tradable(winner),
            "ranking": [(s, f"${v:,.0f}") for s, v in ranked],
        }

    if args.json:
        print(json.dumps(proposal, indent=2))
    else:
        for sector, info in proposal.items():
            tradable = info["paper_tradable"]
            mark = "?" if tradable is None else ("OK" if tradable else "NOT TRADABLE")
            print(f"{sector}: {info['symbol']}  {info['median_daily_dollar_volume']}  [{mark}]")


if __name__ == "__main__":
    main()

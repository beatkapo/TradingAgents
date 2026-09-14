"""Deterministic Alpaca PAPER execution for TradingAgents.

This module deliberately refuses non-paper endpoints. LLM output is only an input
signal; position sizing and every risk check are deterministic Python code.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
import os
from typing import Any

import requests

PAPER_BASE_URL = "https://paper-api.alpaca.markets"
TRADEABLE_RATINGS = {"Buy", "Overweight", "Underweight", "Sell"}


class PaperOnlyError(ValueError):
    """Raised when configuration could reach a live brokerage endpoint."""


class RiskRejected(RuntimeError):
    """Raised when a deterministic risk rule blocks an order."""


@dataclass(frozen=True)
class RiskLimits:
    max_position_pct: Decimal = Decimal("0.10")
    max_positions: int = 10
    daily_stop_pct: Decimal = Decimal("0.02")
    min_order_notional: Decimal = Decimal("10")

    def __post_init__(self) -> None:
        if not Decimal("0") < self.max_position_pct <= Decimal("1"):
            raise ValueError("max_position_pct must be in (0, 1]")
        if self.max_positions < 1:
            raise ValueError("max_positions must be positive")
        if not Decimal("0") < self.daily_stop_pct < Decimal("1"):
            raise ValueError("daily_stop_pct must be in (0, 1)")


@dataclass(frozen=True)
class PortfolioSnapshot:
    equity: Decimal
    last_equity: Decimal
    buying_power: Decimal
    positions: dict[str, Decimal]

    @property
    def daily_return(self) -> Decimal:
        if self.last_equity <= 0:
            return Decimal("0")
        return (self.equity - self.last_equity) / self.last_equity


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: str
    notional: Decimal
    rating: str
    report: str


class AlpacaPaperClient:
    """Small Alpaca Trading API client locked to paper-api.alpaca.markets."""

    def __init__(self, api_key: str, secret_key: str, base_url: str = PAPER_BASE_URL):
        normalized = base_url.rstrip("/")
        if normalized != PAPER_BASE_URL:
            raise PaperOnlyError(f"Only {PAPER_BASE_URL} is allowed")
        if not api_key or not secret_key:
            raise ValueError("Alpaca paper API key and secret are required")
        self.base_url = normalized
        self.session = requests.Session()
        self.session.headers.update(
            {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": secret_key}
        )

    @classmethod
    def from_env(cls) -> "AlpacaPaperClient":
        return cls(
            os.environ["ALPACA_PAPER_API_KEY"],
            os.environ["ALPACA_PAPER_SECRET_KEY"],
            os.getenv("ALPACA_PAPER_BASE_URL", PAPER_BASE_URL),
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self.session.request(method, f"{self.base_url}{path}", timeout=20, **kwargs)
        response.raise_for_status()
        return response.json()

    def portfolio(self) -> PortfolioSnapshot:
        account = self._request("GET", "/v2/account")
        positions = self._request("GET", "/v2/positions")
        return PortfolioSnapshot(
            equity=Decimal(account["equity"]),
            last_equity=Decimal(account["last_equity"]),
            buying_power=Decimal(account["buying_power"]),
            positions={p["symbol"].upper(): Decimal(p["market_value"]) for p in positions},
        )

    def submit(self, intent: OrderIntent) -> dict[str, Any]:
        payload = {
            "symbol": intent.symbol,
            "side": intent.side,
            "type": "market",
            "time_in_force": "day",
            "notional": str(intent.notional),
            "client_order_id": f"tradingagents-{intent.symbol.lower()}-{intent.side}",
        }
        return self._request("POST", "/v2/orders", json=payload)


class PaperExecutor:
    def __init__(self, client: AlpacaPaperClient, limits: RiskLimits | None = None):
        self.client = client
        self.limits = limits or RiskLimits()

    def plan(self, symbol: str, rating: str, report: str = "") -> OrderIntent | None:
        if rating in {"Hold", "REVIEW"}:
            return None
        if rating not in TRADEABLE_RATINGS:
            raise RiskRejected(f"Unknown rating: {rating}")

        snapshot = self.client.portfolio()
        if snapshot.daily_return <= -self.limits.daily_stop_pct:
            raise RiskRejected("Daily loss stop reached")

        symbol = symbol.upper().strip()
        current = snapshot.positions.get(symbol, Decimal("0"))
        side = "buy" if rating in {"Buy", "Overweight"} else "sell"

        if side == "buy" and symbol not in snapshot.positions:
            if len(snapshot.positions) >= self.limits.max_positions:
                raise RiskRejected("Maximum number of positions reached")

        target = snapshot.equity * self.limits.max_position_pct
        capacity = target - abs(current) if side == "buy" else abs(current)
        notional = min(capacity, snapshot.buying_power if side == "buy" else capacity)
        notional = notional.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if notional < self.limits.min_order_notional:
            return None

        return OrderIntent(symbol, side, notional, rating, report)

    def execute(self, symbol: str, rating: str, report: str = "") -> dict[str, Any] | None:
        intent = self.plan(symbol, rating, report)
        return None if intent is None else self.client.submit(intent)

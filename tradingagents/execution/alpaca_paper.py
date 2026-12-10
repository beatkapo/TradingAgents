"""Deterministic Alpaca PAPER execution for TradingAgents.

This module deliberately refuses non-paper endpoints. LLM output is only an input
signal; position sizing and every risk check are deterministic Python code.

Safety semantics (kept intentionally simple and testable):

- Paper-only: the client rejects every base URL except the Alpaca paper host.
- The daily stop blocks only risk-INCREASING orders (buys). Sells and exits are
  always allowed so a bad day can never lock the portfolio into its positions.
- Sizing is checked against free cash minus exposure already reserved by open
  buy orders, never against Alpaca's (margin-inflated) buying power.
- Sells use the real available quantity of the position; selling more than is
  held is impossible, so the adapter can never open a short.
- client_order_id is deterministic per (session, symbol, side, version) and is
  reconciled against Alpaca before submitting: a retry of the same decision run
  returns the existing order instead of duplicating it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
import os
from typing import Any
from zoneinfo import ZoneInfo

import requests

PAPER_BASE_URL = "https://paper-api.alpaca.markets"
NY_TZ = ZoneInfo("America/New_York")
TRADEABLE_RATINGS = {"Buy", "Overweight", "Underweight", "Sell"}
BUY_RATINGS = {"Buy", "Overweight"}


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
class Position:
    """An open long position. qty_available excludes shares already reserved
    by a pending sell order, so it is the most we can sell right now."""

    qty_available: Decimal
    market_value: Decimal


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Account state the risk rules are evaluated against.

    reserved_buys maps symbol -> notional already committed by open buy orders.
    free_cash is what new buys may actually use; buying_power is never used
    because the paper account grants margin we do not want to touch.
    """

    equity: Decimal
    last_equity: Decimal
    cash: Decimal
    positions: dict[str, Position] = field(default_factory=dict)
    reserved_buys: dict[str, Decimal] = field(default_factory=dict)

    @property
    def daily_return(self) -> Decimal:
        if self.last_equity <= 0:
            return Decimal("0")
        return (self.equity - self.last_equity) / self.last_equity

    @property
    def free_cash(self) -> Decimal:
        reserved = sum(self.reserved_buys.values(), Decimal("0"))
        free = self.cash - reserved
        return free if free > 0 else Decimal("0")

    def exposure(self, symbol: str) -> Decimal:
        """Current market value plus notional reserved by open buys."""
        position = self.positions.get(symbol)
        held = position.market_value if position else Decimal("0")
        return held + self.reserved_buys.get(symbol, Decimal("0"))


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: str
    rating: str
    report: str
    client_order_id: str
    notional: Decimal | None = None  # buys are sized by notional
    qty: Decimal | None = None  # sells use the real available quantity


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

    def _request(self, method: str, path: str, allow_404: bool = False, **kwargs: Any) -> Any:
        response = self.session.request(method, f"{self.base_url}{path}", timeout=20, **kwargs)
        if allow_404 and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _reserved_notional(order: dict[str, Any]) -> Decimal:
        """Notional an open buy order still commits. Our own orders are
        notional market orders; foreign orders fall back to limit*qty."""
        if order.get("notional"):
            return Decimal(str(order["notional"]))
        if order.get("limit_price") and order.get("qty"):
            return Decimal(str(order["limit_price"])) * Decimal(str(order["qty"]))
        return Decimal("0")

    def portfolio(self) -> PortfolioSnapshot:
        account = self._request("GET", "/v2/account")
        positions = self._request("GET", "/v2/positions")
        open_orders = self._request("GET", "/v2/orders", params={"status": "open"})
        reserved: dict[str, Decimal] = {}
        for order in open_orders:
            if order.get("side") != "buy":
                continue
            symbol = str(order["symbol"]).upper()
            reserved[symbol] = reserved.get(symbol, Decimal("0")) + self._reserved_notional(order)
        return PortfolioSnapshot(
            equity=Decimal(str(account["equity"])),
            last_equity=Decimal(str(account["last_equity"])),
            cash=Decimal(str(account["cash"])),
            positions={
                str(p["symbol"]).upper(): Position(
                    qty_available=Decimal(str(p.get("qty_available", p["qty"]))),
                    market_value=Decimal(str(p["market_value"])),
                )
                for p in positions
            },
            reserved_buys=reserved,
        )

    def get_order_by_client_id(self, client_order_id: str) -> dict[str, Any] | None:
        return self._request(
            "GET", f"/v2/orders:by_client_order_id/{client_order_id}", allow_404=True
        )

    def submit(self, intent: OrderIntent) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "symbol": intent.symbol,
            "side": intent.side,
            "type": "market",
            "time_in_force": "day",
            "client_order_id": intent.client_order_id,
        }
        if intent.side == "buy":
            if intent.notional is None:
                raise ValueError("Buy intents are sized by notional")
            payload["notional"] = str(intent.notional)
        else:
            if intent.qty is None:
                raise ValueError("Sell intents use the real available quantity")
            payload["qty"] = str(intent.qty)
        return self._request("POST", "/v2/orders", json=payload)


class PaperExecutor:
    """Turns a portfolio-manager rating into at most one paper order per run."""

    def __init__(
        self,
        client: AlpacaPaperClient,
        limits: RiskLimits | None = None,
        order_version: int = 1,
    ):
        self.client = client
        self.limits = limits or RiskLimits()
        if order_version < 1:
            raise ValueError("order_version must be >= 1")
        self.order_version = order_version

    @staticmethod
    def default_session_id(now: datetime | None = None) -> str:
        """One decision run per New York trading day."""
        now = now or datetime.now(NY_TZ)
        return now.astimezone(NY_TZ).strftime("%Y%m%d")

    def client_order_id(self, session_id: str, symbol: str, side: str) -> str:
        return f"ta-{session_id}-{symbol.lower()}-{side}-v{self.order_version}"

    def plan(
        self,
        symbol: str,
        rating: str,
        report: str = "",
        session_id: str | None = None,
        snapshot: PortfolioSnapshot | None = None,
    ) -> OrderIntent | None:
        if rating in {"Hold", "REVIEW"}:
            return None
        if rating not in TRADEABLE_RATINGS:
            raise RiskRejected(f"Unknown rating: {rating}")

        session_id = session_id or self.default_session_id()
        snapshot = snapshot or self.client.portfolio()
        symbol = symbol.upper().strip()
        side = "buy" if rating in BUY_RATINGS else "sell"
        order_id = self.client_order_id(session_id, symbol, side)

        if side == "sell":
            # Exits are always allowed, even past the daily stop. Selling the
            # available quantity can never create or enlarge a short.
            position = snapshot.positions.get(symbol)
            qty = position.qty_available if position else Decimal("0")
            qty = qty.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
            if qty <= 0:
                return None
            return OrderIntent(symbol, side, rating, report, order_id, qty=qty)

        # Buys: the daily stop blocks only risk-increasing orders.
        if snapshot.daily_return <= -self.limits.daily_stop_pct:
            raise RiskRejected("Daily loss stop reached: only risk-reducing orders allowed")

        open_symbols = set(snapshot.positions) | set(snapshot.reserved_buys)
        if symbol not in open_symbols and len(open_symbols) >= self.limits.max_positions:
            raise RiskRejected("Maximum number of positions reached")

        capacity = snapshot.equity * self.limits.max_position_pct - snapshot.exposure(symbol)
        notional = min(capacity, snapshot.free_cash)
        notional = notional.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if notional < self.limits.min_order_notional:
            return None
        return OrderIntent(symbol, side, rating, report, order_id, notional=notional)

    def execute(
        self,
        symbol: str,
        rating: str,
        report: str = "",
        session_id: str | None = None,
    ) -> dict[str, Any] | None:
        intent = self.plan(symbol, rating, report, session_id)
        if intent is None:
            return None
        # Idempotent retry: if this decision run already produced an order,
        # return it instead of submitting a duplicate.
        existing = self.client.get_order_by_client_id(intent.client_order_id)
        if existing is not None:
            return existing
        return self.client.submit(intent)

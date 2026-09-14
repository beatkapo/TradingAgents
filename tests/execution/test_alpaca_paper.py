from decimal import Decimal

import pytest

from tradingagents.execution.alpaca_paper import (
    AlpacaPaperClient,
    PaperExecutor,
    PaperOnlyError,
    PortfolioSnapshot,
    RiskLimits,
    RiskRejected,
)


class FakeClient:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.submitted = []

    def portfolio(self):
        return self.snapshot

    def submit(self, intent):
        self.submitted.append(intent)
        return {"status": "accepted"}


def snapshot(**overrides):
    values = dict(
        equity=Decimal("10000"),
        last_equity=Decimal("10000"),
        buying_power=Decimal("5000"),
        positions={},
    )
    values.update(overrides)
    return PortfolioSnapshot(**values)


def test_live_endpoint_is_impossible():
    with pytest.raises(PaperOnlyError):
        AlpacaPaperClient("key", "secret", "https://api.alpaca.markets")


def test_buy_is_sized_by_position_limit():
    executor = PaperExecutor(FakeClient(snapshot()), RiskLimits(max_position_pct=Decimal("0.05")))
    intent = executor.plan("NVDA", "Buy", "report")
    assert intent.side == "buy"
    assert intent.notional == Decimal("500.00")


def test_daily_stop_blocks_orders():
    executor = PaperExecutor(
        FakeClient(snapshot(equity=Decimal("9700"))),
        RiskLimits(daily_stop_pct=Decimal("0.02")),
    )
    with pytest.raises(RiskRejected, match="Daily loss stop"):
        executor.plan("NVDA", "Buy")


def test_max_positions_blocks_new_symbol():
    executor = PaperExecutor(
        FakeClient(snapshot(positions={"AAPL": Decimal("500")})),
        RiskLimits(max_positions=1),
    )
    with pytest.raises(RiskRejected, match="Maximum number"):
        executor.plan("NVDA", "Buy")


def test_hold_and_review_never_order():
    executor = PaperExecutor(FakeClient(snapshot()))
    assert executor.execute("NVDA", "Hold") is None
    assert executor.execute("NVDA", "REVIEW") is None

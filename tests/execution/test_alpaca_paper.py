from decimal import Decimal

import pytest

from tradingagents.execution.alpaca_paper import (
    AlpacaPaperClient,
    PaperExecutor,
    PaperOnlyError,
    PortfolioSnapshot,
    Position,
    RiskLimits,
    RiskRejected,
)


class FakeClient:
    def __init__(self, snapshot, existing_orders=None):
        self.snapshot = snapshot
        self.existing_orders = existing_orders or {}
        self.submitted = []
        self.lookups = []

    def portfolio(self):
        return self.snapshot

    def get_order_by_client_id(self, client_order_id):
        self.lookups.append(client_order_id)
        return self.existing_orders.get(client_order_id)

    def submit(self, intent):
        self.submitted.append(intent)
        return {"status": "accepted", "client_order_id": intent.client_order_id}


def snapshot(**overrides):
    values = dict(
        equity=Decimal("10000"),
        last_equity=Decimal("10000"),
        cash=Decimal("5000"),
        positions={},
        reserved_buys={},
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


def test_daily_stop_blocks_buys():
    executor = PaperExecutor(
        FakeClient(snapshot(equity=Decimal("9700"))),
        RiskLimits(daily_stop_pct=Decimal("0.02")),
    )
    with pytest.raises(RiskRejected, match="Daily loss stop"):
        executor.plan("NVDA", "Buy")


def test_daily_stop_never_blocks_exits():
    executor = PaperExecutor(
        FakeClient(
            snapshot(
                equity=Decimal("5000"),
                last_equity=Decimal("10000"),
                positions={"NVDA": Position(qty_available=Decimal("3"), market_value=Decimal("900"))},
            )
        )
    )
    intent = executor.plan("NVDA", "Sell")
    assert intent is not None
    assert intent.side == "sell"
    assert intent.qty == Decimal("3.000000")


def test_max_positions_blocks_new_symbol():
    executor = PaperExecutor(
        FakeClient(snapshot(positions={"AAPL": Position(Decimal("5"), Decimal("500"))})),
        RiskLimits(max_positions=1),
    )
    with pytest.raises(RiskRejected, match="Maximum number"):
        executor.plan("NVDA", "Buy")


def test_pending_buy_counts_toward_max_positions():
    executor = PaperExecutor(
        FakeClient(snapshot(reserved_buys={"AAPL": Decimal("400")})),
        RiskLimits(max_positions=1),
    )
    with pytest.raises(RiskRejected, match="Maximum number"):
        executor.plan("NVDA", "Buy")


def test_pending_buys_reduce_free_cash():
    executor = PaperExecutor(
        FakeClient(snapshot(cash=Decimal("1000"), reserved_buys={"AAPL": Decimal("800")})),
        RiskLimits(max_position_pct=Decimal("0.50")),
    )
    intent = executor.plan("NVDA", "Buy")
    assert intent.notional == Decimal("200.00")


def test_pending_buy_counts_toward_symbol_cap():
    executor = PaperExecutor(
        FakeClient(
            snapshot(
                positions={"NVDA": Position(Decimal("2"), Decimal("800"))},
                reserved_buys={"NVDA": Decimal("150")},
            )
        ),
        RiskLimits(max_position_pct=Decimal("0.10")),
    )
    # 10% of 10000 = 1000 target; 800 held + 150 reserved leaves 50 of room.
    intent = executor.plan("NVDA", "Buy")
    assert intent.notional == Decimal("50.00")


def test_sell_uses_real_available_quantity_and_cannot_short():
    executor = PaperExecutor(
        FakeClient(snapshot(positions={"NVDA": Position(Decimal("2.5"), Decimal("900"))}))
    )
    intent = executor.plan("NVDA", "Underweight")
    assert intent.qty == Decimal("2.500000")
    assert intent.notional is None


def test_sell_without_position_is_noop():
    executor = PaperExecutor(FakeClient(snapshot()))
    assert executor.plan("NVDA", "Sell") is None


def test_sell_with_zero_available_is_noop():
    # All shares already reserved by a pending sell order.
    executor = PaperExecutor(
        FakeClient(snapshot(positions={"NVDA": Position(Decimal("0"), Decimal("900"))}))
    )
    assert executor.plan("NVDA", "Sell") is None


def test_hold_and_review_never_order():
    executor = PaperExecutor(FakeClient(snapshot()))
    assert executor.execute("NVDA", "Hold") is None
    assert executor.execute("NVDA", "REVIEW") is None


def test_last_equity_gap_means_no_stop():
    executor = PaperExecutor(
        FakeClient(snapshot(equity=Decimal("0"), last_equity=Decimal("0"))),
        RiskLimits(daily_stop_pct=Decimal("0.02")),
    )
    intent = executor.plan("NVDA", "Buy")
    assert intent is None  # free cash caps it, but no stop is raised


def test_retry_reconciles_instead_of_duplicating():
    client = FakeClient(snapshot())
    executor = PaperExecutor(client)
    first = executor.execute("NVDA", "Buy", session_id="20261210")
    assert first["status"] == "accepted"
    assert len(client.submitted) == 1

    # The same decision run retried: Alpaca now knows the client_order_id.
    client.existing_orders[first["client_order_id"]] = first
    second = executor.execute("NVDA", "Buy", session_id="20261210")
    assert second is first
    assert len(client.submitted) == 1
    assert client.lookups == [first["client_order_id"]] * 2


def test_new_session_resets_idempotency_key():
    client = FakeClient(snapshot())
    executor = PaperExecutor(client)
    executor.execute("NVDA", "Buy", session_id="20261210")
    executor.execute("NVDA", "Buy", session_id="20261211")
    ids = [i.client_order_id for i in client.submitted]
    assert ids == ["ta-20261210-nvda-buy-v1", "ta-20261211-nvda-buy-v1"]


def test_min_notional_floor():
    executor = PaperExecutor(
        FakeClient(snapshot(cash=Decimal("5"))),
        RiskLimits(min_order_notional=Decimal("10")),
    )
    assert executor.plan("NVDA", "Buy") is None


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []

    def request(self, method, url, timeout=20, **kwargs):
        self.calls.append((method, url, kwargs))
        path = url.split("paper-api.alpaca.markets", 1)[1]
        payload, status = self.routes[(method, path)]
        return FakeResponse(payload, status)


def make_client(routes):
    client = AlpacaPaperClient("key", "secret")
    client.session = FakeSession(routes)
    return client


def test_portfolio_aggregates_positions_and_open_orders():
    client = make_client(
        {
            ("GET", "/v2/account"): (
                {"equity": "10000", "last_equity": "9900", "cash": "4000"},
                200,
            ),
            ("GET", "/v2/positions"): (
                [{"symbol": "nvda", "qty": "2.5", "qty_available": "2", "market_value": "900"}],
                200,
            ),
            ("GET", "/v2/orders"): (
                [
                    # Our own notional market buy, partially filled but still open:
                    # it keeps reserving its full notional until it closes.
                    {"symbol": "AAPL", "side": "buy", "notional": "500", "filled_qty": "0.4"},
                    # A foreign limit buy reserves limit*qty.
                    {"symbol": "MSFT", "side": "buy", "qty": "1", "limit_price": "100"},
                    # Open sells reserve nothing.
                    {"symbol": "NVDA", "side": "sell", "qty": "0.5"},
                ],
                200,
            ),
        }
    )
    snap = client.portfolio()
    assert snap.cash == Decimal("4000")
    assert snap.positions["NVDA"].qty_available == Decimal("2")
    assert snap.reserved_buys == {"AAPL": Decimal("500"), "MSFT": Decimal("100")}
    assert snap.free_cash == Decimal("3400")


def test_get_order_by_client_id_404_is_none():
    client = make_client({("GET", "/v2/orders:by_client_order_id/ta-x-nvda-buy-v1"): ({}, 404)})
    assert client.get_order_by_client_id("ta-x-nvda-buy-v1") is None


def test_submit_payload_shapes():
    from tradingagents.execution.alpaca_paper import OrderIntent

    routes = {("POST", "/v2/orders"): ({"status": "accepted"}, 200)}
    client = make_client(routes)
    client.submit(OrderIntent("NVDA", "buy", "Buy", "", "id-1", notional=Decimal("100.00")))
    client.submit(OrderIntent("NVDA", "sell", "Sell", "", "id-2", qty=Decimal("2.5")))
    buy_payload = client.session.calls[0][2]["json"]
    sell_payload = client.session.calls[1][2]["json"]
    assert buy_payload == {
        "symbol": "NVDA",
        "side": "buy",
        "type": "market",
        "time_in_force": "day",
        "client_order_id": "id-1",
        "notional": "100.00",
    }
    assert sell_payload == {
        "symbol": "NVDA",
        "side": "sell",
        "type": "market",
        "time_in_force": "day",
        "client_order_id": "id-2",
        "qty": "2.5",
    }

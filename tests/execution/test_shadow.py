import json
from decimal import Decimal

import pytest

from tradingagents.execution.alpaca_paper import (
    PaperExecutor,
    PortfolioSnapshot,
    Position,
    RiskLimits,
)
from tradingagents.execution.shadow import ShadowRunner


class FakeClient:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def portfolio(self):
        return self.snapshot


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


def runner(snap, tmp_path, universe=("NVDA", "AAPL")):
    executor = PaperExecutor(FakeClient(snap))
    return ShadowRunner(executor, list(universe), tmp_path / "shadow.jsonl")


def read_log(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_two_books_are_logged_per_symbol(tmp_path):
    r = runner(snapshot(), tmp_path)
    records = r.run_session({"NVDA": ("Buy", "rep"), "AAPL": ("Hold", "")}, session_id="s1")
    assert len(records) == 2

    nvda = records[0]
    assert nvda.raw is not None and nvda.raw.side == "buy"
    assert nvda.raw.notional == "5000.00"  # equal weight across 2 symbols
    assert nvda.capped is not None and nvda.capped.notional == "1000.00"  # 10% cap
    assert nvda.capped.client_order_id == "ta-s1-nvda-buy-v1"

    aapl = records[1]
    assert aapl.raw is None and aapl.capped is None

    logged = read_log(tmp_path / "shadow.jsonl")
    assert [row["symbol"] for row in logged] == ["NVDA", "AAPL"]


def test_daily_stop_rejects_capped_buy_but_raw_book_still_shows_it(tmp_path):
    r = runner(snapshot(equity=Decimal("9700")), tmp_path)
    record = next(rec for rec in r.run_session({"NVDA": ("Buy", "")}, session_id="s1") if rec.symbol == "NVDA")
    assert record.raw is not None  # the model wanted in
    assert record.capped is None
    assert "Daily loss stop" in record.capped_rejected


def test_missing_signal_is_review_and_noop(tmp_path):
    r = runner(snapshot(), tmp_path)
    records = r.run_session({}, session_id="s1")
    assert all(rec.rating == "REVIEW" for rec in records)
    assert all(rec.raw is None and rec.capped is None for rec in records)


def test_raw_and_capped_sells_match_when_position_exists(tmp_path):
    snap = snapshot(positions={"NVDA": Position(Decimal("2"), Decimal("900"))})
    r = runner(snap, tmp_path)
    record = next(rec for rec in r.run_session({"NVDA": ("Sell", "")}, session_id="s1") if rec.symbol == "NVDA")
    assert record.raw.side == "sell" and record.raw.qty == "2"
    assert record.capped.side == "sell" and record.capped.qty == "2.000000"


def test_log_appends_across_sessions(tmp_path):
    r = runner(snapshot(), tmp_path)
    r.run_session({"NVDA": ("Buy", "")}, session_id="s1")
    r.run_session({"NVDA": ("Hold", "")}, session_id="s2")
    logged = read_log(tmp_path / "shadow.jsonl")
    assert [row["session_id"] for row in logged] == ["s1", "s1", "s2", "s2"]


def test_empty_universe_rejected(tmp_path):
    with pytest.raises(ValueError):
        ShadowRunner(PaperExecutor(FakeClient(snapshot())), [], tmp_path / "x.jsonl")

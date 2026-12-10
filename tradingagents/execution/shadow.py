"""Shadow mode: record what the strategy WOULD do, without sending any order.

Each session logs one JSONL record per symbol with two virtual books:

- ``raw``: the model's signal applied without risk limits (equal-weight target
  across the universe for buys, full exit for sells). This is the upper bound
  of what the unconstrained LLM signal wants.
- ``capped``: the same signal after :class:`PaperExecutor` risk rules, i.e.
  what would actually reach Alpaca (intent, rejection reason, or nothing).

Nothing here submits orders. The scheduler stays off until the universe,
schedule, and budget are approved.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Mapping

from .alpaca_paper import (
    BUY_RATINGS,
    OrderIntent,
    PaperExecutor,
    PortfolioSnapshot,
    RiskRejected,
    TRADEABLE_RATINGS,
)

Signal = tuple[str, str]  # (rating, report)


@dataclass(frozen=True)
class BookAction:
    side: str
    notional: str | None = None
    qty: str | None = None
    client_order_id: str | None = None


@dataclass(frozen=True)
class ShadowRecord:
    session_id: str
    symbol: str
    rating: str
    equity: str
    free_cash: str
    raw: BookAction | None
    capped: BookAction | None
    capped_rejected: str | None = None


def _intent_to_action(intent: OrderIntent) -> BookAction:
    return BookAction(
        side=intent.side,
        notional=str(intent.notional) if intent.notional is not None else None,
        qty=str(intent.qty) if intent.qty is not None else None,
        client_order_id=intent.client_order_id,
    )


class ShadowRunner:
    """Runs one shadow session over the frozen universe."""

    def __init__(
        self,
        executor: PaperExecutor,
        universe: list[str],
        log_path: str | Path,
    ):
        if not universe:
            raise ValueError("universe must not be empty")
        self.executor = executor
        self.universe = [s.upper() for s in universe]
        self.log_path = Path(log_path)

    def _raw_action(self, symbol: str, rating: str, snapshot: PortfolioSnapshot) -> BookAction | None:
        if rating in BUY_RATINGS:
            weight = Decimal("1") / Decimal(len(self.universe))
            notional = (snapshot.equity * weight).quantize(Decimal("0.01"))
            return BookAction(side="buy", notional=str(notional))
        if rating in TRADEABLE_RATINGS:
            position = snapshot.positions.get(symbol)
            qty = position.qty_available if position else Decimal("0")
            return BookAction(side="sell", qty=str(qty)) if qty > 0 else None
        return None  # Hold / REVIEW / unknown: raw book does nothing

    def run_session(
        self,
        signals: Mapping[str, Signal],
        session_id: str | None = None,
        snapshot: PortfolioSnapshot | None = None,
    ) -> list[ShadowRecord]:
        session_id = session_id or self.executor.default_session_id()
        snapshot = snapshot or self.executor.client.portfolio()

        records: list[ShadowRecord] = []
        for symbol in self.universe:
            rating, report = signals.get(symbol, ("REVIEW", ""))
            raw = self._raw_action(symbol, rating, snapshot)
            capped: BookAction | None = None
            rejected: str | None = None
            try:
                intent = self.executor.plan(symbol, rating, report, session_id, snapshot)
                if intent is not None:
                    capped = _intent_to_action(intent)
            except RiskRejected as exc:
                rejected = str(exc)
            records.append(
                ShadowRecord(
                    session_id=session_id,
                    symbol=symbol,
                    rating=rating,
                    equity=str(snapshot.equity),
                    free_cash=str(snapshot.free_cash),
                    raw=raw,
                    capped=capped,
                    capped_rejected=rejected,
                )
            )

        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(asdict(record), sort_keys=True) + "\n")
        return records

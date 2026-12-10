# Alpaca paper trading

This adapter turns a TradingAgents portfolio-manager rating into an Alpaca **paper** market order. It cannot connect to Alpaca's live endpoint: the client rejects every base URL except `https://paper-api.alpaca.markets`.

## Configuration

Set secrets outside the repository:

```bash
export ALPACA_PAPER_API_KEY='...'
export ALPACA_PAPER_SECRET_KEY='...'
export ALPACA_PAPER_BASE_URL='https://paper-api.alpaca.markets'
```

Use the rating returned by `SignalProcessor` together with the full final report:

```python
from tradingagents.execution import AlpacaPaperClient, PaperExecutor, RiskLimits

client = AlpacaPaperClient.from_env()
executor = PaperExecutor(client, RiskLimits())
result = executor.execute("NVDA", rating, final_trade_decision)
```

Defaults are deliberately conservative and deterministic:

- 10% of account equity maximum per position
- 10 simultaneous positions maximum (open buy orders count)
- daily stop: after a 2% account-equity loss on the day, no new **risk-increasing** orders
- $10 minimum order notional
- `Hold`, `REVIEW`, and unknown ratings never create an order

The adapter refreshes account equity, cash, open orders, and open positions from Alpaca before each plan. LLM text never overrides the limits.

## Risk semantics (read before changing anything)

- **The daily stop blocks buys only.** Exits always pass: a bad day must never lock the portfolio into its positions or block risk reduction. (Changed in December 2026 from blocking every order, which could have prevented selling into a falling day.)
- **Sizing uses free cash, not buying power.** Alpaca paper grants margin; we never touch it. New buys are capped by `cash - notional reserved by open buy orders`.
- **Open orders count.** A pending buy already reserves its notional against both the per-symbol cap and free cash, so re-planning while an order is open cannot double-commit funds.
- **Sells use real quantity.** A sell intent closes the position's `qty_available` (shares not already reserved by a pending sell). Selling more than held is impossible, so the adapter can never open a short.
- **Idempotent execution.** `client_order_id` is deterministic: `ta-<session>-<symbol>-<side>-v<version>` with one session per New York trading day. Before submitting, the executor asks Alpaca for that ID and returns the existing order instead of duplicating it. Retrying a crashed run is safe within the same session; a new day produces a new ID.

## Scheduler

No scheduler is enabled. First define and approve the ticker universe, trading window, frequency, stale-signal behavior, and retry/idempotency policy. Then wrap graph propagation plus `PaperExecutor.execute` in the chosen scheduler. Keep one order attempt per `(symbol, decision run)` and persist the Alpaca order ID.

Start with paper trading and review logs, fills, slippage, rejected orders, and portfolio drawdown before changing any risk limit.

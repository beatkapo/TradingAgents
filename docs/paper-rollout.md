# Paper rollout: universe, shadow mode, budget

Everything here is preparation. Nothing runs on a schedule and no order is sent
until the universe, schedule, and inference budget are approved.

## Universe (proposal, frozen on approval)

Five S&P 500 names, one per sector, chosen by highest median daily dollar
volume over the last 60 trading sessions (`scripts/select_universe.py`):

| Sector | Symbol | Median daily $ volume (60 sessions) |
| --- | --- | --- |
| Information Technology | NVDA | ~$27.8B |
| Health Care | LLY | ~$3.5B |
| Financials | V | ~$2.4B |
| Consumer Staples | WMT | ~$2.5B |
| Industrials | CAT | ~$1.9B |

All five verified active, tradable, and fractionable on Alpaca paper
(`/v2/assets/{symbol}`, December 10, 2026). Re-run the script to refresh the
ranking; changing the frozen list requires a new approval.

## Shadow mode

`tradingagents.execution.shadow.ShadowRunner` records one JSONL record per
symbol per session with two virtual books and sends nothing:

- `raw`: the model signal with no risk limits (equal weight across the
  universe for buys, full exit for sells)
- `capped`: the same signal after `PaperExecutor` rules (intent, rejection
  reason, or nothing)

Plan: signal generated once per day, 30 minutes after the NY close, for 10-20
sessions before any paper order is considered. Compare both books against a
simple 200-day moving-average rule before judging the strategy.

## Inference budget (estimates, to be calibrated on the first session)

Per ticker per session the graph makes ~19 quick-tier calls (analysts with
tool loops, researchers, trader, risk debaters) and 2 deep-tier calls
(research manager, portfolio manager). Estimated at ~105k input + ~25k output
tokens per ticker, ~530k + ~125k per 5-ticker session. These are planning
estimates: the first real session logs actual token usage and the budget is
re-derived from it.

| Option | Config | Per session | Per month (~21 sessions) |
| --- | --- | --- | --- |
| A. Mixed (current default) | quick `gpt-5.6-luna`, deep `gpt-5.6` | ~$1.85 | ~$39 |
| B. All cheap | quick and deep both `gpt-5.6-luna` | ~$0.26 | ~$5 |
| C. Gemini API free tier | `gemini-3.5-flash-lite` etc. via AI Studio | $0 within limits | $0 |
| D. Local model | Ollama, provider supported by the repo | $0 API | $0 |

Notes:

- OpenAI prices as of December 2026: `gpt-5.6` $5/$30 per 1M tokens in/out,
  `gpt-5.6-luna` $0.20/$1.20. Option A's deep calls dominate the cost.
- Option B saves ~85% but the portfolio manager's final decision runs on the
  weakest model; not recommended as the default.
- Option C fits within the published free-tier request allowance
  (~105 requests/day vs 500 RPD for flash-lite), but token-per-minute and
  daily-token caps vary by account and are not fully published, so throttling
  is possible; free-tier prompts may be used by Google for training.
- Option D costs nothing but needs a machine with a strong enough GPU, runs
  far below frontier-model quality, and a 5-ticker session can take hours on
  consumer hardware.
- Any hosted option needs an LLM API key from the user (OpenAI or Google),
  collected through the vault like the Alpaca keys. FRED (macro data) is
  optional and free.

Shadow phase (10-20 sessions) at option A: roughly $18-37 total. The 60-session
paper phase after it: roughly $110. Approve the list, the schedule, and one of
the options before anything is activated.

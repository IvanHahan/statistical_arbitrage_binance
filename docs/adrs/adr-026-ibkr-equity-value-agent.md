# ADR-026: IBKR equity value agent (`equity_ibkr`)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-06 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-023 non-goal “IBKR stock / STK agent” |
| **Superseded by** | [ADR-027](adr-027-finviz-ibkr-equity-screen.md) for D2/D3 (equity universe + primary fundamentals) |
| **Extends** | ADR-024 (STK scanner parallel to futures); ADR-025 (JobStrategy agent) |

---

## Context

ADR-023 limited the IBKR agent to futures (`futures_ibkr`). The operator
wants a **long-only undervalued US stock** path on the same
`AgentStrategy` JobStrategy: liquid STK universe → Yahoo PE/PB hybrid
rank → optional LLM rank / TradingAgents → share orders.

Baskets remain futures-only (ADR-019 short/locate constraints). This
ADR is agent-only.

---

## Decision

### D1 — Profile `equity_ibkr` on existing `AgentStrategy`

YAML instance (e.g. `agent_ibkr_value`) with `profile: equity_ibkr`.
No new strategy class. Symbols: `yahoo_ticker == execution_symbol`
(e.g. `AAPL`).

### D2 — STK Market Scanner (extends ADR-024)

Separate STK scan path (`instrument=STK`, `locationCode=STK.US.MAJOR`);
accept `secType=STK`. Do not overload FUT exchange filters. Register stock
exchange/currency for contract resolve. Catalog fallback remains
futures-only.

### D3 — Yahoo value hybrid

Stage-1 score: liquidity percentile (scanner weight) + value
percentile from Yahoo `trailingPE`/`forwardPE` and `priceToBook`
(lower = cheaper). Optional hard gates: `max_trailing_pe`,
`max_price_to_book`, `min_market_cap_usd`.

### D4 — Share sizing

`IBKRExecutionEngine` sizes STK as
`floor(quote_qty_usd / mid_price)` shares (min 1). Futures keep
multiplier notional.

### D5 — Long-only

Default `trade_actions: [Buy]`. Shorts / locate out of scope.

### D6 — Funnel defaults

`screen_mode: volume` for v1 (skip LLM rank). TradingAgents still
runs on `top_k` as for other agent profiles (`asset_type=stock`).

---

## Consequences

- New modules: STK parse/resolve helpers; `screener_ibkr_equity.py`.
- ADR-023 non-goal “IBKR stock / STK agent” superseded for **agent**
  only; basket STK remains a non-goal.
- AGENTS: do not use `FUT.US` / `futures_ibkr` screener for
  `equity_ibkr`.

---

## Non-goals

- Short selling
- Equity baskets / multi-leg STK
- IB native fundamentals API (Yahoo only)
- Changing global `execution.client_type` beyond STK sizing branch

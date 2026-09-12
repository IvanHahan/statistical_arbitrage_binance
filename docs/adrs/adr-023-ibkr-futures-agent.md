# ADR-023: IBKR futures agent strategy

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-01 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-020 D6 (Binance-only agent venue) for IBKR |
| **Superseded by** | — |

---

## Context

ADR-020 wires TradingAgents into Binance via `agent_crypto` and
`agent_equity`. ADR-019 adds IBKR futures for basket discovery and execution
but leaves agent strategies on Binance only.

The operator wants a **single IBKR agent** that screens IBKR futures roots
(ES, NQ, CL, …), runs TradingAgents analysis, and executes via the existing
IBKR futures stack — without stock baskets or a second Binance-style agent
split on IBKR.

TradingAgents `propagate(ticker, date)` expects a Yahoo-style ticker. IBKR
orders use futures **roots** (ES, NQ). There is no IBKR API that returns a
Yahoo symbol for a given future.

---

## Decision

### D1 — One optional instance: `agent_ibkr`

When `EXCHANGE=ibkr`, YAML may define `agent_ibkr` with profile
`futures_ibkr` in `config/ibkr.yaml` only. Binance stacks keep
`agent_crypto` / `agent_equity` in `binance.yaml`. One `AgentStrategy`
(`JobStrategy`, ADR-025) per instance (`job_id = agent:{strategy_name}`).

### D2 — Futures-only universe on IBKR

Screener reuses the IBKR futures liquid pool (book-ticker liquidity proxy,
same roots as basket). No STK contracts, no IBKR scanner API in v1.

### D3 — LLM ticker vs execution symbol

| Field | Example | Purpose |
|---|---|---|
| `yahoo_ticker` | `ES=F` | TradingAgents `propagate()` input |
| `execution_symbol` | `ES` | IBKR order symbol (root) |

Default LLM ticker: `{ROOT}=F` (Yahoo futures convention). Optional YAML
`symbol_map` overrides per root (e.g. `ES: SPY` for ETF news coverage).
No symbology database or sync job in v1.

### D4 — Schema extension

`AgentCandidate` and `AgentDecisionPayload` gain optional `execution_symbol`.
Binance profiles continue to use `binance_symbol`; `futures_ibkr` requires
`execution_symbol` at execution time.

### D5 — Shared sampling

Stage 1b shortlist uses the same `src/sampling/` engine as ADR-022 basket
funnel and ADR-020 Binance agents (`rotate`, `core_tickers` as roots).

### D6 — IBKR execution sizing

`TradingService` sets `leg.quote_qty` (USD budget). `IBKRExecutionEngine`
converts to contract count via mid price × contract multiplier (min 1
contract) before `place_order`.

---

## Consequences

- ADR-020 D6 amended: agent venue is Binance **or** optional IBKR futures,
  not Binance-only globally.
- New modules: `ibkr_futures_map.py`, `screener_ibkr_futures.py`,
  `ibkr_futures_pool.py` (shared with basket builders).
- AGENTS anti-pattern: do not run Binance quant screener on IBKR agent;
  use `futures_ibkr` profile path only.

---

## Non-goals (v1)

- IBKR stock / STK **baskets** (agent STK: see [ADR-026](adr-026-ibkr-equity-value-agent.md))
- Full IBKR→Yahoo symbology vendor integration

> **Note:** ADR-023 originally listed “IBKR stock / STK agent” as a
> non-goal; that agent path is now specified in ADR-026.

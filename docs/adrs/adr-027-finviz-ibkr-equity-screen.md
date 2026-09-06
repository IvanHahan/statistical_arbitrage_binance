# ADR-027: Finviz universe for IBKR equity agent (`equity_ibkr`)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-06 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-026 D2 (IB STK scanner universe), D3 (Yahoo as primary fundamentals) for `equity_ibkr` |
| **Superseded by** | — |
| **Extends** | ADR-026 (profile, long-only, share sizing); ADR-025 (JobStrategy) |

---

## Context

ADR-026 used IBKR Market Scanner (≤50 rows) then Yahoo PE/PB. The
operator wants a larger value-screened universe. Finviz exposes rich
fundamental filters; IBKR remains the execution venue.

---

## Decision

### D1 — Finviz value screener as universe

`equity_ibkr` pulls candidates via unofficial `finvizfinance` overview
screener (USA + liquidity floor + PE/PB/market-cap gates mapped from
YAML). Cap rows at `finviz_max_rows` / `scanner_max_rows` (default 200).

### D2 — IBKR SMART STK qualify match

After Finviz, qualify each ticker as `Stock(..., exchange=SMART,
currency=USD)`. Drop failures. Register successes via
`register_stock_from_scan` for share sizing. **No** IB Market Scanner
for this profile’s universe.

### D3 — Hybrid rank from Finviz metrics

Stage-1 score uses Finviz P/E, P/B, and Volume (percentile hybrid).
Yahoo re-fetch is not required on this path (optional fallback if a
row lacks P/E).

### D4 — Unchanged policy / execution

Long-only, share sizing, `AgentStrategy` JobStrategy, TradingAgents
`top_k` — as ADR-026 D1/D4/D5/D6.

---

## Consequences

- New `src/agent_pipeline/finviz_screener.py`; rewrite
  `screener_ibkr_equity.py` funnel.
- Dependency: `finvizfinance` (scrape; brittle / ToS-grey).
- ADR-026 D2/D3 superseded for agent equity universe only.
- STK scanner helpers may remain in-tree for other uses; not used by
  `equity_ibkr`.

---

## Non-goals

- Finviz Elite API
- Multi-sector Finviz passes
- Equity baskets
- Replacing Yahoo for Binance `equity_yahoo`

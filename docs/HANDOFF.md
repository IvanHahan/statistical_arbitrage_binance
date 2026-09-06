# handoff.md (canonical schema v1.1)

## Context Snapshot
- **ADR-027** `equity_ibkr` universe is Finviz value screener → IBKR SMART
  STK qualify (no IB Market Scanner for this profile).
- Share sizing / long-only / AgentStrategy JobStrategy unchanged (ADR-026).
- Futures `agent_ibkr` / scanner path unchanged.

## Active Task(s)
- T-058 / ADR-027 implemented locally; commit/PR pending user confirmation.

## Decisions Made
- `finvizfinance` unofficial scrape for v1.
- Qualify-only IBKR match; register STK for sizing.
- Hybrid rank from Finviz PE/PB/Volume (Yahoo PE fallback if missing).

## Changes Since Last Session
- ADR-027; `finviz_screener.py`; `qualify_stock_symbols`; rewired
  `screener_ibkr_equity.py`; YAML `finviz_*` fields; unit tests.

## Validation & Evidence
- Run: `.venv/bin/python -m pytest tests/unit/test_finviz_ibkr_equity.py tests/unit/test_ibkr_equity_agent.py -q`
- Then: `make lint && make type-check && make test-unit` (via venv if needed)

## Risks & Unknowns
- Finviz HTML/ToS brittleness; rate limits.
- Qualify of 200 symbols can be slow on paper gateway.

## Next Steps
1. Confirm with user before commit/push/PR.
2. Smoke: Start `agent_ibkr_value` and confirm Finviz → qualify logs.

## Status Summary
✅ — ADR-027 implemented locally; commit/PR pending user confirmation.

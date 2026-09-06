# handoff.md (canonical schema v1.1)

## Context Snapshot
- **ADR-026** IBKR long-only undervalued stock agent: profile `equity_ibkr` on
  existing `AgentStrategy` (JobStrategy). Funnel: STK scanner → Yahoo PE/PB
  hybrid → sample → TradingAgents → Buy-only → share sizing.
- Futures agent `agent_ibkr` / `futures_ibkr` unchanged.
- ADR-025 Strategy/JobStrategy merge remains in tree.

## Active Task(s)
- T-057 / ADR-026 implemented locally; commit/PR pending user confirmation.

## Decisions Made
- Reuse `AgentStrategy`; no subclass. Profile name `equity_ibkr`.
- Yahoo fundamentals only (v1); long-only; share qty = floor(budget/mid).
- STK scanner path separate from FUT (do not overload FUT exchange filters).

## Changes Since Last Session
- ADR-026; `screener_ibkr_equity.py`; STK scan/resolve; IBKR STK share sizing
- `config/ibkr.yaml` `agent_ibkr_value`; unit tests `test_ibkr_equity_agent.py`
- AGENTS anti-patterns + TRACKER T-057

## Validation & Evidence
- Run: `.venv/bin/python -m pytest tests/unit/test_ibkr_equity_agent.py -q`
- Then: `make lint && make type-check && make test-unit` (via venv if needed)

## Risks & Unknowns
- Paper gateway STK.US.MAJOR availability may vary; no catalog fallback for STK.
- Live Yahoo PE/PB gaps can empty the gated pool on a given day.

## Next Steps
1. Confirm with user before commit/push/PR.
2. Optional smoke: paper IBKR + `agent_ibkr_value` dry path.

## Status Summary
✅ — ADR-026 / T-057 implemented locally; commit/PR pending user confirmation.

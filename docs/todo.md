# todo.md

**Session Date:** 2026-09-06
**Time Budget:** this session
**Session Goal:** ADR-027 Finviz → IBKR qualify for `equity_ibkr`.

**Branch:** current working branch
**Binding spec:** [ADR-027](docs/adrs/adr-027-finviz-ibkr-equity-screen.md)

---

## Guardrails
- No IB Market Scanner for `equity_ibkr` universe.
- Confirm with user before commit / push / merge (`git-workflow`).

---

## Active Tasks for This Session

### T-058 — Finviz screener → IBKR qualify

1. ADR-027 + ADR-026 superseded note
2. `finvizfinance` + `finviz_screener.py`
3. `IBKRClient.qualify_stock_symbols`
4. Rewire `screener_ibkr_equity` + YAML
5. Unit tests + AGENTS/TRACKER/HANDOFF/todo

**Done when:** unit tests for Finviz path green; lint/type-check on touched paths.

---

## Out of Scope
- Finviz Elite
- Commit / push / PR unless requested

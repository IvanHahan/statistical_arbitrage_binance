# todo.md

**Session Date:** 2026-09-06
**Time Budget:** this session
**Session Goal:** ADR-026 IBKR equity value agent (`equity_ibkr`).

**Branch:** current working branch
**Binding spec:** [ADR-026](docs/adrs/adr-026-ibkr-equity-value-agent.md)

---

## Guardrails
- Do not reuse FUT scanner filters for STK.
- Long-only; no equity baskets; Yahoo-only fundamentals for v1.
- Confirm with user before commit / push / merge (`git-workflow`).

---

## Active Tasks for This Session

### T-057 — IBKR equity value agent (ADR-026)

1. ADR-026 on disk + ADR-023 note
2. STK scanner + Stock contract resolve
3. `screener_ibkr_equity` + `build_quant_shortlist` dispatch
4. `AgentStrategyConfig` / `handle_decision` / `agent_ibkr_value` YAML
5. IBKR share sizing for STK
6. Unit tests + AGENTS/TRACKER/HANDOFF/todo

**Done when:** `make lint && make type-check && make test-unit` green on touched paths.

---

## Out of Scope
- Short selling / locate
- Equity baskets
- Commit / push / PR unless requested

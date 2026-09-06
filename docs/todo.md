# todo.md

**Session Date:** 2026-09-06
**Time Budget:** this session
**Session Goal:** ADR-025 Strategy/JobStrategy + consolidate AgentStrategy.

**Branch:** current working branch
**Binding spec:** [ADR-025](docs/adrs/adr-025-strategy-job-runtime.md)

---

## Guardrails
- `propagate` only from `AgentStrategy.run` via `asyncio.to_thread` / analyzer.
- Scheduled strategies are one `JobStrategy` class (no paired Service + Job).
- Confirm with user before commit / push / merge (`git-workflow`).

---

## Active Tasks for This Session

### ADR-025 — Strategy protocol + Agent as JobStrategy

1. ADR-025 on disk
2. Strategy + StrategyRegistry + JobStrategy
3. Merge AgentScreenerJob into AgentStrategy; drop AGENT_DECISIONS apply hop
4. Telegram → StrategyRegistry; hide JobStrategy from Jobs UI
5. Tests + AGENTS/design/TRACKER/HANDOFF

**Done when:** `make lint && make type-check && make test-unit` green on touched paths.

---

## Out of Scope
- IBKR STK / undervalued equity agent
- Converting basket to JobStrategy
- Commit / push / PR unless requested

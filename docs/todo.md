# todo.md

**Session Date:** 2026-08-26
**Time Budget:** this session
**Session Goal:** Switch T-047 to in-process TradingAgents (ADR-020 revised) on `feature/tradingagents-agent-strategy`.

**Branch:** `feature/tradingagents-agent-strategy`
**Binding spec:** [ADR-020](docs/adrs/adr-020-tradingagents-agent-strategy.md) + `docs/TRACKER.md` T-047.

---

## Guardrails
- `propagate` only from `AgentScreenerJob` via `asyncio.to_thread` / analyzer helper.
- AgentStrategy is not a BaseJob and not a TickListener.
- Confirm with user before commit / push / merge (`git-workflow`).
- Do not delete `LLMStrategy`.
- No custom code in TradingAgents upstream clone.

---

## Active Tasks for This Session

### T-047 — In-process TradingAgents

Phases:
1. Revise ADR-020 + AGENTS/docs
2. `tradingagents` dep + `agent_pipeline.analyzer`
3. ScreenerJob → decisions; drop candidates hop + compose worker
4. Tests
5. Delete TradingAgents `worker/`

**Done when:** `make lint && make type-check && make test-unit` green; ADR + tracker updated.

---

## Out of Scope
- IBKR / ADR-019
- Conversational advisor chat
- Redis/FastAPI TradingAgents sidecar
- Live LLM calls in CI

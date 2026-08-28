# handoff.md (canonical schema v1.1)

## Context Snapshot
- Branch `feature/tradingagents-agent-strategy` implements **T-047 / ADR-020**: TradingAgents agent pipeline (ScreenerJob → in-process analyzer → AgentStrategy → Signals).
- `BaseStrategy` no longer subclasses `TickListener`; Trend/LLM/Basket opt in via mixin. AgentStrategy is event-only.
- `main` still has ServiceRegistry / basket primary / T-045 IBKR Proposed (unchanged).

## Active Task(s)
- **T-047 — TradingAgents agent strategy pipeline (ADR-020)** — Status: 🔵 implementation in progress on `feature/tradingagents-agent-strategy`.
- **T-045 — Multi-exchange IBKR (ADR-019)** — still Phase 0 pending; not this branch.

## Decisions Made
- Analysis is in-process via `src/agent_pipeline/analyzer.py` + `asyncio.to_thread`; no Redis sidecar (ADR-020 D1–D2).
- Screener publishes `agent_decisions` only (`strategy_name` isolation; reliable delivery) (ADR-020 D3).
- `AgentStrategy` is policy/arming after decisions; risk exits stay on PositionMonitor (ADR-020 D4–D5).
- Instances `agent_crypto` / `agent_equity`; Binance-only execution via symbol map (ADR-020 D6).
- `analysis_dry_run` defaults True (stub Hold; no LLM) (ADR-020 D8).

## Changes Since Last Session
- Revised ADR-020 for in-process analyzer; dropped tradingagents-worker compose service.
- `tradingagents` pip dependency; analyzer helper; ScreenerJob runs propagate off the event loop.
- TradingAgents repo: removed local `worker/` (upstream-only).
- AGENTS / design / TRACKER / todo refreshed.

## Validation & Evidence
- Unit tests: `test_agent_symbol_map`, `test_agent_strategy`, `test_agent_analyzer`, screener/decision→signal.
- Run: `make lint && make type-check && make test-unit`.

## Risks & Unknowns
- Larger `trading-engine` image (LangGraph / LLM deps).
- Equity trades need explicit `symbol_map` until IBKR (ADR-019).
- Real LLM needs `analysis_dry_run: false` + provider API keys in app env.

## Next Steps
1. Finish green lint/type/unit on this branch; confirm with user before commit/push.
2. Optional: enable `config/simulation_agent.yaml` on testnet with dry_run analysis.
3. Resume T-045 separately on its branch.

## Status Summary
🔵 — 95% (T-047 in-process path on branch; confirm before commit/push)

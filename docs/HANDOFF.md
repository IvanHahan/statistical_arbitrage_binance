# handoff.md (canonical schema v1.1)

## Context Snapshot
- **ADR-025** Strategy protocol orthogonal to Service/Job; `AgentStrategy` is one `JobStrategy` (screen → analyze → `TRADE_SIGNAL`).
- Continuous strategies remain `ContinuousStrategy(Service)` and register in `StrategyRegistry`.
- Telegram discovers strategies via `get_strategy_registry()`; Jobs UI excludes `JobStrategy`.

## Active Task(s)
- ADR-025 implementation locally; PR/commit pending user confirmation.

## Decisions Made
- Drop `AGENT_DECISIONS` bus hop for apply (supersedes ADR-020 D3).
- Agent `job_id = agent:{strategy_name}`; Start/Shut = resume/pause scheduler job.
- Exit-only keeps job scheduled; `skip_state` → `BLOCKED_STRATEGY`.

## Changes Since Last Session
- New: `src/strategies/strategy.py`, `registry.py`, `job_strategy.py`, `docs/adrs/adr-025-strategy-job-runtime.md`
- Merged screener into `AgentStrategy`; deleted `src/jobs/agent_screener.py`
- Builder + Telegram + tests/docs updated

## Validation & Evidence
- Run: `.venv/bin/python -m pytest tests/unit/test_agent_*.py tests/unit/test_strategy_registry.py tests/unit/test_application_builder.py -q`
- Then: `make lint && make type-check && make test-unit` (via venv if needed)

## Risks & Unknowns
- Telegram handlers that assumed agents were Services may need live smoke after deploy.
- Basket still Service + DiscoveryJob (intentional; out of scope).

## Next Steps
1. Confirm with user before commit/push/PR.
2. Optional: IBKR equity/undervalued JobStrategy (separate ADR).

## Status Summary
✅ — ADR-025 implemented locally; commit/PR pending user confirmation.

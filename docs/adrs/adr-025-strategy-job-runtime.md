# ADR-025: Strategy vs Service/Job; JobStrategy; agent consolidation

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-06 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-020 D1 (paired ScreenerJob + AgentStrategy), D2 (separate ScreenerJob only), D3 (`AGENT_DECISIONS` apply hop), D5 (AgentStrategy as policy-only Service) |
| **Superseded by** | — |

---

## Context

ADR-020 split agent work into `AgentScreenerJob` (schedule) and
`AgentStrategy(Service)` (Telegram arming + policy via
`AGENT_DECISIONS`). That forced two classes for one operator-facing
strategy and made Telegram discover strategies only via
`ServiceRegistry` + service isinstance filtering.

Strategy identity (Full / Exit-only / Shut) and process runtime
(Service vs Job) are orthogonal. Scheduled strategies should be a
single class; start/stop should arm the job, not a separate Service.

---

## Decision

### D1 — Strategy protocol orthogonal to Service / Job

`Strategy` is a thin ABC: `strategy_name`, `is_running`,
`can_open_positions`, `running_mode`, `start_listening` /
`stop_listening`, `run_full` / `run_exit_only`.

- Continuous strategies remain `ContinuousStrategy(Service)` and implement
  `Strategy`.
- Scheduled strategies subclass `JobStrategy(BaseJob)` and implement
  `Strategy`.

### D2 — StrategyRegistry

Operator discovery uses `StrategyRegistry` (process singleton), not
`ServiceRegistry` filtering. The composition root registers every
strategy (Service-hosted and Job-hosted) into `StrategyRegistry`.
Service-hosted strategies are *also* registered on `ServiceRegistry`
for lifecycle.

### D3 — JobStrategy arming ↔ scheduler pause/resume

- Boot: JobStrategy registers **paused** (no trades until Telegram Start).
- `start_listening`: mark `RUNNING_FULL` + `scheduler.resume_job(job_id)`.
- `stop_listening`: mark `STOPPED` + `scheduler.pause_job(job_id)`.
- `run_exit_only`: mark exit-only; job stays scheduled;
  `skip_state` returns `BLOCKED_STRATEGY` when `not can_open_positions`.

Telegram Jobs UI **includes** `JobStrategy` instances (pause / resume /
run-now). Jobs pause/resume call `stop_listening` / `start_listening` so
arming stays aligned with the Strategies Start/Shut controls.

### D4 — AgentStrategy is one JobStrategy

`AgentStrategy` consolidates the former screener funnel and policy:

```
AgentStrategy.run:
  quant → sample → optional LLM rank → analyze_candidate (to_thread)
  → await handle_decision → TRADE_SIGNAL
```

`job_id = f"agent:{strategy_name}"`. No paired `AgentScreenerJob`.
No `AGENT_DECISIONS` bus hop for apply (analysis → policy in-process).
`TRADE_SIGNAL` and PositionMonitor unchanged. TradingAgents
`propagate` still only from this job path via `asyncio.to_thread`.

### D5 — ADR-020 remnants preserved

Profiles (`crypto_binance` / `equity_yahoo` / `futures_ibkr`),
sampling, analyzer isolation from tick paths, and multi-instance
`agent_*` YAML names remain as in ADR-020 / ADR-023.

---

## Consequences

- Delete `src/jobs/agent_screener.py`.
- Telegram strategy list uses `get_strategy_registry()`.
- Jobs tab lists JobStrategy agents with pause / resume / run-now;
  pause/resume sync arming via `stop_listening` / `start_listening`.
- `EventType.AGENT_DECISIONS` removed from the apply path (enum may be
  deleted if unused).
- Future scheduled strategies subclass `JobStrategy` only — no dual
  Service + Job pair.
- Basket discovery pairing (Service + DiscoveryJob) is unchanged.

---

## Non-goals

- Converting basket / trend / llm to JobStrategy
- IBKR STK / undervalued equity agent
- Changing PositionMonitor or TradingService contracts

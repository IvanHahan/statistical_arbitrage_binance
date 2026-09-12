# ADR-020: TradingAgents agent strategy pipeline

| Field | Value |
|---|---|
| **Status** | Accepted (partially superseded) |
| **Date** | 2026-08-26 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — (extends strategy surface; does not change ADR-016/017 basket model) |
| **Superseded by** | [ADR-025](adr-025-strategy-job-runtime.md) for D1/D2/D3/D5 (JobStrategy merge; no `AGENT_DECISIONS` apply hop) |

---

## Context

The operator wants multi-agent LLM research (Tauric Research
[TradingAgents](https://github.com/TauricResearch/TradingAgents)) wired into
the trading engine as a first-class strategy path: screen a universe, run
per-ticker multi-agent analysis, then optionally open Binance positions under
the same Telegram / dry-run / PositionMonitor harness as existing strategies.

TradingAgents is a separate package: LangGraph, sync I/O, heavy vendor deps. It
exposes `TradingAgentsGraph.propagate(ticker, date)` for **one ticker per
run** — not a chat advisor and not an exchange client. Calling `propagate` on
the asyncio event loop would violate AGENTS async rules; analysis therefore
runs via `asyncio.to_thread` from the screener job only.

`BaseStrategy` must not force every strategy to implement `on_tick` /
`symbols`. An agent strategy is **event-driven** (decisions), not tick-driven;
protective SL/TP already lives on `PositionMonitorService`.

---

## Decision

### D1 — Pipeline: ScreenerJob → quant → LLM rank → analyzer → AgentStrategy

```
ScreenerJob (BaseJob; daily when slots available)
  → quant pool (profile-specific; score-ranked)
  → sample shortlist (shared src/sampling/; stage 1b)
  → optional LLM batch rank (cheap model; screen_mode=llm_rank)
  → agent_pipeline.analyzer (asyncio.to_thread → propagate)
  → events:agent_decisions
AgentStrategy (BaseStrategy, no ticks)
  → policy gates → TRADE_SIGNAL
TradingService / PositionMonitor
```

**Quant pool (stage 1a):** `crypto_binance` uses Binance 24h tickers
(volume, bounded \|change\|, exclude open symbols, exclude
`TRADIFI_PERPETUAL`). `equity_yahoo` discovers Binance futures with
`underlying_type=EQUITY` (USDT), applies an optional base denylist, then
ranks by `quant_style`: `volume` (liquidity score) or `hybrid` (blend of
liquidity percentile + Yahoo trailing P/E / P/B cheapness percentiles).
Yahoo ticker = `base_asset` (tradable by construction). Top
`shortlist_pool_size` names form the pool.

**Sample shortlist (stage 1b):** shared `src/sampling/` engine (same as
ADR-022 basket funnel) draws `quant_shortlist` from the pool via
`sample_method` (`top_n`, `weighted`, `epsilon`, `rotate`, `stratified`).
Agent profiles default to `rotate` with `rotate_order=ranked` (sliding window
over the liquid tier). Deterministic `sample_seed: daily` for reproducible
logs. `core_tickers` always included when present in the pool.

**LLM rank (stage 2):** NOOA CodeAct agent (`ranker_agent.py`) using the same
Zen/OpenAI-compatible LLM env as TradingAgents. The agent calls keyless
DuckDuckGo web helpers (`search_web`, `fetch_page`); on failure falls back to
quant order. `screen_mode=volume` skips rank entirely.

Screener skips when `max_positions` reached (`BLOCKED_ACTIVE`). Deep analysis
runs at most `min(entry_slots, top_k)` tickers per cycle.

### D2 — One bot BaseJob; analysis only from ScreenerJob

Only `ScreenerJob` is registered with `SchedulerService`
(`job_id = f"agent_screener:{strategy_name}"`). There is **no** separate
`AgentAnalysisJob`. Analysis lives in `src/agent_pipeline/analyzer.py`,
invoked only from `AgentScreenerJob` via `asyncio.to_thread`. Collectors,
`TradingService`, and strategy tick paths must not call `propagate`.

### D3 — Decisions stream; isolate by `strategy_name` (ADR-017 style)

- `EventType.AGENT_DECISIONS` / Redis key `events:agent_decisions`
- Payload carries `strategy_name`; consumers early-return on mismatch
- Reliable delivery (no drop-oldest) so queued decisions are not discarded
- No `AGENT_CANDIDATES` hop — screening and analysis are the same job

### D4 — `BaseStrategy` is not a `TickListener`

`BaseStrategy` remains `Service` + running modes + Telegram identity.
`TickListener` is an opt-in mixin for Trend / LLM / Basket.
`AgentStrategy` does not subscribe to `MARKET_TICK`. Risk exits for open
agent positions remain on `PositionMonitorService`.

### D5 — AgentStrategy is the policy / arming layer

After decisions arrive, `AgentStrategy` applies: running mode
(full / exit-only), Binance symbol map, rating→side, max positions,
sizing metadata, `strategy_name` on `Signal`, Telegram notification.
It does not call TradingAgents and does not schedule analysis.

### D6 — Instances: `agent_crypto`, `agent_equity`, optional `agent_ibkr`

One `ScreenerJob` / `AgentStrategy` implementation; YAML instances with
profiles `crypto_binance`, `equity_yahoo`, and (IBKR only) `futures_ibkr`.
Binance agents use Binance screener paths; IBKR agent uses futures roots
only — see [ADR-023](adr-023-ibkr-futures-agent.md). Equity candidates on
Binance come from TradFi `EQUITY` perpetuals (`binance_symbol` set at screen
time); `symbol_map` is unused for discovery on Binance equity.

### D7 — Keep `LLMStrategy`

In-process trend+LLM path remains; Agent path is additive.

### D8 — Analysis dry-run flag

`AgentStrategyConfig.analysis_dry_run` (default `True`) stubs Hold decisions
without calling the LLM. Set `false` and provide provider API keys in the app
env when running real `propagate()`.

---

## Consequences

- `tradingagents` is a trading-engine pip dependency (larger image).
- Package `src/agent_pipeline/` holds symbol map, schemas, screener, ranker,
  and analyzer.
- AGENTS anti-pattern: no `propagate` on strategy ticks, collectors, or
  `TradingService`; analyzer helper may be used from `AgentScreenerJob` only.
- Symbol demand for PositionMonitor still comes from open positions /
  collector paths when agent trades are live.

---

## Non-goals (this ADR)

- IBKR / ADR-019 execution
- Conversational “what should I buy?” chat
- Out-of-process Redis/FastAPI TradingAgents sidecar
- Deleting `LLMStrategy`

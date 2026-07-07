# todo.md

**Session Date:** 2026-07-02 (T-045 Phase 0 planning slice; ADR-019 already written this session)
**Branch:** `feature/ibkr-integration` (cut from `main`).
**Binding spec:** [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md) + `docs/TRACKER.md` T-045 entry.
**Session Goal:** T-045 — multi-exchange support: add an **IBKR** exchange backend alongside Binance, reusing the existing harness. One `trading-engine` image, selected at startup via `EXCHANGE=binance|ibkr` (a sibling of `MODE`). Five sequential phases (0–4); T-045a–h sub-tasks. Phase 1 (the abstraction refactor) is a **behaviour-preserving** prerequisite gated on a green Binance baseline before any IBKR code lands.

**Guardrails (from ADR-019 § Compliance + AGENTS.md):**
- No per-exchange image / `Dockerfile.ibkr`. The single `Dockerfile` is rebuilt after `ib-async` is added.
- `EXCHANGE` is startup-only and immutable at runtime — no `Runner.switch_exchange`, no `set_exchange`, no Telegram toggle. Mirrors `MODE` (ADR-011/012) + `dry_run` (ADR-015).
- Dry-run is reused unchanged (ADR-015); the `_execute_leg_dry_run` stub is factored into `BaseExecutionEngine`.
- Basket-only on IBKR; `PairDiscoveryJob` is gated off by strategy absence (not by an exchange hard-code).
- IBKR futures v1 — `ContFuture` for discovery, front-month `Future` for execution (mapping isolated in `IBKRClient`).

---

## Phase order (binding; no reordering)

`T-045a (P0 config)` → `T-045b (P1 abstraction, green-baseline gate)` → `T-045c (P2 client)` → `T-045d (P2 feed+engine)` → `T-045e (P2 runner dispatch + unit tests)` → `T-045f (P3 docker/env)` → `T-045g (P4 dry-run factor + guards + integration)` → `T-045h (P4 docs + pre-flight)`.

> **Hard gate:** T-045b must land green (Binance path byte-identical in behaviour) before T-045c starts. T-045c–e may be one PR or three; T-045f needs T-045c–e merged; T-045g needs T-045d + T-045f.

---

## Phase 0 — Config axis + anti-pattern (T-045a)

### T-045a (S1) — ADR-019 + `EXCHANGE` field + `IBKRClientConfig` + AGENTS rule
**Status: ✅ ADR-019 written this session; config + AGENTS steps below pending.**

1. ✅ **ADR-019** at `docs/adrs/adr-19-multi-exchange-engine.md` (Context + Decision (5-phase plan) + Consequences + Alternatives + Compliance + References).
2. **`src/utils/config.py` — `Settings.exchange` field + `_unify_exchange` validator.**
   - Add `exchange: Literal["binance", "ibkr"] = Field(default="binance", description="Active exchange backend; see ADR-019. Startup-only.")`.
   - Add `@model_validator(mode="after") def _unify_exchange(self) -> "Settings"` mirroring `_unify_binance_mode`: top-level `EXCHANGE` is SSOT; override any per-client drift so a stray YAML/env value cannot silently connect to the wrong backend.
3. **`src/utils/config.py` — `IBKRClientConfig`.** New `class IBKRClientConfig(PydanticBaseSettings)` (prefix `IBKR_`): `host: str = "127.0.0.1"`, `port: int = 7497`, `client_id: int = 1`, `account: str = ""`, `password: str = ""`, optional `default_exchange: str = "SMART"`, `default_currency: str = "USD"`. Add `ibkr: IBKRClientConfig = IBKRClientConfig()` to `Settings`.
4. **`AGENTS.md` anti-pattern block — new rule.**
   > Re-introducing a per-exchange image / `Dockerfile.ibkr`, a runtime `EXCHANGE` switch (`Runner.switch_exchange`, `set_exchange`, a Telegram `/exchange` toggle), or any `self.exchange =` assignment outside `Settings` is forbidden. The one-image-N-env-files model is binding under ADR-019: `EXCHANGE=binance|ibkr` is a sibling of `MODE`, startup-only, env-var-bound. The static-guard test `tests/unit/test_no_runtime_exchange_switch.py` pins the invariant. Re-introducing a runtime exchange switch, a per-exchange Dockerfile, or a per-exchange image requires a new ADR that supersedes ADR-019.
5. **Env templates.** Add `EXCHANGE=binance` to `.env.testnet.template` + `.env.live.template` (explicit Binance identity).
6. **Commit.** One cohesive docs+config commit. Confirm with user before committing (AGENTS.md git rule).

**Acceptance (T-045a):**
- [ ] `Settings.exchange` default `binance`; `_unify_exchange` validator present; `settings.ibkr` exists.
- [ ] `EXCHANGE=binance` in both Binance env templates.
- [ ] AGENTS.md has the new anti-pattern rule citing ADR-019.
- [ ] `make lint && make type-check && make test-unit` green (no behaviour change; config is additive).

---

## Phase 1 — Abstraction refactor (T-045b) — behaviour-preserving

> **The whole phase has one purpose: make consumers depend on contracts, not on `BinanceClient` by name.** Binance behaviour must not change. The green gate at the end is the proof.

### T-045b (S2) — `BaseExchangeClient` + `MarketDataFeed` + retype consumers + gate pair job

1. **`src/infra/exchange/base.py` (new).**
   - `class BaseExchangeClient(Protocol)`: common surface derived from the current `BinanceClient` — `account_info`, `fetch_ticker`, `fetch_order_book`, `fetch_ohlcv`, `place_order`, `cancel_order`, `fetch_order`, `get_symbol_info`, `get_position_info`, `fetch_book_ticker`, `fetch_book_tickers`, `fetch_all_tickers`, `get_exchange_info`, `test_connection`, `close`, `get_status`.
   - `class FuturesExchangeClient(BaseExchangeClient, Protocol)`: futures-only methods `set_leverage`, `set_margin_type`, `get_funding_rate`.
   - `BinanceClient` adopts `FuturesExchangeClient` (it already implements all of it — this is a type-only declaration).
   - Re-export `BaseExchangeClient` + `FuturesExchangeClient` from `src/infra/exchange/__init__.py`.
2. **`src/market_collector/feed.py` (new) — `MarketDataFeed` Protocol.**
   - `watch_ticker(symbols, callback)` where callback receives **normalised** `(symbol, TickData)`, plus `close()`.
   - Refactor `BinanceWebSocketClient` to satisfy `MarketDataFeed`: emit `(symbol, TickData)` instead of raw `(symbol, dict)`. Move the Binance `bookTicker` JSON parsing that currently lives in `MarketDataCollector._parse_ticker` **into** the Binance feed. The collector stops knowing Binance payload shapes.
3. **Retype consumers against the abstractions (types only; no logic changes):**
   - `src/execution/exchange.py` + `src/execution/__init__.py`: `client: BaseExchangeClient` (the futures-leverage path keeps requiring the `FuturesExchangeClient` surface — express via `isinstance`/cast or a narrow type at the call site; keep behaviour identical).
   - `src/portfolio_manager.py`, `src/position_reconciler/job.py`: `client: BaseExchangeClient`.
   - `src/market_collector/collector.py`: `exchange_client: MarketDataFeed`, `rest_client: BaseExchangeClient`; delete `_parse_ticker` (parsing moved to the feed).
   - `src/basket_discovery/job.py` + `src/basket_discovery/engine.py`: `client: BaseExchangeClient`.
   - `src/runner.py`: `_build_core_resources` returns the typed clients; `_setup` consumes them.
4. **Gate `PairDiscoveryJob` on strategy presence.** In `Runner._setup`, wrap the `PairDiscoveryJob` construction in `if "pairs_strategy" in self.config.strategies:`. (Basket discovery already keys generically via `isinstance(strategy, BasketStrategy)` — no change.)
5. **Tests for the refactor (no behaviour change → existing tests are the regression suite):**
   - Add a small `tests/unit/test_exchange_client_protocol.py` asserting `BinanceClient` satisfies `FuturesExchangeClient` (`isinstance`/structural check) and `BinanceWebSocketClient` satisfies `MarketDataFeed`.
   - Run the **full existing suite** as the regression anchor.
6. **🚦 GREEN GATE (binding):** `make lint && make type-check && make test-unit` all green with the Binance path unchanged. Do **not** start T-045c until this gate passes.

**Acceptance (T-045b):**
- [ ] `BaseExchangeClient` + `FuturesExchangeClient` Protocols in `src/infra/exchange/base.py`; re-exported.
- [ ] `MarketDataFeed` Protocol; Binance WS emits `TickData`; Binance parsing out of the collector.
- [ ] All consumers retyped; `PairDiscoveryJob` gated on `"pairs_strategy" in config.strategies`.
- [ ] **`make lint && make type-check && make test-unit` green (Binance behaviour-identical).**
- [ ] Pre-flight: `rg "from src.infra.exchange import .*BinanceClient" src/` → matches only where a concrete Binance client is genuinely needed (runner construction); consumers use `BaseExchangeClient`.

---

## Phase 2 — IBKR client, feed, execution engine, runner dispatch

### T-045c (S3) — `ib-async` dependency + `IBKRClient`

1. **`requirements.txt`:** add `ib-async` (maintained async-native fork of `ib_insync`). Optionally the official `ibapi` wheel as fallback. Rebuild the single image later in T-045f.
2. **`src/infra/exchange/ibkr_client.py` (new) — `IBKRClient(BaseExchangeClient)`.**
   - Uses `ib_async.Ib`; `connect(host, port, clientId)` in an async `start()`/`close()`; lazy connect on first call.
   - **Symbol→`Contract` mapper** (the main design risk, isolated here): default `Stock`/`Future`/`ContFuture` on `SMART`/`USD`, overridable per symbol from `IBKRClientConfig`. **`ContFuture` for discovery** (`fetch_ohlcv`, volume ranking), **front-month `Future` for execution** (`place_order`/`fetch_order`). Document the roll-policy knob (volume-drop vs first-notice) in a config field + ADR-019 Consequences.
   - Implement the full `BaseExchangeClient` surface:
     - `reqHistoricalData` → `fetch_ohlcv` (map to `Candlestick`).
     - `reqMktData`/`reqTickers` → `fetch_book_ticker`/`fetch_book_tickers`/`fetch_all_tickers` (volume ranking for basket universe).
     - `placeOrder` → `place_order`. IBKR returns fill + commission directly in `fill` events → **no** `recover_avg_price` (Binance-testnet-specific quirk).
     - `reqOpenOrders`/`reqAllOpenOrders` → `fetch_order`/`cancel_order`.
     - `accountSummary`/`positions` → `account_info`/`get_position_info` (map to `AccountInfo`/`PositionInfo`; IBKR-absent fields default sensibly, e.g. `leverage=1` unless configured).
   - `_validate_config`: **reject** `leverage_ratio`/`margin_mode` (IBKR has no per-order leverage/margin API).
   - Add `IBKRClientError(Exception)`.

**Acceptance (T-045c):**
- [ ] `ib-async` in `requirements.txt` (image rebuild deferred to T-045f).
- [ ] `IBKRClient` implements `BaseExchangeClient`; contract mapper handles `ContFuture` vs front-month; `_validate_config` rejects leverage/margin.
- [ ] Unit tests (mocked `ib_async`): each surface method maps IBKR responses to domain models; mapper returns continuous vs front-month as appropriate; errors raise `IBKRClientError`. Coverage ≥85% on the new file.

### T-045d (S4) — `IBKRMarketDataFeed` + `IBKRExecutionEngine`

1. **`src/market_collector/ibkr_feed.py` (new) — `IBKRMarketDataFeed(MarketDataFeed)`.**
   - Subscribes via `reqMktData` streaming callbacks (bid/ask/last); emits normalised `TickData` on the existing `market_data:all` stream (and per-symbol `market_data:{symbol}`).
   - **No strategy code change** — `BasketStrategy` consumes IBKR ticks exactly as Binance ticks.
2. **`src/execution/ibkr.py` (new) — `IBKRExecutionEngine(BaseExecutionEngine)`.**
   - Implements `_execute_leg`/`_rollback` against `IBKRClient`.
   - `_validate_config`: forbid `leverage_ratio`/`margin_mode` (mirrors the client).
   - Reuses the shared atomic multi-leg `execute()` on `BaseExecutionEngine` (open-all-or-rollback).
   - Reuses the factored-out dry-run stub from T-045g (the stub depends only on `self.client.fetch_book_ticker`, which `IBKRClient` implements).

**Acceptance (T-045d):**
- [ ] `IBKRMarketDataFeed` emits `TickData`; `IBKRExecutionEngine` implements `_execute_leg`/`_rollback`, rejects leverage/margin.
- [ ] Unit tests (mocked): feed normalisation; engine real path (place→fill→poll) + dry-run path (after T-045g factors the stub).

### T-045e (S5) — Runner dispatch + execution-engine factory + unit tests

1. **`src/runner.py` — dispatch on `config.exchange`.**
   - `_build_core_resources`: `ibkr` → `IBKRClient(config.ibkr)` + `IBKRMarketDataFeed(config.ibkr)`; `binance` → `BinanceClient(config.binance)` + `BinanceWebSocketClient(config.binance)` (unchanged).
   - `_setup`: build the right execution engine per `config.exchange`.
2. **`src/execution/__init__.py` — `create_execution_engine`.** Add an exchange/engine-type switch: `exchange=ibkr` → `IBKRExecutionEngine`; `binance` → `ExchangeExecutionEngine`. Keep `paper` unchanged.
3. **Tests.**
   - `tests/unit/test_runner_exchange_dispatch.py`: `EXCHANGE=binance` builds Binance clients+engine; `EXCHANGE=ibkr` builds IBKR clients+engine; dispatch is construction-time only (no runtime switch — this is the pre-emptive guard before the static-guard test lands in T-045g).
   - `tests/unit/test_create_execution_engine.py` (extend): IBKR branch returns `IBKRExecutionEngine`.

**Acceptance (T-045e):**
- [ ] Runner + factory dispatch on `config.exchange`; both branches covered by unit tests; ≥85% coverage on new code.
- [ ] Binance dispatch path is a regression (identical to pre-T-045).

---

## Phase 3 — Docker compose, env templates, Makefile, IBKR YAML

### T-045f (S6) — Compose services + env templates + Makefile + IBKR YAML

1. **No new Dockerfile.** Rebuild the single `trading-engine` image after `ib-async` is in `requirements.txt`. Add a static-guard assertion (in T-045g) that no `Dockerfile.*` per-exchange variants exist.
2. **`docker-compose.yml` — IBKR services (all using the same `trading-engine` image), under `profiles: [ibkr]`** so `make docker-up` (Binance testnet) is untouched:
   - `ib-gateway-testnet` (host `4001:4002`) + `ib-gateway-live` (`4003:4002`): pulled `ghcr.io/gnz-ftw/ib-gateway-docker:stable`, `TRADING_MODE=paper|live`, `IB_ACCOUNT`/`IB_PASSWORD` from env; healthcheck; `restart: unless-stopped`.
   - Dedicated infra per mode: `timescaledb-ibkr-testnet`/`-ibkr-live`, `redis-ibkr-testnet`/`-ibkr-live` (mirror the existing per-mode two-stack topology, ADR-006).
   - `migration-ibkr-testnet`/`-ibkr-live`: one-shot (per ADR-012 D5), `depends_on` the IBKR DB healthy.
   - `app-ibkr-testnet` (host `8002`) + `app-ibkr-live` (`8003`): `env_file: .env.ibkr-testnet`/`.env.ibkr-live`; `depends_on` gateway (healthy) + DB + Redis + migration.
   - New volumes: `tsdb_ibkr_testnet`/`tsdb_ibkr_live`/`redis_ibkr_testnet`/`redis_ibkr_live`.
3. **Env templates (new):** `.env.ibkr-testnet.template` + `.env.ibkr-live.template` — `EXCHANGE=ibkr`, `MODE=testnet|live`, IBKR creds, `IBKR_GATEWAY_HOST=ib-gateway-testnet|live` + port + `IBKR_CLIENT_ID`, dedicated `DATABASE_HOST`/`REDIS_HOST`, a separate Telegram bot, `EXECUTION__DRY_RUN=false`.
4. **Makefile.** `docker-up-ibkr-testnet`, `docker-up-ibkr-live`, `docker-up-ibkr-both`, `db-migrate-ibkr-testnet`/`-ibkr-live`, `dev-start-ibkr-testnet`/`-live`/`-both`, `build-ibkr` (no-op alias to `build`; documents that the single image is reused). Help-block update. Mirror in `docker-compose.prod.yml`.
5. **`config/simulation_ibkr.yaml` (new).** Only `basket_strategy_<k>` instances (e.g. k=3/5/7/10) + per-name `basket_discoveries` (IBKR futures universe — a configurable contract list: index/energy/metals futures). **`pairs_strategy` omitted** (this is what gates the pair job off via T-045b's strategy-presence check).
6. **`tests/integration/test_docker_compose_config.py` (extend).** Assert the new IBKR services exist, use the same image, point at their own env files, and that `profiles: [ibkr]` keeps them out of the default `docker compose up`.

**Acceptance (T-045f):**
- [ ] No new Dockerfile; compose IBKR services under `profiles: [ibkr]`; dedicated per-mode DB/Redis + migration; pulled gateway sidecars; both `app-ibkr-*` use the same image + their own env files.
- [ ] `.env.ibkr-testnet.template`/`.env.ibkr-live.template` created; Binance templates carry `EXCHANGE=binance`.
- [ ] Makefile targets added; `config/simulation_ibkr.yaml` is basket-only.
- [ ] `tests/integration/test_docker_compose_config.py` covers the new services + the profile isolation.

---

## Phase 4 — Dry-run wiring, static guards, integration, docs

### T-045g (S7) — Factor dry-run stub + static-guard tests + integration test

1. **Factor `_execute_leg_dry_run` + startup banner into `BaseExecutionEngine`** (or a `DryRunMixin`). Move out of `ExchangeExecutionEngine`. The stub depends only on `self.client.fetch_book_ticker(...)` (which `IBKRClient` implements) → `IBKRExecutionEngine` inherits dry-run. Update `tests/unit/test_exchange_dry_run.py` to cover the base-engine path.
2. **Verify dry-run on IBKR end-to-end (gated):** `EXECUTION__DRY_RUN=true` in `.env.ibkr-testnet` → gateway connected, market data flows, no orders placed, positions in-memory only, `dry_run_simulated_orders` counter increments. (Requires a running gateway; otherwise assert via mocked integration.)
3. **`tests/unit/test_no_runtime_exchange_switch.py` (new).** Static-guard mirroring `test_runner_no_switch_mode.py` + `test_runner_no_runtime_dry_run.py`:
   - `rg "switch_exchange|set_exchange" src/` → 0 matches.
   - `rg "self\.exchange\s*=" src/` → only `config.py` (the `Settings` field assignment).
   - Assert no `Dockerfile.*` (per-exchange) files exist in the repo root.
4. **Integration test (gated `integration` + `ibkr`; needs a running gateway):** `tests/integration/test_ibkr_order_lifecycle.py` — place → fill → poll → cancel; `tests/integration/test_ibkr_basket_discovery.py` — discovery produces baskets from IBKR OHLCV; reconciler against IBKR positions (no false-positive orphans). Mark `@pytest.mark.ibkr`; skip if gateway unavailable.

**Acceptance (T-045g):**
- [ ] Dry-run stub + banner on `BaseExecutionEngine`; IBKR inherits; `test_exchange_dry_run.py` green.
- [ ] `test_no_runtime_exchange_switch.py` passes; static-guard greps clean; no `Dockerfile.*`.
- [ ] Integration tests (gated) pass when a gateway is available; skip cleanly otherwise.

### T-045h (S8) — Docs + final pre-flight + HANDOFF refresh

1. **`docs/design.md`:**
   - §11 file tree: add `src/infra/exchange/base.py`, `ibkr_client.py`; `src/market_collector/feed.py`, `ibkr_feed.py`; `src/execution/ibkr.py`.
   - §14: change "Single exchange (Binance) — multi-exchange support would require adapter pattern" → "Multi-exchange supported (Binance + IBKR) via `BaseExchangeClient`/`MarketDataFeed` (ADR-019)"; drop the "Future Enhancements" multi-exchange bullet.
   - Decision Log: add ADR-019 row.
2. **`docs/scope.md`:** add IBKR futures basket scope bullet; bump version.
3. **Pre-flight greps (all must be clean):**
   - `rg "Dockerfile\." .` → only `Dockerfile` (no `Dockerfile.ibkr`).
   - `rg "switch_exchange|set_exchange" src/` → 0 matches.
   - `rg "self\.exchange\s*=" src/` → only `config.py`.
   - `rg "EXCHANGE=" .env*template*` → present in all 4 templates (binance=`binance`, ibkr=`ibkr`).
   - `rg "from src.infra.exchange import .*BinanceClient" src/runner.py` → the only direct Binance import is the construction site in `_build_core_resources`.
4. **`make test-unit && make type-check && make lint && make test-integration` all green.**
5. **`docs/HANDOFF.md` refresh** per methodology §4 (T-045 in Active Task; ADR-019 decisions; sub-task ledger; Status Summary row; Risks & Unknowns — continuous-vs-front-month roll risk, gateway session limits, larger image).
6. **`docs/TRACKER.md`** — tick the T-045 acceptance boxes; flip ADR-019 Status `Proposed → Accepted` on merge of Phase 4.

**Acceptance (T-045h):**
- [ ] `design.md` §11 + §14 + Decision Log updated; `scope.md` IBKR bullet added.
- [ ] Pre-flight greps clean; full test suite green; HANDOFF + TRACKER refreshed; ADR-019 → Accepted.

---

## Open implementation questions (resolve before/within the relevant sub-task)

1. **Roll policy** for `ContFuture`→front-month (volume-drop vs first-notice). Decide in T-045c; expose as `IBKRClientConfig`/`BasketStrategyConfig` knob; record in ADR-019 Consequences.
2. **`FuturesExchangeClient` type at the futures-leverage call site** in `execution/exchange.py` — narrow cast vs a guarded `hasattr`. Decide in T-045b for the least-noise typing that keeps mypy green and Binance behaviour identical.
3. **Gateway image tag** — `:stable` vs a pinned digest for reproducibility. Decide in T-045f.

---

## Relationship to other documents

- **ADR-019** (`docs/adrs/adr-19-multi-exchange-engine.md`) — binding spec; the 5-phase plan there is the contract this file executes.
- **TRACKER.md** T-045 — task + acceptance + evidence (high level).
- **HANDOFF.md** `## Active Task(s)` — session-level status.

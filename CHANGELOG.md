# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.6.0] - 2026-06-25

### Features

- BasketStrategy live strategy — Johansen cointegration (T-040c) (`7a91a3a`)
- BasketDiscoveryEngine + job + CRUD + migration (T-040b) (`3f85b1f`)
- Wire TradeManager ratio-weighted sizing + runner wiring + delete old PCA code (T-040d) (`1187c3d`)

### Documentation

- ADR-016 — Basket Strategy (Johansen cointegration) replaces PCA-on-returns (`ead4f34`)
- Rewrite design.md § 6.5 + scope.md for Basket Strategy (ADR-016) (`4837bf4`)
- T-040 code-complete — mark sub-tasks done, refresh HANDOFF (T-040f) (`685fa3e`)

### Tests

- Basket hot-path end-to-end + discovery engine + sizing contract (T-040e) (`872252a`)

### Chores

- Increase expiry date to 100 (`b3e69e5`)
- Increase expiry hours for pairs (`d11e384`)

## [1.5.1] - 2026-06-22

### Features

- Add dry run badge (`b3021a2`)

## [1.5.0] - 2026-06-22

### Features

- Skip position reconciler registration in dry-run (T-039d) (`e2e8d59`)

## [1.4.0] - 2026-06-22

### Features

- Dry-run mode (T-039b / ADR-015) - env-var-bound, no runtime mutation (`f5fff73`)
- Multi-level pause for PairsStrategy (T-038 / ADR-014) (`c2d2156`)

### Documentation

- Add dry run doc (`60a0af0`)

### Chores

- Shrink trackerhandoff (`11ae7cd`)

## [1.3.0] - 2026-06-20

### Features

- Simplify PairsStrategy lifecycle - expiry as single source of truth (3f959be)
- Pairs submenu UI + two-tap confirm flow (9016c77)
- Pairs:invalidate event + PairInvalidateListener + _reload_pairs reset (fe4f052)
- CRUD invalidate_pair soft-delete (c113c87)
- 48h default expiry + drop expiry_factor (design pivoted) (45a2f88)

### Bug Fixes

- Handle empty stats data in chart helpers (424f5bf)

### Refactoring

- Extract PairManager from PairsStrategy (4940260)

### Documentation

- HANDOFF + TRACKER refresh (T-037f) (8c9b84f)
- ADR-013 manual pair invalidation + 48h default expiry (19f521e)

## [1.2.0] - 2026-06-20

### Features

- Add Settings.mode field bound to MODE env var (f9f5b22)
- Per-mode TelegramConfig + TelegramBot reads active() (cf02820)

### Bug Fixes

- Unify Settings.mode with BinanceClientConfig.mode (4cc2811)

### Refactoring

- One image two env files (compose + Makefile + env templates + tests) (c1895fb)
- Delete runtime mode switch + Telegram UI for mode switch (7399567)
- Runner.__init__ reads static Settings.mode (e615dd6)
- Collapse TelegramConfig to 4 single fields + env rewrite (c6549e5)
- Collapse RedisConfig to single direct host/port fields (2a8a46f)
- Collapse DatabaseConfig to single direct host/port/name fields (73049d8)
- Collapse BinanceClientConfig to single credential set (ddea034)

### Documentation

- HANDOFF + TRACKER refresh per methodology §4 (T-035 ✅ 100%) (7139535)
- HANDOFF + TRACKER + todo refresh per methodology §4 (T-034 ✅ 100%) (df907eb)
- ADR-012 one image two env files + ADR-011 status edit (104ffee)
- Step 9 final pre-flight + HANDOFF refresh per methodology §4 (308d2c6)
- Add ADR-011 one image per mode; record T-034 in TRACKER + HANDOFF + SCOPE + DESIGN + AGENTS (359a0d0)

[Unreleased]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.6.0...HEAD
[1.6.0]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.5.2...v1.6.0
[1.5.1]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/IvanHahan/statistical_arbitrage_binance/compare/v1.1.3...v1.2.0

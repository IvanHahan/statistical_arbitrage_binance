# handoff.md (canonical schema v1.1)

## Context Snapshot
- **ADR-028** offline walk-forward basket discovery backtest is implemented.
- Live basket path unchanged; denylist not applied in backtest (concentration
  reported instead).
- Prior: ADR-027 Finviz equity universe still local / pending commit.

## Active Task(s)
- T-059 / ADR-028 implemented; commit/PR pending user confirmation.

## Decisions Made
- Reuse `analyze_baskets_sync`; freeze `(w, mean, std)` at as-of `T`.
- Pure bar sim mirrors `BasketStrategyConfig` gates; no ServiceRegistry.
- OHLCV via public Binance futures REST; pickle cache if pyarrow missing.

## Changes Since Last Session
- `docs/adrs/adr-028-basket-walkforward-backtest.md`; TRACKER T-059.
- `src/basket_backtest/` + `scripts/backtest_basket_walkforward.py`.
- Unit tests `tests/unit/test_basket_backtest.py`; `artifacts/` gitignored.

## Validation & Evidence
- `python -m pytest tests/unit/test_basket_backtest.py -q` → 8 passed
- `flake8 src/basket_backtest scripts/backtest_basket_walkforward.py tests/unit/test_basket_backtest.py`
- `mypy src/basket_backtest --follow-imports=skip`
- Smoke: `python scripts/backtest_basket_walkforward.py --config config/binance.yaml --start 2026-08-01 --end 2026-08-15 --lookback-days 30 --horizon-days 7 --step-days 14 --top-k 15 --max-baskets 3 --out-dir artifacts/basket_backtest --no-cache`

## Risks & Unknowns
- Strict YAML filters + small universes can yield 0 discoveries per fold.
- Full 90–180d runs are CPU-heavy (Johansen × folds).

## Next Steps
1. Confirm with user before commit/push/PR.
2. Optional: longer walk-forward (90–180d) for MR hit-rate evidence.

## Status Summary
✅ — ADR-028 / T-059 implemented locally; commit/PR pending user confirmation.

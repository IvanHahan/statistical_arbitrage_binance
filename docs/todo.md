# todo.md

**Session Date:** 2026-09-12
**Time Budget:** this session
**Session Goal:** ADR-028 walk-forward basket discovery backtest.

**Branch:** current working branch
**Binding spec:** [ADR-028](docs/adrs/adr-028-basket-walkforward-backtest.md)

---

## Guardrails
- Offline only — no live policy / denylist changes.
- Confirm with user before commit / push / merge (`git-workflow`).

---

## Active Tasks for This Session

### T-059 — Walk-forward basket backtest

1. ADR-028 + TRACKER row
2. `src/basket_backtest/` (data / discover_at / simulate / walkforward / metrics)
3. CLI `scripts/backtest_basket_walkforward.py`
4. Unit tests (no-peek, gates, MR vs stop)
5. Local smoke + `--help` / ADR run docs

**Done when:** unit tests green; smoke writes artifacts; ADR + TRACKER updated.

---

## Out of Scope
- k=2/5 fan-out, tick sim, auto `exclude_symbols`
- Commit / push / PR unless requested

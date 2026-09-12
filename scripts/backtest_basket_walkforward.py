#!/usr/bin/env python3
"""Walk-forward basket discovery backtest (ADR-028).

Discovers baskets on past-only data at each as-of ``T``, freezes the hedge,
then simulates live entry/exit rules on ``[T, T+H)``.

Example::

    python scripts/backtest_basket_walkforward.py \\
      --config config/binance.yaml \\
      --start 2026-06-01 --end 2026-09-01 \\
      --lookback-days 90 --horizon-days 7 --step-days 7 --top-k 40

Artifacts land in ``artifacts/basket_backtest/`` (gitignored).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.basket_backtest.data import (  # noqa: E402
    fetch_close_volume_matrix,
    fetch_top_symbols_24h,
)
from src.basket_backtest.metrics import trades_to_rows  # noqa: E402
from src.basket_backtest.validation import OOSValidationConfig  # noqa: E402
from src.basket_backtest.walkforward import run_walkforward  # noqa: E402
from src.basket_discovery.models import BasketDiscoveryConfig  # noqa: E402
from src.services.basket_strategy_service import BasketStrategyConfig  # noqa: E402
from src.utils.config import Settings  # noqa: E402
from src.utils.logging import logger  # noqa: E402

STRATEGY_NAME = "basket_strategy_3"


def _parse_date(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _load_knobs(
    config_path: Path,
    strategy_name: str,
) -> tuple[BasketStrategyConfig, BasketDiscoveryConfig, float]:
    settings = Settings.from_yaml(config_path)
    strat = settings.strategies.get(strategy_name)
    if not isinstance(strat, BasketStrategyConfig):
        raise SystemExit(
            f"Missing BasketStrategyConfig for {strategy_name!r} in {config_path}"
        )
    disc = settings.basket_discoveries.get(strategy_name)
    if not isinstance(disc, BasketDiscoveryConfig):
        raise SystemExit(
            f"Missing BasketDiscoveryConfig for {strategy_name!r} in {config_path}"
        )
    budget = float(settings.trade_manager.position_budget_usd)
    # v1 / ADR-028: no denylist — report concentration instead
    strat = strat.model_copy(update={"exclude_symbols": []})
    disc = disc.model_copy(update={"exclude_symbols": []})
    return strat, disc, budget


async def _async_main(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    strategy_cfg, discovery_cfg, budget = _load_knobs(config_path, args.strategy)
    lookback_days = args.lookback_days or discovery_cfg.lookback_days

    start = _parse_date(args.start)
    end = _parse_date(args.end)
    # Need lookback history before first as-of
    data_start = start - timedelta(days=lookback_days)
    data_end = end + timedelta(days=args.horizon_days)
    if args.to_now:
        data_end = max(data_end, datetime.now(timezone.utc))

    fixed: Optional[List[str]] = None
    if args.symbols:
        fixed = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        seed = fixed
    else:
        seed_k = max(args.top_k * 2, args.top_k + 20)
        seed = await fetch_top_symbols_24h(seed_k)
        if not seed:
            raise SystemExit("Failed to fetch top symbols from Binance (empty).")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_path = Path(args.cache) if args.cache else out_dir / "ohlcv_cache.parquet"

    logger.info(
        "Fetching OHLCV: {} symbols, {} → {}, interval=1h",
        len(seed),
        data_start.date(),
        data_end.date(),
    )
    closes, volumes = await fetch_close_volume_matrix(
        seed,
        start=data_start,
        end=data_end,
        interval="1h",
        semaphore_limit=discovery_cfg.semaphore_limit,
        cache_path=None if args.no_cache else cache_path,
    )
    if closes.empty:
        raise SystemExit("No OHLCV data fetched.")

    oos = None
    if args.oos_validation_days > 0:
        oos = OOSValidationConfig(
            validation_days=args.oos_validation_days,
            max_abs_z=args.oos_max_abs_z,
            min_mean_crossings=args.oos_min_crossings,
            max_half_life_ratio=args.oos_max_hl_ratio,
            max_std_ratio=args.oos_max_std_ratio,
        )

    result = run_walkforward(
        closes,
        strategy_cfg=strategy_cfg,
        discovery_cfg=discovery_cfg,
        start=start,
        end=end,
        lookback_days=lookback_days,
        horizon_days=args.horizon_days,
        step_days=args.step_days,
        top_k=None if fixed else args.top_k,
        volumes=None if fixed else volumes,
        fixed_universe=fixed,
        budget_usd=budget,
        max_baskets_per_fold=args.max_baskets,
        to_now=args.to_now,
        oos_validation=oos,
        control_baskets_per_fold=args.control_baskets,
    )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    trades_path = out_dir / f"trades_{stamp}.csv"
    summary_path = out_dir / f"summary_{stamp}.json"

    rows = trades_to_rows(result.trades)
    if rows:
        with trades_path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    else:
        trades_path.write_text("assets,as_of,close_reason,pnl_usd\n")

    summary = {
        "metrics": result.metrics,
        "config": result.config_snapshot,
        "n_folds": len(result.folds),
        "trades_csv": str(trades_path),
        "strategy": args.strategy,
        "start": start.isoformat(),
        "end": end.isoformat(),
    }
    summary_path.write_text(json.dumps(summary, indent=2, default=str))

    m = result.metrics
    print(
        f"folds={m.get('n_folds')} trades={m.get('n_trades')} "
        f"mr_hit_rate={m.get('mr_hit_rate')} "
        f"never_reverted={m.get('never_reverted_rate')} "
        f"total_pnl={m.get('total_pnl_usd')}"
    )
    gross_pt = m.get("gross_per_trade_usd")
    cost_pt = m.get("cost_per_trade_usd")
    if gross_pt is not None and cost_pt is not None:
        verdict = "BEATS" if m.get("beats_cost_bar") else "BELOW"
        print(
            f"gross/trade=${gross_pt:.3f} vs cost/trade=${cost_pt:.3f} "
            f"-> {verdict} the cost bar"
        )
    gate = m.get("oos_gate")
    if gate:
        print(
            f"oos gate: {gate['survivors']}/{gate['candidates']} survived, "
            f"rejects={gate['rejects']}"
        )
    ctrl = m.get("random_control")
    if ctrl and ctrl.get("n_trades"):
        print(
            f"random control: n={ctrl['n_trades']} "
            f"gross/trade=${ctrl.get('gross_per_trade_usd', 0.0):.3f} "
            f"mr={ctrl.get('mr_hit_rate')}"
        )
    print(f"wrote {trades_path}")
    print(f"wrote {summary_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Offline walk-forward basket discovery backtest (ADR-028). "
            "Discovers on [T-lookback, T), simulates [T, T+H) with live z gates."
        )
    )
    p.add_argument(
        "--config",
        default="config/binance.yaml",
        help=(
            "YAML with basket_strategy_3 + basket_discoveries "
            "(default: config/binance.yaml)"
        ),
    )
    p.add_argument(
        "--strategy",
        default=STRATEGY_NAME,
        help=f"Strategy / discovery name (default: {STRATEGY_NAME})",
    )
    p.add_argument("--start", required=True, help="First as-of date (YYYY-MM-DD)")
    p.add_argument("--end", required=True, help="End of as-of range (YYYY-MM-DD)")
    p.add_argument(
        "--lookback-days",
        type=int,
        default=None,
        help="Discovery lookback days (default: YAML discovery.lookback_days)",
    )
    p.add_argument("--horizon-days", type=int, default=7, help="Forward horizon H days")
    p.add_argument("--step-days", type=int, default=7, help="As-of step days")
    p.add_argument(
        "--top-k",
        type=int,
        default=40,
        help="Universe size: top-k by lookback volume at each as-of",
    )
    p.add_argument(
        "--symbols",
        default=None,
        help="Comma-separated fixed universe (skips volume ranking)",
    )
    p.add_argument(
        "--max-baskets",
        type=int,
        default=None,
        help="Cap discovered baskets per fold (default: YAML max_baskets)",
    )
    p.add_argument(
        "--to-now",
        action="store_true",
        help="Extend last fold horizon / as-of range to wall-clock now",
    )
    p.add_argument(
        "--oos-validation-days",
        type=int,
        default=0,
        help=(
            "Hold out the last N days of each lookback: Johansen fits on the "
            "earlier slice, then the frozen hedge must survive the unseen "
            "tail. 0 disables the gate (v1 behavior)."
        ),
    )
    p.add_argument(
        "--oos-max-abs-z",
        type=float,
        default=3.0,
        help="OOS gate: reject if |z| exceeds this in hold-out",
    )
    p.add_argument(
        "--oos-min-crossings",
        type=int,
        default=4,
        help="OOS gate: minimum hold-out crossings of the fit mean",
    )
    p.add_argument(
        "--oos-max-hl-ratio",
        type=float,
        default=3.0,
        help="OOS gate: max hold-out/fit half-life ratio",
    )
    p.add_argument(
        "--oos-max-std-ratio",
        type=float,
        default=2.5,
        help="OOS gate: max hold-out/fit spread-std ratio",
    )
    p.add_argument(
        "--control-baskets",
        type=int,
        default=0,
        help=(
            "Random OLS triples per fold run through the same gates, as a "
            "null. Any filter must beat this, not just zero."
        ),
    )
    p.add_argument(
        "--out-dir",
        default="artifacts/basket_backtest",
        help="Output directory for CSV/JSON",
    )
    p.add_argument(
        "--cache",
        default=None,
        help="Parquet/pickle cache path (default: <out-dir>/ohlcv_cache.parquet)",
    )
    p.add_argument(
        "--no-cache",
        action="store_true",
        help="Skip reading/writing OHLCV parquet cache",
    )
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())

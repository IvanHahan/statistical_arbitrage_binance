#!/usr/bin/env python3
"""Smoke-test agent quant screener + LLM ranker (no TradingAgents).

Runs stage 1 (quant shortlist) and stage 2 (LLM rank with web search).
Does not call ``analyze_candidate`` / ``TradingAgentsGraph.propagate``.

Examples::

    # Crypto (live Binance tickers; needs BINANCE_* in .env.binance-testnet)
    python scripts/test_agent_screener_funnel.py --profile crypto_binance --pick-n 3

    # Equity YAML universe
    python scripts/test_agent_screener_funnel.py --profile equity_yahoo --pick-n 2 \\
        --strategy agent_equity

    # Load full strategy block from binance.yaml
    python scripts/test_agent_screener_funnel.py --strategy agent_crypto --pick-n 5

Requires the key for the active backend: ``OPENROUTER_API_KEY`` when
``TRADINGAGENTS_LLM_PROVIDER=openrouter``, or ``OPENAI_COMPATIBLE_API_KEY``
for OpenCode Zen (``openai_compatible``).
Web search uses keyless DuckDuckGo helpers inside the NOOA CodeAct agent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.agent_pipeline.schemas import AgentCandidate
    from src.strategies.agent_strategy import AgentStrategyConfig

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _load_dotenv() -> None:
    for name in (
        ".env.binance-testnet",
        ".env.testnet",
        ".env",
        ".env.binance-live",
        ".env.live",
    ):
        env_path = _REPO_ROOT / name
        if not env_path.is_file():
            continue
        try:
            from dotenv import load_dotenv
        except ImportError:
            return
        load_dotenv(env_path)
        print(f"Loaded env: {env_path.name}")
        return


def _load_yaml(path: Path) -> dict[str, Any]:
    import yaml

    return yaml.safe_load(path.read_text()) or {}


def _strategy_config_from_yaml(
    yaml_path: Path,
    strategy_name: str,
) -> AgentStrategyConfig:
    from src.strategies.agent_strategy import AgentStrategyConfig

    data = _load_yaml(yaml_path)
    strategies = data.get("strategies") or {}
    if strategy_name not in strategies:
        raise SystemExit(
            f"Strategy '{strategy_name}' not found in {yaml_path}. "
            f"Available: {', '.join(sorted(strategies)) or '(none)'}"
        )
    raw = dict(strategies[strategy_name])
    return AgentStrategyConfig.model_validate(raw)


def _format_candidate(c: AgentCandidate) -> str:
    vol = c.extras.get("quote_volume", "n/a")
    chg = c.extras.get("price_change_percent", "n/a")
    return (
        f"  {c.yahoo_ticker:12s} binance={c.binance_symbol or 'n/a':12s} "
        f"score={c.score:,.0f} vol={vol} chg={chg}% | {c.reason}"
    )


async def _run_rank_with_trace(
    candidates: list[AgentCandidate],
    pick_n: int,
    config: AgentStrategyConfig,
) -> tuple[list[AgentCandidate], dict[str, Any]]:
    from src.agent_pipeline.ranker import _order_by_ranked_tickers
    from src.agent_pipeline.ranker_agent import rank_with_nooa_agent

    meta: dict[str, Any] = {
        "rank_path": "nooa_codeact",
        "web_search_verified": False,
        "web_search_calls": 0,
        "page_fetch_calls": 0,
        "ranked_tickers": [],
    }

    if len(candidates) <= pick_n:
        return candidates[:pick_n], {**meta, "rank_path": "skipped_shortlist_small"}

    if config.screen_mode == "volume":
        meta["rank_path"] = "quant_only"
        return candidates[:pick_n], meta

    try:
        tickers, trace = await rank_with_nooa_agent(candidates, pick_n, config)
        meta["web_search_calls"] = trace.web_search_calls
        meta["page_fetch_calls"] = trace.page_fetch_calls
        meta["web_search_verified"] = trace.used_web_search
        meta["ranked_tickers"] = trace.ranked_tickers
        if tickers:
            return _order_by_ranked_tickers(candidates, tickers, pick_n), meta
        meta["rank_path"] = "nooa_empty_quant_fallback"
    except Exception as exc:
        meta["rank_path"] = "nooa_failed_quant_fallback"
        meta["nooa_error"] = str(exc)
        print(f"NOOA ranker failed: {exc}", file=sys.stderr)

    return candidates[:pick_n], meta


async def _async_main(args: argparse.Namespace) -> int:
    from src.agent_pipeline.llm_backend import resolve_ranker_llm
    from src.agent_pipeline.screener import build_quant_shortlist
    from src.infra.exchange.binance_client import BinanceClient, BinanceClientConfig
    from src.strategies.agent_strategy import AgentStrategyConfig

    yaml_path = Path(args.config).resolve()
    if args.strategy:
        config = _strategy_config_from_yaml(yaml_path, args.strategy)
        profile = config.profile
    else:
        profile = args.profile
        config = AgentStrategyConfig(profile=profile)
        if profile == "equity_yahoo" and args.universe:
            config = config.model_copy(update={"universe": args.universe})

    overrides: dict[str, Any] = {}
    if args.quant_shortlist is not None:
        overrides["quant_shortlist"] = args.quant_shortlist
    if args.pick_n is not None:
        overrides["top_k"] = args.pick_n
    if args.rank_model:
        overrides["rank_model"] = args.rank_model
    if args.screen_mode:
        overrides["screen_mode"] = args.screen_mode
    if overrides:
        config = config.model_copy(update=overrides)

    pick_n = args.pick_n if args.pick_n is not None else min(3, config.top_k)

    print("=== Agent screener funnel (quant + rank, no TradingAgents) ===")
    print(f"profile:            {config.profile}")
    print(f"quant_shortlist:    {config.quant_shortlist}")
    print(f"min_quote_volume:   {config.min_quote_volume_usd:,.0f}")
    print(f"max_abs_change_pct: {config.max_abs_change_pct}")
    print(f"pick_n (rank):      {pick_n}")
    print(f"screen_mode:        {config.screen_mode}")
    key_set = resolve_ranker_llm(rank_model=config.rank_model).api_key_set
    print(f"LLM key set:        {key_set}")
    print("--- stage 1: quant shortlist ---")

    exchange_client = None
    if config.profile == "crypto_binance":
        binance_cfg = BinanceClientConfig()
        exchange_client = BinanceClient(binance_cfg)
        print(f"binance mode:       {binance_cfg.mode}")

    shortlist = await build_quant_shortlist(
        config,
        exchange_client=exchange_client,
        held_symbols=set(),
    )
    print(f"quant candidates:   {len(shortlist)}")
    for cand in shortlist[: args.show_quant]:
        print(_format_candidate(cand))
    if len(shortlist) > args.show_quant:
        print(f"  ... and {len(shortlist) - args.show_quant} more")

    if not shortlist:
        print("No quant candidates; nothing to rank.")
        return 1

    print("--- stage 2: LLM rank ---")
    ranked, meta = await _run_rank_with_trace(shortlist, pick_n, config)

    print(f"rank path:          {meta.get('rank_path')}")
    print(f"web_search calls:   {meta.get('web_search_calls', 0)}")
    print(f"page_fetch calls:   {meta.get('page_fetch_calls', 0)}")
    print(f"web search OK:      {meta.get('web_search_verified')}")

    print(f"\nranked picks ({len(ranked)}):")
    for cand in ranked:
        print(_format_candidate(cand))

    if args.json_out:
        payload = {
            "quant": [c.model_dump() for c in shortlist],
            "ranked": [c.model_dump() for c in ranked],
            "meta": meta,
        }
        Path(args.json_out).write_text(json.dumps(payload, indent=2, default=str))
        print(f"\nWrote {args.json_out}")

    if config.screen_mode == "llm_rank" and not meta.get("web_search_verified"):
        if meta.get("rank_path") == "nooa_codeact":
            print(
                "\nFAIL: NOOA agent finished but never called search_web/fetch_page.",
                file=sys.stderr,
            )
            return 3
        if meta.get("rank_path") in (
            "nooa_failed_quant_fallback",
            "nooa_empty_quant_fallback",
        ):
            print(
                "\nWARN: NOOA rank failed or returned empty; used quant order.",
                file=sys.stderr,
            )
            return 2 if args.strict_web_search else 0

    print("\nDone (TradingAgents not invoked).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Test quant screener + LLM ranker without TradingAgents"
    )
    parser.add_argument(
        "--profile",
        choices=("crypto_binance", "equity_yahoo"),
        default="crypto_binance",
        help="Screener profile when --strategy is not set",
    )
    parser.add_argument(
        "--strategy",
        help="Load config from YAML strategies.<name> (e.g. agent_crypto)",
    )
    parser.add_argument(
        "--config",
        default=str(_REPO_ROOT / "config" / "binance.yaml"),
        help="YAML config path (default: config/binance.yaml)",
    )
    parser.add_argument(
        "--pick-n",
        type=int,
        default=None,
        help="How many names to pick after LLM rank (default: 3)",
    )
    parser.add_argument(
        "--quant-shortlist",
        type=int,
        default=None,
        help="Override quant_shortlist size",
    )
    parser.add_argument(
        "--universe",
        nargs="+",
        help="Equity tickers when not using --strategy",
    )
    parser.add_argument(
        "--show-quant",
        type=int,
        default=15,
        help="Max quant rows to print",
    )
    parser.add_argument(
        "--rank-model",
        default="",
        help="Override rank_model for NOOA ranker LLM",
    )
    parser.add_argument(
        "--screen-mode",
        choices=("llm_rank", "volume"),
        default="",
        help="Override screen_mode (volume skips NOOA rank)",
    )
    parser.add_argument(
        "--strict-web-search",
        action="store_true",
        help="Exit 2 if NOOA failed and quant order was used",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to write quant+rank JSON",
    )
    args = parser.parse_args()
    _load_dotenv()
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())

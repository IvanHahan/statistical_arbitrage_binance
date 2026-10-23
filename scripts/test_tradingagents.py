#!/usr/bin/env python3
"""Smoke-test TradingAgents against one ticker (ADR-020).

Uses the same ``DEFAULT_CONFIG`` + ``TRADINGAGENTS_*`` / provider key env
vars as ``src.agent_pipeline.analyzer``. Does not touch Redis or the bot.

Examples::

    # OpenRouter (active default). Leave BACKEND_URL unset.
    export TRADINGAGENTS_LLM_PROVIDER=openrouter
    export OPENROUTER_API_KEY=...
    export TRADINGAGENTS_DEEP_THINK_LLM=openai/gpt-6.1-sol
    export TRADINGAGENTS_QUICK_THINK_LLM=openai/gpt-6-luna

    # OpenCode Zen (alternative)
    export TRADINGAGENTS_LLM_PROVIDER=openai_compatible
    export TRADINGAGENTS_LLM_BACKEND_URL=https://opencode.ai/zen/v1
    export OPENAI_COMPATIBLE_API_KEY=...
    export TRADINGAGENTS_DEEP_THINK_LLM=deepseek-v4-pro
    export TRADINGAGENTS_QUICK_THINK_LLM=deepseek-v4-flash

    python scripts/test_tradingagents.py SOL-USD --asset-type crypto
    python scripts/test_tradingagents.py NVDA --date 2026-08-20
    python scripts/test_tradingagents.py BTC-USD --asset-type crypto --debug
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

# Allow ``python scripts/test_tradingagents.py`` from repo root.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _load_dotenv() -> None:
    env_path = _REPO_ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(env_path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run TradingAgentsGraph.propagate for one ticker"
    )
    parser.add_argument(
        "ticker",
        help="Yahoo-style ticker (e.g. NVDA, SOL-USD, BTC-USD)",
    )
    parser.add_argument(
        "--date",
        default=datetime.now(UTC).strftime("%Y-%m-%d"),
        help="Analysis date YYYY-MM-DD (default: today UTC)",
    )
    parser.add_argument(
        "--asset-type",
        choices=("stock", "crypto"),
        default="stock",
        help="TradingAgents asset pipeline (default: stock)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable TradingAgentsGraph debug=True",
    )
    args = parser.parse_args()
    _load_dotenv()

    try:
        from tradingagents.default_config import DEFAULT_CONFIG
        from tradingagents.graph.trading_graph import TradingAgentsGraph
    except ImportError as exc:
        print(
            "tradingagents is not installed. Run:\n"
            "  pip install -e ../TradingAgents\n"
            "  # or: pip install -r requirements.txt",
            file=sys.stderr,
        )
        print(f"Import error: {exc}", file=sys.stderr)
        return 1

    from src.agent_pipeline.analyzer import normalize_action

    config = DEFAULT_CONFIG.copy()
    print("=== TradingAgents smoke test ===")
    print(f"ticker:       {args.ticker}")
    print(f"date:         {args.date}")
    print(f"asset_type:   {args.asset_type}")
    print(f"llm_provider: {config.get('llm_provider')}")
    print(f"deep_think:   {config.get('deep_think_llm')}")
    print(f"quick_think:  {config.get('quick_think_llm')}")
    print(f"backend_url:  {config.get('backend_url')}")
    key_set = any(
        os.environ.get(name)
        for name in (
            "OPENAI_COMPATIBLE_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GOOGLE_API_KEY",
            "OPENROUTER_API_KEY",
        )
    )
    print(f"api key set:  {key_set}")

    from src.agent_pipeline.llm_backend import cap_trading_agents_llms

    graph = TradingAgentsGraph(debug=args.debug, config=config)
    output_cap = cap_trading_agents_llms(graph)
    print(f"max_tokens:   {output_cap if output_cap is not None else 'unset'}")
    print("--- running propagate (may take several minutes) ---")
    try:
        final_state, decision = graph.propagate(
            args.ticker, args.date, asset_type=args.asset_type
        )
    except Exception as exc:
        print(f"propagate failed: {exc}", file=sys.stderr)
        return 2

    action, rating, summary = normalize_action(decision)
    print("=== raw decision ===")
    print(decision)
    print("=== normalized ===")
    print(f"action:  {action}")
    print(f"rating:  {rating}")
    print(f"summary: {summary[:500]}{'…' if len(summary) > 500 else ''}")
    if isinstance(final_state, dict) and final_state:
        keys = sorted(final_state.keys())
        print(f"final_state keys ({len(keys)}): {', '.join(keys[:20])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import time
from typing import Any, List, Optional, cast

from loguru import logger
from pydantic import BaseModel

from src.llm.openai_client import OpenAIClient
from src.llm.parsers import parse_json, parse_output_with_thinking
from src.services.position_manager_service import PositionManagerService
from src.services.event_bus.service import RedisEventBusService
from src.strategies.trend_strategy import (
    TrendAnalysis,
    TrendStrategy,
    TrendStrategyConfig,
)


class LLMStrategyConfig(TrendStrategyConfig):
    """Configuration for LLM-based strategy."""

    take_profit_pct: float = 0.01


class PredictionItem(BaseModel):
    verdict: str  # "RISE", "FALL", or "STABLE"
    confidence: float  # Confidence score between 0 and 1


class Prediction(BaseModel):
    prediction_1h: PredictionItem
    prediction_1d: PredictionItem
    prediction_1w: PredictionItem


class LLMStrategy(TrendStrategy):
    """LLM-based trading strategy."""

    config_class = LLMStrategyConfig
    strategy_name = "llm_strategy"

    def __init__(
        self,
        config: LLMStrategyConfig,
        position_manager: PositionManagerService,
        openai_client: Optional[OpenAIClient] = None,
        *,
        event_bus_service: Optional[RedisEventBusService] = None,
        db_pool: Optional[Any] = None,
        strategy_name: Optional[str] = None,
    ) -> None:
        super().__init__(
            config,
            position_manager,
            event_bus_service=event_bus_service,
            db_pool=db_pool,
            strategy_name=strategy_name,
        )
        self.openai_client = openai_client or OpenAIClient()

    def validate_signal(self, signal: Any) -> bool:
        return True

    async def _manage_entries(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        current_price: float,
        n_active_positions: int,
    ) -> None:
        """Evaluate and potentially open new positions.

        Args:
            symbol: Trading symbol to potentially open position for
            analysis: Trend analysis results
            current_price: Current price
            n_active_positions: Number of active positions for this symbol
        """
        if n_active_positions >= self.max_positions:
            return

        avg_prices_list: List[float] = self.price_trackers[symbol].avg_prices.tolist()
        result = await self._llm_should_open_position(
            symbol,
            analysis,
            n_active_positions,
            avg_prices_list,
        )
        entry_signal, confidence, reasoning = result

        if entry_signal is not None and confidence is not None:
            reasoning_str = ", ".join(reasoning) if reasoning else ""
            reason_text = f"TREND_FOLLOWING_ENTRY {entry_signal}" + (
                f": {reasoning_str[:100]}" if reasoning_str else ""
            )
            await self.open_position(
                symbol,
                entry_signal,
                current_price,
                confidence,
                metadata={
                    "reason": reason_text,
                },
            )
            self._last_entry_time[symbol] = time.time()

    async def _llm_should_open_position(
        self,
        symbol: str,
        analysis: TrendAnalysis,
        n_active_positions: int,
        avg_prices: List[float],
    ) -> tuple[Optional[str], Optional[float], List[str]]:
        if n_active_positions >= self.max_positions:
            return None, None, None

        response = await self.openai_client.run(
            PROMPT.format(
                symbol=symbol,
                analysis={
                    "rsi": analysis.rsi,
                    "ema_diff": analysis.ema_diff,
                    "adx": analysis.adx,
                    "ema_diff_pct": analysis.ema_diff_pct,
                    "trend_strength": analysis.trend_strength,
                    "trend_direction": (
                        "UP"
                        if analysis.trend_direction == 1
                        else "DOWN"
                        if analysis.trend_direction == -1
                        else "NEUTRAL"
                    ),
                },
                avg_prices=avg_prices,
                config={
                    "candlestick_timeperiod": (
                        f"{self.config.price_tracker.tick_accumulation_sec // 60}"
                        " minutes"
                    ),
                    "lookback_period": self.config.price_tracker.lookback_period,
                    "slow_ema_period": self.config.price_tracker.slow_ema_period,
                    "fast_ema_period": self.config.price_tracker.fast_ema_period,
                    "rsi_period": self.config.price_tracker.rsi_period,
                },
            ),
            model="gpt-5-nano",
        )
        response = parse_output_with_thinking(response, thinking_token="JUSTIFICATION")
        parsed = parse_json(response.result, data_schema=Prediction)
        prediction = cast(Prediction, parsed)
        logger.info(f"LLM Strategy response for {symbol}:\n{response}")
        if (
            prediction.prediction_1h.verdict == "RISE"
            and prediction.prediction_1h.confidence >= 0.6
        ):
            return "LONG", prediction.prediction_1h.confidence, response.reasoning
        elif (
            prediction.prediction_1h.verdict == "FALL"
            and prediction.prediction_1h.confidence >= 0.6
        ):
            return "SHORT", prediction.prediction_1h.confidence, response.reasoning
        else:
            return None, 0.0, response.reasoning

    async def _should_exit_position(
        self,
        symbol: str,
        current_price: float,
        analysis: TrendAnalysis,
        position: Any,
    ) -> Optional[str]:
        if position.unrealized_pnl_pct >= self.config.take_profit_pct:
            return "TAKE_PROFIT_HIT"
        return None


PROMPT = """
You are a professional trader specializing in {symbol}.

You have access to web search tools to analyze current market
risks, news, and sentiment.
You also are given current trend analysis data: {analysis}.
The analysis data is based on the configuration: {config}.
Also the last per-candle average prices are: {avg_prices}.
Based on your research, provide a prediction for short-term (1 hour),
medium-term (1 day), and long-term (1 week) trends for {symbol}.

## Prediction Schena:
{{
    "prediction_1h": {{
        "verdict": "<RISE|FALL|STABLE>",
        "confidence": <float 0-1>
    }},
    "prediction_1d": {{
        "verdict": "<RISE|FALL|STABLE>",
        "confidence": <float 0-1>
    }},
    "prediction_1w": {{
        "verdict": "<RISE|FALL|STABLE>",
        "confidence": <float 0-1>
    }}
}}

## Instructions:
1. Check latest news, tweets, and market sentiment for
   any relevant information. Use web search tools.
2. Check recent world political/economic events that could
   impact {symbol}. Use web search tools.
3. Analyze the provided trend data for insights on market direction.
4. Using all of the above, provide predictions for short/medium/long-term trends.

## Rules:
- Do not mention urls in your reasoning.
- Pay close attention to global economic or political events that could
  impact the market. If unsure, prefer HOLD. For example, when Trump
  imposed global tariffs, it caused massive drop in stock markets and
  crypto.

## Response Format (strictly follow including tags):
JUSTIFICATION: <Step-by-step reasoning process with numbered points
(8 steps max, <=20 words each)>
FINAL_OUTPUT: <prediction_json>
"""


if __name__ == "__main__":
    llm_strategy: Any = LLMStrategy(
        config=LLMStrategyConfig(),
        position_manager=cast(PositionManagerService, None),
        openai_client=OpenAIClient(),
    )
    response = llm_strategy._llm_should_open_position(
        symbol="BTCUSDT",
        analysis=TrendAnalysis(
            rsi=55.0,
            ema_diff=1.08,
            adx=30.0,
            ema_diff_pct=1.07,
            trend_strength=12,
            trend_direction=1,
            atr=0.001,
            ema_slope=0.001,
            momentum=0.002,
        ),
        avg_prices=[93100, 93200, 93300, 93400, 93500],
        n_active_positions=0,
    )
    print(response)

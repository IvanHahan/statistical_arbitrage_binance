import os
from dataclasses import dataclass, field
from typing import Any, List, Optional

from openai import AsyncOpenAI
from pydantic import Field
from pydantic_settings import BaseSettings


class OpenAISettings(BaseSettings):
    api_key: str = Field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))


@dataclass
class OpenAIResponseTrace:
    """Responses API result with output-item trace (web_search verification)."""

    output_text: str
    output_item_types: List[str] = field(default_factory=list)
    web_search_call_count: int = 0

    @property
    def used_web_search(self) -> bool:
        return self.web_search_call_count > 0


class OpenAIClient:
    """Thin AsyncOpenAI wrapper.

    Client construction is deferred until first use so importing / registering
    ``LLMStrategy`` does not crash when ``OPENAI_API_KEY`` is unset (agent
    strategies use different provider env vars).
    """

    def __init__(self, settings: Optional[OpenAISettings] = None):
        self.settings = settings or OpenAISettings()
        self._client: Optional[AsyncOpenAI] = None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            key = (self.settings.api_key or "").strip()
            if not key:
                raise RuntimeError(
                    "OPENAI_API_KEY is not set; required for LLMStrategy / OpenAIClient"
                )
            self._client = AsyncOpenAI(api_key=key)
        return self._client

    async def run_with_trace(
        self, message: str, model: str = "gpt-5-nano", **kwargs: Any
    ) -> OpenAIResponseTrace:
        response = await self.client.responses.create(
            model=model,
            tools=[{"type": "web_search"}],
            input=message,
            **kwargs,
        )
        item_types: List[str] = []
        web_search_calls = 0
        for item in response.output or []:
            item_type = str(getattr(item, "type", type(item).__name__))
            item_types.append(item_type)
            if item_type == "web_search_call":
                web_search_calls += 1
        return OpenAIResponseTrace(
            output_text=response.output_text or "",
            output_item_types=item_types,
            web_search_call_count=web_search_calls,
        )

    async def run(self, message: str, model: str = "gpt-5-nano", **kwargs: Any) -> Any:
        trace = await self.run_with_trace(message, model=model, **kwargs)
        return trace.output_text


prompt = """
You are a professional trader specializing in BTC.
You have access to web search tools to analyze current market
risks, news, and sentiment.
Based on your research, provide a clear recommendation: should you
go long, short, or hold a position in {asset}?
Justify your conclusion with relevant market data and reasoning.
"""

if __name__ == "__main__":
    client = OpenAIClient()
    response = client.run(prompt)
    print(response)

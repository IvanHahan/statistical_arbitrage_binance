import os
from typing import Any, Optional

from openai import AsyncOpenAI
from pydantic import Field
from pydantic_settings import BaseSettings


class OpenAISettings(BaseSettings):
    api_key: str = Field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))


class OpenAIClient:
    def __init__(self, settings: Optional[OpenAISettings] = None):
        self.settings = settings or OpenAISettings()
        self.client = AsyncOpenAI(api_key=self.settings.api_key)

    async def run(self, message: str, model: str = "gpt-5-nano", **kwargs: Any) -> Any:
        response = await self.client.responses.create(
            model=model, tools=[{"type": "web_search"}], input=message
        )
        return response.output_text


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

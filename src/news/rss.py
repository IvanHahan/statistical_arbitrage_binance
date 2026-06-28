import asyncio
from typing import Dict, List, Set

import aiohttp
import feedparser  # type: ignore[import]
from pydantic import BaseModel


class NewsItem(BaseModel):
    title: str
    summary: str
    url: str
    published: str
    source: str


class NewsFetcher:
    def __init__(self, feeds: Dict[str, str]):
        """
        feeds: dict where key = source name, value = RSS URL
        example:
            {
                "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
                "newsbtc": "https://newsbtc.com/feed/"
            }
        """
        self.feeds = feeds
        self.seen_ids: Set[str] = set()

    async def _fetch_text(self, session: aiohttp.ClientSession, url: str) -> str:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            return await resp.text()

    async def _fetch_feed(
        self, session: aiohttp.ClientSession, source: str, url: str
    ) -> List[NewsItem]:
        try:
            raw = await self._fetch_text(session, url)
            parsed = feedparser.parse(raw)

            items = []
            for entry in parsed.entries:
                uid = getattr(entry, "id", None) or entry.link

                if uid in self.seen_ids:
                    continue

                self.seen_ids.add(uid)

                item = NewsItem(
                    title=entry.title,
                    summary=getattr(entry, "summary", ""),
                    url=entry.link,
                    published=getattr(entry, "published", ""),
                    source=source,
                )
                items.append(item)

            return items

        except Exception as e:
            print(f"Error fetching {source}: {e}")
            return []

    async def get_latest_news(self) -> List[NewsItem]:
        """
        Fetches new (unseen) items from all feeds.
        Returns list of NewsItem.
        """
        async with aiohttp.ClientSession() as session:
            tasks = [
                self._fetch_feed(session, source, url)
                for source, url in self.feeds.items()
            ]
            results = await asyncio.gather(*tasks)
            # flatten list of lists
            return [item for sub in results for item in sub]


if __name__ == "__main__":
    feeds = {
        "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "newsbtc": "https://newsbtc.com/feed/",
    }

    fetcher = NewsFetcher(feeds)

    async def main() -> None:
        news_items = await fetcher.get_latest_news()
        for item in news_items:
            print(f"[{item.source}] {item.title} - {item.summary}")

    asyncio.run(main())

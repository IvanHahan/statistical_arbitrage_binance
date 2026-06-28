import asyncio
import os
from typing import List, Optional, Set

import tweepy  # type: ignore[import]
from pydantic import BaseModel


class TweetItem(BaseModel):
    id: str
    text: str
    username: str
    created_at: str
    url: str
    source: str = "twitter"


class TweetFetcher:
    def __init__(self, query: str, limit: int = 20, bearer_token: Optional[str] = None):
        """
        query: twitter search query, e.g. 'bitcoin OR btc OR eth lang:en'
        limit: max tweets per fetch
        bearer_token: Twitter API v2 Bearer Token (or set TWITTER_BEARER_TOKEN env var)
        """
        self.query = query
        self.limit = limit
        self.seen_ids: Set[str] = set()

        token = bearer_token or os.getenv("TWITTER_BEARER_TOKEN")
        if not token:
            raise ValueError(
                "Bearer token required. Pass bearer_token or set "
                "TWITTER_BEARER_TOKEN env var"
            )

        self.client = tweepy.Client(bearer_token=token)

    async def get_latest_tweets(self) -> List[TweetItem]:
        """
        Fetch latest tweets matching the query using Twitter API v2.
        """
        loop = asyncio.get_event_loop()

        def fetch() -> list[TweetItem]:
            tweets: list[TweetItem] = []
            try:
                response = self.client.search_recent_tweets(
                    query=self.query,
                    max_results=min(self.limit, 100),  # API max is 100
                    tweet_fields=["created_at", "author_id"],
                    expansions=["author_id"],
                    user_fields=["username"],
                )

                if not response.data:
                    return tweets

                # Create user lookup
                users = {user.id: user for user in response.includes["users"]}

                for tweet in response.data:
                    if tweet.id in self.seen_ids:
                        continue

                    self.seen_ids.add(tweet.id)
                    user = users.get(tweet.author_id)

                    item = TweetItem(
                        id=str(tweet.id),
                        text=tweet.text,
                        username=user.username if user else "unknown",
                        created_at=str(tweet.created_at),
                        url=(
                            f"https://twitter.com/{user.username}/status/{tweet.id}"
                            if user
                            else f"https://twitter.com/i/status/{tweet.id}"
                        ),
                        source="tweepy",
                    )
                    tweets.append(item)

                    if len(tweets) >= self.limit:
                        break

            except tweepy.TweepyException as e:
                print(f"Error fetching tweets: {e}")

            return tweets

        return await loop.run_in_executor(None, fetch)


if __name__ == "__main__":

    async def main() -> None:
        # Set your Bearer Token via environment variable or pass directly
        # Get it from: https://developer.twitter.com/en/portal/dashboard
        fetcher = TweetFetcher(
            query="bitcoin OR btc lang:en",
            limit=10,
            # bearer_token="your_bearer_token_here"
            # or use TWITTER_BEARER_TOKEN env var
        )

        tweets = await fetcher.get_latest_tweets()
        for tweet in tweets:
            print(
                f"{tweet.created_at} - {tweet.username}: "
                f"{tweet.text}\nURL: {tweet.url}\n"
            )

    asyncio.run(main())

"""Keyless web helpers for the NOOA ranker agent (ADR-020)."""

from __future__ import annotations

import html
import json
import re
from typing import Any

import httpx

_USER_AGENT = "stat-arb-agent-ranker/1.0"


def ddg_instant_search(query: str) -> dict[str, Any]:
    """DuckDuckGo instant-answer API (no API key)."""
    response = httpx.get(
        "https://api.duckduckgo.com/",
        params={"q": query, "format": "json", "no_redirect": 1},
        headers={"User-Agent": _USER_AGENT},
        timeout=20.0,
    )
    response.raise_for_status()
    data = response.json()
    related: list[str] = []
    for item in data.get("RelatedTopics") or []:
        if isinstance(item, dict) and item.get("Text"):
            related.append(str(item["Text"]))
        elif isinstance(item, dict):
            for sub in item.get("Topics") or []:
                if isinstance(sub, dict) and sub.get("Text"):
                    related.append(str(sub["Text"]))
    return {
        "query": query,
        "heading": data.get("Heading") or "",
        "abstract": data.get("AbstractText") or "",
        "source": data.get("AbstractURL") or "",
        "related": related[:5],
    }


def ddg_lite_search(query: str, *, max_results: int = 5) -> list[dict[str, str]]:
    """Scrape DuckDuckGo lite HTML (no API key). Best-effort parsing."""
    response = httpx.post(
        "https://lite.duckduckgo.com/lite/",
        data={"q": query},
        headers={"User-Agent": _USER_AGENT},
        timeout=20.0,
    )
    response.raise_for_status()
    text = response.text
    rows = re.findall(
        r'<a rel="nofollow" class="result-link" href="([^"]+)">([^<]+)</a>',
        text,
    )
    snippets = re.findall(
        r'<td class="result-snippet">([^<]+)</td>',
        text,
    )
    out: list[dict[str, str]] = []
    for idx, (href, title) in enumerate(rows[:max_results]):
        snippet = snippets[idx] if idx < len(snippets) else ""
        out.append(
            {
                "title": html.unescape(title.strip()),
                "url": html.unescape(href.strip()),
                "snippet": html.unescape(snippet.strip()),
            }
        )
    return out


def fetch_page_excerpt(url: str, *, max_chars: int = 3000) -> str:
    """Fetch a public URL and return a plain-text excerpt."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("Only http/https URLs are allowed")
    response = httpx.get(
        url,
        headers={"User-Agent": _USER_AGENT},
        timeout=20.0,
        follow_redirects=True,
    )
    response.raise_for_status()
    raw = response.text
    # Strip scripts/styles/tags — good enough for ranker snippets.
    raw = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<[^>]+>", " ", raw)
    raw = html.unescape(re.sub(r"\s+", " ", raw)).strip()
    return raw[:max_chars]


def search_web_summary(query: str, *, max_results: int = 5) -> str:
    """Combined instant + lite search JSON for the ranker agent."""
    instant = ddg_instant_search(query)
    lite: list[dict[str, str]] = []
    try:
        lite = ddg_lite_search(query, max_results=max_results)
    except Exception:
        lite = []
    return json.dumps({"instant": instant, "results": lite}, ensure_ascii=False)


__all__ = [
    "ddg_instant_search",
    "ddg_lite_search",
    "fetch_page_excerpt",
    "search_web_summary",
]

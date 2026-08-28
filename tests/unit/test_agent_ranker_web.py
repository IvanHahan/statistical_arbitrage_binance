"""Unit tests for ranker web helpers."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.agent_pipeline.ranker_web import ddg_instant_search, search_web_summary


@pytest.mark.unit
def test_ddg_instant_search_parses_json():
    payload = {
        "Heading": "Bitcoin",
        "AbstractText": "Crypto asset",
        "RelatedTopics": [{"Text": "BTC price"}],
    }
    mock_resp = MagicMock()
    mock_resp.json.return_value = payload
    mock_resp.raise_for_status = MagicMock()
    with patch("src.agent_pipeline.ranker_web.httpx.get", return_value=mock_resp):
        out = ddg_instant_search("BTC news")
    assert out["heading"] == "Bitcoin"
    assert out["abstract"] == "Crypto asset"
    assert out["related"] == ["BTC price"]


@pytest.mark.unit
def test_search_web_summary_includes_instant():
    with patch(
        "src.agent_pipeline.ranker_web.ddg_instant_search",
        return_value={"query": "ETH", "abstract": "ok"},
    ), patch(
        "src.agent_pipeline.ranker_web.ddg_lite_search",
        return_value=[{"title": "t", "url": "u", "snippet": "s"}],
    ):
        raw = search_web_summary("ETH news")
    assert "ETH" in raw
    assert "ok" in raw

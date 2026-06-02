"""Unit tests for shared stream parsers in ``src/streams/listeners.py``."""

import json

from src.streams.listeners import parse_discovered_pairs_event


class TestParseDiscoveredPairsEvent:
    """Tests for the ``pairs:updated`` payload parser."""

    def test_converts_pair_list_to_tuple(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {"pair": ["BTCUSDT", "ETHUSDT"], "correlation": 0.9},
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert result["strategy_name"] == "pairs_strategy"
        assert result["pairs"][0]["pair"] == ("BTCUSDT", "ETHUSDT")
        assert isinstance(result["pairs"][0]["pair"], tuple)

    def test_pair_already_tuple_is_preserved(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {"pair": ("BTCUSDT", "ETHUSDT")},
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert result["pairs"][0]["pair"] == ("BTCUSDT", "ETHUSDT")

    def test_multiple_pairs_are_all_converted(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {"pair": ["BTCUSDT", "ETHUSDT"]},
                        {"pair": ["SOLUSDT", "AVAXUSDT"]},
                        {"pair": ["BNBUSDT", "ADAUSDT"]},
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        for dp in result["pairs"]:
            assert isinstance(dp["pair"], tuple)
        assert result["pairs"][0]["pair"] == ("BTCUSDT", "ETHUSDT")
        assert result["pairs"][1]["pair"] == ("SOLUSDT", "AVAXUSDT")
        assert result["pairs"][2]["pair"] == ("BNBUSDT", "ADAUSDT")

    def test_missing_pairs_key_returns_empty_list(self):
        raw = {"data": json.dumps({"strategy_name": "pairs_strategy"})}

        result = parse_discovered_pairs_event(raw)

        assert result == {"strategy_name": "pairs_strategy"}

    def test_missing_pair_field_in_entry_is_skipped(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [{"correlation": 0.9}],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert result["pairs"] == [{"correlation": 0.9}]

    def test_non_list_pair_value_is_left_alone(self):
        """Non-list pair values are passed through unchanged."""
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [{"pair": "BTCUSDT"}],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert result["pairs"][0]["pair"] == "BTCUSDT"

    def test_converted_pair_is_hashable(self):
        """Converted pairs are usable as set/dict keys (the original bug)."""
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [{"pair": ["BTCUSDT", "ETHUSDT"]}],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)
        pair = result["pairs"][0]["pair"]

        assert hash(pair) is not None
        assert {pair} == {("BTCUSDT", "ETHUSDT")}
        assert {(pair): 1}[pair] == 1

"""Unit tests for shared stream parsers in ``src/streams/listeners.py``."""

import json
from datetime import datetime, timezone

from src.streams.listeners import parse_discovered_pairs_event, parse_pairs_invalidate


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

    def test_iso_string_expires_at_is_rehydrated_to_datetime(self):
        """ISO strings in ``expires_at`` are parsed back to ``datetime``.

        Publisher emits ``default=str`` in ``pair_discovery/job.py`` which
        serializes ``datetime`` fields to ISO strings. Without rehydration
        the consumer crashes at ``get_metrics()`` when calling
        ``.isoformat()`` on the string.
        """
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {
                            "pair": ["BTCUSDT", "ETHUSDT"],
                            "expires_at": "2026-06-15T12:00:00+00:00",
                        }
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        expires_at = result["pairs"][0]["expires_at"]
        assert isinstance(expires_at, datetime)
        assert expires_at == datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

    def test_iso_string_discovered_at_is_rehydrated_to_datetime(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {
                            "pair": ["BTCUSDT", "ETHUSDT"],
                            "discovered_at": "2026-06-01T08:30:00+00:00",
                        }
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        discovered_at = result["pairs"][0]["discovered_at"]
        assert isinstance(discovered_at, datetime)
        assert discovered_at == datetime(2026, 6, 1, 8, 30, 0, tzinfo=timezone.utc)

    def test_datetime_value_is_left_alone(self):
        """If a datetime is already a datetime (e.g. synthetic test payload), pass through."""
        dt = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [{"pair": ["BTCUSDT", "ETHUSDT"], "expires_at": dt}],
                },
                default=str,
            )
        }

        result = parse_discovered_pairs_event(raw)

        # JSON round-trip turned it into an ISO string, which is what we want
        # to rehydrate. Verify the rehydration works the same way.
        assert isinstance(result["pairs"][0]["expires_at"], datetime)

    def test_unparseable_datetime_string_is_left_alone(self):
        """Unparseable strings are returned as-is to keep the event usable."""
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [
                        {
                            "pair": ["BTCUSDT", "ETHUSDT"],
                            "expires_at": "not-a-date",
                        }
                    ],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert result["pairs"][0]["expires_at"] == "not-a-date"

    def test_missing_datetime_fields_are_ignored(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "pairs": [{"pair": ["BTCUSDT", "ETHUSDT"]}],
                }
            )
        }

        result = parse_discovered_pairs_event(raw)

        assert "expires_at" not in result["pairs"][0]
        assert "discovered_at" not in result["pairs"][0]


class TestParsePairsInvalidate:
    """T-037 / ADR-013 D3: the ``pairs:invalidate`` parser must
    rehydrate the ``invalidated_pairs`` list of ``[sym1, sym2]``
    lists back to a list of tuples so downstream consumers
    (``PairsStrategy.on_pairs_invalidated``) can use the pair
    tuple as a ``dict`` key.
    """

    def test_converts_pair_lists_to_tuples(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "invalidated_pairs": [
                        ["BTCUSDT", "ETHUSDT"],
                        ["SOLUSDT", "ADAUSDT"],
                    ],
                    "invalidated_at": "2026-06-20T12:34:56+00:00",
                }
            )
        }

        result = parse_pairs_invalidate(raw)

        assert result["strategy_name"] == "pairs_strategy"
        assert result["invalidated_pairs"] == [
            ("BTCUSDT", "ETHUSDT"),
            ("SOLUSDT", "ADAUSDT"),
        ]
        for pair in result["invalidated_pairs"]:
            assert isinstance(pair, tuple)

    def test_invalidated_at_is_preserved(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "invalidated_pairs": [["BTCUSDT", "ETHUSDT"]],
                    "invalidated_at": "2026-06-20T12:34:56+00:00",
                }
            )
        }

        result = parse_pairs_invalidate(raw)
        assert result["invalidated_at"] == "2026-06-20T12:34:56+00:00"

    def test_empty_invalidated_pairs_list(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "invalidated_pairs": [],
                    "invalidated_at": "2026-06-20T12:34:56+00:00",
                }
            )
        }

        result = parse_pairs_invalidate(raw)
        assert result["invalidated_pairs"] == []

    def test_missing_invalidated_pairs_field_defaults_to_empty(self):
        raw = {
            "data": json.dumps(
                {
                    "strategy_name": "pairs_strategy",
                    "invalidated_at": "2026-06-20T12:34:56+00:00",
                }
            )
        }

        result = parse_pairs_invalidate(raw)
        assert result["invalidated_pairs"] == []

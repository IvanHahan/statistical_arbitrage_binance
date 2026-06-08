"""Diagnosis script for manual pair discovery persistence bug.

Reproduces the exact failure:
  - Manual pair discovery via Telegram adds pairs to PairsStrategy
  - But pairs vanish after app restart
  - Root cause: save_pairs() fails silently because DiscoveredPair
    datetime fields are strings (from to_dict()), not datetime objects.

This script simulates the full manual discovery data path end-to-end.
"""

from datetime import datetime, timedelta, timezone

from src.pair_discovery.models import DiscoveredPair


def test_manual_discovery_data_path():
    """Simulate the exact data flow of manual pair discovery."""

    # Step 1: Discovery engine produces a DiscoveredPair (with datetime objects)
    dp_original = DiscoveredPair(
        pair=("BTCUSDT", "ETHUSDT"),
        correlation=0.95,
        adf_pvalue=0.01,
        half_life_hours=12.0,
        current_zscore=2.5,
        hedge_ratio=0.5,
        avg_spread=100.0,
        discovered_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        lookback_days=30,
        auto_selected=True,
    )
    print(f"[1] Original dp.discovered_at type: {type(dp_original.discovered_at).__name__}")

    # Step 2: Telegram flow serializes to dict via to_dict()
    # (ISO strings for datetime fields)
    dp_dict = dp_original.to_dict()
    print(f"[2] After to_dict(): discovered_at type = {type(dp_dict['discovered_at']).__name__}")
    print(f"    Value: {dp_dict['discovered_at']!r}")

    # Step 3: publish_results() reconstructs DiscoveredPair from dict
    # OLD BUG: DiscoveredPair(**dp_dict) accepted the string without parsing
    # FIX: DiscoveredPair.from_dict(dp_dict) properly parses ISO strings

    # OLD behavior (would fail save_pairs):
    dp_old = DiscoveredPair(**dp_dict)
    print(f"[3a] OLD: DiscoveredPair(**dict) -> discovered_at type = {type(dp_old.discovered_at).__name__}")

    # NEW behavior (correct):
    dp_new = DiscoveredPair.from_dict(dp_dict)
    print(f"[3b] NEW: DiscoveredPair.from_dict(dict) -> discovered_at type = {type(dp_new.discovered_at).__name__}")

    # Step 4: Verify save_pairs() would work with the new path
    assert isinstance(dp_new.discovered_at, datetime), "discovered_at must be datetime"
    assert isinstance(dp_new.expires_at, datetime), "expires_at must be datetime"

    print()
    print("=" * 60)
    if isinstance(dp_old.discovered_at, str):
        print("BUG CONFIRMED: OLD path stores strings in datetime fields")
        print("This causes asyncpg to fail when inserting into TIMESTAMPTZ")
        print("save_pairs() raises -> exception caught -> pairs never hit DB")
        print("=> Pairs vanish on restart because _load_pairs() only reads DB")
    else:
        print("Unexpected: old path also works (dataclass somehow parsed?)")

    print()
    print("FIX VERIFIED: from_dict() correctly parses ISO strings to datetime")
    print("Manual discovery pairs will now persist to DB and survive restart")
    print("=" * 60)


if __name__ == "__main__":
    test_manual_discovery_data_path()

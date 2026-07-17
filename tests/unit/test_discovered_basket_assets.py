"""Unit tests for order-independent discovered-basket asset identity."""

from __future__ import annotations

from src.data_operations.discovered_baskets import assets_match, basket_assets_key


def test_basket_assets_key_is_order_independent():
    assert basket_assets_key(("EWYUSDT", "AMDUSDT")) == basket_assets_key(
        ("AMDUSDT", "EWYUSDT")
    )


def test_assets_match_ignores_order():
    assert assets_match(["EWYUSDT", "AMDUSDT"], ("AMDUSDT", "EWYUSDT"))
    assert not assets_match(["AMDUSDT", "EWYUSDT"], ("AMDUSDT", "SPYUSDT"))

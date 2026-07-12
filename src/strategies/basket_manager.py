"""DEPRECATED — moved to :mod:`src.services.basket_service`."""

from src.services.basket_service import BasketService, BasketState, _default_expiry

BasketManager = BasketService

__all__ = [
    "BasketManager",
    "BasketService",
    "BasketState",
    "_default_expiry",
]

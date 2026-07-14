"""DEPRECATED — basket state lives on :class:`BasketStrategyService`."""

from src.services.basket_strategy_service import BasketStrategyService

BasketManager = BasketStrategyService

__all__ = ["BasketManager", "BasketStrategyService"]

"""Feasibility engine package."""

from feasibility.engine import evaluate_offer, round_half_up_cents
from feasibility.strategies import (
    DEFAULT_STRATEGY_REGISTRY,
    BalloonPaymentStrategy,
    EvenPaymentStrategy,
    PaymentStrategy,
    PaymentStrategyRegistry,
    StaircasePaymentStrategy,
)

__all__ = [
    "evaluate_offer",
    "round_half_up_cents",
    "PaymentStrategy",
    "EvenPaymentStrategy",
    "BalloonPaymentStrategy",
    "StaircasePaymentStrategy",
    "PaymentStrategyRegistry",
    "DEFAULT_STRATEGY_REGISTRY",
]

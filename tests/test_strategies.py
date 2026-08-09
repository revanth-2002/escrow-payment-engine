"""Unit tests for the payment strategy class hierarchy and strategy registry."""

from __future__ import annotations

from datetime import date
from typing import Sequence

import pytest

from feasibility.engine import EvalContext, PaymentPlan, evaluate_offer
from feasibility.helpers import load_case
from feasibility.models import CreditorRules
from feasibility.strategies import (
    DEFAULT_STRATEGY_REGISTRY,
    BalloonPaymentStrategy,
    EvenPaymentStrategy,
    PaymentStrategy,
    PaymentStrategyRegistry,
    StaircasePaymentStrategy,
)


def _sample_rules(*, even_pays: bool = False, balloon: bool = False) -> CreditorRules:
    return CreditorRules(
        max_terms=12,
        max_payments=12,
        min_payment_cents=2500,
        max_token_pays=6,
        min_payment_tiers=[],
        even_pays=even_pays,
        is_ballooning_allowed=balloon,
        max_segments=2,
        bank_fee_cents=500,
        program_fee_pct=0.0,
    )


def test_strategy_names_and_applicability():
    even_strat = EvenPaymentStrategy()
    balloon_strat = BalloonPaymentStrategy()
    staircase_strat = StaircasePaymentStrategy()

    assert even_strat.name == "even"
    assert balloon_strat.name == "balloon"
    assert staircase_strat.name == "staircase"

    even_rules = _sample_rules(even_pays=True)
    balloon_rules = _sample_rules(even_pays=False, balloon=True)
    staircase_rules = _sample_rules(even_pays=False, balloon=False)

    assert even_strat.is_applicable(even_rules) is True
    assert even_strat.is_applicable(balloon_rules) is False

    assert balloon_strat.is_applicable(balloon_rules) is True
    assert balloon_strat.is_applicable(even_rules) is False

    assert staircase_strat.is_applicable(staircase_rules) is True
    assert staircase_strat.is_applicable(balloon_rules) is False


def test_registry_register_and_unregister():
    registry = PaymentStrategyRegistry(strategies=[EvenPaymentStrategy()])
    assert len(registry.strategies) == 1
    assert registry.get_strategy("even") is not None
    assert registry.get_strategy("balloon") is None

    registry.register(BalloonPaymentStrategy())
    assert len(registry.strategies) == 2
    assert registry.get_strategy("balloon") is not None

    registry.unregister("even")
    assert len(registry.strategies) == 1
    assert registry.get_strategy("even") is None


class ExtraCustomPaymentStrategy(PaymentStrategy):
    """Example custom payment strategy to demonstrate easy extensibility."""

    @property
    def name(self) -> str:
        return "even"

    def is_applicable(self, rules: CreditorRules) -> bool:
        return rules.even_pays

    def generate_plans_for_count(
        self, k: int, ctx: EvalContext, rules: CreditorRules
    ) -> Sequence[PaymentPlan]:
        base = ctx.offer_total_cents // k
        remainder = ctx.offer_total_cents % k
        payments = [base] * k
        for i in range(k - remainder, k):
            payments[i] += 1
        return [PaymentPlan("even", tuple(payments))]


def test_custom_strategy_with_evaluate_offer():
    client, offer, rules = load_case("cases/case1_feasible_even")

    custom_registry = PaymentStrategyRegistry(strategies=[ExtraCustomPaymentStrategy()])
    result = evaluate_offer(client, offer, rules, strategy_registry=custom_registry)

    assert result.feasible is True
    assert result.pay_shape_used == "even"
    assert result.schedule is not None

"""Payment strategy pattern implementation for candidate plan generation.

This module provides the strategy pattern for payment plan generation, making it easy
to add new payment strategies by subclassing `PaymentStrategy` and registering them
in `PaymentStrategyRegistry`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from heapq import heappop, heappush
from typing import Sequence

from feasibility.helpers import compositions
from feasibility.models import CreditorRules
from feasibility.engine import EvalContext, PaymentPlan


def floor_for_payment(position: int, rules: CreditorRules) -> int:
    """Calculate the minimum payment floor for a given 1-based payment position."""
    floor = rules.min_payment_cents
    if position > rules.max_token_pays:
        floor = max(floor, rules.min_payment_cents + 1)
    for from_position, tier_floor in rules.min_payment_tiers:
        if position >= from_position:
            floor = max(floor, tier_floor)
    return floor


def floors_for_count(k: int, rules: CreditorRules) -> tuple[int, ...]:
    """Return a tuple of payment floors for positions 1..k."""
    return tuple(floor_for_payment(i, rules) for i in range(1, k + 1))


def is_non_decreasing(values: Sequence[int]) -> bool:
    """Check if sequence is non-decreasing."""
    return all(a <= b for a, b in zip(values, values[1:]))


def late_weighted_increments(lengths: Sequence[int], remainder: int) -> tuple[int, ...] | None:
    """Find segment increments that put as much extra money as possible late."""
    if remainder == 0:
        return tuple(0 for _ in lengths)
    if len(lengths) == 1:
        if remainder % lengths[0] == 0:
            return (remainder // lengths[0],)
        return None

    last_len = lengths[-1]
    target = remainder % last_len
    heap: list[tuple[int, int, int, tuple[int, ...]]] = []
    heappush(heap, (0, 0, 0, tuple(0 for _ in lengths[:-1])))
    best: dict[int, int] = {0: 0}

    while heap:
        cost, tie, residue, counts_so_far = heappop(heap)
        if residue == target and cost <= remainder:
            last_increment = (remainder - cost) // last_len
            return (*counts_so_far, last_increment)

        for idx, segment_len in enumerate(lengths[:-1]):
            next_cost = cost + segment_len
            if next_cost > remainder:
                continue
            next_residue = (residue + segment_len) % last_len
            if next_cost >= best.get(next_residue, remainder + 1):
                continue
            counts = list(counts_so_far)
            counts[idx] += 1
            best[next_residue] = next_cost
            heappush(heap, (next_cost, tie - idx, next_residue, tuple(counts)))

    return None


class PaymentStrategy(ABC):
    """Abstract Base Class for payment plan generation strategies.

    To add a new payment strategy:
    1. Subclass `PaymentStrategy`.
    2. Implement `name`, `is_applicable`, and `generate_plans_for_count`.
    3. Register your strategy instance with a `PaymentStrategyRegistry`.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Name or shape identifier of the payment strategy (e.g., 'even', 'balloon', 'staircase')."""
        pass

    @abstractmethod
    def is_applicable(self, rules: CreditorRules) -> bool:
        """Determine whether this strategy applies given the creditor rules."""
        pass

    @abstractmethod
    def generate_plans_for_count(
        self, k: int, ctx: EvalContext, rules: CreditorRules
    ) -> Sequence[PaymentPlan]:
        """Generate candidate PaymentPlan instances for a payment count k."""
        pass


class EvenPaymentStrategy(PaymentStrategy):
    """Strategy for generating even (equal or as equal as possible) payment plans."""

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


class BalloonPaymentStrategy(PaymentStrategy):
    """Strategy for generating balloon payment plans (floors early, remaining balance absorbed in final payment)."""

    @property
    def name(self) -> str:
        return "balloon"

    def is_applicable(self, rules: CreditorRules) -> bool:
        return not rules.even_pays and rules.is_ballooning_allowed

    def generate_plans_for_count(
        self, k: int, ctx: EvalContext, rules: CreditorRules
    ) -> Sequence[PaymentPlan]:
        if k == 1:
            payments = (ctx.offer_total_cents,)
        else:
            early = list(floors_for_count(k - 1, rules))
            final = ctx.offer_total_cents - sum(early)
            payments = tuple(early + [final])
        return [PaymentPlan("balloon", payments)]


class StaircasePaymentStrategy(PaymentStrategy):
    """Strategy for generating staircase payment plans (stepping levels)."""

    @property
    def name(self) -> str:
        return "staircase"

    def is_applicable(self, rules: CreditorRules) -> bool:
        return not rules.even_pays and not rules.is_ballooning_allowed

    def generate_plans_for_count(
        self, k: int, ctx: EvalContext, rules: CreditorRules
    ) -> Sequence[PaymentPlan]:
        floors = floors_for_count(k, rules)
        plans: list[PaymentPlan] = []
        seen: set[tuple[int, ...]] = set()
        max_segments = min(rules.max_segments, k)

        for segment_count in range(1, max_segments + 1):
            for lengths in compositions(k, segment_count):
                levels: list[int] = []
                start = 0
                for length in lengths:
                    segment_floors = floors[start : start + length]
                    levels.append(max(segment_floors))
                    start += length

                base_total = sum(length * level for length, level in zip(lengths, levels))
                remainder = ctx.offer_total_cents - base_total
                if remainder < 0:
                    continue

                increments = late_weighted_increments(lengths, remainder)
                if increments is None:
                    continue

                final_levels = [level + inc for level, inc in zip(levels, increments)]
                if not is_non_decreasing(final_levels):
                    continue

                payments: list[int] = []
                for length, level in zip(lengths, final_levels):
                    payments.extend([level] * length)

                payment_tuple = tuple(payments)
                if payment_tuple in seen:
                    continue
                seen.add(payment_tuple)

                plans.append(PaymentPlan("staircase", payment_tuple))

        for suffix_start in range(k):
            payments = list(floors)
            suffix_len = k - suffix_start
            remainder = ctx.offer_total_cents - sum(payments)
            if remainder < 0:
                continue
            add_each, extra = divmod(remainder, suffix_len)
            for idx in range(suffix_start, k):
                payments[idx] += add_each
            for idx in range(k - extra, k):
                payments[idx] += 1
            payment_tuple = tuple(payments)
            if payment_tuple in seen:
                continue
            seen.add(payment_tuple)
            plans.append(PaymentPlan("staircase", payment_tuple))

        return plans


class PaymentStrategyRegistry:
    """Registry and manager for active payment strategies.

    Allows registering custom or extra payment strategies dynamically.
    """

    def __init__(self, strategies: Sequence[PaymentStrategy] | None = None) -> None:
        self._strategies: list[PaymentStrategy] = []
        if strategies is not None:
            for s in strategies:
                self.register(s)
        else:
            self.register(EvenPaymentStrategy())
            self.register(BalloonPaymentStrategy())
            self.register(StaircasePaymentStrategy())

    def register(self, strategy: PaymentStrategy) -> None:
        """Register a new strategy instance."""
        self._strategies.append(strategy)

    def unregister(self, strategy_name: str) -> None:
        """Unregister a strategy by its name."""
        self._strategies = [s for s in self._strategies if s.name != strategy_name]

    def get_strategy(self, name: str) -> PaymentStrategy | None:
        """Retrieve a registered strategy by name."""
        for s in self._strategies:
            if s.name == name:
                return s
        return None

    @property
    def strategies(self) -> tuple[PaymentStrategy, ...]:
        """Return tuple of registered strategies."""
        return tuple(self._strategies)

    def get_applicable_strategies(self, rules: CreditorRules) -> list[PaymentStrategy]:
        """Return strategies that are applicable for given rules."""
        return [s for s in self._strategies if s.is_applicable(rules)]

    def generate_candidate_plans(
        self, ctx: EvalContext, rules: CreditorRules
    ) -> list[PaymentPlan]:
        """Generate candidate plans using applicable registered strategies."""
        plans: list[PaymentPlan] = []
        seen: set[tuple[str, tuple[int, ...]]] = set()
        max_k = min(ctx.max_payment_count, len(ctx.payment_cadence_dates))

        applicable = self.get_applicable_strategies(rules)

        for k in range(1, max_k + 1):
            for strategy in applicable:
                for plan in strategy.generate_plans_for_count(k, ctx, rules):
                    key = (plan.shape, plan.payments)
                    if key not in seen:
                        seen.add(key)
                        plans.append(plan)

        return plans


DEFAULT_STRATEGY_REGISTRY = PaymentStrategyRegistry()

__all__ = [
    "PaymentStrategy",
    "EvenPaymentStrategy",
    "BalloonPaymentStrategy",
    "StaircasePaymentStrategy",
    "PaymentStrategyRegistry",
    "DEFAULT_STRATEGY_REGISTRY",
    "floor_for_payment",
    "floors_for_count",
    "is_non_decreasing",
]

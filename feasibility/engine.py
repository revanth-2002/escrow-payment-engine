"""Feasibility engine entry point and core domain evaluation logic."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Sequence

from feasibility.helpers import (
    default_first_payment_date,
    find_minimum_amount,
    money_product,
    monthly_dates_until,
    offer_total_cents,
    program_fee_cents,
    round_half_up_cents,
)
from feasibility.models import (
    Client,
    CreditorRules,
    Offer,
)
@dataclass
class ScheduleRow:
    date: date
    creditor_payment_cents: int
    program_fee_cents: int
    bank_fee_cents: int
    balance_cents: int


@dataclass
class FundsOption:
    amount_cents: int
    within_guardrail: bool
    reason: str
    date: date | None = None
    num_drafts: int | None = None


@dataclass
class AdditionalFunds:
    lump_sum: FundsOption
    monthly_increment: FundsOption


@dataclass
class Result:
    feasible: bool
    pay_shape_used: str | None = None
    schedule: list[ScheduleRow] | None = None
    additional_funds: AdditionalFunds | None = None

    def to_dict(self) -> dict:
        out: dict = {"feasible": self.feasible, "pay_shape_used": self.pay_shape_used}
        out["schedule"] = (
            [
                {
                    "date": r.date.isoformat(),
                    "creditor_payment_cents": r.creditor_payment_cents,
                    "program_fee_cents": r.program_fee_cents,
                    "bank_fee_cents": r.bank_fee_cents,
                    "balance_cents": r.balance_cents,
                }
                for r in self.schedule
            ]
            if self.schedule is not None
            else None
        )
        if self.additional_funds is None:
            out["additional_funds"] = None
        else:

            def opt(o: FundsOption) -> dict:
                d = {
                    "amount_cents": o.amount_cents,
                    "within_guardrail": o.within_guardrail,
                    "reason": o.reason,
                }
                if o.date is not None:
                    d["date"] = o.date.isoformat()
                if o.num_drafts is not None:
                    d["num_drafts"] = o.num_drafts
                return d

            out["additional_funds"] = {
                "lump_sum": opt(self.additional_funds.lump_sum),
                "monthly_increment": opt(self.additional_funds.monthly_increment),
            }
        return out


@dataclass(frozen=True)
class EvalContext:
    offer_total_cents: int
    program_fee_total_cents: int
    horizon: date
    first_payment_date: date
    max_payment_count: int
    payment_cadence_dates: tuple[date, ...]
    fee_cadence_dates: tuple[date, ...]


@dataclass(frozen=True)
class PaymentPlan:
    shape: str
    payments: tuple[int, ...]


from feasibility.strategies import (
    DEFAULT_STRATEGY_REGISTRY,
    BalloonPaymentStrategy,
    EvenPaymentStrategy,
    PaymentStrategy,
    PaymentStrategyRegistry,
    StaircasePaymentStrategy,
    floor_for_payment,
    floors_for_count,
    is_non_decreasing,
)


def build_context(client: Client, offer: Offer, rules: CreditorRules) -> EvalContext:
    first_payment_date = offer.first_payment_date or default_first_payment_date(client)
    max_payment_count = min(rules.max_terms, rules.max_payments)
    all_cadence_dates = monthly_dates_until(first_payment_date, client.last_draft_date)
    payment_cadence_dates = all_cadence_dates[:max_payment_count]
    return EvalContext(
        offer_total_cents=offer_total_cents(offer),
        program_fee_total_cents=program_fee_cents(offer, rules),
        horizon=client.last_draft_date,
        first_payment_date=first_payment_date,
        max_payment_count=max_payment_count,
        payment_cadence_dates=payment_cadence_dates,
        fee_cadence_dates=all_cadence_dates,
    )


def is_evenish(payments: Sequence[int]) -> bool:
    if not payments:
        return False
    return max(payments) - min(payments) <= 1 and is_non_decreasing(payments)


def count_token_pays(payments: Sequence[int], rules: CreditorRules) -> int:
    return sum(1 for p in payments if p == rules.min_payment_cents)


def count_segments(payments: Sequence[int]) -> int:
    return len(set(payments))


def validate_payment_plan(plan: PaymentPlan, ctx: EvalContext, rules: CreditorRules) -> bool:
    payments = plan.payments
    k = len(payments)
    if k < 1 or k > ctx.max_payment_count or k > len(ctx.payment_cadence_dates):
        return False
    if sum(payments) != ctx.offer_total_cents:
        return False
    if not is_non_decreasing(payments):
        return False
    if count_token_pays(payments, rules) > rules.max_token_pays:
        return False
    for idx, payment in enumerate(payments, start=1):
        if payment < floor_for_payment(idx, rules):
            return False
    if rules.even_pays and (plan.shape != "even" or not is_evenish(payments)):
        return False
    if plan.shape == "balloon" and not rules.is_ballooning_allowed:
        return False
    if plan.shape == "staircase" and count_segments(payments) > rules.max_segments:
        return False
    return True


def generate_candidate_payment_plans(
    ctx: EvalContext,
    rules: CreditorRules,
    strategy_registry: PaymentStrategyRegistry | None = None,
) -> list[PaymentPlan]:
    registry = strategy_registry or DEFAULT_STRATEGY_REGISTRY
    plans: list[PaymentPlan] = []
    seen: set[tuple[str, tuple[int, ...]]] = set()

    raw_candidates = registry.generate_candidate_plans(ctx, rules)
    for plan in raw_candidates:
        if not validate_payment_plan(plan, ctx, rules):
            continue
        key = (plan.shape, plan.payments)
        if key in seen:
            continue
        seen.add(key)
        plans.append(plan)

    return plans


def future_ledger_entries(client: Client) -> list[tuple[date, int, str]]:
    return [
        (entry.date, entry.amount_cents, entry.type)
        for entry in client.ledger
        if client.as_of_date < entry.date <= client.last_draft_date
    ]


def future_draft_count(client: Client) -> int:
    return sum(1 for _, _, entry_type in future_ledger_entries(client) if entry_type == "credit")


def simulate_plan(
    client: Client,
    rules: CreditorRules,
    ctx: EvalContext,
    plan: PaymentPlan,
    extra_lump: tuple[date, int] | None = None,
    draft_increment_cents: int = 0,
) -> list[ScheduleRow] | None:
    credits_by_date: dict[date, int] = defaultdict(int)
    debits_by_date: dict[date, int] = defaultdict(int)

    for entry_date, amount, entry_type in future_ledger_entries(client):
        if entry_type == "credit":
            credits_by_date[entry_date] += amount + draft_increment_cents
        else:
            debits_by_date[entry_date] += amount

    if extra_lump is not None:
        lump_date, lump_amount = extra_lump
        if client.as_of_date < lump_date <= ctx.horizon:
            credits_by_date[lump_date] += lump_amount
        elif lump_amount:
            return None

    payment_by_date = {
        payment_date: payment
        for payment_date, payment in zip(ctx.payment_cadence_dates, plan.payments)
    }
    fee_dates = set(ctx.fee_cadence_dates)
    payment_dates = set(payment_by_date)
    all_dates = sorted(set(credits_by_date) | set(debits_by_date) | fee_dates | payment_dates)

    balance = client.current_balance_cents
    remaining_program_fee = ctx.program_fee_total_cents
    rows: list[ScheduleRow] = []

    for current_date in all_dates:
        if current_date > ctx.horizon:
            continue

        balance += credits_by_date[current_date]
        fixed_debit = debits_by_date[current_date]
        creditor_payment = payment_by_date.get(current_date, 0)
        bank_fee = rules.bank_fee_cents if creditor_payment > 0 else 0

        balance -= fixed_debit + creditor_payment + bank_fee
        if balance < 0:
            return None

        program_fee = 0
        if current_date in fee_dates and current_date >= ctx.first_payment_date:
            program_fee = min(remaining_program_fee, balance)
            balance -= program_fee
            remaining_program_fee -= program_fee

        if creditor_payment > 0 or program_fee > 0:
            rows.append(
                ScheduleRow(
                    date=current_date,
                    creditor_payment_cents=creditor_payment,
                    program_fee_cents=program_fee,
                    bank_fee_cents=bank_fee,
                    balance_cents=balance,
                )
            )

    if remaining_program_fee != 0:
        return None
    return rows


def fee_frontload_score(schedule: Sequence[ScheduleRow], ctx: EvalContext) -> tuple[int, ...]:
    fee_by_date = {row.date: row.program_fee_cents for row in schedule}
    cumulative = 0
    score: list[int] = []
    for fee_date in ctx.fee_cadence_dates:
        cumulative += fee_by_date.get(fee_date, 0)
        score.append(cumulative)
    return tuple(score)


def best_feasible_result(
    client: Client,
    rules: CreditorRules,
    ctx: EvalContext,
    extra_lump: tuple[date, int] | None = None,
    draft_increment_cents: int = 0,
    strategy_registry: PaymentStrategyRegistry | None = None,
    candidate_plans: Sequence[PaymentPlan] | None = None,
) -> Result | None:
    best_key = None
    best_result: Result | None = None

    plans = (
        candidate_plans
        if candidate_plans is not None
        else generate_candidate_payment_plans(ctx, rules, strategy_registry=strategy_registry)
    )

    for generation_index, plan in enumerate(plans):
        schedule = simulate_plan(
            client,
            rules,
            ctx,
            plan,
            extra_lump=extra_lump,
            draft_increment_cents=draft_increment_cents,
        )
        if schedule is None:
            continue
        final_date_ordinal = schedule[-1].date.toordinal() if schedule else ctx.horizon.toordinal()
        key = (
            fee_frontload_score(schedule, ctx),
            -len(plan.payments),
            tuple(-payment for payment in plan.payments),
            -final_date_ordinal,
            -generation_index,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_result = Result(
                feasible=True,
                pay_shape_used=plan.shape,
                schedule=schedule,
                additional_funds=None,
            )

    return best_result


def earliest_lump_date(client: Client, ctx: EvalContext) -> date | None:
    candidates = [
        entry_date
        for entry_date, _, _ in future_ledger_entries(client)
        if client.as_of_date < entry_date <= ctx.horizon
    ]
    if client.as_of_date < ctx.first_payment_date <= ctx.horizon:
        candidates.append(ctx.first_payment_date)
    return min(candidates) if candidates else None


def funds_option(amount: int, limit: int, reason_prefix: str, **kwargs) -> FundsOption:
    within = amount <= limit
    return FundsOption(
        amount_cents=amount,
        within_guardrail=within,
        reason="" if within else f"Exceeds {reason_prefix} guardrail",
        **kwargs,
    )


def compute_additional_funds(
    client: Client,
    rules: CreditorRules,
    ctx: EvalContext,
    strategy_registry: PaymentStrategyRegistry | None = None,
) -> AdditionalFunds:
    candidate_plans = generate_candidate_payment_plans(
        ctx, rules, strategy_registry=strategy_registry
    )

    lump_limit = money_product(ctx.offer_total_cents, 0.65)
    lump_date = earliest_lump_date(client, ctx)
    if lump_date is None:
        lump_option = FundsOption(
            amount_cents=0,
            date=None,
            within_guardrail=False,
            reason="No date available for lump-sum funding",
        )
    else:
        lump_amount = find_minimum_amount(
            lambda amount: best_feasible_result(
                client,
                rules,
                ctx,
                extra_lump=(lump_date, amount),
                candidate_plans=candidate_plans,
            )
            is not None,
            hint_limit=lump_limit,
        )
        if lump_amount is None:
            lump_option = FundsOption(
                amount_cents=0,
                date=lump_date,
                within_guardrail=False,
                reason="No feasible lump-sum amount found",
            )
        else:
            lump_option = funds_option(
                lump_amount,
                lump_limit,
                "lump-sum",
                date=lump_date,
            )

    future_drafts = future_draft_count(client)
    monthly_limit = max(10000, money_product(client.draft_amount_cents, 0.40))
    if future_drafts == 0:
        monthly_option = FundsOption(
            amount_cents=0,
            num_drafts=0,
            within_guardrail=False,
            reason="No future drafts available for a monthly increment",
        )
    else:
        monthly_amount = find_minimum_amount(
            lambda amount: best_feasible_result(
                client,
                rules,
                ctx,
                draft_increment_cents=amount,
                candidate_plans=candidate_plans,
            )
            is not None,
            hint_limit=monthly_limit,
        )
        if monthly_amount is None:
            monthly_option = FundsOption(
                amount_cents=0,
                num_drafts=future_drafts,
                within_guardrail=False,
                reason="No feasible monthly increment found",
            )
        else:
            monthly_option = funds_option(
                monthly_amount,
                monthly_limit,
                "monthly-increment",
                num_drafts=future_drafts,
            )

    return AdditionalFunds(lump_sum=lump_option, monthly_increment=monthly_option)


def evaluate_offer(
    client: Client,
    offer: Offer,
    rules: CreditorRules,
    strategy_registry: PaymentStrategyRegistry | None = None,
) -> Result:
    """Evaluate a single offer against the settlement feasibility rules."""
    ctx = build_context(client, offer, rules)
    result = best_feasible_result(client, rules, ctx, strategy_registry=strategy_registry)
    if result is not None:
        return result
    return Result(
        feasible=False,
        pay_shape_used=None,
        schedule=None,
        additional_funds=compute_additional_funds(
            client, rules, ctx, strategy_registry=strategy_registry
        ),
    )


__all__ = [
    "ScheduleRow",
    "FundsOption",
    "AdditionalFunds",
    "Result",
    "EvalContext",
    "PaymentPlan",
    "evaluate_offer",
    "round_half_up_cents",
    "PaymentStrategy",
    "EvenPaymentStrategy",
    "BalloonPaymentStrategy",
    "StaircasePaymentStrategy",
    "PaymentStrategyRegistry",
    "DEFAULT_STRATEGY_REGISTRY",
    "generate_candidate_payment_plans",
]

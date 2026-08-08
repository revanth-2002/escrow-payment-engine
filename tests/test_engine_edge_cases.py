from __future__ import annotations

from datetime import date

from feasibility.engine import evaluate_offer, round_half_up_cents
from feasibility.helpers import offer_total_cents
from feasibility.models import Client, CreditorRules, LedgerEntry, Offer


def _client(*, ledger: list[LedgerEntry], horizon: date, current_balance: int = 0) -> Client:
    return Client(
        draft_amount_cents=10000,
        draft_day=1,
        first_draft_date=date(2026, 1, 1),
        last_draft_date=horizon,
        as_of_date=date(2025, 12, 31),
        current_balance_cents=current_balance,
        ledger=ledger,
    )


def _rules(
    *,
    max_payments: int = 1,
    min_payment: int = 2500,
    bank_fee: int = 0,
    program_fee_pct: float = 0.0,
) -> CreditorRules:
    return CreditorRules(
        max_terms=max_payments,
        max_payments=max_payments,
        min_payment_cents=min_payment,
        max_token_pays=max_payments,
        min_payment_tiers=[],
        even_pays=True,
        is_ballooning_allowed=False,
        max_segments=1,
        bank_fee_cents=bank_fee,
        program_fee_pct=program_fee_pct,
    )


def test_round_half_up_is_used_for_offer_totals():
    offer = Offer(
        creditor="HalfUpCo",
        current_balance_cents=101,
        original_balance_cents=0,
        settlement_pct=0.5,
        first_payment_date=date(2026, 1, 31),
    )

    assert round_half_up_cents(50.5) == 51
    assert offer_total_cents(offer) == 51


def test_same_day_credits_are_available_before_debits_and_zero_is_allowed():
    client = _client(
        horizon=date(2026, 1, 1),
        ledger=[LedgerEntry(date(2026, 1, 1), 5500, "credit")],
    )
    offer = Offer(
        creditor="SameDayCo",
        current_balance_cents=5000,
        original_balance_cents=5000,
        settlement_pct=1.0,
        first_payment_date=date(2026, 1, 1),
    )

    result = evaluate_offer(client, offer, _rules(min_payment=5000, bank_fee=500))

    assert result.feasible is True
    assert result.schedule is not None
    assert result.schedule[0].balance_cents == 0


def test_program_fee_is_not_collected_before_first_payment_date():
    client = _client(
        horizon=date(2026, 1, 31),
        ledger=[LedgerEntry(date(2026, 1, 1), 7500, "credit")],
    )
    offer = Offer(
        creditor="FeeTimingCo",
        current_balance_cents=2500,
        original_balance_cents=10000,
        settlement_pct=1.0,
        first_payment_date=date(2026, 1, 31),
    )

    result = evaluate_offer(client, offer, _rules(program_fee_pct=0.5))

    assert result.feasible is True
    assert result.schedule is not None
    assert [row.date for row in result.schedule] == [date(2026, 1, 31)]
    assert result.schedule[0].program_fee_cents == 5000


def test_fee_only_cadence_date_does_not_charge_bank_fee():
    client = _client(
        horizon=date(2026, 2, 28),
        ledger=[
            LedgerEntry(date(2026, 1, 1), 3000, "credit"),
            LedgerEntry(date(2026, 2, 1), 5000, "credit"),
        ],
    )
    offer = Offer(
        creditor="FeeOnlyCo",
        current_balance_cents=2500,
        original_balance_cents=10000,
        settlement_pct=1.0,
        first_payment_date=date(2026, 1, 31),
    )

    result = evaluate_offer(client, offer, _rules(bank_fee=500, program_fee_pct=0.5))

    assert result.feasible is True
    assert result.schedule is not None
    fee_only_row = result.schedule[-1]
    assert fee_only_row.date == date(2026, 2, 28)
    assert fee_only_row.creditor_payment_cents == 0
    assert fee_only_row.bank_fee_cents == 0
    assert fee_only_row.program_fee_cents == 5000


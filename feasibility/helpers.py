"""Helper functions for loading, date math, money rounding, and generic utilities."""

from __future__ import annotations

import json
from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Callable, Iterable

from feasibility.models import (
    Client,
    CreditorRules,
    LedgerEntry,
    Offer,
)


def round_half_up_cents(value: float | Decimal) -> int:
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money_product(amount_cents: int, pct: float) -> int:
    return round_half_up_cents(Decimal(amount_cents) * Decimal(str(pct)))


def offer_total_cents(offer: Offer) -> int:
    return money_product(offer.current_balance_cents, offer.settlement_pct)


def program_fee_cents(offer: Offer, rules: CreditorRules) -> int:
    return money_product(offer.original_balance_cents, rules.program_fee_pct)


def end_of_month(d: date) -> date:
    return date(d.year, d.month, monthrange(d.year, d.month)[1])


def is_end_of_month(d: date) -> bool:
    return d.day == monthrange(d.year, d.month)[1]


def add_months(d: date, n: int) -> date:
    """Shift a date by ``n`` whole months, clamping the day to month length."""
    total = (d.year * 12 + (d.month - 1)) + n
    year, month = divmod(total, 12)
    month += 1
    day = min(d.day, monthrange(year, month)[1])
    return date(year, month, day)


def default_first_payment_date(client: Client) -> date:
    """Default creditor first-payment date: end of the first draft's month."""
    return end_of_month(client.first_draft_date)


def monthly_payment_dates(start: date, count: int) -> list[date]:
    """Generate ``count`` monthly dates from ``start``.

    If ``start`` is the last day of its month, every generated date is the last
    day of its month. Otherwise the day-of-month is preserved and clamped.
    """
    if count <= 0:
        return []
    eom = is_end_of_month(start)
    out: list[date] = []
    for i in range(count):
        d = add_months(start, i)
        out.append(end_of_month(d) if eom else d)
    return out


def monthly_dates_until(start: date, horizon: date) -> tuple[date, ...]:
    if start > horizon:
        return ()
    eom = is_end_of_month(start)
    dates: list[date] = []
    i = 0
    while True:
        d = add_months(start, i)
        if eom:
            d = end_of_month(d)
        if d > horizon:
            break
        dates.append(d)
        i += 1
    return tuple(dates)


def _d(s: str) -> date:
    return date.fromisoformat(s)


def load_client(path: str | Path) -> Client:
    raw = json.loads(Path(path).read_text())
    return Client(
        draft_amount_cents=int(raw["draft_amount_cents"]),
        draft_day=int(raw["draft_day"]),
        first_draft_date=_d(raw["first_draft_date"]),
        last_draft_date=_d(raw["last_draft_date"]),
        as_of_date=_d(raw["as_of_date"]),
        current_balance_cents=int(raw["current_balance_cents"]),
        ledger=[
            LedgerEntry(_d(e["date"]), int(e["amount_cents"]), e["type"])
            for e in raw.get("ledger", [])
        ],
    )


def load_offer(path: str | Path) -> Offer:
    raw = json.loads(Path(path).read_text())
    first_payment_date = raw.get("first_payment_date")
    return Offer(
        creditor=raw["creditor"],
        current_balance_cents=int(raw["current_balance_cents"]),
        original_balance_cents=int(raw["original_balance_cents"]),
        settlement_pct=float(raw["settlement_pct"]),
        first_payment_date=_d(first_payment_date) if first_payment_date else None,
    )


def load_creditor_rules(path: str | Path) -> CreditorRules:
    raw = json.loads(Path(path).read_text())
    return CreditorRules(
        max_terms=int(raw["max_terms"]),
        max_payments=int(raw["max_payments"]),
        min_payment_cents=int(raw["min_payment_cents"]),
        max_token_pays=int(raw["max_token_pays"]),
        min_payment_tiers=[(int(a), int(b)) for a, b in raw.get("min_payment_tiers", [])],
        even_pays=bool(raw.get("even_pays", False)),
        is_ballooning_allowed=bool(raw.get("is_ballooning_allowed", False)),
        max_segments=int(raw.get("max_segments", 4)),
        bank_fee_cents=int(raw["bank_fee_cents"]),
        program_fee_pct=float(raw["program_fee_pct"]),
    )


def load_case(case_dir: str | Path) -> tuple[Client, Offer, CreditorRules]:
    p = Path(case_dir)
    return (
        load_client(p / "client.json"),
        load_offer(p / "offer.json"),
        load_creditor_rules(p / "creditor_rules.json"),
    )


def find_minimum_amount(
    predicate: Callable[[int], bool],
    hint_limit: int | None = None,
) -> int | None:
    if predicate(0):
        return 0

    if hint_limit is not None and hint_limit > 0 and predicate(hint_limit):
        low = 1
        high = hint_limit
    else:
        low = (hint_limit + 1) if (hint_limit is not None and hint_limit > 0) else 1
        high = max(1, low)
        for _ in range(40):
            if predicate(high):
                break
            low = high + 1
            high *= 2
        else:
            return None

    while low < high:
        mid = (low + high) // 2
        if predicate(mid):
            high = mid
        else:
            low = mid + 1
    return low


def compositions(total: int, parts: int) -> Iterable[tuple[int, ...]]:
    if parts == 1:
        yield (total,)
        return
    for first in range(1, total - parts + 2):
        for rest in compositions(total - first, parts - 1):
            yield (first, *rest)

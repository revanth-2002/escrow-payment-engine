# Implementation Plan

This plan describes a simple, efficient way to implement the settlement
feasibility and fee engine required by `ASSIGNMENT.md`.

The main goal is to implement:

```python
evaluate_offer(client, offer, rules) -> Result
```

The function should decide whether a settlement offer is affordable from the
client's escrow account. If it is affordable, it should return a valid payment
schedule. If it is not affordable, it should compute the minimum additional funds
needed in two forms: a lump sum and a monthly draft increase.

## High-Level Design

Use a small deterministic solver:

1. Build an evaluation context from the inputs.
2. Generate candidate creditor payment plans.
3. Simulate each plan against the ledger.
4. Greedily collect program fees as early as possible.
5. Pick the feasible plan that best front-loads fees.
6. If no plan is feasible, compute minimum additional funds.

Recommended structure inside `feasibility/engine.py`:

```text
evaluate_offer
  -> build_context
  -> generate_candidate_payment_plans
  -> simulate_plan_with_frontloaded_fees
  -> choose_best_feasible_plan
  -> compute_additional_funds
```

Keep the implementation mostly as plain functions and small dataclasses. 


## Design Principles

Use these principles lightly, only where they make the code clearer.

### Single Responsibility Principle

Each helper should do one job:

- money rounding
- date/cadence setup
- floor calculation
- payment plan generation
- payment plan validation
- ledger simulation
- additional-funds search

### Open/Closed Principle

Payment-shape generation should be isolated. If a new payment shape is added
later, it should be possible to add another generator without rewriting ledger
simulation.

### Dependency Inversion, Lightly Applied

The simulation logic should not care how a payment plan was generated. It should
only receive a list of payment amounts and dates.

Similarly, payment plan generators should not know the details of ledger
simulation.

### Deterministic Output

The same inputs should always produce the same result. This is important for
tests and for explaining behavior in the README.

## Phase 1: Money Helpers

Implement explicit round-half-up behavior. Do not use Python's built-in `round`
for assignment calculations, because Python uses banker's rounding in some cases.

Suggested helper:

```python
from decimal import Decimal, ROUND_HALF_UP

def round_half_up_cents(value: float) -> int:
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
```

Use this helper for:

- offer total
- program fee total
- guardrail calculations

Required calculations:

```text
offer_total = round_half_up(settlement_pct * creditor_balance_cents)
program_fee = round_half_up(program_fee_pct * original_balance_cents)
```

Important repo note:

- `ASSIGNMENT.md` refers to `offer.creditor_balance_cents`.
- The current model uses `offer.current_balance_cents`.
- Treat `offer.current_balance_cents` as the creditor balance unless the model is
  renamed.
- Document this assumption in the README.

## Phase 2: Evaluation Context

Create a small internal dataclass to hold derived values:

```python
@dataclass(frozen=True)
class EvalContext:
    offer_total_cents: int
    program_fee_total_cents: int
    horizon: date
    first_payment_date: date
    max_payment_count: int
    cadence_dates: tuple[date, ...]
```

Build it from `client`, `offer`, and `rules`.

Rules:

- `horizon = client.last_draft_date`
- `max_payment_count = min(rules.max_terms, rules.max_payments)`
- if `offer.first_payment_date` is missing, use `default_first_payment_date(client)`
- generate monthly cadence dates using `monthly_payment_dates`
- remove any cadence dates after the horizon

If no cadence dates remain, then no creditor payments can be scheduled and the
offer is infeasible.

## Phase 3: Payment Floors

Create a helper:

```python
def floor_for_payment(position: int, rules: CreditorRules) -> int:
```

`position` is 1-based.

The floor is the maximum of:

- base minimum: `rules.min_payment_cents`
- token-pay rule
- applicable tier minimums

### Token-Pay Rule

A token pay is a creditor payment exactly equal to the base minimum.

At most `rules.max_token_pays` payments may equal the base minimum.

Because payments must be non-decreasing, a simple implementation is:

```python
if position > rules.max_token_pays:
    floor = max(floor, rules.min_payment_cents + 1)
```

This means payments after the token limit must strictly exceed the base minimum,
unless a tier already raises the floor higher.

### Tier Rule

`rules.min_payment_tiers` contains entries like:

```python
[(7, 5000)]
```

This means payment 7 and later must be at least 5000 cents.

For each tier:

```python
if position >= from_payment_number:
    floor = max(floor, tier_min_cents)
```

## Phase 4: Payment Plan Dataclass

Create an internal representation:

```python
@dataclass(frozen=True)
class PaymentPlan:
    shape: str
    payments: tuple[int, ...]
```

`shape` must be one of:

- `"even"`
- `"balloon"`
- `"staircase"`

The public result should copy this shape into `Result.pay_shape_used`.

## Phase 5: Generate Candidate Payment Plans

Generate candidates for each valid payment count `k`.

Valid `k`:

```text
1 <= k <= min(max_payment_count, len(cadence_dates))
```

Every generated plan must sum exactly to `offer_total_cents`.

### Even Payment Generator

Use when:

```python
rules.even_pays is True
```

Behavior:

- all payments should be as equal as possible
- if there is a remainder, place extra cents on the latest payments so the
  sequence remains non-decreasing

Example:

```text
offer_total = 100
k = 3
payments = [33, 33, 34]
```

Algorithm:

```python
base = offer_total // k
remainder = offer_total % k
payments = [base] * k
for i in range(k - remainder, k):
    payments[i] += 1
```

Then validate floors, exact sum, and non-decreasing order.

Shape:

```python
"even"
```

### Balloon Payment Generator

Use when:

```python
rules.even_pays is False
rules.is_ballooning_allowed is True
```

Behavior:

- early payments are as low as possible
- final payment absorbs the remaining balance

Algorithm:

```text
for payments 1 through k - 1:
    use floor_for_payment

final payment:
    offer_total - sum(early_payments)
```

Validate:

- exact sum
- all floors met
- final payment is at least previous payment
- sequence is non-decreasing
- token and tier rules are respected

Shape:

```python
"balloon"
```

README assumption to document:

- token and tier floors apply to balloon payments too
- the final balloon may exceed floors and absorb the full remaining balance

### Staircase Payment Generator

Use when:

```python
rules.even_pays is False
rules.is_ballooning_allowed is False
```

Behavior:

- payments are non-decreasing
- payments may step up over time
- number of distinct payment levels must be at most `rules.max_segments`
- early payments should be as low as possible to leave room for early program fee
  collection

Simple deterministic strategy:

1. Start with floor payments.
2. Compute:

   ```python
   remaining = offer_total - sum(floors)
   ```

3. If `remaining < 0`, no plan is possible for this `k`.
4. Add the remaining amount as late as possible while respecting:
   - non-decreasing order
   - max segment count
   - exact sum

Practical candidate generation:

- candidate A: add all remainder to the last payment
- candidate B: spread remainder across the last segment
- candidate C: spread remainder across the last two segments, if allowed
- candidate D: spread remainder evenly across all payments

Then run all candidates through the shared validator.

This keeps the implementation simple while still supporting the assignment's
open-ended staircase requirement.

Shape:

```python
"staircase"
```

README assumption to document:

- staircase segments are contiguous
- the algorithm prefers lower earlier payments
- max segments counts distinct creditor payment amounts

## Phase 6: Payment Plan Validation

Create one shared validator:

```python
def validate_payment_plan(plan: PaymentPlan, ctx: EvalContext, rules: CreditorRules) -> bool:
```

It should verify:

- payment count is valid
- all payment dates are within the horizon
- payments sum exactly to offer total
- payments are non-decreasing
- every payment meets its floor
- token-pay count is not exceeded
- if `rules.even_pays` is true, the plan is even
- if `plan.shape == "balloon"`, ballooning is allowed
- if `plan.shape == "staircase"`, distinct payment levels are within
  `rules.max_segments`

Helper:

```python
def count_segments(payments: Sequence[int]) -> int:
    return len(set(payments))
```

## Phase 7: Ledger Simulation

Create:

```python
def simulate_plan(
    client: Client,
    rules: CreditorRules,
    ctx: EvalContext,
    plan: PaymentPlan,
    extra_lump: tuple[date, int] | None = None,
    draft_increment_cents: int = 0,
) -> list[ScheduleRow] | None:
```

Return:

- list of `ScheduleRow` if feasible
- `None` if infeasible

### Simulation Inputs

The simulator must combine:

- existing future ledger entries
- creditor payments
- bank fees
- program fees
- optional lump-sum credit
- optional draft increments

Start with:

```python
balance = client.current_balance_cents
```

Ignore ledger entries on or before:

```python
client.as_of_date
```

Those entries are already included in `current_balance_cents`.

### Same-Day Ordering

On each date:

1. apply all credits
2. apply all debits
3. apply new creditor payment and bank fee
4. collect program fee if allowed

The assignment says credits happen before debits on the same date. The important
thing is that all credits for the date are available before any outgoing money is
checked.

### Creditor Payments

For each creditor payment date:

- debit the creditor payment amount
- debit `rules.bank_fee_cents`

Bank fee is charged only when there is a creditor payment.

No bank fee is charged on fee-only dates.

### Program Fee Collection

Use greedy front-loading:

On every cadence date from first payment date through the horizon:

1. after fixed ledger activity and creditor/bank debits, check available balance
2. collect as much program fee as possible without making balance negative
3. never collect more than the remaining program fee

Pseudo-code:

```python
if date >= ctx.first_payment_date and date in fee_allowed_dates:
    fee = min(remaining_program_fee, balance)
    balance -= fee
    remaining_program_fee -= fee
```

Program fee rules:

- no fee before the first creditor payment date
- fee may be collected on a creditor payment date
- fee-only cadence dates are allowed
- all program fee must be collected by the horizon

If program fee remains after the horizon, simulation fails.

### Schedule Rows

Return one schedule row for each cadence date that carries:

- creditor payment, or
- program fee

Each row must include:

- date
- creditor payment cents
- program fee cents
- bank fee cents
- resulting running balance

## Phase 8: Choosing the Best Feasible Plan

Run simulation for every valid generated payment plan.

Keep all successful schedules.

Choose the schedule that best satisfies the objective:

```text
collect program fee as early as possible
```

Use a deterministic score:

```python
def fee_frontload_score(schedule):
    cumulative = 0
    score = []
    for row in schedule:
        cumulative += row.program_fee_cents
        score.append(cumulative)
    return tuple(score)
```

Higher cumulative fee earlier is better.

Tie-breakers:

1. higher fee-frontload score
2. fewer creditor payments
3. lower early creditor payments
4. earlier final scheduled date
5. stable original generation order

This keeps behavior predictable.

## Phase 9: Infeasible Case - Additional Funds

If no feasible schedule exists, compute two independent funding options:

1. minimum lump sum
2. minimum monthly draft increment

Both should reuse the same candidate generation and simulation logic.

Do not create a separate feasibility algorithm.

## Phase 10: Minimum Lump Sum

Definition:

The smallest one-time extra credit `L`, placed on a date of your choosing no
later than the horizon, that makes a feasible schedule exist.

Since earlier cash is always at least as useful as later cash, place it on the
earliest useful future date.

Suggested lump date:

```python
min(
    first future ledger date after client.as_of_date,
    ctx.first_payment_date,
)
```

Make sure the chosen date is:

```text
client.as_of_date < lump_date <= client.last_draft_date
```

If needed, use `client.first_draft_date` as the practical earliest date.

### Binary Search

Implement:

```python
def is_feasible_with_lump(amount_cents: int) -> bool:
    ...
```

Search:

```text
low = 0
high = offer_total + program_fee + bank_fee * max_payment_count
```

If `high` is not enough, double it until feasible or until a safe cap is reached.

Then binary search the smallest feasible amount.

Return:

```python
FundsOption(
    amount_cents=L,
    date=lump_date,
    within_guardrail=L <= round_half_up_cents(0.65 * offer_total),
    reason="" if within_guardrail else "Exceeds lump-sum guardrail",
)
```

## Phase 11: Minimum Monthly Increment

Definition:

The smallest uniform amount `X` added to every future draft dated after
`client.as_of_date` that makes a feasible schedule exist.

Count future drafts from the ledger:

```python
future_drafts = [
    entry
    for entry in client.ledger
    if entry.type == "credit" and entry.date > client.as_of_date
]
```

`N = len(future_drafts)`

During simulation, add `X` to each future draft credit.

### Binary Search

Implement:

```python
def is_feasible_with_increment(amount_cents: int) -> bool:
    ...
```

Search:

```text
low = 0
high = offer_total + program_fee + bank_fee * max_payment_count
```

If `high` is not enough, double it until feasible or until a safe cap is reached.

Then binary search the smallest feasible amount.

Guardrail:

```python
limit = max(
    10000,
    round_half_up_cents(0.40 * client.draft_amount_cents),
)
```

Return:

```python
FundsOption(
    amount_cents=X,
    num_drafts=N,
    within_guardrail=X <= limit,
    reason="" if within_guardrail else "Exceeds monthly-increment guardrail",
)
```

If there are no future drafts, return a result with a reason explaining that a
monthly increment cannot be applied.

## Phase 12: Final `evaluate_offer` Flow

Recommended flow:

```python
def evaluate_offer(client, offer, rules):
    ctx = build_context(client, offer, rules)

    feasible = find_best_feasible_result(client, offer, rules, ctx)
    if feasible is not None:
        return feasible

    additional_funds = compute_additional_funds(client, offer, rules, ctx)
    return Result(
        feasible=False,
        pay_shape_used=None,
        schedule=None,
        additional_funds=additional_funds,
    )
```

`find_best_feasible_result` should:

1. generate candidate payment plans
2. simulate each plan
3. discard infeasible simulations
4. choose the best front-loaded-fee schedule
5. return a `Result`

## Phase 13: Testing Plan

The existing tests in `tests/test_cases.py` are the minimum bar. Add focused
tests for edge cases.

### Rounding Tests

Test that `.5` rounds up.

Examples:

- `round_half_up_cents(100.5) == 101`
- `round_half_up_cents(101.5) == 102`

### Payment Plan Tests

Cover:

- even payments distribute remainder to latest payments
- balloon final payment absorbs the remainder
- staircase respects `max_segments`
- token-pay limit prevents too many base-minimum payments
- tier floors apply from the correct payment number
- payment sum is exactly the offer total

### Ledger Simulation Tests

Cover:

- credits before debits on same date
- balance exactly zero is allowed
- negative balance fails
- bank fee is charged only on creditor-payment dates
- fee-only dates do not get bank fees
- no program fee before first payment date
- program fee must be fully collected by horizon
- nothing is scheduled after the horizon

### Provided Case Tests

Ensure the existing examples pass:

- `case1_feasible_even`
- `case2_infeasible_minima`
- `case3_balloon`
- `case4_tiers`

### Additional Funds Tests

Cover:

- minimum lump sum amount
- lump sum date
- lump sum guardrail pass/fail
- minimum monthly increment amount
- number of affected drafts
- monthly increment guardrail pass/fail

## Phase 14: README Updates

Add a short section to `README.md` after implementation.

Include:

- approach
- alternatives considered
- payment shape interpretation
- assumptions
- known limitations
- how to run tests

Important assumptions to document:

- `Offer.current_balance_cents` is treated as creditor balance because the
  current model has not adopted `creditor_balance_cents`.
- Program fee collection is greedy and front-loaded.
- Token and tier floors apply to balloon payments.
- Staircase segments are contiguous and non-decreasing.
- `max_segments` counts distinct creditor payment amounts.
- The solver chooses the best candidate by earliest cumulative program fee
  collection, then deterministic tie-breakers.

## Suggested Implementation Order

Implement in this order to get useful milestones:

1. Add round-half-up money helper.
2. Add evaluation context builder.
3. Add payment floor helper.
4. Add payment plan validator.
5. Add even payment generator.
6. Add ledger simulation with greedy program-fee collection.
7. Make `case1_feasible_even` pass.
8. Add balloon payment generator.
9. Make `case3_balloon` pass.
10. Add staircase payment generator.
11. Make `case4_tiers` pass.
12. Add additional-funds binary search.
13. Make `case2_infeasible_minima` pass.
14. Add edge-case tests.
15. Update README with approach and assumptions.

## Success Criteria

The implementation is complete when:

- `python run.py cases/case1_feasible_even` prints a valid feasible result
- all provided tests pass
- added edge-case tests pass
- feasible schedules never let balance go negative
- infeasible cases return both additional-funds options
- README documents the payment-shape interpretation and assumptions


# Settlement Feasibility & Fee Engine — Take-home

Welcome, and thanks for taking the time. The full problem is in
[`ASSIGNMENT.md`](./ASSIGNMENT.md). This README is just orientation.

## The task in one line

Given a client's escrow account, a settlement offer, and a creditor's rules,
decide whether the offer is affordable (and schedule it, collecting our fee as
early as allowed) or — if not — compute the minimum extra funding needed.

## Setup

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

## Layout

```
hiring_takehome/
├── ASSIGNMENT.md            # full specification — read this
├── feasibility/
│   ├── models.py            # dataclasses and serialized Result shape
│   ├── helpers.py           # loaders, date/money helpers, solver internals
│   ├── strategies.py        # payment strategy hierarchy & strategy registry
│   └── engine.py            # public evaluate_offer entry point
├── cases/                   # four example cases (client.json / offer.json / creditor_rules.json)
│   ├── case1_feasible_even
│   ├── case2_infeasible_minima
│   ├── case3_balloon
│   └── case4_tiers
├── tests/
│   ├── test_smoke.py        # scaffolding sanity tests (pass out of the box)
│   ├── test_cases.py        # example expectations — make these pass, then add your own
│   ├── test_engine_edge_cases.py
│   └── test_strategies.py   # payment strategy hierarchy & registry tests
├── run.py                   # python3 run.py cases/<case>
└── requirements.txt
```

## Run

```bash
# evaluate a single case (prints the Result as JSON)
python3 run.py cases/case1_feasible_even

# tests
pytest -q
```

## Implementation notes

The solver is organized as a small deterministic pipeline. Data models live in
`feasibility/models.py`, reusable helper logic lives in `feasibility/helpers.py`,
payment plan generation is modularized via the Strategy pattern in `feasibility/strategies.py`,
and `feasibility/engine.py` exposes the public `evaluate_offer` entry point.

The flow is:

1. derive totals, cadence dates, and the horizon;
2. generate creditor-payment candidates using applicable strategies registered in `PaymentStrategyRegistry`;
3. validate hard payment constraints;
4. simulate the combined ledger date by date;
5. greedily collect program fee as early as possible without overdrawing the SDA;
6. choose the feasible schedule with the best front-loaded fee score; and
7. when no schedule works, binary-search the minimum lump sum and monthly draft
   increment using the same feasibility solver.

### Payment Strategy Architecture

Payment plan generation implements the Strategy design pattern (`PaymentStrategy` base class and concrete strategies `EvenPaymentStrategy`, `BalloonPaymentStrategy`, `StaircasePaymentStrategy`). Strategies are managed by `PaymentStrategyRegistry`.

Adding a new payment strategy is straightforward:
```python
from feasibility import PaymentStrategy, PaymentStrategyRegistry

class CustomPaymentStrategy(PaymentStrategy):
    @property
    def name(self) -> str:
        return "custom"

    def is_applicable(self, rules: CreditorRules) -> bool:
        return True  # Or custom condition

    def generate_plans_for_count(self, k: int, ctx: EvalContext, rules: CreditorRules):
        # Generate custom PaymentPlan objects
        ...

# Register with registry
registry = PaymentStrategyRegistry()
registry.register(CustomPaymentStrategy())

# Pass to evaluate_offer
result = evaluate_offer(client, offer, rules, strategy_registry=registry)
```

The ledger simulation starts from `client.current_balance_cents`, ignores entries
on or before `as_of_date`, applies same-day credits before debits, and rejects any
candidate whose running balance drops below zero. Schedule rows are emitted for
cadence dates that carry creditor payments or collected program fee.

The new edge cases are added in files naming test_engine_edge_cases.py and test_strategies.py

### Payment shape interpretation

- `even`: all creditor payments are as equal as possible. Remainder cents are put
  on the latest payments so the sequence stays non-decreasing.
- `balloon`: early payments sit at their applicable floors and the final payment
  absorbs the remaining settlement balance. Token and tier floors still apply to
  every position, including the final balloon.
- `staircase`: payments are modeled as contiguous non-decreasing levels. The
  solver prefers lower early levels and allocates remaining creditor balance as
  late as possible while respecting `max_segments`.

### Assumptions and limitations

- I wanted to collect all the program fee in the first draft,but that would cross the guardrail most of the times,
  so keeping it to collect max(program fee) as early as possible without crossing the guardrail.
- We can Calculate `lump_sump` and `monthly_increment` using math formula too,but I'm using binary search as it's latency added is negligible.
- The current model names the offer balance `current_balance_cents`; this is
  treated as the creditor balance described as `creditor_balance_cents` in the
  assignment.
- `max_segments` counts distinct creditor payment amounts.
- Program fees are collected greedily on cadence dates after mandatory debits for
  that date. This directly models the objective of collecting fees as early as
  possible while preserving feasibility.
- The staircase generator is deterministic and intentionally compact. It explores
  contiguous segment partitions plus suffix-spread candidates rather than an
  exhaustive arbitrary integer optimizer.

<!-- ## What to submit

Your implementation, your tests, and a short README section describing:
- your approach and the alternatives you considered,
- **your interpretation of the payment shapes** (even / staircase / balloon — we
  left these loosely defined on purpose),
- assumptions you made, and known edge cases / limitations.

Budget ~5–6 hours. Prefer a correct, well-tested core over breadth. When in
doubt, write down your assumption and keep going. -->

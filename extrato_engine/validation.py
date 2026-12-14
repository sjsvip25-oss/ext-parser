from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .models import Checkpoint, Transaction, Validation


def validate(transactions: list[Transaction], checkpoints: list[Checkpoint]) -> Validation:
    credits = sum((t.value for t in transactions if t.value is not None and t.value > 0), Decimal("0"))
    debits = sum((t.value for t in transactions if t.value is not None and t.value < 0), Decimal("0"))
    v = Validation(total_credits=credits, total_debits=debits, net=credits + debits)

    by_date: dict = defaultdict(lambda: Decimal("0"))
    for t in transactions:
        if t.date is not None and t.value is not None:
            by_date[t.date] += t.value

    # Daily/EOD checkpoints: one per date. Use chronological order.
    daily = {}
    for cp in checkpoints:
        if cp.date is None:
            continue
        label = cp.label.upper()
        if "SALDO DO DIA" in label or "SALDO TOTAL DISPONÍVEL DIA" in label:
            daily[cp.date] = cp.balance
    dates = sorted(daily)
    for prev, cur in zip(dates, dates[1:]):
        # Only a direct daily relation when no transaction-dates are skipped between checkpoints.
        relevant = [d for d in by_date if prev < d <= cur]
        movement = sum((by_date[d] for d in relevant), Decimal("0"))
        expected = (daily[prev] + movement).quantize(Decimal("0.01"))
        actual = daily[cur].quantize(Decimal("0.01"))
        v.daily_pairs_checked += 1
        if expected == actual:
            v.daily_pairs_closed += 1
        else:
            v.daily_pair_failures.append(f"{prev}->{cur}: esperado {expected}, encontrado {actual}")
    return v

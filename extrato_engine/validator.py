from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal

from .models import BalanceCheckpoint, StatementMetadata, Transaction, ValidationSummary

CENT = Decimal("0.01")


def _close(a: Decimal, b: Decimal, tolerance: Decimal = CENT) -> bool:
    return abs(a - b) <= tolerance


def detect_order(txs: list[Transaction]) -> str:
    dates = [t.date for t in txs if t.date]
    if len(dates) < 2:
        return "unknown"
    pos = neg = 0
    for a, b in zip(dates, dates[1:]):
        if b > a:
            pos += 1
        elif b < a:
            neg += 1
    if pos > neg * 2:
        return "ascending"
    if neg > pos * 2:
        return "descending"
    return "mixed"


def _balance_evidence_order(txs: list[Transaction]) -> str | None:
    """Infer display direction only when adjacent balances demonstrate it mathematically.

    This covers statements whose visible sample contains only one accounting day (all dates
    equal) and mixed/partially unreadable dates.  A tie remains unresolved rather than being
    guessed.
    """
    asc = desc = 0
    for a, b in zip(txs, txs[1:]):
        if a.balance is None or b.balance is None or a.value is None or b.value is None:
            continue
        sa = a.evidence.get("source_page")
        sb = b.evidence.get("source_page")
        if sa is not None and sb is not None and sa != sb and abs(int(sa) - int(sb)) != 1:
            continue
        if a.date and b.date and abs((a.date - b.date).days) > 4:
            continue
        if _close(a.balance + b.value, b.balance):
            asc += 1
        if _close(b.balance + a.value, a.balance):
            desc += 1
    if asc and asc > desc * 2:
        return "ascending"
    if desc and desc > asc * 2:
        return "descending"
    return None


def validate(txs: list[Transaction], checkpoints: list[BalanceCheckpoint], meta: StatementMetadata) -> ValidationSummary:
    s = ValidationSummary(order=detect_order(txs))
    if s.order not in {"ascending", "descending"}:
        balance_order = _balance_evidence_order(txs)
        if balance_order:
            s.order = balance_order
    for t in txs:
        if t.value is None:
            continue
        if t.value >= 0:
            s.total_credits += t.value
        else:
            s.total_debits += t.value
        s.net += t.value

    # Pairwise running balance validation. Works in either display direction.
    if s.order in {"ascending", "descending"}:
        for i in range(len(txs) - 1):
            a, b = txs[i], txs[i + 1]
            if a.balance is None or b.balance is None or a.value is None or b.value is None:
                continue
            # Skip known source-page gaps. Selected-page PDFs may place original page 1 next
            # to page 9; their balances are not adjacent even though the physical file is.
            sa = a.evidence.get("source_page")
            sb = b.evidence.get("source_page")
            if sa is not None and sb is not None and sa != sb and abs(int(sa)-int(sb)) != 1:
                continue
            # Skip likely date gaps; balance continuity can only be asserted across adjacent chronology.
            if a.date and b.date and abs((a.date - b.date).days) > 4:
                continue
            s.balance_pairs_checked += 1
            if s.order == "ascending":
                expected = a.balance + b.value
                ok = _close(expected, b.balance)
                target = b
            else:
                expected = b.balance + a.value
                ok = _close(expected, a.balance)
                target = a
            if ok:
                s.balance_pairs_closed += 1
                target.evidence["balance_closes"] = True
            else:
                s.balance_pairs_failed += 1
                target.evidence["balance_closes"] = False
                target.alerts.append("encadeamento de saldo não fecha")

    # Daily checkpoint validation: compare consecutive end-of-day checkpoints when all intervening txs are visible.
    cps = sorted([c for c in checkpoints if c.date is not None], key=lambda c: c.date)
    by_day: dict = defaultdict(list)
    for t in txs:
        if t.date and t.value is not None:
            by_day[t.date].append(t.value)
    for prev, cur in zip(cps, cps[1:]):
        if (cur.date - prev.date).days != 1:
            continue
        vals = by_day.get(cur.date, [])
        if not vals:
            continue
        s.daily_checkpoints_checked += 1
        expected = prev.balance + sum(vals, Decimal("0"))
        if _close(expected, cur.balance):
            s.daily_checkpoints_closed += 1
        else:
            s.daily_checkpoints_failed += 1
            s.warnings.append(f"saldo diário não fecha em {cur.date.isoformat()}: esperado {expected}, PDF {cur.balance}")

    # Duplicates are suspicious only when page+date+description+value are identical.
    keys = Counter((t.page, t.date, t.description, t.value) for t in txs)
    s.duplicate_suspicions = sum(n - 1 for n in keys.values() if n > 1)

    # Period validation is a warning, not silent dropping.
    if meta.period_start and meta.period_end:
        out = [t for t in txs if t.date and not (meta.period_start <= t.date <= meta.period_end)]
        if out:
            s.warnings.append(f"{len(out)} movimentação(ões) fora do período declarado do extrato")
            for t in out:
                t.alerts.append("data fora do período declarado")

    return s


def score_confidence(t: Transaction, layout_confidence: float) -> None:
    score = Decimal("0.20")
    if t.date:
        score += Decimal("0.16")
    if t.value is not None:
        score += Decimal("0.22")
    if t.description.strip():
        score += Decimal("0.12")
    score += Decimal(str(min(0.12, max(0.0, layout_confidence * 0.12))))
    if t.evidence.get("explicit_sign") or t.type_hint:
        score += Decimal("0.05")
    if t.document:
        score += Decimal("0.03")
    if t.evidence.get("visual_structure"):
        score += Decimal("0.03")
    if t.balance is not None:
        score += Decimal("0.05")
    if t.evidence.get("balance_closes") is True:
        score += Decimal("0.15")
    elif t.evidence.get("balance_closes") is False:
        score -= Decimal("0.22")
    score -= Decimal("0.06") * len(t.alerts)
    v = float(max(Decimal("0"), min(Decimal("1"), score)))
    t.confidence = round(v, 3)
    t.confidence_label = "Alta" if v >= 0.82 else "Média" if v >= 0.62 else "Baixa"

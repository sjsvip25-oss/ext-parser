from __future__ import annotations

"""Conservative plain-text fallback.

This module never assumes extract_text order is structurally correct. It is only used when
coordinate/table reconstruction finds no transactions on a page, and only accepts lines that
contain a leading transaction date plus a terminal monetary amount (or a proven same-day row).
"""

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Callable

from .models import BalanceCheckpoint, DiscardedCandidate, PageStructure, StatementMetadata, Transaction
from .normalize import DATE_FULL_RE, DATE_SHORT_RE, NumberStyle, compact_space, parse_date_token, parse_money

_TERMINAL_MONEY = re.compile(
    r"(?P<money>(?:[-+]?\s*(?:R\$|BRL|US\$|USD|EUR)?\s*\(?\d[\d.,]*\)?\s*(?:[DC]|-)?))\s*$",
    re.I,
)


@dataclass(slots=True)
class TextStrategyResult:
    transactions: list[Transaction] = field(default_factory=list)
    checkpoints: list[BalanceCheckpoint] = field(default_factory=list)
    discarded: list[DiscardedCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _leading_date(line: str, start: date | None, end: date | None, previous: date | None) -> tuple[date | None, str]:
    stripped = line.strip()
    m = DATE_FULL_RE.match(stripped) or DATE_SHORT_RE.match(stripped)
    if not m:
        return None, stripped
    token = m.group(0)
    return parse_date_token(token, start, end, previous), stripped[m.end():].strip()


def parse_plain_text(
    page: PageStructure,
    style: NumberStyle,
    metadata: StatementMetadata,
    bank: str,
    is_non_transaction: Callable[[str], bool],
    previous_date: date | None,
) -> TextStrategyResult:
    out = TextStrategyResult()
    local_date = previous_date
    lines = [compact_space(x) for x in page.plain_text.splitlines() if compact_space(x)]
    accepted = 0
    considered = 0

    for line_no, line in enumerate(lines, 1):
        d, rest = _leading_date(line, metadata.period_start, metadata.period_end, local_date)
        m = _TERMINAL_MONEY.search(rest)
        if not m:
            continue
        money_text = m.group("money").strip()
        # Require decimal-looking cents to reduce phone/document false positives.
        if not re.search(r"[.,]\d{1,2}(?:\s*[DC-])?\)?\s*$", money_text, re.I):
            continue
        considered += 1
        try:
            value, explicit, _ = parse_money(money_text, style)
        except ValueError:
            out.discarded.append(DiscardedCandidate(page.page, line, "texto: valor terminal inválido", float(line_no)))
            continue
        desc = compact_space(rest[: m.start()])
        if d is None:
            # Same-day no-date lines are accepted only if there is an established date and a plausible description.
            if local_date is None or len(desc) < 3:
                out.discarded.append(DiscardedCandidate(page.page, line, "texto: valor sem data segura", float(line_no)))
                continue
            d = local_date
        if not desc:
            out.discarded.append(DiscardedCandidate(page.page, line, "texto: descrição vazia", float(line_no)))
            continue
        if is_non_transaction(desc):
            out.checkpoints.append(BalanceCheckpoint(page.page, d, value, desc, float(line_no), line))
            local_date = d
            accepted += 1
            continue
        out.transactions.append(Transaction(
            date=d,
            description=desc,
            value=value,
            bank=metadata.institution or bank,
            page=page.page,
            strategy="plain-text-fallback",
            raw_text=line,
            reconstructed_text=desc,
            evidence={
                "explicit_sign": explicit,
                "layout_source": "plain-text-fallback",
                "layout_confidence": 0.48,
                "visual_structure": False,
                "text_line": line_no,
            },
        ))
        local_date = d
        accepted += 1

    out.notes = [f"texto: {accepted}/{considered} linhas monetárias aceitas"]
    return out

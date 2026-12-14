from __future__ import annotations

"""Quality-gated parser for explicit tables exposed by the PDF engine.

This strategy is intentionally conservative: an explicit table is only allowed to become
authoritative when it has a recognizable financial header and most candidate rows can be
parsed coherently. Poorly detected tables therefore fall through to coordinate reconstruction.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Callable

from .layout import canonical_header
from .models import BalanceCheckpoint, DiscardedCandidate, PageStructure, StatementMetadata, Transaction
from .normalize import NumberStyle, compact_space, parse_date_token, parse_money


@dataclass(slots=True)
class TableStrategyResult:
    transactions: list[Transaction] = field(default_factory=list)
    checkpoints: list[BalanceCheckpoint] = field(default_factory=list)
    discarded: list[DiscardedCandidate] = field(default_factory=list)
    quality: float = 0.0
    table_index: int | None = None
    notes: list[str] = field(default_factory=list)


def _cell_text(value: str | None) -> str:
    return compact_space((value or "").replace("\n", " "))


def _money_cell(value: str, style: NumberStyle) -> tuple[Decimal | None, bool]:
    if not value:
        return None, False
    try:
        parsed, explicit, _ = parse_money(value, style)
        return parsed, explicit
    except ValueError:
        return None, False


def _header_map(row: list[str | None]) -> dict[str, int]:
    found: dict[str, int] = {}
    for idx, cell in enumerate(row):
        key = canonical_header(_cell_text(cell))
        if key and key not in found:
            found[key] = idx
    return found


def parse_explicit_tables(
    page: PageStructure,
    style: NumberStyle,
    metadata: StatementMetadata,
    bank: str,
    is_non_transaction: Callable[[str], bool],
) -> TableStrategyResult:
    best = TableStrategyResult(notes=["nenhuma tabela explícita passou pelo controle de qualidade"])
    for table_index, table in enumerate(page.explicit_tables):
        if not table or len(table) < 2:
            continue
        header_index = None
        mapping: dict[str, int] = {}
        for i, row in enumerate(table[: min(8, len(table))]):
            m = _header_map(row)
            has_value_family = any(k in m for k in ("value", "debit", "credit"))
            if "date" in m and "description" in m and has_value_family:
                header_index, mapping = i, m
                break
        if header_index is None:
            continue

        txs: list[Transaction] = []
        checkpoints: list[BalanceCheckpoint] = []
        discarded: list[DiscardedCandidate] = []
        candidate_rows = 0
        successful_rows = 0
        dated_rows = 0
        previous_date: date | None = None

        for row_no, raw_row in enumerate(table[header_index + 1 :], start=header_index + 2):
            row = [_cell_text(x) for x in raw_row]
            # Pad ragged rows to simplify indexed access.
            max_index = max(mapping.values())
            if len(row) <= max_index:
                row += [""] * (max_index + 1 - len(row))

            date_text = row[mapping["date"]]
            desc = row[mapping["description"]]
            doc = row[mapping["document"]] if "document" in mapping else None
            type_hint = row[mapping["type"]] if "type" in mapping else None

            value, value_explicit = _money_cell(row[mapping["value"]], style) if "value" in mapping else (None, False)
            debit, _ = _money_cell(row[mapping["debit"]], style) if "debit" in mapping else (None, False)
            credit, _ = _money_cell(row[mapping["credit"]], style) if "credit" in mapping else (None, False)
            balance, _ = _money_cell(row[mapping["balance"]], style) if "balance" in mapping else (None, False)

            has_money = any(v is not None for v in (value, debit, credit, balance))
            if not date_text and not desc and not has_money:
                continue
            candidate_rows += 1

            d = parse_date_token(date_text, metadata.period_start, metadata.period_end, previous_date) if date_text else None
            if d:
                dated_rows += 1
            # In a real table, an omitted date on a monetary row usually means same-day continuation.
            if d is None and has_money and previous_date is not None:
                d = previous_date

            if value is None:
                if debit is not None and credit is None:
                    value = -abs(debit)
                    value_explicit = True
                elif credit is not None and debit is None:
                    value = abs(credit)
                    value_explicit = True

            if value is not None and not value_explicit and type_hint:
                t = type_hint.strip().lower()
                if t in {"saída", "saida", "débito", "debito", "debit", "out"}:
                    value, value_explicit = -abs(value), True
                elif t in {"entrada", "crédito", "credito", "credit", "in"}:
                    value, value_explicit = abs(value), True

            raw_text = " | ".join(x for x in row if x)
            if desc and is_non_transaction(desc):
                checkpoint_value = balance if balance is not None else value
                if checkpoint_value is not None:
                    checkpoints.append(BalanceCheckpoint(page.page, d, checkpoint_value, desc, float(row_no), raw_text))
                    successful_rows += 1
                continue

            # Description-only rows immediately after a transaction are table-level continuations.
            if d is None and desc and not has_money and txs:
                txs[-1].description = compact_space(txs[-1].description + " " + desc)
                txs[-1].reconstructed_text = txs[-1].description
                successful_rows += 1
                continue

            if d is None or value is None or not desc:
                discarded.append(DiscardedCandidate(
                    page.page,
                    raw_text,
                    "linha de tabela explícita incompleta",
                    evidence={"table_index": table_index, "row": row_no, "columns": mapping},
                ))
                continue

            txs.append(Transaction(
                date=d,
                description=desc,
                value=value,
                document=doc or None,
                debit=debit,
                credit=credit,
                balance=balance,
                bank=metadata.institution or bank,
                page=page.page,
                strategy="explicit-table",
                type_hint=type_hint or None,
                raw_text=raw_text,
                reconstructed_text=desc,
                evidence={
                    "explicit_sign": value_explicit,
                    "layout_source": "explicit-table",
                    "layout_confidence": 0.98,
                    "visual_structure": bool(page.elements),
                    "table_index": table_index,
                    "table_row": row_no,
                },
            ))
            previous_date = d
            successful_rows += 1

        if not candidate_rows:
            continue
        parse_ratio = successful_rows / candidate_rows
        dated_ratio = dated_rows / max(1, len(txs) + len(checkpoints))
        core_bonus = 0.08 if "balance" in mapping or ("debit" in mapping and "credit" in mapping) else 0.0
        quality = min(1.0, 0.55 + 0.30 * parse_ratio + 0.07 * min(1.0, dated_ratio) + core_bonus)
        # A tiny or weak table is not allowed to suppress the coordinate strategy.
        if len(txs) < 3 or parse_ratio < 0.72:
            quality = min(quality, 0.79)

        candidate = TableStrategyResult(
            transactions=txs,
            checkpoints=checkpoints,
            discarded=discarded,
            quality=quality,
            table_index=table_index,
            notes=[
                f"cabeçalho explícito: {', '.join(mapping)}",
                f"linhas úteis={successful_rows}/{candidate_rows}",
                f"qualidade={quality:.3f}",
            ],
        )
        if candidate.quality > best.quality:
            best = candidate
    return best

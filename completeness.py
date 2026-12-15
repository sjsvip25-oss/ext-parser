"""Independent completeness gate for extracted bank statements.

Parser confidence is intentionally not used as a completeness probability.
This module evaluates page coverage, unresolved evidence, and explicit balance
checks independently from the bank-specific parsing strategies.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class CompletenessReport:
    status: str
    reasons: tuple[str, ...]
    checks: dict


def evaluate_completeness(
    *,
    expected_page_count: int,
    pages: Iterable,
    transactions: Iterable,
    checkpoints: Iterable,
    validation,
    issues: Iterable[dict] = (),
    warnings: Iterable[str] = (),
    missing_source_pages: Iterable[int] = (),
    used_generic_fallback: bool = False,
    period_start=None,
    period_end=None,
) -> CompletenessReport:
    page_rows = list(pages)
    tx_rows = list(transactions)
    checkpoint_rows = list(checkpoints)
    issue_rows = list(issues)
    warning_rows = [str(item) for item in warnings if item]
    reasons: list[str] = []
    incomplete = False
    review = False

    numbers = [getattr(page, "page_number", None) for page in page_rows]
    expected = set(range(1, int(expected_page_count) + 1))
    actual = set(numbers)
    if len(page_rows) != expected_page_count or actual != expected or len(actual) != len(numbers):
        incomplete = True
        reasons.append("A cobertura das páginas físicas está incompleta ou duplicada.")

    unreadable = [
        page for page in page_rows
        if getattr(page, "source_mode", None) == "unreadable"
        or getattr(page, "processing_status", None) == "failed"
    ]
    if unreadable:
        incomplete = True
        reasons.append("Uma ou mais páginas não produziram extração utilizável.")
    if any(getattr(page, "processing_status", None) == "review_required" for page in page_rows):
        review = True
        reasons.append("Uma ou mais páginas possuem resultado que exige revisão.")

    missing = sorted(set(missing_source_pages))
    if missing:
        incomplete = True
        reasons.append("A paginação impressa indica páginas ausentes no documento.")

    open_issues = [
        issue for issue in issue_rows
        if issue.get("status", "open") == "open"
    ]
    if any(issue.get("severity") in {"blocking", "error"} for issue in open_issues):
        incomplete = True
        reasons.append("Existem problemas bloqueantes ou erros de extração não resolvidos.")
    if any(issue.get("severity") == "warning" for issue in open_issues):
        review = True
        reasons.append("Existem blocos ou candidatos que exigem revisão.")

    balance_pairs_checked = int(getattr(validation, "balance_pairs_checked", 0) or 0)
    balance_pairs_closed = int(getattr(validation, "balance_pairs_closed", 0) or 0)
    daily_checked = int(getattr(validation, "daily_checkpoints_checked", 0) or 0)
    daily_closed = int(getattr(validation, "daily_checkpoints_closed", 0) or 0)
    if balance_pairs_checked and balance_pairs_closed != balance_pairs_checked:
        incomplete = True
        reasons.append("A cadeia de saldos entre movimentações apresenta divergências.")
    if daily_checked and daily_closed != daily_checked:
        incomplete = True
        reasons.append("A conciliação entre checkpoints diários apresenta divergências.")

    checked_balances = balance_pairs_checked + daily_checked
    passed_balances = balance_pairs_closed + daily_closed

    # A passing sample of one or two balances is not proof that the statement
    # was fully checked. Require complete coverage by either the transaction
    # balance chain or every adjacent daily-checkpoint interval.
    tx_with_balance = [
        tx for tx in tx_rows
        if getattr(tx, "value", None) is not None
        and getattr(tx, "balance", None) is not None
    ]
    transaction_chain_complete = (
        len(tx_rows) >= 2
        and len(tx_with_balance) == len(tx_rows)
        and balance_pairs_checked == len(tx_rows) - 1
        and balance_pairs_closed == balance_pairs_checked
        and statement_span_complete
    )
    checkpoint_dates = {
        getattr(checkpoint, "date", None)
        for checkpoint in checkpoint_rows
        if getattr(checkpoint, "date", None) is not None
    }
    transaction_dates = [
        getattr(tx, "date", None) for tx in tx_rows
        if getattr(tx, "date", None) is not None
    ]
    coverage_start = period_start or (min(transaction_dates) if transaction_dates else None)
    coverage_end = period_end or (max(transaction_dates) if transaction_dates else None)
    evidence_dates = set(checkpoint_dates) | set(transaction_dates)
    statement_span_complete = (
        (coverage_start is None and coverage_end is None)
        or (
            bool(evidence_dates)
            and (coverage_start is None or min(evidence_dates) <= coverage_start)
            and (coverage_end is None or max(evidence_dates) >= coverage_end)
        )
    )
    daily_checkpoint_coverage_complete = (
        len(checkpoint_dates) >= 2
        and daily_checked == len(checkpoint_dates) - 1
        and daily_closed == daily_checked
        and statement_span_complete
    )
    balance_coverage_complete = (
        transaction_chain_complete or daily_checkpoint_coverage_complete
    )
    if not balance_coverage_complete:
        review = True
        reasons.append("As verificações de saldo não cobrem integralmente a cadeia de movimentações ou todos os intervalos de checkpoints.")
    if checked_balances == 0:
        reasons.append("Não houve evidência suficiente para executar uma verificação independente de saldos.")
    if any(getattr(page, "source_mode", None) in {"ocr", "mixed"} for page in page_rows):
        review = True
        reasons.append("O documento contém páginas processadas por OCR e requer conferência.")
    if used_generic_fallback:
        review = True
        reasons.append("Foi necessário utilizar o parser genérico como alternativa.")
    if warning_rows:
        review = True
        reasons.extend(warning_rows)

    status = "incomplete" if incomplete else "review_required" if review else "reconciled"
    checks = {
        "expected_pages": int(expected_page_count),
        "pages_with_outcome": len(page_rows),
        "pages_processed": sum(
            1 for page in page_rows
            if getattr(page, "processing_status", None) in {"processed", "review_required"}
        ),
        "unreadable_pages": len(unreadable),
        "transactions": len(tx_rows),
        "checkpoints": len(checkpoint_rows),
        "balance_pairs_checked": balance_pairs_checked,
        "balance_pairs_passed": balance_pairs_closed,
        "daily_checkpoints_checked": daily_checked,
        "daily_checkpoints_passed": daily_closed,
        "balance_checks_checked": checked_balances,
        "balance_checks_passed": passed_balances,
        "balance_coverage_complete": balance_coverage_complete,
        "statement_span_complete": statement_span_complete,
        "transaction_chain_complete": transaction_chain_complete,
        "daily_checkpoint_coverage_complete": daily_checkpoint_coverage_complete,
        "open_issues": len(open_issues),
    }
    return CompletenessReport(status, tuple(dict.fromkeys(reasons)), checks)

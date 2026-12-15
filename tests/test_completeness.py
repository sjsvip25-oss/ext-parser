from types import SimpleNamespace

from completeness import evaluate_completeness


def page(number, mode="digital_text", status="processed"):
    return SimpleNamespace(
        page_number=number,
        source_mode=mode,
        processing_status=status,
    )


def validation(pairs=0, pairs_closed=0, daily=0, daily_closed=0):
    return SimpleNamespace(
        balance_pairs_checked=pairs,
        balance_pairs_closed=pairs_closed,
        daily_checkpoints_checked=daily,
        daily_checkpoints_closed=daily_closed,
    )


def test_only_complete_pages_and_passed_balance_checks_can_reconcile():
    report = evaluate_completeness(
        expected_page_count=2,
        pages=[page(1), page(2)],
        transactions=[
            SimpleNamespace(value=1, balance=101),
            SimpleNamespace(value=-1, balance=100),
            SimpleNamespace(value=2, balance=102),
        ],
        checkpoints=[object()],
        validation=validation(pairs=2, pairs_closed=2),
    )
    assert report.status == "reconciled"
    assert report.checks["balance_checks_passed"] == 2


def test_missing_or_unreadable_page_is_incomplete_even_if_transactions_exist():
    report = evaluate_completeness(
        expected_page_count=2,
        pages=[page(1), page(2, "unreadable", "failed")],
        transactions=[object()],
        checkpoints=[],
        validation=validation(pairs=1, pairs_closed=1),
    )
    assert report.status == "incomplete"
    assert report.checks["unreadable_pages"] == 1


def test_missing_balance_evidence_and_ocr_require_review_not_reconciled():
    report = evaluate_completeness(
        expected_page_count=1,
        pages=[page(1, "ocr")],
        transactions=[object()],
        checkpoints=[],
        validation=validation(),
    )
    assert report.status == "review_required"


def test_unresolved_discarded_candidate_blocks_reconciled_status():
    report = evaluate_completeness(
        expected_page_count=1,
        pages=[page(1)],
        transactions=[object()],
        checkpoints=[],
        validation=validation(pairs=1, pairs_closed=1),
        issues=[{"severity": "warning", "status": "open"}],
    )
    assert report.status == "review_required"


def test_failed_balance_chain_is_incomplete():
    report = evaluate_completeness(
        expected_page_count=1,
        pages=[page(1)],
        transactions=[object()],
        checkpoints=[object()],
        validation=validation(pairs=3, pairs_closed=2),
    )
    assert report.status == "incomplete"


def test_daily_checkpoint_checks_must_span_the_declared_statement_period():
    from datetime import date

    checkpoints = [
        SimpleNamespace(date=date(2026, 12, 1)),
        SimpleNamespace(date=date(2026, 12, 31)),
    ]
    report = evaluate_completeness(
        expected_page_count=1,
        pages=[page(1)],
        transactions=[object()],
        checkpoints=checkpoints,
        validation=validation(daily=1, daily_closed=1),
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    assert report.status == "reconciled"

    partial = evaluate_completeness(
        expected_page_count=1,
        pages=[page(1)],
        transactions=[object()],
        checkpoints=[
            SimpleNamespace(date=date(2026, 12, 1)),
            SimpleNamespace(date=date(2026, 12, 2)),
        ],
        validation=validation(daily=1, daily_closed=1),
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    assert partial.status == "review_required"

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import extrato_engine.parser as parser_module
from extrato_engine.models import Checkpoint, PageExtraction


def test_generic_profile_is_not_run_twice_and_does_not_duplicate_checkpoints(monkeypatch):
    page = SimpleNamespace(
        number=1,
        text="EXTRATO SEM MOVIMENTOS",
        lines=["EXTRATO SEM MOVIMENTOS"],
        words=[],
        width=612,
        height=792,
        ocr_used=False,
        source_mode="digital_text",
        ocr_error=None,
    )
    monkeypatch.setattr(
        parser_module,
        "load_pdf",
        lambda _path: ([page], page.text),
    )
    monkeypatch.setattr(parser_module, "detect_profile", lambda _path, _text: "generic")
    calls = []

    def generic(_pages, _metadata, _bank):
        calls.append(1)
        checkpoint = Checkpoint(
            date=date(2026, 12, 1),
            balance=Decimal("100.00"),
            page=1,
            label="Saldo anterior",
        )
        discarded = [{"page": 1, "reason": "header", "raw": "EXTRATO"}]
        return [], [checkpoint], discarded

    monkeypatch.setattr(parser_module, "parse_generic", generic)
    result = parser_module.StatementParser(allow_unreadable=True).parse("fixture.pdf")
    assert len(calls) == 1
    assert len(result.checkpoints) == 1
    assert len(result.discarded) == 1
    assert result.used_generic_fallback is False
    assert result.profile_name == "generic"


def test_known_profile_generic_fallback_deduplicates_shared_evidence(monkeypatch):
    page = SimpleNamespace(
        number=1,
        text="EXTRATO",
        lines=["EXTRATO"],
        words=[],
        width=612,
        height=792,
        ocr_used=False,
        source_mode="digital_text",
        ocr_error=None,
    )
    monkeypatch.setattr(
        parser_module,
        "load_pdf",
        lambda _path: ([page], page.text),
    )
    monkeypatch.setattr(parser_module, "detect_profile", lambda _path, _text: "stone")
    checkpoint = Checkpoint(
        date=date(2026, 12, 1),
        balance=Decimal("100.00"),
        page=1,
        label="Saldo anterior",
    )
    discarded = [{"page": 1, "reason": "candidate", "raw": "texto"}]
    monkeypatch.setitem(
        parser_module.STRATEGIES,
        "stone",
        lambda _pages, _metadata: ([], [checkpoint], discarded),
    )
    monkeypatch.setattr(
        parser_module,
        "parse_generic",
        lambda _pages, _metadata, _bank: ([], [checkpoint], discarded),
    )
    result = parser_module.StatementParser(allow_unreadable=True).parse("fixture.pdf")
    assert result.used_generic_fallback is True
    assert len(result.checkpoints) == 1
    assert len(result.discarded) == 1

import sqlite3
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import fitz

from document_storage import DocumentStorage
from document_engine import DocumentEngine, DocumentEngineError
from extrato_engine.models import (
    Checkpoint, Metadata, PageExtraction, ParseResult, Transaction, Validation,
)
from orchestration import BatchService
from storage import migrate


def setup_document(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE TABLE users(username TEXT PRIMARY KEY);
        CREATE TABLE companies(id TEXT PRIMARY KEY, owner TEXT REFERENCES users(username), active INTEGER DEFAULT 1);
        CREATE TABLE banks(id TEXT PRIMARY KEY, company TEXT REFERENCES companies(id), active INTEGER DEFAULT 1);
        INSERT INTO users VALUES('contabil');
        INSERT INTO companies VALUES('empresa-1','contabil',1);
        INSERT INTO banks VALUES('banco-1','empresa-1',1);
    """)
    migrate(conn)
    storage = DocumentStorage(tmp_path / "private")
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "EXTRATO DE TESTE")
    raw = pdf.tobytes()
    pdf.close()
    stored = storage.store_chunks([raw], filename="extrato.pdf")
    service = BatchService(conn)
    batch_id = service.create("empresa-1", "banco-1", "contabil")
    document_id = service.add_stored_document(
        batch_id, "contabil", stored.original_filename,
        content_sha256=stored.sha256,
        storage_key=stored.storage_key,
        media_type="application/pdf",
        byte_size=stored.byte_size,
        page_count=stored.page_count,
    )
    return conn, storage, batch_id, document_id, raw, stored


def parsed_result(source_mode="digital_text", checked=True):
    page = PageExtraction(
        page_number=1,
        source_mode=source_mode,
        processing_status="processed",
        text="EXTRATO DE TESTE\nPIX RECEBIDO 10,00",
    )
    validation = Validation()
    if checked:
        validation.balance_pairs_checked = 1
        validation.balance_pairs_closed = 1
    metadata = Metadata(
        institution="Banco de Teste",
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    transaction = Transaction(
        date=date(2026, 12, 2),
        description="PIX RECEBIDO",
        value=Decimal("10.00"),
        balance=Decimal("110.00"),
        page=1,
        raw_text="02/12/2026 PIX RECEBIDO 10,00 110,00",
        strategy="fixture",
    )
    second_transaction = Transaction(
        date=date(2026, 12, 3),
        description="PAGAMENTO",
        value=Decimal("-5.00"),
        balance=Decimal("105.00"),
        page=1,
        raw_text="03/12/2026 PAGAMENTO -5,00 105,00",
        strategy="fixture",
    )
    checkpoint = Checkpoint(
        date=date(2026, 12, 1),
        balance=Decimal("100.00"),
        page=1,
        label="Saldo anterior",
    )
    closing_checkpoint = Checkpoint(
        date=date(2026, 12, 31),
        balance=Decimal("105.00"),
        page=1,
        label="Saldo final",
    )
    return ParseResult(
        source="fixture.pdf",
        transactions=[transaction, second_transaction],
        checkpoints=[checkpoint, closing_checkpoint],
        metadata=metadata,
        validation=validation,
        pages=[page],
        profile_name="stone",
    )


class QueueParser:
    def __init__(self, results):
        self.results = list(results)

    def parse(self, _path):
        return self.results.pop(0)


def test_document_engine_persists_run_page_text_and_preserves_retry_history(tmp_path):
    conn, storage, batch_id, document_id, original, stored = setup_document(tmp_path)
    parser = QueueParser([
        parsed_result("digital_text", checked=True),
        parsed_result("ocr", checked=False),
    ])
    engine = DocumentEngine(conn, storage, parser=parser)

    first = engine.extract(document_id, "contabil")
    assert first["status"] == "reconciled", "failure_code=" + str(first["metrics"].get("failure_code"))
    first_run = first["extraction_run_id"]
    first_page = conn.execute(
        "SELECT extracted_text_key,extracted_text_sha256 FROM ei_extraction_page_results "
        "WHERE extraction_run_id=?",
        (first_run,),
    ).fetchone()
    assert first_page["extracted_text_key"]
    text_path = storage.root / first_page["extracted_text_key"]
    assert text_path.read_text(encoding="utf-8").startswith("EXTRATO DE TESTE")

    second = engine.extract(document_id, "contabil")
    assert second["status"] == "review_required"
    second_run = second["extraction_run_id"]
    assert second_run != first_run
    assert conn.execute(
        "SELECT supersedes_run_id FROM ei_extraction_runs WHERE id=?",
        (second_run,),
    ).fetchone()[0] == first_run
    assert conn.execute(
        "SELECT COUNT(*) FROM ei_extraction_page_results WHERE document_id=?",
        (document_id,),
    ).fetchone()[0] == 2
    assert conn.execute(
        "SELECT COUNT(*) FROM ei_extracted_transactions WHERE document_id=?",
        (document_id,),
    ).fetchone()[0] == 4
    assert storage.verify(stored.storage_key, stored.sha256, stored.byte_size).read_bytes() == original
    assert conn.execute(
        "SELECT status FROM ei_processing_batches WHERE id=?", (batch_id,)
    ).fetchone()[0] == "review"


def test_document_engine_failure_marks_every_page_incomplete(tmp_path):
    conn, storage, _batch_id, document_id, _original, _stored = setup_document(tmp_path)

    class BrokenParser:
        def parse(self, _path):
            raise RuntimeError("internal parser failure")

    result = DocumentEngine(conn, storage, parser=BrokenParser()).extract(
        document_id, "contabil"
    )
    assert result["status"] == "incomplete"
    run = conn.execute(
        "SELECT status FROM ei_extraction_runs WHERE id=?",
        (result["extraction_run_id"],),
    ).fetchone()
    assert run["status"] == "failed"
    page = conn.execute(
        "SELECT source_mode,processing_status FROM ei_document_pages WHERE document_id=?",
        (document_id,),
    ).fetchone()
    assert tuple(page) == ("unreadable", "failed")
    assert conn.execute(
        "SELECT severity FROM ei_extraction_issues WHERE extraction_run_id=?",
        (result["extraction_run_id"],),
    ).fetchone()[0] == "blocking"


def test_document_engine_rejects_a_second_run_while_processing(tmp_path):
    conn, storage, _batch_id, document_id, _original, _stored = setup_document(tmp_path)
    conn.execute(
        "UPDATE ei_statement_documents SET status='processing' WHERE id=?",
        (document_id,),
    )
    conn.commit()
    engine = DocumentEngine(conn, storage, parser=QueueParser([]))
    try:
        engine.extract(document_id, "contabil")
    except DocumentEngineError as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("A concurrent extraction run should be rejected.")
    assert conn.execute(
        "SELECT COUNT(*) FROM ei_extraction_runs WHERE document_id=?",
        (document_id,),
    ).fetchone()[0] == 0

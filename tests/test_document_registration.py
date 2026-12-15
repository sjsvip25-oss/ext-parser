import sqlite3
import pytest

from storage import migrate
from orchestration import BatchService, WorkflowError


def setup_db():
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
    return conn


def test_registers_stored_pdf_and_creates_one_pending_row_per_physical_page():
    conn = setup_db()
    service = BatchService(conn)
    batch_id = service.create("empresa-1", "banco-1", "contabil")
    doc_id = service.add_stored_document(
        batch_id,
        "contabil",
        "extrato.pdf",
        content_sha256="a" * 64,
        storage_key=f"sha256/aa/{'a' * 64}.pdf",
        media_type="application/pdf",
        byte_size=1234,
        page_count=3,
    )
    doc = conn.execute(
        "SELECT page_count,status FROM ei_statement_documents WHERE id=?", (doc_id,)
    ).fetchone()
    assert tuple(doc) == (3, "uploaded")
    pages = conn.execute(
        "SELECT page_number,source_mode,processing_status FROM ei_document_pages "
        "WHERE document_id=? ORDER BY page_number",
        (doc_id,),
    ).fetchall()
    assert [tuple(row) for row in pages] == [
        (1, "pending", "pending"),
        (2, "pending", "pending"),
        (3, "pending", "pending"),
    ]


def test_stored_pdf_registration_rejects_invalid_scope_and_duplicate():
    conn = setup_db()
    service = BatchService(conn)
    batch_id = service.create("empresa-1", "banco-1", "contabil")
    kwargs = dict(
        content_sha256="b" * 64,
        storage_key=f"sha256/bb/{'b' * 64}.pdf",
        media_type="application/pdf",
        byte_size=100,
        page_count=1,
    )
    service.add_stored_document(batch_id, "contabil", "a.pdf", **kwargs)
    with pytest.raises(WorkflowError, match="já foi adicionado"):
        service.add_stored_document(batch_id, "contabil", "b.pdf", **kwargs)
    with pytest.raises(WorkflowError):
        service.add_stored_document(batch_id, "intruso", "c.pdf", **{
            **kwargs, "content_sha256": "c" * 64,
            "storage_key": f"sha256/cc/{'c' * 64}.pdf",
        })
    with pytest.raises(WorkflowError):
        service.add_stored_document(batch_id, "contabil", "d.pdf", **{
            **kwargs, "content_sha256": "d" * 64, "storage_key": "../d.pdf",
        })

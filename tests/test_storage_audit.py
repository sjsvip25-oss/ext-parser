import sqlite3

from document_storage import DocumentStorage
from orchestration import BatchService
from storage import migrate
from storage_audit import audit_document_storage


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


def test_storage_audit_reports_orphans_missing_and_temp_files_without_deleting(tmp_path):
    conn = setup_db()
    storage = DocumentStorage(tmp_path / "private")
    stored = storage.store_page_text("a" * 32, "b" * 32, 1, "texto de página")
    batch_id = BatchService(conn).create("empresa-1", "banco-1", "contabil")
    doc_id = BatchService(conn).add_stored_document(
        batch_id, "contabil", "extrato.pdf",
        content_sha256="c" * 64,
        storage_key=f"sha256/cc/{'c' * 64}.pdf",
        media_type="application/pdf",
        byte_size=10,
        page_count=1,
    )
    # The referenced original is intentionally missing; derived text is
    # referenced by a page result, and another file is deliberately orphaned.
    conn.execute(
        """INSERT INTO ei_extraction_runs
           (id,document_id,method,status,started_at)
           VALUES(?,?,'specialized','completed','2026-12-01')""",
        ("d" * 32, doc_id),
    )
    conn.execute(
        """INSERT INTO ei_extraction_page_results
           (id,document_id,extraction_run_id,page_number,source_mode,processing_status,
            extracted_text_key,extracted_text_sha256)
           VALUES(?,?,?,?,?,?,?,?)""",
        ("e" * 32, doc_id, "d" * 32, 1, "digital_text", "processed",
         stored.storage_key, stored.sha256),
    )
    orphan = storage.root / "sha256" / "ff" / f"{'f' * 64}.pdf"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"orphan")
    (storage.temporary / "unfinished.part").write_bytes(b"partial")

    result = audit_document_storage(conn, storage.root)
    assert result["missing_files"] == [f"sha256/cc/{'c' * 64}.pdf"]
    assert result["orphaned_files"] == [f"sha256/ff/{'f' * 64}.pdf"]
    assert result["temporary_files"] == [".tmp/unfinished.part"]
    assert orphan.exists()
    assert (storage.root / stored.storage_key).exists()

import sqlite3

from storage import SCHEMA, migrate
from orchestration import BatchService


def base_connection():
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
    return conn


def test_fresh_database_applies_migrations_one_and_two_idempotently():
    conn = base_connection()
    migrate(conn)
    migrate(conn)
    versions = [row[0] for row in conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version"
    )]
    assert versions == [1, 2]
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert "ei_extraction_page_results" in tables
    columns = {row["name"] for row in conn.execute(
        "PRAGMA table_info(ei_extraction_issues)"
    )}
    assert "extraction_run_id" in columns


def test_existing_v1_database_migrates_without_replacing_existing_schema():
    conn = base_connection()
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'2026-12-01')")
    migrate(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version=1"
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version=2"
    ).fetchone()[0] == 1


def test_page_results_are_preserved_independently_for_each_extraction_run():
    conn = base_connection()
    migrate(conn)
    service = BatchService(conn)
    batch_id = service.create("empresa-1", "banco-1", "contabil")
    doc_id = service.add_stored_document(
        batch_id, "contabil", "extrato.pdf",
        content_sha256="e" * 64,
        storage_key=f"sha256/ee/{'e' * 64}.pdf",
        media_type="application/pdf",
        byte_size=100,
        page_count=1,
    )
    for run_id in ("run-1", "run-2"):
        conn.execute(
            """INSERT INTO ei_extraction_runs
               (id,document_id,method,status,started_at)
               VALUES(?,?,'specialized','started','2026-12-01T00:00:00+00:00')""",
            (run_id, doc_id),
        )
    conn.execute(
        """INSERT INTO ei_extraction_page_results
           (id,document_id,extraction_run_id,page_number,source_mode,processing_status)
           VALUES('page-r1',?,'run-1',1,'digital_text','processed')""",
        (doc_id,),
    )
    conn.execute(
        """INSERT INTO ei_extraction_page_results
           (id,document_id,extraction_run_id,page_number,source_mode,processing_status)
           VALUES('page-r2',?,'run-2',1,'unreadable','failed')""",
        (doc_id,),
    )
    conn.execute(
        """INSERT INTO ei_extraction_issues
           (id,document_id,extraction_run_id,category,severity,status,created_at)
           VALUES('issue-r2',?,'run-2','ocr_failed','blocking','open','2026-12-01')""",
        (doc_id,),
    )
    assert conn.execute(
        "SELECT COUNT(*) FROM ei_extraction_page_results WHERE document_id=?",
        (doc_id,),
    ).fetchone()[0] == 2
    assert conn.execute(
        "SELECT extraction_run_id FROM ei_extraction_issues WHERE id='issue-r2'"
    ).fetchone()[0] == "run-2"

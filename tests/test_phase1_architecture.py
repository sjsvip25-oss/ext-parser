import hashlib
import sqlite3
import pytest
from storage import migrate
from domain import NormalizedTransaction, validate_batch_transition
from orchestration import BatchService, WorkflowError


def setup_db():
    c=sqlite3.connect(':memory:')
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.executescript('''
    CREATE TABLE users(username TEXT PRIMARY KEY);
    CREATE TABLE companies(id TEXT PRIMARY KEY, owner TEXT REFERENCES users(username), active INTEGER DEFAULT 1);
    CREATE TABLE banks(id TEXT PRIMARY KEY, company TEXT REFERENCES companies(id), active INTEGER DEFAULT 1);
    INSERT INTO users VALUES('contabil');
    INSERT INTO companies VALUES('empresa-1','contabil',1);
    INSERT INTO banks VALUES('banco-1','empresa-1',1);
    ''')
    migrate(c)
    return c


def test_migration_is_idempotent_and_creates_normalized_schema():
    c=setup_db(); migrate(c)
    tables={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'ei_processing_batches','ei_statement_documents','ei_document_pages','ei_extraction_runs','ei_extracted_transactions','ei_accounting_entries','ei_accounting_entry_lines','ei_audit_events'} <= tables
    assert c.execute('SELECT COUNT(*) FROM schema_migrations WHERE version=1').fetchone()[0] == 1


def test_batch_document_registration_and_audit():
    c=setup_db(); service=BatchService(c)
    batch=service.create('empresa-1','banco-1','contabil')
    content=b'%PDF fake fixture'
    doc=service.add_document(batch,'contabil','extrato.pdf',content,'documents/hash.pdf','application/pdf')
    row=c.execute('SELECT * FROM ei_statement_documents WHERE id=?',(doc,)).fetchone()
    assert row['content_sha256']==hashlib.sha256(content).hexdigest()
    assert row['original_filename']=='extrato.pdf'
    assert c.execute('SELECT document_count FROM ei_processing_batches WHERE id=?',(batch,)).fetchone()[0]==1
    assert c.execute('SELECT COUNT(*) FROM ei_audit_events WHERE batch_id=?',(batch,)).fetchone()[0]==2


def test_duplicate_document_and_cross_user_are_rejected():
    c=setup_db(); service=BatchService(c); batch=service.create('empresa-1','banco-1','contabil')
    service.add_document(batch,'contabil','a.pdf',b'pdf','a','application/pdf')
    with pytest.raises(WorkflowError):service.add_document(batch,'contabil','b.pdf',b'pdf','b','application/pdf')
    with pytest.raises(WorkflowError):service.add_document(batch,'intruso','c.pdf',b'other','c','application/pdf')


def test_batch_state_machine_rejects_skipped_transitions():
    validate_batch_transition('created','receiving')
    with pytest.raises(ValueError):validate_batch_transition('created','exported')
    with pytest.raises(WorkflowError):BatchService(setup_db()).transition('missing','contabil','processing')


def test_normalized_transaction_uses_exact_decimal_and_validates_origin():
    tx=NormalizedTransaction('t','d','r',0,'2026-12-01','PIX RECEBIDO','123.45',direction='credit')
    assert str(tx.amount)=='123.45'
    with pytest.raises(ValueError):NormalizedTransaction('t','d','r',0,None,'x','NaN')

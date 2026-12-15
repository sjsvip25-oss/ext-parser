"""Persistence foundation for Escritura Inteligente.

SQLite is the only active adapter in the internal pilot. SQL and repository
contracts deliberately avoid SQLite-only value types so a PostgreSQL adapter
can be added without changing the domain model.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 3

SCHEMA = r'''
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ei_processing_batches (
    id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(id),
    bank_id TEXT NOT NULL REFERENCES banks(id),
    created_by TEXT NOT NULL REFERENCES users(username),
    status TEXT NOT NULL CHECK(status IN ('created','receiving','processing','review','ready_to_export','exported','failed','cancelled')),
    document_count INTEGER NOT NULL DEFAULT 0 CHECK(document_count >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ei_batches_company_created ON ei_processing_batches(company_id, created_at);

CREATE TABLE IF NOT EXISTS ei_statement_documents (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES ei_processing_batches(id) ON DELETE CASCADE,
    company_id TEXT NOT NULL REFERENCES companies(id),
    bank_id TEXT NOT NULL REFERENCES banks(id),
    original_filename TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    media_type TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK(byte_size >= 0),
    page_count INTEGER,
    institution TEXT,
    layout_profile_version_id TEXT,
    statement_start TEXT,
    statement_end TEXT,
    status TEXT NOT NULL CHECK(status IN ('uploaded','queued','processing','reconciled','review_required','incomplete','failed')),
    created_by TEXT NOT NULL REFERENCES users(username),
    created_at TEXT NOT NULL,
    UNIQUE(batch_id, content_sha256)
);
CREATE INDEX IF NOT EXISTS ei_documents_batch ON ei_statement_documents(batch_id);
CREATE INDEX IF NOT EXISTS ei_documents_company_hash ON ei_statement_documents(company_id, content_sha256);

CREATE TABLE IF NOT EXISTS ei_document_pages (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL CHECK(page_number > 0),
    source_mode TEXT NOT NULL CHECK(source_mode IN ('digital_text','ocr','mixed','unreadable','pending')),
    processing_status TEXT NOT NULL CHECK(processing_status IN ('pending','processed','review_required','failed')),
    extracted_text_key TEXT,
    extracted_text_sha256 TEXT,
    warning_json TEXT NOT NULL DEFAULT '[]',
    candidate_count INTEGER NOT NULL DEFAULT 0 CHECK(candidate_count >= 0),
    UNIQUE(document_id, page_number)
);

CREATE TABLE IF NOT EXISTS ei_extraction_runs (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
    method TEXT NOT NULL CHECK(method IN ('specialized','generic','ocr','ai_recovery','manual_correction')),
    parser_name TEXT,
    parser_version TEXT,
    profile_version_id TEXT,
    status TEXT NOT NULL CHECK(status IN ('started','completed','review_required','failed','superseded')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    supersedes_run_id TEXT REFERENCES ei_extraction_runs(id)
);
CREATE INDEX IF NOT EXISTS ei_extraction_document ON ei_extraction_runs(document_id, started_at);

CREATE TABLE IF NOT EXISTS ei_extracted_transactions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
    extraction_run_id TEXT NOT NULL REFERENCES ei_extraction_runs(id) ON DELETE CASCADE,
    source_order INTEGER NOT NULL CHECK(source_order >= 0),
    transaction_date TEXT,
    original_description TEXT NOT NULL,
    normalized_description TEXT,
    amount_decimal TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'BRL',
    direction TEXT NOT NULL CHECK(direction IN ('debit','credit','unknown')),
    running_balance_decimal TEXT,
    counterparty TEXT,
    reference TEXT,
    source_page INTEGER,
    source_evidence TEXT,
    extraction_origin TEXT NOT NULL CHECK(extraction_origin IN ('digital_text','ocr','ai','manual')),
    uncertainty_json TEXT NOT NULL DEFAULT '{}',
    is_candidate INTEGER NOT NULL DEFAULT 0 CHECK(is_candidate IN (0,1)),
    UNIQUE(extraction_run_id, source_order)
);
CREATE INDEX IF NOT EXISTS ei_transactions_run_order ON ei_extracted_transactions(extraction_run_id, source_order);

CREATE TABLE IF NOT EXISTS ei_balance_checkpoints (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
    extraction_run_id TEXT NOT NULL REFERENCES ei_extraction_runs(id) ON DELETE CASCADE,
    checkpoint_date TEXT,
    amount_decimal TEXT NOT NULL,
    checkpoint_type TEXT NOT NULL CHECK(checkpoint_type IN ('opening','daily','closing','other')),
    source_page INTEGER,
    source_evidence TEXT
);

CREATE TABLE IF NOT EXISTS ei_extraction_issues (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
    page_number INTEGER,
    category TEXT NOT NULL,
    severity TEXT NOT NULL CHECK(severity IN ('info','warning','error','blocking')),
    evidence TEXT,
    status TEXT NOT NULL CHECK(status IN ('open','resolved','dismissed')),
    resolved_by TEXT REFERENCES users(username),
    resolution TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS ei_accounting_entries (
    id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(id),
    bank_id TEXT NOT NULL REFERENCES banks(id),
    document_id TEXT NOT NULL REFERENCES ei_statement_documents(id),
    transaction_id TEXT NOT NULL REFERENCES ei_extracted_transactions(id),
    decision_status TEXT NOT NULL CHECK(decision_status IN ('pending','approved','superseded')),
    decision_mode TEXT CHECK(decision_mode IN ('approve_once','approve_and_learn','manual')),
    chart_version_id TEXT,
    approved_by TEXT REFERENCES users(username),
    approved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ei_entries_transaction ON ei_accounting_entries(transaction_id);

CREATE TABLE IF NOT EXISTS ei_accounting_entry_lines (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES ei_accounting_entries(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK(side IN ('debit','credit')),
    reduced_account_code TEXT NOT NULL,
    amount_decimal TEXT NOT NULL,
    cost_center TEXT,
    branch_code TEXT,
    history_code TEXT,
    history_complement TEXT,
    line_order INTEGER NOT NULL CHECK(line_order >= 0)
);

CREATE TABLE IF NOT EXISTS ei_audit_events (
    id TEXT PRIMARY KEY,
    company_id TEXT REFERENCES companies(id),
    batch_id TEXT REFERENCES ei_processing_batches(id),
    document_id TEXT REFERENCES ei_statement_documents(id),
    actor TEXT NOT NULL REFERENCES users(username),
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    occurred_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ei_audit_batch_time ON ei_audit_events(batch_id, occurred_at);
'''


def connect_sqlite(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=15000')
    return conn


@contextmanager
def database(path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = connect_sqlite(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def migrate(conn: sqlite3.Connection) -> None:
    """Apply additive, versioned schema migrations after legacy tables exist."""
    conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)')
    applied = {row['version'] for row in conn.execute('SELECT version FROM schema_migrations')}
    if 1 not in applied:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES(1, datetime('now'))")
        applied.add(1)

    if 2 not in applied:
        issue_columns = {
            row['name'] for row in conn.execute('PRAGMA table_info(ei_extraction_issues)')
        }
        if 'extraction_run_id' not in issue_columns:
            conn.execute(
                'ALTER TABLE ei_extraction_issues ADD COLUMN extraction_run_id '
                'TEXT REFERENCES ei_extraction_runs(id)'
            )
        conn.executescript(r'''
            CREATE INDEX IF NOT EXISTS ei_issues_run
                ON ei_extraction_issues(extraction_run_id, status);
            CREATE TABLE IF NOT EXISTS ei_extraction_page_results (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL REFERENCES ei_statement_documents(id) ON DELETE CASCADE,
                extraction_run_id TEXT NOT NULL REFERENCES ei_extraction_runs(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL CHECK(page_number > 0),
                source_mode TEXT NOT NULL CHECK(source_mode IN ('digital_text','ocr','mixed','unreadable')),
                processing_status TEXT NOT NULL CHECK(processing_status IN ('processed','review_required','failed')),
                extracted_text_key TEXT,
                extracted_text_sha256 TEXT,
                warning_json TEXT NOT NULL DEFAULT '[]',
                candidate_count INTEGER NOT NULL DEFAULT 0 CHECK(candidate_count >= 0),
                UNIQUE(extraction_run_id, page_number),
                FOREIGN KEY(document_id, page_number)
                    REFERENCES ei_document_pages(document_id, page_number) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ei_page_results_run
                ON ei_extraction_page_results(extraction_run_id, page_number);
        ''')
        conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES(2, datetime('now'))")


def database_backend() -> str:
    """Explicitly report the supported backend; PostgreSQL is a future adapter."""
    return os.environ.get('ESCRITURA_DB_BACKEND', 'sqlite').lower()

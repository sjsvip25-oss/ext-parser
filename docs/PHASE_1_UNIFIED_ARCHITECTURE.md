# Escritura Inteligente — Phase 1: Unified Architecture

**Status:** Phase 1 implementation baseline complete; internal pilot remains SQLite-only.
**Scope:** Normalized workflow schema, typed domain contracts, batch orchestration, and integration with the existing FastAPI application. PDF parsing, OCR, AI recovery, accounting classification redesign, and Domínio export remain in later phases.

## 1. Architecture delivered

The project now has a small modular-monolith foundation around the existing FastAPI application:

- `app.py`: HTTP routes, authentication, current XLSX workflow, and API composition.
- `storage.py`: SQLite connection/migration boundary and additive versioned schema.
- `domain.py`: typed normalized transaction contract and batch/document state enums/transitions.
- `orchestration.py`: application service for batch creation, document registration, ownership checks, state transitions, and workflow audit events.
- `engine.py`, `rule_text.py`, `auth_store.py`: existing XLSX and accounting-rule/authentication subsystems retained.
- `ext-parser`: remains a separate extraction subsystem to be integrated in Phase 2; no parser code was changed in Phase 1.

The legacy XLSX `jobs` workflow remains intact. The new `ei_*` workflow tables are additive and do not reinterpret or migrate XLSX jobs as PDF statements. This avoids corrupting existing user work and allows the old workflow to remain operational during the transition.

## 2. Persistence and migration

`storage.py` introduces a versioned additive migration (`schema_migrations`, version 1). The application applies it after creating the legacy tables and initializing users, so foreign-key dependencies exist. The active adapter is SQLite, with foreign keys and a busy timeout enabled.

The new schema includes:

- `ei_processing_batches`
- `ei_statement_documents`
- `ei_document_pages`
- `ei_extraction_runs`
- `ei_extracted_transactions`
- `ei_balance_checkpoints`
- `ei_extraction_issues`
- `ei_accounting_entries`
- `ei_accounting_entry_lines`
- `ei_audit_events`

Important design choices:

- Monetary values in the normalized transaction and accounting-line contracts are persisted as decimal strings, not binary floating-point values. Conversion to `Decimal` is part of the domain boundary.
- A transaction belongs to a document and a specific extraction run. Reprocessing creates another run rather than overwriting the previous result.
- Source order is explicit and unique within an extraction run.
- Document content is represented by SHA-256, byte size, media type, and a storage key. The database schema does not store the PDF binary; immutable file storage is a Phase 2 integration concern.
- Every page can have an explicit processing status and source mode, including unreadable pages.
- Accounting entries can have multiple debit/credit lines and remain linked to the originating extracted transaction.
- The current company/user ownership boundary is retained. Organization-level multi-user tenancy remains deferred.

## 3. Workflow orchestration

`BatchService` provides the first unified processing-batch operations:

1. Create a batch only when the authenticated user owns the active company and the selected active bank account belongs to it.
2. Register a document against the batch, preserving the original filename, content hash, media type, byte size, and storage reference.
3. Reject empty files, duplicate content within the same batch, documents added after intake closes, and cross-user access.
4. Update the batch document count and write an audit event in the same database transaction.
5. Enforce an explicit batch state machine; invalid jumps such as `created → exported` are rejected.

The new HTTP endpoints are:

- `POST /api/batches` — create a processing batch (`company_id`, `bank_id`).
- `GET /api/batches?company_id=...` — list the authenticated user's batches for an owned company.
- `GET /api/batches/{batch_id}` — inspect batch metadata and registered document metadata.

Document registration is available in the application service but no PDF upload endpoint is exposed yet. Phase 2 will own secure original-file storage, PDF validation, page inspection, parser integration, and extraction-run creation.

## 4. State model baseline

Batch states implemented in `domain.py`:

`created → receiving → processing → review → ready_to_export → exported`

Failure/retry and cancellation transitions are explicitly limited. A batch cannot enter processing/review/export states without at least one registered document. The state machine is intentionally conservative and will be refined as extraction/review/export services arrive.

Document states are constrained in the schema to:

`uploaded`, `queued`, `processing`, `reconciled`, `review_required`, `incomplete`, `failed`.

## 5. Compatibility and deliberate non-goals

- Existing XLSX upload, review, approval, and download routes remain unchanged.
- Existing `companies`, `banks`, `rules`, `jobs`, and authentication tables remain in place.
- No automatic PDF parsing, OCR, AI provider call, chart import, or Domínio TXT generation was added.
- No PostgreSQL runtime adapter or database URL switch was added. The schema and service boundaries are PostgreSQL-oriented, but SQLite is the only supported backend until a later migration is explicitly planned and tested.
- No changes were made to `ext-parser` in this phase.

## 6. Verification

Automated verification after Phase 1:

- Existing application regression suite retained: 12 baseline tests.
- New architecture tests cover migration idempotency, normalized schema presence, exact decimal validation, batch ownership, duplicate document rejection, document hashing, audit creation, and state-transition rejection.
- API integration test covers batch creation/list/detail and cross-company bank rejection.

**Latest result:** `18 passed`.

## 7. Open items for later phases

1. Phase 2: choose and implement private original-file storage, file size/type validation, retention, and backup strategy.
2. Phase 2: connect `ext-parser` through an adapter that persists page outcomes, extraction runs, candidate transactions, checkpoints, and issues.
3. Phase 2: add page-level OCR and completeness/reconciliation logic; the Phase 0 mixed-PDF OCR finding remains open.
4. Phase 4: add chart-version/account tables and full company-specific classification decision/rule persistence to the normalized schema.
5. Phase 6: implement export records and independent Domínio A–J validation.
6. Before production use, add migration backup/rollback rehearsal and concurrent-write tests on representative data volume.
7. Before PostgreSQL deployment, implement and test a real adapter, locking semantics, migrations, and integration tests; do not assume the SQLite adapter is interchangeable by configuration alone.

## 8. Phase completion boundary

Phase 1 establishes the normalized workflow architecture and batch orchestration. It does not claim that PDF statements can yet be ingested or processed end-to-end. The next authorized phase is Phase 2 — Document Engine.

# Escritura Inteligente — Phase 2: Document Engine Plan

**Status:** Technical execution plan; implementation not yet started.
**Baseline:** Phase 1 branch commit `82cfa3942c54388f2fdac2206ff1892d94f1e89e`.
**Working branch:** `phase-2/document-engine-from-phase-1`.
**Scope:** Secure PDF intake, immutable original storage, page-level inspection/OCR, parser adapter, extraction persistence, and conservative completeness/reconciliation outcomes.

## 1. Phase 2 objective

Deliver the first safe, auditable PDF document pipeline without changing the existing XLSX workflow:

1. Authenticated user uploads PDF statements into a company/bank-scoped batch.
2. The original bytes are validated and stored immutably.
3. Every physical page receives a recorded processing outcome.
4. Existing `extrato_engine` parsing strategies are invoked through an adapter.
5. Transactions, balance checkpoints, page outcomes, and extraction issues are persisted against a versioned extraction run.
6. A separate completeness evaluator determines `reconciled`, `review_required`, or `incomplete`.
7. Reprocessing creates a new run and never overwrites the original or previous extraction evidence.

This phase does not implement AI recovery, accounting classification, PDC import, Domínio export, layout authoring/publishing, or the UI redesign.

## 2. Verified baseline and constraints

The Phase 1 baseline has:
- Additive SQLite migration v1 and the `ei_*` normalized tables.
- `BatchService` for batch creation, document metadata registration, ownership checks, and audit.
- No PDF upload route and no original-file storage implementation.
- Existing `extrato_engine` modules and bank-specific strategies.
- Existing XLSX routes and tables that must remain operational.

Specific gaps confirmed by source inspection:
- `pdf_source.load_pdf` makes one document-wide OCR decision using `not any(page_text)`. This fails to OCR scanned pages in a mixed digital/scanned PDF.
- OCR exceptions are swallowed and represented as empty text without a structured page failure reason.
- `StatementParser.parse` invokes generic fallback only when the selected strategy returns zero transactions. A partial non-zero result is not proof that all candidates were extracted.
- Existing confidence score is transaction-confidence aggregation, not a calibrated completeness measure.
- The existing parser does not by itself guarantee every page, transaction-like block, or discarded block has been reconciled.

These are explicit Phase 2 design constraints, not assumptions to paper over.

## 3. Architecture and trust boundaries

Keep the modular monolith and existing parser subsystem. Add narrow modules rather than moving or rewriting the parser wholesale:

- `document_storage.py`: immutable original-file storage abstraction.
- `document_validation.py`: upload/PDF structural validation and configured limits.
- `document_engine.py`: orchestration of inspection, extraction, persistence, and status evaluation.
- `parser_adapter.py`: translation between `extrato_engine` models and normalized domain records.
- `completeness.py`: independent page/candidate/checkpoint evaluation.
- `tests/test_document_storage.py`, `tests/test_document_validation.py`, `tests/test_document_engine.py`, and focused parser regression tests.

The exact module split may be adjusted only to fit existing repository conventions after full source/test inspection; responsibilities and invariants must remain.

Trust boundaries:
- The browser supplies bytes and a filename, never a trusted MIME type or storage path.
- The server derives the content hash, byte size, PDF signature, and storage key.
- Storage keys are generated internally and never derived from a user path.
- The parser receives only a validated server-side file path/stream.
- Parser output is untrusted extraction evidence until completeness evaluation.
- No PDF bytes, OCR text, or parser output are sent to an AI provider in this phase.

## 4. Original-file storage

### 4.1 Storage contract

Implement a configurable local private storage root for the internal pilot. Do not place uploaded files under a public/static directory or inside the repository.

Required behavior:
- Stream uploads to a temporary file while enforcing a configurable maximum byte size.
- Calculate SHA-256 during streaming.
- Validate the PDF signature and then open/inspect with PyMuPDF; signature alone is insufficient.
- Reject empty, malformed, unsupported, encrypted-with-unknown-password, and over-limit files with stable error codes.
- Generate an opaque storage key from server-side identifiers/content hash; never trust filename/path input.
- Write atomically (temporary file then atomic replace) and avoid overwriting an existing immutable object.
- Verify stored size and hash before parser use.
- Preserve original filename only as metadata after basename normalization and safe length limits.
- Never mutate an existing stored object. Duplicate uploads should reference or reject the existing content according to a documented batch policy; Phase 1 currently rejects duplicate hashes within a batch.
- Restrict filesystem permissions where supported and ensure path resolution cannot escape the configured root.
- Keep derived page images/text separate from the original object and out of scope unless required for parser operation.

### 4.2 Failure and cleanup semantics

- If storage succeeds but the database transaction fails, remove only the newly created unreferenced object after checking no document references it.
- If the database commits but a later extraction fails, retain the original and record the failure.
- Never delete or overwrite an existing object during rollback.
- Record upload and validation failures in application logs; create durable audit events for accepted document registration and later processing transitions.
- Define retention/deletion policy as a separate explicit operation; no automatic deletion in Phase 2.

### 4.3 Configuration

Use explicit environment configuration for storage root and upload limits. Fail startup or reject uploads clearly if the root is unavailable or unsafe. Document backup requirements: database and original-file storage must be backed up together, with a restore rehearsal before production use.

## 5. PDF validation and page inspection

For every uploaded PDF:
- Inspect page count, metadata, encryption state, and per-page text extraction.
- Enforce configured page-count and file-size limits to prevent resource exhaustion.
- OCR decision is per page, never document-wide.
- A page with usable digital text is `digital_text`; a scanned page processed by OCR is `ocr`; a page with both meaningful digital text and OCR-derived regions may be `mixed` only when the implementation can evidence both sources; otherwise use the dominant source mode and preserve warnings.
- OCR failure or no usable text is recorded as `unreadable`, not silently converted into an empty successful page.
- Persist one `ei_document_pages` row per physical page before declaring document inspection complete.
- Record warnings, OCR engine availability/version, and page processing outcome. Do not store an unsupported confidence interpretation.

Do not add OCR dependencies blindly. First verify runtime availability of Tesseract, language packs (at least Portuguese where OCR is enabled), Pillow, and PyMuPDF. Missing OCR capability must produce a visible page-level outcome and conservative document status, not an application crash or false success.

## 6. Parser adapter and extraction runs

The adapter must:
- Call the existing `StatementParser` without rewriting bank-specific strategies.
- Capture parser/profile identity and available version metadata.
- Preserve transaction source order, source page, original description, signed amount, running balance, and raw source evidence where available.
- Preserve checkpoints and all discarded/unrecognized blocks as extraction issues/candidates; discarded output must not disappear.
- Map extraction origin accurately (digital text vs OCR; use `mixed` only where evidence supports it).
- Convert monetary values to decimal strings/Decimal without float round-trips.
- Persist a run even when parsing fails, with failure status and structured issue.
- Use one transaction boundary for run metadata and its associated persisted output where practical; do not leave half-written transaction sets appearing complete.
- Never replace output from a prior run. A retry creates a new `ei_extraction_runs` row linked by `supersedes_run_id`.

A non-zero transaction count is not a completeness signal. The generic fallback behavior must be reviewed so that it cannot silently combine duplicate candidates or hide partial profile output. Any fallback attempt must be explicit in run metadata and issue reporting.

## 7. Independent completeness and reconciliation

The evaluator must be separate from parser strategy code and use explicit evidence.

### 7.1 Blocking conditions

A document cannot be `reconciled` when:
- Any physical page lacks a terminal processing outcome.
- Any page is unreadable or materially failed.
- Any transaction-like/discarded block remains unresolved.
- A parser failure or unrecognized content indicates likely omitted movements.
- A required balance-chain/checkpoint validation fails.
- Persisted page/transaction/checkpoint counts do not match the run manifest.

### 7.2 Outcomes

- `reconciled`: every page is accounted for; no unresolved material issue/candidate remains; all applicable independent checks pass.
- `review_required`: useful extraction exists, but ambiguity or unavailable evidence prevents a full reconciliation claim. This includes statements without sufficient balance checkpoints when policy requires human confirmation; the UI must say balance reconciliation was unavailable.
- `incomplete`: missing/unreadable pages, material parse failure, likely omitted transaction candidates, or a financial inconsistency that cannot be resolved.

The exact rule for statements without checkpoints must be finalized against representative statement samples before implementation. The system must never claim that a balance check passed when no check was possible.

### 7.3 Independent checks

At minimum:
- Physical page count equals persisted page outcomes.
- Each persisted transaction references a valid document/run and source page when known.
- Source order is unique and deterministic within a run.
- Opening/closing and daily balance checkpoints are evaluated only when their dates/semantics support the calculation.
- Balance arithmetic uses Decimal and an explicit currency tolerance (BRL cent precision unless a statement format demonstrates otherwise).
- Validation records checked count, passed count, skipped count, reasons, and evidence references; do not reduce all checks to one confidence score.

Do not infer missing pages solely from gaps in printed page numbers unless the statement explicitly establishes the expected total.

## 8. HTTP/API behavior

Preserve existing `/api/...` XLSX routes. Add PDF endpoints under a versioned namespace consistent with Phase 0, while avoiding a premature full API migration:

- `POST /api/v1/processing-batches` — create a batch and accept one or more PDF files, or use the existing batch creation route followed by a document upload route; choose one coherent contract and document it.
- `POST /api/v1/processing-batches/{batch_id}/documents` — multipart PDF upload if separate upload is selected.
- `GET /api/v1/processing-batches/{batch_id}` — status and document summaries.
- `GET /api/v1/documents/{document_id}` — authorized document metadata/status.
- `GET /api/v1/documents/{document_id}/pages` — authorized page outcomes.
- `GET /api/v1/documents/{document_id}/transactions` — extraction candidates with pagination.
- `POST /api/v1/documents/{document_id}/extraction-runs` — explicit deterministic retry creating a new run.

Every route must enforce authenticated user ownership through the company/bank/batch/document relationship. Do not authorize solely because a random ID exists or because a batch's creator matches without revalidating the parent scope. Never expose filesystem paths or storage keys in public responses.

Uploads must have bounded streaming reads, stable error envelopes, safe filenames, and CSRF protection consistent with the existing session-authenticated application.

## 9. Migration strategy

Keep Phase 1 migration v1 intact. Add a new additive migration version only when a schema change is necessary.

Potential schema gaps to evaluate before migration:
- Need to persist per-page extracted text or a content reference and hash.
- Need structured page failure details/OCR engine metadata.
- Need candidate/discarded-block evidence and issue linkage to a specific extraction run.
- Need explicit completeness/reconciliation report and checked/passed/skipped counters.
- Need parser strategy/profile/version provenance and run-level source manifest.
- Need unique content constraints across company scope vs batch scope; retain Phase 1's within-batch duplicate rule unless product policy explicitly changes.

Do not rewrite or squash the Phase 1 schema migration. Migrations must be idempotent and tested against both a fresh database and a copy of a database already at schema v1.

## 10. Security, privacy, and operational safeguards

- No public/static exposure of originals, extracted text, OCR images, or evidence.
- Every document/page/transaction read and mutation must enforce company ownership.
- Use generated opaque IDs and safe storage keys; never use user filenames as paths.
- Enforce upload size/page limits before expensive OCR.
- Do not log PDF contents, full account numbers, CPF/CNPJ, or extracted transaction descriptions by default.
- No AI provider calls in Phase 2.
- Audit accepted uploads, extraction start/completion/failure, retry, and manual resolution.
- Backup SQLite and document storage as a consistent recoverable set; document restore procedure.
- Retention/deletion remains explicit and auditable.

## 11. Test and acceptance plan

### 11.1 Storage and upload tests
- Valid PDF accepted; original bytes preserved exactly.
- Empty file, wrong signature, malformed PDF, encrypted PDF, oversized file, excessive page count rejected safely.
- MIME spoofing and filename/path traversal cannot bypass validation or escape storage root.
- SHA-256 and byte size match the original bytes.
- Atomic write behavior under failure; no partial object is treated as accepted.
- Duplicate file in the same batch follows the documented duplicate policy.
- Cross-user, cross-company, cross-bank, and guessed document IDs are denied.
- DB failure after file write does not delete an existing referenced object or leave a silently accepted record.

### 11.2 Page/OCR tests
- All-digital PDF.
- All-scanned PDF.
- Mixed PDF with digital and scanned pages; only scanned pages invoke OCR.
- OCR missing, OCR runtime failure, and OCR empty result produce explicit unreadable outcomes.
- Every physical page has exactly one persisted outcome.
- Encrypted and malformed PDFs fail with stable error codes.

### 11.3 Parser/completeness tests
- Representative supported-bank fixtures with expected transaction ground truth.
- Profile parser returns zero transactions and generic fallback behavior.
- Profile parser returns partial non-zero transactions.
- Discarded transaction-like blocks become visible issues/candidates.
- Duplicate fallback candidates are not double-persisted.
- Missing printed page numbers, explicit page-total mismatch, and physical page coverage.
- Balance chain passes, fails, or is not applicable; each result is distinguished.
- Decimal arithmetic and cent tolerance.
- Retry creates a new run and preserves prior run/output/audit.

### 11.4 Compatibility and operational tests
- Full pre-existing XLSX suite unchanged and passing.
- Phase 1 architecture tests unchanged and passing.
- Migration from v1 to new schema tested on a copy.
- Authorization and CSRF regression tests.
- Backup/restore rehearsal documented before production use.

### 11.5 Phase 2 completion gate

Phase 2 is complete only when:
1. Original PDFs are stored immutably and can be hash-verified.
2. Upload validation and authorization tests pass.
3. Every physical page receives a persisted terminal outcome.
4. Mixed digital/scanned PDFs are handled page by page.
5. Existing parser output is persisted through an adapter without losing evidence.
6. Partial extraction cannot be marked reconciled merely because some transactions were found.
7. Retry preserves previous runs and original bytes.
8. Existing XLSX and Phase 1 regression suites pass.
9. No AI calls, classification approvals, or Domínio exports occur in this phase.

## 12. Implementation sequence

Implement in small reviewable commits on `phase-2/document-engine-from-phase-1`:

1. Baseline test/runtime inventory and parser fixture inventory.
2. Storage abstraction and isolated storage tests.
3. Upload validation and bounded streaming.
4. Additive schema migration for run/page evidence only after data needs are confirmed.
5. Per-page OCR behavior and page inspection tests.
6. Parser adapter and extraction persistence.
7. Independent completeness evaluator and status transitions.
8. Authenticated API routes and integration tests.
9. XLSX regression, security review, documentation, and final Phase 2 report.

No production deployment or merge to `main` is part of this phase.

## 13. Verified pre-implementation gate

The recursive Phase 1 repository tree was inspected before implementation. It contains the application, parser modules, and Python tests, but no PDF fixtures or representative statement corpus were found (no `.pdf` files or fixture/corpus directories were present). Therefore, the parser regression and completeness acceptance criteria cannot yet be demonstrated against real supported layouts.

Before enabling automatic extraction for any bank/layout, add a sanitized, non-production test corpus with:
- at least one representative PDF per supported profile/layout;
- at least one mixed digital/scanned PDF;
- expected transaction ground truth (date, description, signed amount, source page, and order);
- expected opening/closing/daily checkpoints where present;
- documented known limitations and intentionally problematic examples.

Do not commit live customer statements or sensitive banking/PII data. If safe representative fixtures cannot be committed, provide a private test corpus and a reproducible local test procedure. Until this gate is satisfied, development may proceed on storage, validation, and page inspection using synthetic fixtures, but a parser profile must not be declared complete or production-safe based only on synthetic tests.

The Phase 1 branch also contains committed Python `__pycache__` artifacts. Cleanup and ignore rules should be handled as a separate, low-risk repository hygiene change after confirming the exact paths and avoiding unrelated deletions; do not mix this cleanup into document-engine behavior changes.

## 14. Implementation progress (working branch only)

The following Phase 2 foundations have now been committed to the working branch:

- `document_storage.py`: private content-addressed PDF storage, bounded chunk reads, SHA-256 verification, PDF signature/structure checks, page-count and byte limits, atomic no-overwrite publication, and separate immutable derived page-text artifacts.
- `POST /api/batches/{batch_id}/documents`: authenticated upload. Batch/company/bank ownership is checked before file storage and revalidated transactionally during registration. A physical-page inventory row is created for every PDF page.
- `extrato_engine/pdf_source.py`: OCR is selected independently for each page lacking usable digital text. OCR failures remain explicit page outcomes. OCR raster dimensions are bounded.
- `PageExtraction` and parser provenance fields: parser results now expose per-page source mode, processing status, warnings, extracted text, profile identity, and whether generic fallback was used. The default parser behavior for unreadable PDFs remains backward-compatible; the document engine opts into explicit unreadable results.
- Schema migration v2: adds run-linked extraction issues and `ei_extraction_page_results`, preserving per-page outcomes across retries instead of overwriting historical results.
- `completeness.py`: independent conservative gate. Reconciliation requires complete physical-page coverage, no unresolved material issues, and full balance-chain or daily-checkpoint coverage. OCR, generic fallback, unresolved candidates, or insufficient balance evidence require review; failed pages or failed checks produce incomplete status.
- `document_engine.py`: verifies original bytes before parsing; stores derived page text; persists transactions, checkpoints, page results, issues, metrics, and audit events; creates a new immutable run on retry; and retains prior run evidence.
- Authenticated APIs: extraction-run creation, document metadata, page outcomes, and paginated transaction candidates.
- Root application wiring: the Phase 1 API now explicitly resolves its existing authentication modules and static assets from `Escritura_Inteligente/`; root requirements include the application and parser dependencies.
- A GitHub Actions test workflow was added for root workflow tests and legacy application regression tests.
- `backup_phase2.py`: offline, manifest-verified SQLite and document-storage backup, including original PDFs and derived page text.
- `storage_audit.py`: read-only report of missing references, orphaned files, temporary artifacts, and unsafe paths; it never deletes files.

### Tests added (execution still pending)

New automated tests cover:
- immutable PDF storage, hash verification, invalid files, size/page limits, safe paths, and derived text;
- per-page OCR routing and OCR failure visibility;
- stored-document registration and physical-page inventory;
- additive migration from v1 to v2 and run-specific page-result retention;
- completeness outcomes and balance-coverage requirements;
- extraction persistence, retry history, and failure handling;
- authenticated PDF upload and extraction API smoke flows.

**Verification:** GitHub Actions run #38 completed successfully on commit `101f3a09bd44fca8cb242bb17e8133fb9074f7de`. The root Phase 1/2 suite passed **41 tests**, and the legacy application regression suite passed **12 tests** (53 total). Both suites emitted one non-blocking Starlette/httpx TestClient deprecation warning. The first CI run exposed a document-ID scoping defect in the extraction persistence method; it was corrected, and the subsequent full run passed. No test failure is being hidden.

### Remaining Phase 2 work

1. Run the full root and legacy regression suites in GitHub Actions or a clean local checkout and fix all failures.
2. Add authorization tests for document, page, transaction, and extraction-run endpoints across users/companies.
3. Add optional OCR installation guidance (done) and verify Tesseract plus Portuguese language data in the intended runtime.
4. Review parser fallback/candidate detection against a sanitized representative PDF corpus. No bank profile is certified yet.
5. Add issue-list/review endpoints and explicit retry/error behavior where needed (issue/run/page/transaction read endpoints and concurrent-run rejection are implemented; manual issue resolution remains out of scope).
6. Perform a restore rehearsal and verify concurrency under load (backup and non-destructive storage audit tooling are implemented).
7. Perform final code/security review and Phase 2 acceptance gate.

No AI provider calls, automatic layout creation, accounting classification, or Domínio export have been introduced.

## 15. Verified CI result

Latest full verification:
- Workflow: `Python tests`
- Run: `49535859269` (run number 70)
- Branch: `phase-2/document-engine-from-phase-1`
- Tested commit: `db19c0afc65b3ecfa6af2b7a1a6bd1e467e9597c`
- Root Phase 1/2 tests: **48 passed**
- Legacy application regression tests: **12 passed**
- Total: **60 passed**
- Overall conclusion: **success**

The only warnings were Starlette's deprecation notice about using `httpx` with `starlette.testclient`; neither test suite failed. Keep this warning visible for dependency maintenance.

The successful run includes historical-run review APIs, parser fallback deduplication, conservative statement-period balance coverage, concurrent-run protection, offline backup, and non-destructive storage auditing. Any subsequent code commit must trigger and pass the workflow again before it is treated as verified.

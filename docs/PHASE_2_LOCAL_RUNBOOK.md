# Phase 2 local development runbook

This runbook starts the unified Phase 1/2 API from the repository root. It is for local development and controlled internal testing only.

## 1. Python environment

Use Python 3.12 and install the repository dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

For scanned-PDF OCR, also install the optional Python packages and the native Tesseract executable with Portuguese language data:

```powershell
python -m pip install -r requirements-ocr.txt
```

See [OCR runtime setup](OCR_RUNTIME_SETUP.md). OCR is not available merely because the Python package is installed; the Tesseract executable and `por` trained data must also be present.

## 2. Keep application data outside the source tree

Use a private local data directory. Example PowerShell session:

```powershell
$env:ESCRITURA_DATA = "$env:LOCALAPPDATA\EscrituraInteligente\data"
$env:ESCRITURA_DOCUMENTS = "$env:LOCALAPPDATA\EscrituraInteligente\documents"
$env:ESCRITURA_USER = "contador"
```

Do not place original PDFs, extracted page text, the SQLite database, or credentials in a public/static directory or source-control folder.

If `ESCRITURA_PASSWORD` is not set, the app generates a local initial password file in the data directory. Protect that directory and change the password through the application's supported user-management flow.

Optional configuration:
- `ESCRITURA_HOST`: defaults to `127.0.0.1`. Do not expose the development server to a network without an explicit security review.
- `ESCRITURA_PORT`: defaults to `8765`.
- `ESCRITURA_PDF_MAX_BYTES`: defaults to 25 MiB.
- `ESCRITURA_PDF_MAX_PAGES`: defaults to 500.
- `TESSERACT_CMD`: optional full path to the Tesseract executable.
- `ESCRITURA_OCR_LANG`: defaults to `por`.

## 3. Start the unified API

From the repository root:

```powershell
python run_phase2.py
```

The API listens on `http://127.0.0.1:8765` by default. The existing static UI is still the legacy interface; the new document workflow is exposed through authenticated API routes and is not yet a completed redesigned user experience.

## 4. Current API workflow

1. Authenticate using the existing session flow.
2. Create a processing batch with the existing `POST /api/batches` route.
3. Upload a PDF to `POST /api/batches/{batch_id}/documents`.
4. Start a deterministic extraction with `POST /api/documents/{document_id}/extraction-runs`.
5. Inspect document metadata, per-page outcomes, extraction runs, issues, and transaction candidates through the corresponding `GET /api/documents/{document_id}...` routes.
6. A retry creates a new extraction run; it does not overwrite earlier run evidence or the original PDF.

The extraction status is conservative:
- `reconciled`: physical pages are accounted for, no unresolved material issue remains, and complete balance-check coverage passed.
- `review_required`: extraction is usable but OCR, generic fallback, unresolved candidates, or insufficient balance evidence prevents a reconciliation claim.
- `incomplete`: unreadable/missing pages, blocking extraction issues, or failed financial checks remain.

## 5. Backup and test-data rules

The SQLite database and the complete document storage root must be backed up as one recoverable set. If `ESCRITURA_DOCUMENTS` is separate from `ESCRITURA_DATA`, back up both locations together. The storage root contains original PDFs and derived page text.

Do not use live customer statements in committed test fixtures. Do not enable automatic processing for a bank/layout until a sanitized representative PDF corpus with expected transaction ground truth has passed regression testing. No bank profile is certified by the synthetic Phase 2 tests alone.

This runbook does not authorize production deployment. Backup/restore rehearsal, Tesseract runtime validation, real-layout corpus validation, and a final security review remain required.

## 6. Offline backup and restore

Stop the application before backing up so the SQLite database and document filesystem are captured as one consistent set. Then run from the repository root:

```powershell
$env:ESCRITURA_BACKUP_DIR = "$env:USERPROFILE\EscrituraInteligenteBackups"
python backup_phase2.py
```

The script creates a timestamped backup containing:
- a consistent SQLite backup made with SQLite's backup API;
- the complete document storage tree, including originals and derived page text;
- a manifest with file sizes and SHA-256 hashes.

The script verifies the backup immediately after creating it. Keep backups outside the source repository and protect them as sensitive financial data.

For a restore, stop the application, run `verify_backup(<backup-folder>)` from Python, preserve the current database and storage directory as a separate safety copy, then restore `base.sqlite3` to `ESCRITURA_DATA` and the backup's `documents` directory to `ESCRITURA_DOCUMENTS`. Restore both from the same timestamped backup; never mix a database from one backup with document files from another. Restart the application only after both locations have been restored. A restore rehearsal on a disposable copy is still required before production use.

## 7. Non-destructive storage audit

With the application stopped or in a quiet maintenance window, run:

```powershell
python storage_audit.py
```

The report lists:
- database references whose files are missing;
- stored files not referenced by any document/page result;
- temporary upload artifacts left under `.tmp`;
- unsafe references or symlinks escaping the storage root.

This command is read-only. It never deletes orphaned or temporary files. Review the report and preserve evidence before any manual cleanup.

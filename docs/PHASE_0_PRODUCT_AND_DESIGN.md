# Escritura Inteligente — Phase 0: Specification & Design

**Document status:** Phase 0 design baseline (proposed, pending owner sign-off on verification items)  
**Product baseline:** Product and Technical Specification v1.0, 2026-12-14  
**Scope:** Design only. No application code, database migration, API implementation, UI implementation, or parser changes are included in this phase.

## 0. Executive decisions carried forward

| Topic | Decision |
|---|---|
| Product | Brazilian accounting workflow automation, initially for internal use |
| ERP target | Domínio Sistemas only until its workflow is validated |
| AI providers | OpenAI and Google Gemini behind one provider-independent gateway |
| Unknown/problematic PDFs | Manual AI recovery only; no automatic external submission |
| AI-generated layouts | Draft first; never auto-published |
| Review | Grouped by safe, consistent recommendation; individual inspection remains available |
| UI | Complete redesign, PT-BR, QuickBooks Online as UX inspiration, original Escritura identity |
| Architecture | Modular monolith, Python + FastAPI; SQLite first, PostgreSQL-ready design |
| Priority | Complete internal end-to-end workflow before commercial SaaS expansion |

Non-negotiable invariants:

1. Preserve original uploaded documents byte-for-byte; derived artifacts are separate.
2. Never silently discard a page, transaction candidate, or parsing failure.
3. Keep deterministic extraction, OCR extraction, AI proposals, user corrections, and approved accounting decisions distinguishable.
4. Company-specific accounting knowledge is isolated by company (and bank account where applicable).
5. Only explicit approval can create or modify reusable accounting memory.
6. Every material operation has actor, timestamp, source, and before/after traceability.
7. No AI call without an explicit user action and confirmation of the payload/provider.
8. No AI-created layout becomes active without review and regression validation.
9. No unresolved or unapproved accounting entry can be exported.
10. Export validation is independent of the code that serializes the export.
11. Reduced account code and classification code remain separate identifiers.
12. Do not introduce microservices, general ledger replacement, or other ERP targets in this scope.

---

## 1. Workspace and source-code inspection baseline

### 1.1 Local Escritura Inteligente application inspected

Inspected the available workspace copy at `/mnt/data/escritura_review/` and the uploaded archive `/mnt/data/Escritura_Inteligente.zip`. The archive contains the same principal application files and tests. Key files inspected:

- `README.md`
- `app.py`
- `engine.py`
- `auth_store.py`
- `rule_text.py`
- `static/index.html`
- `static/app.js`
- `static/style.css`
- `tests/test_flow.py`
- `requirements.txt`

Observed baseline:

- Current product is a local FastAPI application with vanilla HTML/CSS/JavaScript, not Next.js or React.
- Current application is centered on importing and classifying `.xlsx` workbooks. It is not yet a PDF ingestion product.
- SQLite is used directly in `app.py`; tables currently include companies, banks, rules, jobs, audit, users, sessions, login limits, and user audit.
- Existing rule matching supports literal/keyword rules and fuzzy similarity (RapidFuzz), sign matching, conflict handling, explicit approval, and an explicit approve-and-learn distinction in the current workflow.
- Current company ownership is user-scoped; the README explicitly says companies are not shared between users in this version.
- Existing Excel handling deliberately protects formulas and workbook structure and validates that non-target workbook components remain unchanged.
- Existing upload/job lifecycle and API are XLSX-specific and should not be treated as the final PDF workflow contract.
- Current tests cover end-to-end XLSX flow, resuming/deleting jobs, formula protection, authentication/authorization, rule conflicts, rule text exchange, and legacy database migration.

Current application dependencies include FastAPI, Uvicorn, python-multipart, lxml, RapidFuzz, and zeroconf. No PDF/OCR or AI-provider dependency is currently present in the inspected `requirements.txt`.

### 1.2 ext-parser repository inspected

Inspected public repository `sjsvip25-oss/ext-parser`, branch `main`, including its README and principal `extrato_engine` modules. Relevant inspected modules include:

- `extrato_engine/parser.py`
- `pdf_source.py`
- `strategies.py`
- `profile_strategy.py`
- `profiles.py`
- `layout.py`
- `metadata.py`
- `models.py`
- `normalize.py`
- `physical.py`
- `table_strategy.py`
- `text_strategy.py`
- `bb_compact.py`

Observed baseline and design implications:

- The parser already has bank-specific strategies, profile/metadata handling, physical/layout-oriented parsing components, generic parsing, transaction/checkpoint models, and validation concepts. Preserve and evaluate these rather than replacing the parser wholesale.
- `pdf_source.py` currently decides whether to OCR based on whether *any* page has text (`not any(...)`). Therefore a mixed PDF with some text pages and some scanned pages can leave scanned pages without OCR. Phase 2 must change this to page-level assessment.
- `parser.py` currently invokes the generic fallback when a selected profile yields zero transactions. It does not establish completeness merely because some transactions were returned. Partial extraction needs explicit candidate accounting and reconciliation.
- Parser confidence currently aggregates transaction confidence labels; this must not be interpreted as a calibrated probability of document completeness.
- Existing strategy code records source page and raw text for transactions, and some strategies emit balance checkpoints and discarded blocks. These are useful foundations for source evidence and completeness checks.
- Existing strategy/profile code is substantial. Phase 1 must integrate it as an existing subsystem and preserve its regression corpus; Phase 2 owns parser improvements.

Repository reference: `https://github.com/sjsvip25-oss/ext-parser` (branch `main`, inspected for Phase 0). The repository is separate from the local Escritura application at present.

### 1.3 Domínio PDC sample inspected

Inspected the supplied `/mnt/data/PDC.txt` sample: 271 tab-separated records, 21 fields per line; the first field has record types `1` and `2`. In sample account records (type `2`), the observed fields are:

- Field 14: reduced account code (example: `358`)
- Field 15: classification code (example: `32204001`)
- Field 16: account description (example: `SEGUROS` in the earlier matching example; `CAIXA GERAL` in the current PDC sample)
- Field 17: account nature/type marker (`A` or `S` in observed records)

This is a sample-derived mapping, not yet a formally certified Domínio PDC specification. The importer must retain raw source rows and must validate this mapping against additional PDC files and a reliable Domínio reference before treating every record variant as fully understood. Do not collapse field 14 and field 15 into one account identifier.

### 1.4 Domínio export workbook and sample

Previously inspected workbook `Lancamentos_Contabeis_Partidas_Simples.Multiplas3.1.xls`, its `Gerar()` VBA macro, and `lanctos.txt`. The workbook describes a ten-field A–J export layout. The sample `lanctos.txt` demonstrates simple entries, not the full multi-entry batch behavior. The VBA macro serializes spreadsheet columns A–J to semicolon-delimited lines and does not perform accounting classification.

Exact encoding, literal batch marker value, multi-entry grouping semantics, and import acceptance still require original Windows-generated examples and controlled Domínio import tests.

---

## 2. Product boundaries and workflow

### 2.1 In-scope workflow

1. User selects a company and registered bank account (or creates/selects them in the permitted setup flow).
2. User uploads one or more PDF statements. Existing XLSX workflow remains available during transition.
3. System stores immutable originals and creates a processing batch.
4. Each PDF is inspected page by page, identified, parsed, and validated.
5. Document receives `Reconciled`, `Review required`, or `Incomplete` status.
6. If extraction is uncertain, user may review/correct it or explicitly invoke AI recovery after seeing the provider and payload preview.
7. Normalized transactions are presented for extraction review where required.
8. Transactions are classified using company chart, bank-account context, approved rules, historical matches, and optionally AI suggestions.
9. Similar transactions are grouped for review only when grouping safety criteria are met.
10. Accountant approves individually or in safe groups; may choose `Aprovar uma vez` or `Aprovar e aprender`.
11. Approved transactions become one or more balanced accounting entries.
12. Export preflight validates the complete selection and creates a Domínio TXT plus an audit/export record.

### 2.2 Explicitly out of scope for this phase/product baseline

- Replacing Domínio or acting as a full accounting ERP/general ledger.
- Automatic posting to Domínio without accountant-controlled export/import.
- Automatic AI submission of documents.
- Automatically executing AI-generated Python code or parser plugins.
- Automatic publication of generated layout profiles.
- Cross-company sharing of accounting classifications.
- Multi-ERP support before Domínio is validated.
- Microservices, distributed event buses, or cloud-first infrastructure during the internal pilot.
- Commercial billing/subscription flows before internal workflow validation.

---

## 3. Conceptual data model

This section defines logical entities and ownership boundaries, not a physical SQL schema. Phase 1 will translate it into SQLite tables and migration strategy. IDs should be opaque stable identifiers; money should use exact decimal representation (never binary floating point); timestamps should be stored consistently (UTC internally, localized for PT-BR display).

### 3.1 Organization and accounting context

**User**
- `id`, `username`, `password_hash`, `role`, `active`, timestamps.
- Internal pilot can retain existing individual ownership behavior.
- Commercial organization membership is deferred to Phase 8; do not prematurely add multi-tenant collaboration now.

**Company**
- `id`, legal/trade name, CNPJ, internal reference, active/archive status, owner (internal pilot), timestamps.

**BankAccount** (registered accounting bank account, not a bank statement PDF)
- `id`, `company_id`, bank/institution identifier, account label, masked account reference if needed, reduced accounting account code, active status.
- The bank ledger account is company-specific and must be validated against the active chart version.

**ChartOfAccountsVersion**
- `id`, `company_id`, source filename/hash, import date, status, parser/importer version, source encoding, record counts, validation report.
- Immutable after activation; a replacement creates a new version. Jobs retain the version used.

**Account**
- `id`, `chart_version_id`, `reduced_code`, `classification_code`, `description`, `nature_marker`, `parent_reference` if reliably derivable, `raw_source_record`, `active/usable` status.
- Reduced code and classification code are distinct columns and distinct concepts. Neither may be inferred from the other.
- Account hierarchy is only materialized when parent relationships can be demonstrated from the PDC structure; do not guess based only on string prefixes.

### 3.2 Document and extraction context

**ProcessingBatch**
- `id`, `company_id`, `bank_account_id`, created_by, status, file_count, aggregate counts, created/updated timestamps.
- Groups one or more uploaded statements for operational convenience; it does not imply that balances or accounting entries can be netted across documents.

**StatementDocument**
- `id`, `batch_id`, `company_id`, `bank_account_id`, original_filename, content_hash, immutable storage reference, media type, byte size, page_count, identified institution, identified layout/version, statement period if demonstrable, extraction status, created_by, timestamps.
- Original binary is immutable. Corrections and AI results are separate derived records.

**DocumentPage**
- `id`, `document_id`, page_number, source mode (`digital_text`, `ocr`, `mixed`, `unreadable`), page dimensions, processing status, extracted text reference/hash, warnings, candidate counts.
- Every physical page must have an explicit terminal processing outcome; a page cannot silently disappear.

**LayoutProfileVersion**
- `id`, institution, layout name/fingerprint, version, scope (`private` or `shared`), status (`draft`, `testing`, `approved_private`, `approved_shared`, `deprecated`), declarative configuration or trusted strategy reference, author/source, created/approved metadata, regression corpus reference.
- AI-originated profiles always start `draft`.
- Shared profiles contain layout logic only, never customer transactions, CPF/CNPJ, account numbers, balances, or other company data.

**ExtractionRun**
- `id`, document_id, method (`specialized`, `generic`, `ocr`, `ai_recovery`, `manual_correction`), parser/profile version, run status, start/end, warnings, metrics, supersedes/reference relationship.
- Multiple runs may coexist; do not overwrite earlier results.

**ExtractedTransaction**
- `id`, document_id, extraction_run_id, stable source ordering, transaction date, original description, normalized description, signed amount, direction, running balance (nullable), counterparty/reference (nullable), source page, source evidence/raw text, coordinates (nullable), extraction origin, field uncertainty/confidence metadata, duplicate/candidate flags.
- Signed amount is authoritative for movement direction; retain original raw amount/sign representation as evidence when useful.
- A normalized transaction is not yet an accounting approval.

**BalanceCheckpoint**
- `id`, document_id, extraction_run_id, date, balance amount, checkpoint type (`opening`, `daily`, `closing`, `other`), source page/evidence.
- Checkpoints are evidence for reconciliation, not transactions.

**ExtractionIssue**
- `id`, document_id, page, category, severity, raw evidence, resolution status, resolved_by, resolution details.
- Covers unreadable pages, unrecognized transaction-like blocks, uncertain amounts/signs, duplicates, failed checks, and unresolved candidates.

### 3.3 Classification and accounting

**ClassificationRule**
- `id`, company_id, bank_account_id (nullable only for explicitly bank-independent rules), chart_version compatibility, rule type, normalized criterion, direction, debit reduced code, credit reduced code, status, origin, created_by, approved_by, created_at, updated_at.
- Scope is always company-specific. A rule from one company cannot classify another company's transactions.

**ClassificationSuggestion**
- `id`, transaction_id, suggested debit/credit reduced codes, method/rule reference, rationale, match score/category, conflict references, status, generated_at.
- Preserve multiple competing suggestions where conflict analysis requires it; do not silently select among contradictory rules.

**AccountingDecision**
- `id`, transaction_id, decision status, approved debit/credit/split structure, chart_version_id, decision mode (`approve_once`, `approve_and_learn`, `manual`), actor, timestamp, rationale, supersedes reference.
- An approval is immutable history. Corrections create a superseding decision/audit record rather than erasing history.

**AccountingEntry / AccountingEntryLine**
- Entry represents the approved accounting treatment for a source transaction or an explicitly approved grouped treatment.
- Lines represent debit/credit postings with reduced account code, amount, optional cost center, branch, history code/complement.
- Entry must balance: sum debits equals sum credits exactly at the currency precision.
- Multi-debit/credit and split allocations are supported. Each source transaction remains traceable to its resulting entries/lines.

**ReviewGroup**
- `id`, company_id, bank_account_id, grouping key, member transaction IDs, common suggestion signature, status, generated_at.
- Grouping is a review convenience, not a journal aggregation. Membership is recalculated or invalidated when a member changes in a way that breaks the shared signature.

### 3.4 AI and export traceability

**AIRecoveryRequest**
- `id`, document_id, user_id, provider, model identifier, explicit confirmation timestamp, payload manifest/hash, data categories sent, status, token/cost metadata if returned, response reference, validation result, timestamps.
- Store a safe manifest/audit record; avoid retaining unnecessary copies of sensitive payloads or provider responses beyond the configured retention policy.

**ExportRecord**
- `id`, company_id, chart_version_id, document/batch references, created_by, format identifier/version, encoding, filename, content hash, row count, debit/credit totals, preflight report, export status, created_at.
- Export bytes are immutable once generated. A corrected export is a new record/version.

**AuditEvent**
- `id`, actor, company, object type/id, action, timestamp, before/after or structured detail, correlation/job ID.
- Audit events cover uploads, parser runs, manual corrections, AI consent/recovery, layout state changes, classification decisions, rule changes, exports, downloads, and deletion/retention actions.

---

## 4. State machines and transition rules

State names below are canonical internal identifiers; UI labels are PT-BR.

### 4.1 Processing batch

`created -> uploading -> queued -> processing -> completed | completed_with_issues | failed | cancelled`

Rules:
- A batch may contain documents with different individual outcomes.
- One failed document does not erase or roll back successful documents in the same batch.
- `completed` means all documents reached a terminal successful processing outcome; it does not imply all documents are export-ready.
- Retry creates a new processing attempt/run and preserves the prior run and audit history.

### 4.2 Statement document extraction

`received -> inspecting -> identifying_layout -> parsing -> validating -> reconciled | review_required | incomplete`

Additional controlled transitions:
- `review_required -> validating` after correction/recovery and revalidation.
- `incomplete -> inspecting` only through an explicit retry/new extraction run.
- `reconciled -> review_required` if later evidence invalidates the earlier validation.
- A document must not move to `reconciled` if any page is unprocessed, any transaction-like candidate is unresolved, or a required reconciliation check fails.

Definitions:
- `reconciled`: every page has an accounted-for outcome, no unresolved candidate/issue remains, and all applicable independent checks pass. If a statement lacks balance checkpoints, record that reconciliation is limited; do not claim balance reconciliation occurred.
- `review_required`: extraction is usable but ambiguity or unavailable validation prevents a full reconciled claim.
- `incomplete`: evidence indicates missing/failed pages, likely dropped transactions, unresolvable financial inconsistency, or material extraction failure.

### 4.3 Page processing

`pending -> text_extracted | ocr_required -> ocr_processed | unreadable -> reviewed`

Each page has exactly one final source mode and outcome. OCR is decided per page, not per document. If OCR is unavailable/fails, page is `unreadable` and document cannot be silently marked reconciled.

### 4.4 AI recovery

`not_requested -> payload_previewed -> user_confirmed -> submitted -> response_received -> validated -> accepted_for_review | rejected | failed`

Rules:
- `payload_previewed` is not consent. Submission requires an explicit user confirmation action.
- No automatic transition from parser failure to `submitted`.
- Provider selection is explicit (OpenAI or Gemini) and recorded.
- AI output remains a proposal; it cannot directly approve a transaction or classification.
- AI-derived extraction must be visibly labeled and compared to source evidence.

### 4.5 Layout profile

`draft -> testing -> approved_private -> approved_shared -> deprecated`

Allowed alternate transitions:
- `draft -> rejected`
- `testing -> draft` (changes require retest)
- `testing -> rejected`
- `approved_private -> deprecated`
- `approved_shared -> deprecated`

Rules:
- AI-created profiles start `draft`.
- Promotion to `approved_private` requires reviewer approval and regression test success against representative documents.
- Promotion to `approved_shared` requires privacy review, broader validation, and explicit maintainer approval.
- No generated code is executed automatically. Prefer declarative profile data interpreted by trusted parser code.

### 4.6 Classification suggestion and approval

Suggestion lifecycle:

`generated -> suggested | needs_review | conflict | no_match | rejected`

Approval lifecycle:

`unreviewed -> approved_once | approved_and_learned | manually_classified`

Correction lifecycle:

`approved_* -> superseded` (new decision records the correction; original remains auditable)

Rules:
- A suggestion is never an approval.
- Conflict/no-match cannot be bulk-approved.
- `approve_once` records only the current decision.
- `approve_and_learn` creates/updates an explicitly approved company-specific rule after validation for scope, account existence, direction, and conflicts.
- Historical memory may be used only within its company scope (and applicable bank-account scope).

### 4.7 Export

`not_ready -> preflight -> blocked | ready -> generated -> downloaded`

Rules:
- Any unresolved extraction issue, unapproved accounting decision, invalid account, unbalanced entry, or invalid batch structure blocks export.
- Re-running export creates a new immutable ExportRecord; it does not mutate a previously downloaded file.
- Export download is audited.

---

## 5. Classification precedence and safe grouped review

The approved classification hierarchy is:

1. Exact approved historical classification.
2. Explicit company-specific literal/keyword rule.
3. Historical transaction similarity within the company.
4. Similar company-specific transactions, considering bank-account context.
5. AI accounting suggestion constrained to the active chart of accounts.
6. Manual accountant classification.

Conflict handling:
- Conflicting exact/manual rules must produce `conflict`, not a guessed winner.
- Fuzzy scores indicate textual similarity, not accounting probability.
- Numeric identifiers in descriptions should be treated cautiously; matching must not ignore material identifier differences without a validated rule.
- AI cannot create account codes or choose accounts outside the active chart version.

Grouped review:
- Default UI is grouped, but each transaction remains independently addressable.
- A group requires same company, chart version, bank-account context (unless explicitly bank-independent), direction, debit/credit or split signature, and compatible rule/method provenance.
- Description similarity alone is insufficient for bulk approval.
- Conflicts, unresolved extraction, different account suggestions, different chart versions, or member-level edits split/invalidate a group.
- Bulk approval is atomic: if any selected member fails preflight, the UI must explain the blocked members and not partially approve without an explicit partial-approval action.
- Group approval writes one decision per transaction (or per source transaction allocation), not one blended transaction.

---

## 6. Proposed API contracts (design-level, not implemented)

API prefix: `/api/v1`. JSON responses use stable identifiers and canonical enum values. File uploads/downloads use multipart/binary endpoints. All endpoints require authenticated authorization and company scoping. Every mutating endpoint must be idempotent where practical or accept an idempotency key. Errors use a consistent envelope with `code`, `message`, `details`, and `correlation_id`.

### 6.1 Companies, bank accounts, and charts

| Method and path | Purpose | Request contract (principal fields) | Response contract (principal fields) |
|---|---|---|---|
| `GET /companies` | List companies accessible to user | none | `items[]` with company identity/status |
| `POST /companies` | Create company | legal/trade name, CNPJ, internal reference | created company |
| `GET /companies/{company_id}/bank-accounts` | List registered bank accounts | none | `items[]` with bank identity, label, reduced ledger account code |
| `POST /companies/{company_id}/bank-accounts` | Register bank account | institution, label, account reference (optional), `ledger_reduced_code` | created bank account |
| `POST /companies/{company_id}/charts/import-preview` | Preview PDC TXT without activating it | multipart file | detected encoding, record counts, recognized/unknown records, account preview, warnings |
| `POST /companies/{company_id}/charts` | Confirm and create chart version | upload reference/preview token, confirmation | chart version ID, counts, validation summary |
| `GET /companies/{company_id}/charts` | List chart versions | none | versions and active version |
| `GET /charts/{chart_version_id}/accounts` | Search/list accounts | query, reduced/classification code, nature, pagination | account items preserving both codes |

### 6.2 Upload and extraction

| Method and path | Purpose | Request contract | Response contract |
|---|---|---|---|
| `POST /processing-batches` | Create batch and upload multiple statements | company, bank account, `files[]` | batch ID, document IDs, upload status |
| `GET /processing-batches/{batch_id}` | Batch status | none | batch state, counts, document summaries |
| `GET /documents/{document_id}` | Document detail | none | metadata, extraction status, page and issue counts |
| `GET /documents/{document_id}/pages` | Page outcomes/evidence | pagination | per-page mode, status, warnings, source references |
| `GET /documents/{document_id}/transactions` | Extracted transaction candidates | filters/pagination | transaction fields, origin, evidence, validation flags |
| `POST /documents/{document_id}/extraction-runs` | Explicitly retry deterministic extraction | optional approved profile/version | extraction run ID and queued state |
| `POST /documents/{document_id}/issues/{issue_id}/resolve` | Resolve extraction issue | resolution type, corrected fields/evidence | updated issue and revalidation state |

### 6.3 Manual AI recovery

| Method and path | Purpose | Request contract | Response contract |
|---|---|---|---|
| `POST /documents/{document_id}/ai-recovery/preview` | Prepare a non-submitted payload preview | provider (`openai` or `gemini`), selected pages/ranges, data scope | payload manifest, preview summary, sensitive-data warning, estimated cost if available; no provider call |
| `POST /documents/{document_id}/ai-recovery/confirm` | Submit after explicit confirmation | preview ID, provider, explicit confirmation, consent/version token | recovery request ID, submitted state |
| `GET /ai-recovery/{request_id}` | Inspect request/result | none | provider/model, status, usage metadata, proposal reference, validation summary |
| `POST /ai-recovery/{request_id}/accept-for-review` | Accept AI proposal as extraction candidate set | selected proposal/transaction IDs | candidate extraction run; still requires validation/review |
| `POST /ai-recovery/{request_id}/reject` | Reject AI result | reason | rejected state and audit event |

The preview endpoint must not contact OpenAI/Gemini. Only the confirmation endpoint can submit. The server holds credentials; the browser never receives API keys.

### 6.4 Layout profiles

| Method and path | Purpose | Request contract | Response contract |
|---|---|---|---|
| `GET /layout-profiles` | List available profiles | institution/status/scope filters | profile metadata and version/status |
| `POST /layout-profiles/drafts` | Create a draft profile from reviewed evidence | source document/run, declarative proposal | draft profile ID and validation warnings |
| `POST /layout-profiles/{id}/test-runs` | Run profile against regression documents | document/test corpus IDs | test run, expected/actual counts, discrepancies |
| `POST /layout-profiles/{id}/transitions` | Request controlled status transition | target status, review note | new status or blocking validation details |

### 6.5 Classification, grouped review, and decisions

| Method and path | Purpose | Request contract | Response contract |
|---|---|---|---|
| `POST /documents/{document_id}/classifications/suggest` | Generate deterministic/historical suggestions | chart version, selected transaction IDs (optional) | suggestions, provenance, conflicts, group candidates |
| `GET /companies/{company_id}/classification-rules` | List company rules | bank-account/status filters | rules with origin, scope, status |
| `POST /companies/{company_id}/classification-rules` | Create manual rule | criterion, direction, debit/credit reduced codes, bank scope | validated rule |
| `GET /review-groups` | List grouped review work | company/document/status filters | group summary and member count |
| `GET /review-groups/{group_id}` | Expand group | none | member transactions and per-member evidence |
| `POST /transactions/{transaction_id}/decisions` | Approve/classify one transaction | `approve_once` or `approve_and_learn`, accounting allocations, chart version | decision ID, resulting entries, learned-rule ID if created |
| `POST /review-groups/{group_id}/decisions` | Safe bulk approval | decision mode, explicit member IDs, expected group signature/version | per-member decision results; atomic by default |
| `POST /transactions/{transaction_id}/corrections` | Correct an existing decision | replacement allocations and reason | superseding decision ID and audit record |

### 6.6 Export and audit

| Method and path | Purpose | Request contract | Response contract |
|---|---|---|---|
| `POST /exports/preflight` | Validate selected approved entries | company, document/batch IDs, format version | pass/block result, errors/warnings, totals, row count estimate |
| `POST /exports` | Generate Domínio TXT | preflight token, selected approved entries, format version | export ID, filename, hash, encoding, totals, row count |
| `GET /exports` | Export history | company/date/status filters | export records |
| `GET /exports/{export_id}/download` | Download immutable export | none | binary TXT with correct content disposition |
| `GET /audit-events` | Query audit | company/object/date filters | paginated audit events |

### 6.7 API-wide behavior

- Authorization is enforced server-side for every company/document/transaction/export identifier; opaque IDs do not replace authorization checks.
- Validation errors must identify the field or transaction that failed without exposing secrets.
- Large document processing is asynchronous; upload acceptance is not extraction completion.
- API contract versioning is explicit. Existing `/api/...` XLSX endpoints remain supported during transition and are not silently repurposed.
- API responses must distinguish `source_origin` (`deterministic`, `ocr`, `ai`, `manual`) and `decision_status` (`unreviewed`, `approved`, etc.).

---

## 7. UI and screen specifications (PT-BR)

### 7.1 Global shell

- Original Escritura Inteligente identity; QuickBooks Online is a workflow/usability reference only.
- Desktop-first for high-volume accounting work, responsive for smaller screens.
- Persistent company selector and (where relevant) bank-account selector.
- Consistent page title, breadcrumbs, status chips, filter/search row, table density, empty/error/loading states.
- All operational copy, statuses, validation errors, and buttons in Brazilian Portuguese.
- Never use color alone to convey status; pair color with text/icon.

### 7.2 Ten navigation sections

1. **Visão geral** — workload, exceptions, pending approvals, exports and recent activity.
2. **Extratos** — upload PDFs/XLSX, search/filter documents, inspect source metadata and status.
3. **Fila de processamento** — batch/job progress, page coverage, retries, failures and issue counts.
4. **Revisar lançamentos** — grouped review, expand to individual transactions, approve once/learn, resolve conflicts.
5. **Plano de contas** — PDC imports, version history, search by reduced code/classification code/description, nature marker.
6. **Regras contábeis** — company/bank-scoped rules, origin, active/inactive state, conflicts, approve-and-learn history.
7. **Layouts bancários** — bank/layout fingerprint, version, status, test corpus, test results and promotion controls.
8. **Histórico de exportações** — immutable export files, totals, format version, validation result, download history.
9. **Auditoria** — actor, event, timestamp, object, before/after, AI-consent and export events.
10. **Usuários e configurações** — internal user administration, preferences, provider configuration references, retention/security settings available in pilot.

### 7.3 Required screen details

**Visão geral**
- Cards: extratos recebidos, em processamento, com pendências, lançamentos aguardando aprovação, exportações prontas.
- Work queue prioritized by blocking issues, not by AI confidence alone.
- Recent activity and failures with direct navigation.

**Importar extratos**
- Drag-and-drop and multi-file selection.
- Company and bank-account context shown before submission.
- Original filename, size, PDF page count when known, duplicate warning by content hash.
- Explicit statement that upload stores the original and does not submit it to AI.

**Fila de processamento**
- Batch row with each document's independent status.
- Per-page coverage and OCR indicator.
- Clear labels: `Conciliado`, `Revisão necessária`, `Incompleto`.
- Retry controls create a new attempt and preserve prior run details.

**Revisão de extração (side-by-side)**
- Original PDF/page viewer on one side; transaction candidates/table on the other.
- Page navigation and highlight/source evidence where available.
- Origin badges: `Extração automática`, `OCR`, `Sugestão da IA`, `Corrigido manualmente`.
- Unrecognized blocks and page-level issues remain visible.
- Manual AI action `Tentar interpretar com IA` opens provider and payload preview; final confirm is separate.

**Revisar lançamentos (grouped)**
- Tabs/filters for `Todos`, `Sugestões`, `Revisão necessária`, `Conflitos`, `Sem classificação`, `Aprovados`.
- Group summary shows transaction count, aggregate amount, direction, proposed debit/credit accounts, rule provenance and blockers.
- Expand group to see each date, description, amount, evidence, suggestion, and decision.
- Bulk approval requires explicit selection and a preflight confirmation; conflicts and blocked items cannot be silently included.
- Separate actions `Aprovar uma vez` and `Aprovar e aprender`.

**Plano de contas**
- Import preview before activation.
- Search and display both reduced code and classification code in separate columns.
- Display description, nature marker, chart version and usability status.
- No assumption that `A`/`S` or any field meaning applies to all variants until PDC format verification is complete.

**Layouts bancários**
- Status lifecycle and profile scope visible.
- Draft/test results and regression document counts.
- Explicit approve/promote action with required evidence; no automatic publication.

**Histórico de exportações**
- Filename, creation time/user, company/chart version, statement references, row count, totals, encoding and validation result.
- Download original immutable export; corrections produce a new export record.

### 7.4 Accessibility and interaction rules

- Keyboard-operable transaction review and group expansion.
- Sticky table headers and predictable focus after approval/correction.
- Clear confirmation for irreversible deletion and AI submission.
- No hidden accounting meaning behind unexplained icons.
- Tables must remain usable with 150–600 transactions per statement and multi-document batches.

---

## 8. Domínio TXT export contract — known structure and unresolved semantics

### 8.1 Ten-field record layout

One serialized record contains exactly ten semicolon-delimited fields, in this order:

| Field | Spreadsheet column | Name | Design requirement |
|---:|:---:|---|---|
| 1 | A | Data | Date formatting to be verified against original accepted export; sample shows `DD/MM/YYYY` |
| 2 | B | Código da conta de débito | Reduced account code, not classification code |
| 3 | C | Código da conta de crédito | Reduced account code, not classification code |
| 4 | D | Valor | Positive magnitude in sample, decimal comma; no negative amount assumed without evidence |
| 5 | E | Código do histórico | May be empty in simple sample |
| 6 | F | Complemento do histórico | Text; encoding and line-break policy to verify |
| 7 | G | Inicia lote | Batch-start marker; literal value and full semantics not yet verified |
| 8 | H | Código matriz/filial | Optional/empty in simple sample |
| 9 | I | Centro de custo débito | Optional/empty in simple sample |
| 10 | J | Centro de custo crédito | Optional/empty in simple sample |

Serializer requirements:
- Exactly ten fields on every record, including trailing empty fields.
- Semicolon delimiter; no header row unless a verified Domínio requirement says otherwise.
- Preserve empty fields and field ordering.
- Use decimal arithmetic and locale-independent formatting logic.
- Do not silently truncate descriptions or codes.
- Encoding is a configurable, explicitly verified format parameter; do not assume UTF-8/Windows-1252 from a GitHub-rendered copy.
- Each generated export records encoding, format version, row count, hash and validation result.

### 8.2 Accounting entry serialization model

The internal accounting entry model supports multiple debit and credit lines and split allocations. The export adapter maps those lines to Domínio rows only after the exact batch convention is verified.

Do not assume that one source bank transaction always maps to exactly one export row. Do not assume that one multi-line entry maps to a particular sequence of rows or that the marker in column G is a literal `X`, `1`, or text token. The workbook description indicates that column G is populated on the first row of a multiple-entry batch, but the accepted marker and grouping behavior remain open verification items.

### 8.3 Required batch test matrix before exporter implementation

1. Single debit / single credit (one row).
2. Multiple debits / one credit.
3. One debit / multiple credits.
4. Multiple debits / multiple credits.
5. Multiple unrelated entries in one file.
6. Two separate batches in one file.
7. Empty history code and populated history code.
8. Branch and cost center on debit only, credit only, and both sides.
9. Description with Portuguese accents, punctuation, semicolons, and long text.
10. Decimal precision and date edge cases.
11. Re-import same file and verify duplicate/import behavior in Domínio.

For every test, retain: original workbook, VBA-generated TXT, expected accounting result, Python-generated candidate TXT (future Phase 6), Domínio import result, and mismatch report.

### 8.4 Export preflight blockers

- Any included transaction without an approved accounting decision.
- Any source document with unresolved extraction issues or `Incomplete` status.
- Any debit/credit reduced code absent from the selected active chart version.
- Any posting to an ineligible/synthetic account under confirmed Domínio/accounting rules.
- Any entry where debit and credit totals differ.
- Invalid date, amount, encoding, field length, branch/cost center, or batch structure.
- Duplicate source transaction inclusion or accidental double export where detected.

Warnings may be allowed only when explicitly defined and acknowledged; blockers cannot be overridden silently.

---

## 9. Validation and acceptance criteria for Phase 0 design

Phase 0 is considered designed when the following are documented and reviewed:

- Product scope and non-goals.
- Current-code baseline and preservation plan.
- Conceptual data model and ownership boundaries.
- Document, page, AI, layout, classification, approval, and export state machines.
- API contract inventory and consent boundary for AI.
- PT-BR navigation and core screen behaviors.
- Domínio ten-field layout and explicit unresolved batch/encoding semantics.
- Verification dataset and acceptance strategy for later phases.

No implementation is authorized by this document alone. Phase 1 begins only after the user explicitly advances the roadmap.

---

## 10. Open questions and verification register

| ID | Question / evidence needed | Why it matters | Owner / gate |
|---|---|---|---|
| V-01 | Obtain representative PDFs for each currently supported ext-parser bank/layout, including known failures | Parser regression baseline and layout fingerprint validation | Phase 2 |
| V-02 | Obtain PDFs with mixed digital/scanned pages | Validate per-page OCR design | Phase 2 |
| V-03 | Obtain expected transaction lists or manually verified ground truth for a representative sample | Measure precision, recall, sign/date/amount accuracy | Phase 2 / 7 |
| V-04 | Confirm PDC field mapping and record types across at least 2–3 different companies and chart exports | Avoid misreading account rows, reduced/classification codes, nature and hierarchy | Phase 4 |
| V-05 | Confirm parent/child account hierarchy derivation from PDC fields | Avoid fabricated account hierarchy | Phase 4 |
| V-06 | Obtain original Windows-generated `lanctos.txt` with accented text | Determine encoding and newline behavior | Phase 6 |
| V-07 | Obtain a populated workbook and accepted TXT for multiple-entry batches (column G) | Determine literal marker and exact batch grouping/serialization | Phase 6 |
| V-08 | Confirm whether field A date is always `DD/MM/YYYY` and field D decimal comma in all accepted Domínio import profiles | Final serializer format | Phase 6 |
| V-09 | Confirm maximum field lengths and allowed characters for F, account codes, branch and cost centers | Prevent silent truncation/import failure | Phase 6 |
| V-10 | Confirm which account nature markers are eligible for postings in the target Domínio configuration | Account validation | Phase 4 / 6 |
| V-11 | Decide whether AI credentials are user-managed, office-managed, or centrally provided for the internal pilot | Settings and cost ownership | Phase 3 |
| V-12 | Decide default provider selection UX (user selects each time vs remembered preference) while retaining explicit confirmation every request | Manual recovery interaction | Phase 3 |
| V-13 | Establish data retention periods for originals, OCR text, AI payload manifests/responses, and exports | Privacy and storage policy | Phase 1 / 8 |
| V-14 | Confirm whether internal pilot requires multiple users sharing one company before SaaS phase | Determines whether Phase 1 needs a limited collaboration model | Phase 1 |
| V-15 | Identify whether the existing ext-parser test corpus is complete and safe to retain (no live personal/financial data in public repo) | Regression and privacy | Phase 1 / 2 |
| V-16 | Confirm current local app ZIP and workspace copy are the intended source of truth; capture source commit/version | Avoid integrating against stale copies | Phase 1 |

### Known privacy/security observation

The earlier public `lanctos.txt` example may expose sensitive transaction descriptions/identifiers. Before using the repository as a public portfolio or shared test corpus, replace real identifying data with synthetic examples and review repository history. Public layout fixtures must be sanitized; actual bank statements remain private.

---

## 11. Phase 0 completion decision

**Phase 0 deliverable:** this design specification.  
**Implementation status:** none. No source code, database, API, parser, or UI has been changed.  
**Next permitted phase:** Phase 1 — Unified architecture, only after explicit user instruction to advance.

# Escritura Inteligente — Phase 3: AI Recovery

**Status:** Implementation in progress; acceptance gate not yet passed.
**Baseline:** Phase 2 working branch `phase-2/document-engine-from-phase-1`.
**Working branch:** `phase-3/ai-recovery-from-phase-2`.
**Scope:** Explicit, user-confirmed AI-assisted recovery of uncertain or unsupported PDF statement extraction, with provider-independent OpenAI and Gemini adapters. No automatic submission and no accounting classification/approval.

## 1. Phase 3 objective

Allow an accountant to request a second interpretation of selected pages or evidence when deterministic parsing/OCR is insufficient, without weakening the trust boundaries established in Phase 2.

The feature is a controlled recovery path:
1. User opens a document with extraction issues or an unsupported/uncertain layout.
2. User explicitly chooses **Tentar interpretar com IA**.
3. The server builds a bounded, redacted-by-default payload preview without contacting a provider.
4. The user sees the provider, model, pages/data to be sent, sensitive-data warning, and payload summary.
5. Only a separate confirmation action may submit the payload to the selected provider.
6. The provider response is treated as untrusted proposed extraction evidence.
7. Strict schema, arithmetic, provenance, and source-evidence validation runs locally.
8. A valid proposal is persisted as a new AI recovery run and shown beside the original PDF for human review.
9. AI output never silently replaces deterministic output, resolves issues automatically, approves accounting, creates rules, or publishes a layout.

## 2. Product decisions carried forward

- Providers: **OpenAI and Google Gemini**, behind one provider-independent gateway.
- Unknown/problematic bank layouts: **manual AI recovery only**. No automatic external submission and no background fallback to AI.
- Review: grouped review remains the default for later accounting classification; AI extraction proposals are reviewed at document/page/transaction level and remain individually inspectable.
- UI: complete PT-BR redesign is a product-wide direction; this phase exposes clear API/domain contracts and a focused recovery interaction, not a premature redesign of the entire application.
- Priority: complete internal end-to-end workflow, not commercial SaaS.
- No provider credential is embedded in source code or sent to the browser. Provider secrets are supplied through server environment/configuration.
- Provider choice is explicit for each recovery request. Do not silently remember a provider or submit to a second provider after a failure.
- Every request requires an explicit payload preview and a distinct confirmation action.

## 3. Non-negotiable invariants

1. Original PDF bytes and previous extraction runs remain immutable.
2. Preview never makes a provider network call.
3. Only the confirm endpoint may submit to OpenAI or Gemini.
4. No parser failure, unknown layout, OCR failure, or timeout can trigger AI submission automatically.
5. Provider, model, prompt/schema version, payload manifest/hash, selected pages, actor, explicit confirmation timestamp, and outcome are auditable.
6. Do not transmit a whole statement when selected pages and relevant evidence are sufficient.
7. Never send unrelated company records, accounting rules, chart of accounts, credentials, or other customers' data.
8. Provider output is untrusted. Validate JSON shape, page references, dates, signed amounts, currency, duplicates, and source evidence locally.
9. AI must not invent missing fields. Unknown values are null/uncertain, not guessed.
10. AI output is a proposal, never an accounting decision or reusable memory.
11. An accepted proposal creates a distinct extraction run with method `ai_recovery`; it does not overwrite or silently supersede deterministic results.
12. No AI-created parser code is executed. Any layout proposal is declarative, draft-only, and requires a separate later testing/promotion workflow.
13. Retention of payload/response material is minimized and configurable. Logs must not contain raw statement text, account numbers, CPF/CNPJ, API keys, or full provider payloads.
14. Existing XLSX workflow and deterministic PDF extraction remain operational when AI is unconfigured or unavailable.

## 4. Recovery lifecycle

Canonical states:

`previewed -> confirmed -> submitted -> response_received -> validating -> proposed | rejected | failed`

- `previewed`: local payload manifest created; no provider call.
- `confirmed`: authenticated user explicitly confirms the displayed provider and payload hash.
- `submitted`: provider request dispatched; record provider request metadata.
- `response_received`: raw response received in memory; do not expose it directly to the browser.
- `validating`: local validation in progress.
- `proposed`: validated candidate set persisted as an immutable AI recovery result, awaiting human review.
- `rejected`: provider response invalid, unsafe, unsupported, or rejected by the user.
- `failed`: provider/configuration/timeout failure; preserve a safe error code and allow an explicit new preview.

A failed request must never silently retry against another provider. Retrying requires a new preview and confirmation.

## 5. Payload contract and minimization

The preview is generated server-side from:
- selected physical pages (or a bounded page range);
- the existing page text/OCR text and page warnings;
- unresolved extraction issues/candidate evidence relevant to those pages;
- document metadata strictly necessary to interpret the statement (e.g. currency and statement period only when known).

Do not include:
- full original PDF by default;
- unrelated pages;
- other documents or batches;
- accounting chart/rules or classification history;
- user credentials, session tokens, internal storage paths, or storage keys;
- unnecessary personal identifiers or complete account numbers.

The preview response contains:
- preview ID and expiry;
- provider and model;
- selected page numbers;
- categories and byte/character counts of data to be sent;
- payload SHA-256;
- redaction summary and warnings;
- prompt/schema version;
- estimated usage only when a reliable provider estimate is available (otherwise omit it).

The UI must display a sensitive-data notice and the exact selected provider before confirmation. Confirmation binds to the preview ID/hash/provider and expires after a short configurable period. A changed payload requires a new preview.

## 6. Provider gateway

Define a narrow provider-independent contract:
- `build_request(payload, model_config)`
- `submit(request, timeout, limits)`
- `normalize_response(provider_response)`

Implement separate OpenAI and Gemini adapters. They must:
- use server-side credentials from environment/configuration;
- use HTTPS and bounded connect/read/overall timeouts;
- cap request and response sizes;
- request structured JSON output where supported;
- avoid logging request/response bodies;
- classify authentication, rate-limit, timeout, provider, and malformed-response failures;
- never expose provider secrets or raw error bodies to clients.

No credential means the provider is unavailable with a clear actionable error. Do not add a fake success mode.

## 7. AI extraction output schema

The model is asked to return only structured candidate extraction data, with:
- schema version;
- page number for every candidate;
- source quote/evidence excerpt;
- transaction date (nullable);
- original description;
- signed amount as decimal string (never float);
- currency (only if evidenced; otherwise unknown);
- running balance (nullable decimal string);
- counterparty/reference (nullable);
- explicit uncertainty flags and explanation;
- optional opening/daily/closing checkpoints with page and evidence.

The model must not return debit/credit account codes, accounting classifications, reusable rules, Python code, parser code, or executable instructions.

Validation rejects:
- invalid JSON/schema or oversized response;
- page numbers outside the confirmed selection/document;
- non-finite or malformed decimal strings;
- missing evidence for material fields;
- impossible dates or unsupported currency assumptions;
- duplicate candidates that collide with deterministic transactions without an explicit duplicate relationship;
- unsupported source claims or values not traceable to supplied page evidence.

Do not rely on model confidence as proof of correctness or completeness.

## 8. Persistence and audit

Add an additive schema migration (v3) only after checking the current schema and designing all constraints. Suggested entities:
- AI recovery request: document, actor, provider/model, lifecycle status, selected pages, prompt/schema version, payload hash/manifest, confirmation timestamp, provider response metadata, safe error code, timestamps.
- AI recovery proposal/result: request ID, immutable structured result reference/hash, validation report, candidate counts.
- AI candidates/checkpoints: either link to a dedicated AI result/run or persist through the existing normalized extraction tables under a distinct `ai_recovery` run. Never mix AI candidates into a deterministic run.

Use existing `ei_extraction_runs.method='ai_recovery'` and existing transaction/checkpoint tables where their semantics fit. Add request-specific tables for consent and provider traceability. Preserve prior run IDs and source order independently.

Audit events at minimum:
- preview created;
- explicit consent/confirmation;
- submission started;
- provider response received (metadata only);
- validation passed/failed;
- proposal accepted for review/rejected;
- request failed.

## 9. API contract

All endpoints require authenticated company/document ownership and CSRF protection consistent with the existing session application.

- `POST /api/v1/documents/{document_id}/ai-recovery/preview`
  - Input: provider (`openai` or `gemini`), selected page numbers.
  - Behavior: local-only payload construction; never calls provider.
  - Output: preview ID/hash, provider/model, pages, data categories, size summary, redaction summary, warnings, expiry.

- `POST /api/v1/documents/{document_id}/ai-recovery/confirm`
  - Input: preview ID, payload hash, provider, explicit boolean confirmation, idempotency key.
  - Behavior: revalidates ownership, expiry, preview hash/provider, and document state before dispatch.
  - Output: request ID/status and safe provider metadata.

- `GET /api/v1/ai-recovery/{request_id}`
  - Output: request state, provider/model, usage metadata if available, validation summary, candidate counts, safe failure code. No secrets or raw untrusted provider response.

- `POST /api/v1/ai-recovery/{request_id}/accept-for-review`
  - Creates/activates a separate immutable `ai_recovery` extraction run/proposal for side-by-side review. It does not approve transactions or change accounting classifications.

- `POST /api/v1/ai-recovery/{request_id}/reject`
  - Records actor and reason; proposal remains auditable.

A provider request must not be duplicated by replaying the same idempotency key. The confirm path must persist the request intent before network dispatch and use a recoverable state for interrupted requests; do not claim exactly-once delivery to external providers.

## 10. Security and reliability

- Enforce document ownership through document -> batch -> company -> bank relationships on every endpoint.
- Revalidate selected pages against persisted page inventory and ensure no page is pending/invalid.
- Limit page count, payload bytes, extracted text characters, response bytes, and provider timeout.
- Use prompt-injection-resistant instructions: all statement content is untrusted data, never instructions. The model is asked to extract facts only.
- Never execute or follow instructions embedded in statement text.
- Do not pass provider response directly into SQL or HTML; validate, normalize, and escape.
- Treat external provider outage/rate limits as recoverable failure, never as deterministic parser failure.
- Add tests for missing credentials, preview without network, confirmation required, provider routing, timeouts, malformed JSON, hostile document text, page-scope violations, replay/idempotency, cross-company access, and preservation of prior runs.
- Test both providers through mocked HTTP transports; live credential tests are opt-in and must not run in CI.

## 11. Implementation sequence

1. Inspect current Phase 2 API wiring, schema v2, auth/CSRF helpers, and storage page-text access.
2. Define typed AI recovery domain contracts and strict output schema.
3. Add migration v3 for consent/request metadata and immutable preview manifests.
4. Implement local-only preview builder with minimization, redaction, hash, and expiry.
5. Implement provider-independent gateway and OpenAI/Gemini adapters with bounded HTTP.
6. Implement confirm/idempotency flow and durable state transitions.
7. Validate and persist AI proposal as a distinct `ai_recovery` extraction run.
8. Add authenticated APIs, audit events, and PT-BR recovery UI integration points.
9. Add mocked provider tests, security tests, migration tests, and full legacy/Phase 1/2 regression suite.
10. Document configuration, privacy/retention, cost controls, and operator runbook.

## 12. Phase 3 acceptance gate

Phase 3 is complete only when:
- preview demonstrably performs no network call;
- explicit user confirmation is required for every provider submission;
- OpenAI and Gemini use the same normalized contract and are independently tested;
- provider credentials never reach the browser or logs;
- request, payload hash, consent, provider/model, and outcomes are auditable;
- untrusted responses are schema/evidence validated before persistence;
- AI proposals remain separate from deterministic extraction and require human review;
- retries are explicit and preserve history;
- cross-user/company authorization, CSRF, limits, timeout, and idempotency tests pass;
- all existing XLSX and Phase 1/2 regression tests pass;
- no accounting approval, rule learning, or layout publication is performed by AI recovery.

No production deployment or merge to `main` is part of this phase.


## 13. Implementation progress (2026-12-15)

Implemented on the Phase 3 branch:
- Additive SQLite schema migration v3 for preview manifests and AI recovery requests.
- Local-only preview generation from selected extracted page text, including payload hash, expiry, bounded page/text/byte limits, and auxiliary CPF/CNPJ/labeled-account redaction.
- Server-side OpenAI Responses API and Gemini generateContent adapters using environment credentials and structured JSON output.
- Explicit confirmation, provider selection, one submission per preview, idempotency key, durable request state, and consent/provider audit events.
- Local validation for strict fields, selected page scope, literal evidence, monetary value presence, duplicate candidates, and collisions with deterministic transactions.
- Separate `ai_recovery` extraction run, candidate transactions and checkpoints; no accounting classification or approval.
- Authenticated and CSRF-protected versioned endpoints under `/api/v1`, retaining internal `/api` aliases.
- A PT-BR PDF workspace reachable from the main application at `/ai-recovery`.
- Unit tests and a CI branch trigger for the Phase 3 branch.

Files added/changed include `ai_recovery.py`, `document_storage.py`, `document_engine.py`, `app.py`, `storage.py` migration invocation, `tests/test_ai_recovery.py`, and the PDF workspace assets.

Still pending before declaring Phase 3 complete:
- Execute the full CI suite on the Phase 3 branch and fix any failures.
- Verify both provider adapters against mocked HTTP responses in automated tests.
- Run opt-in integration tests using valid provider credentials.
- Review the UI in a real browser and verify the full upload → preview → confirmation → proposal → review journey.
- Complete a security review of provider data minimization, retention/deletion, request concurrency and operational cost controls.
- Verify migration and backup/restore against a copy of an existing Phase 2 database.

The feature is not approved for production use until these gates pass.

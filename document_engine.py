"""Deterministic document extraction and persistence orchestration."""
from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation
from typing import Any

from completeness import evaluate_completeness
from document_storage import DocumentStorage, DocumentStorageError
from extrato_engine import StatementParser
from extrato_engine.normalize import normalize_text
from orchestration import uid, now


logger = logging.getLogger(__name__)


class DocumentEngineError(ValueError):
    def __init__(self, message: str, status_code: int = 404):
        super().__init__(message)
        self.status_code = status_code


def _iso(value):
    return value.isoformat() if value is not None else None


def _decimal_text(value) -> str:
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Valor monetário não finito.")
    return format(amount, "f")


def _checkpoint_type(label: str) -> str:
    value = (label or "").casefold()
    if "anterior" in value or "inicial" in value or "abertura" in value:
        return "opening"
    if "final" in value or "encerramento" in value:
        return "closing"
    if "dia" in value or "diário" in value or "diario" in value:
        return "daily"
    return "other"


class DocumentEngine:
    """Runs a versioned parser pass without mutating the original PDF or prior runs."""

    def __init__(self, conn, storage: DocumentStorage, parser=None):
        self.conn = conn
        self.storage = storage
        self.parser = parser or StatementParser(allow_unreadable=True)

    def _authorized_document(self, document_id: str, actor: str):
        row = self.conn.execute(
            """SELECT d.*, b.created_by AS batch_creator, b.status AS batch_status, c.owner AS company_owner,
                      c.active AS company_active, k.company AS bank_company,
                      k.active AS bank_active
               FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies c ON c.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=?""",
            (document_id,),
        ).fetchone()
        if (
            not row
            or row["created_by"] != actor
            or row["batch_creator"] != actor
            or row["company_owner"] != actor
            or not row["company_active"]
            or not row["bank_active"]
            or row["bank_company"] != row["company_id"]
            or row["batch_status"] not in {"receiving", "processing", "review"}
        ):
            raise DocumentEngineError("Documento não encontrado.")
        if row and row["status"] == "processing":
            raise DocumentEngineError("O documento já está em processamento.", 409)
        return row

    def extract(self, document_id: str, actor: str) -> dict:
        # Serialize run creation in SQLite so two simultaneous retry requests
        # cannot start competing runs for the same document.
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            document = self._authorized_document(document_id, actor)
            previous = self.conn.execute(
                """SELECT id FROM ei_extraction_runs
                   WHERE document_id=? AND method!='ai_recovery' ORDER BY started_at DESC LIMIT 1""",
                (document_id,),
            ).fetchone()
            run_id = uid()
            started = now()
            if document["batch_status"] in {"receiving", "review"}:
                self.conn.execute(
                    "UPDATE ei_processing_batches SET status='processing',updated_at=? WHERE id=?",
                    (started, document["batch_id"]),
                )
            self.conn.execute(
                """INSERT INTO ei_extraction_runs
                   (id,document_id,method,parser_name,status,started_at,supersedes_run_id)
                   VALUES(?,?,'specialized','StatementParser','started',?,?)""",
                (run_id, document_id, started, previous["id"] if previous else None),
            )
            self.conn.execute(
                "UPDATE ei_statement_documents SET status='processing' WHERE id=?",
                (document_id,),
            )
            self._audit(
                document, actor, run_id, "extraction_started",
                {"supersedes_run_id": previous["id"] if previous else None},
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        try:
            original_path = self.storage.verify(
                document["storage_key"],
                document["content_sha256"],
                document["byte_size"],
            )
            parsed = self.parser.parse(str(original_path))
        except Exception as exc:
            logger.exception('PDF verification or parser execution failed (run_id=%s)', run_id)
            return self._finish_failure(document, run_id, actor, exc)

        try:
            return self._persist_parsed(document, run_id, actor, parsed)
        except Exception as exc:
            logger.exception('Extraction persistence failed (run_id=%s)', run_id)
            self.conn.rollback()
            return self._finish_failure(document, run_id, actor, exc)

    def _persist_parsed(self, document, run_id: str, actor: str, parsed) -> dict:
        document_id = document['id']
        page_by_number = {
            page.page_number: page for page in parsed.pages
            if isinstance(page.page_number, int) and 1 <= page.page_number <= document["page_count"]
        }
        page_text_refs: dict[int, tuple[str | None, str | None]] = {}
        issues: list[dict[str, Any]] = []
        for page in parsed.pages:
            if not isinstance(page.page_number, int) or not 1 <= page.page_number <= document["page_count"]:
                issues.append({
                    "page_number": None,
                    "category": "invalid_page_reference",
                    "severity": "blocking",
                    "evidence": str(page.page_number),
                })

        for page in parsed.pages:
            if page.text:
                try:
                    stored_text = self.storage.store_page_text(
                        document_id, run_id, page.page_number, page.text
                    )
                    page_text_refs[page.page_number] = (
                        stored_text.storage_key, stored_text.sha256
                    )
                except DocumentStorageError as exc:
                    issues.append({
                        "page_number": page.page_number,
                        "category": "page_text_storage_failed",
                        "severity": "blocking",
                        "evidence": exc.code,
                    })
            if page.processing_status == "failed":
                issues.append({
                    "page_number": page.page_number,
                    "category": "page_extraction_failed",
                    "severity": "blocking",
                    "evidence": page.warning or "Página sem extração utilizável.",
                })

        persisted_transactions = 0
        for source_order, tx in enumerate(parsed.transactions):
            page_number = tx.page if isinstance(tx.page, int) and 1 <= tx.page <= document["page_count"] else None
            origin = "digital_text"
            if page_number is not None and page_number in page_by_number:
                if page_by_number[page_number].source_mode in {"ocr", "mixed"}:
                    origin = "ocr"
            if page_number is None:
                issues.append({
                    "page_number": None,
                    "category": "transaction_source_page_unknown",
                    "severity": "warning",
                    "evidence": tx.raw_text or tx.description,
                })
            try:
                amount_text = _decimal_text(tx.value)
            except (InvalidOperation, ValueError, TypeError):
                issues.append({
                    "page_number": page_number,
                    "category": "transaction_amount_unusable",
                    "severity": "blocking",
                    "evidence": tx.raw_text or tx.description,
                })
                continue

            amount = Decimal(amount_text)
            direction = "credit" if amount > 0 else "debit" if amount < 0 else "unknown"
            uncertainty = {
                "confidence": getattr(tx, "confidence", None),
                "confidence_label": getattr(tx, "confidence_label", None),
                "alerts": list(getattr(tx, "alerts", []) or []),
                "strategy": getattr(tx, "strategy", None),
            }
            confidence_label = str(uncertainty["confidence_label"] or "").casefold()
            low_confidence = confidence_label in {"média", "media", "baixa", "low", "medium"}
            candidate = bool(
                uncertainty["alerts"] or low_confidence or not tx.date
                or not (tx.description or "").strip() or page_number is None
            )
            transaction_id = uid()
            self.conn.execute(
                """INSERT INTO ei_extracted_transactions
                   (id,document_id,extraction_run_id,source_order,transaction_date,
                    original_description,normalized_description,amount_decimal,currency,
                    direction,running_balance_decimal,counterparty,reference,source_page,
                    source_evidence,extraction_origin,uncertainty_json,is_candidate)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    transaction_id, document_id, run_id, source_order, _iso(tx.date),
                    tx.description or "", normalize_text(tx.description or ""), amount_text, "BRL", direction,
                    self._safe_balance(tx.balance, page_number, issues),
                    tx.counterparty or None, tx.document or None, page_number,
                    tx.raw_text or tx.description or "", origin,
                    json.dumps(uncertainty, ensure_ascii=False, sort_keys=True),
                    int(candidate),
                ),
            )
            persisted_transactions += 1
            if candidate:
                issues.append({
                    "page_number": page_number,
                    "category": "transaction_uncertainty",
                    "severity": "warning",
                    "evidence": tx.raw_text or tx.description,
                })

        persisted_checkpoints = 0
        for checkpoint in parsed.checkpoints:
            try:
                amount_text = _decimal_text(checkpoint.balance)
            except (InvalidOperation, ValueError, TypeError):
                issues.append({
                    "page_number": checkpoint.page if isinstance(checkpoint.page, int) else None,
                    "category": "checkpoint_amount_unusable",
                    "severity": "blocking",
                    "evidence": checkpoint.label or "Checkpoint sem valor utilizável.",
                })
                continue
            page_number = checkpoint.page if isinstance(checkpoint.page, int) and 1 <= checkpoint.page <= document["page_count"] else None
            if checkpoint.page is not None and page_number is None:
                issues.append({
                    "page_number": None,
                    "category": "checkpoint_source_page_invalid",
                    "severity": "blocking",
                    "evidence": str(checkpoint.page),
                })
            self.conn.execute(
                """INSERT INTO ei_balance_checkpoints
                   (id,document_id,extraction_run_id,checkpoint_date,amount_decimal,
                    checkpoint_type,source_page,source_evidence)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    uid(), document_id, run_id, _iso(checkpoint.date), amount_text,
                    _checkpoint_type(checkpoint.label), page_number, checkpoint.label,
                ),
            )
            persisted_checkpoints += 1

        for discarded in parsed.discarded:
            raw_page = discarded.get("page")
            page_number = raw_page if isinstance(raw_page, int) and 1 <= raw_page <= document["page_count"] else None
            issues.append({
                "page_number": page_number,
                "category": "unparsed_candidate_block",
                "severity": "error" if discarded.get("severity") == "error" else "warning",
                "evidence": " | ".join(
                    str(discarded.get(key, "")) for key in ("reason", "raw") if discarded.get(key)
                ),
            })

        for missing_page in parsed.metadata.missing_source_pages:
            issues.append({
                "page_number": None,
                "category": "printed_source_page_missing",
                "severity": "blocking",
                "evidence": str(missing_page),
            })

        warnings = list(parsed.metadata.warnings or [])
        warnings.extend(list(parsed.validation.warnings or []))
        if parsed.used_generic_fallback:
            warnings.append("Fallback genérico utilizado após o perfil principal não produzir transações.")

        report = evaluate_completeness(
            expected_page_count=document["page_count"],
            pages=parsed.pages,
            transactions=parsed.transactions,
            checkpoints=parsed.checkpoints,
            validation=parsed.validation,
            issues=issues,
            warnings=warnings,
            missing_source_pages=parsed.metadata.missing_source_pages,
            used_generic_fallback=parsed.used_generic_fallback,
            period_start=parsed.metadata.period_start,
            period_end=parsed.metadata.period_end,
        )

        for issue in issues:
            issue["id"] = uid()
            issue["status"] = "open"
            issue["created_at"] = now()

        page_counts: dict[int, int] = {}
        for issue in issues:
            number = issue["page_number"]
            if number is not None:
                page_counts[number] = page_counts.get(number, 0) + 1

        for page in parsed.pages:
            if not isinstance(page.page_number, int) or not 1 <= page.page_number <= document["page_count"]:
                continue
            text_key, text_hash = page_text_refs.get(page.page_number, (None, None))
            page_warning = [page.warning] if page.warning else []
            self.conn.execute(
                """INSERT INTO ei_extraction_page_results
                   (id,document_id,extraction_run_id,page_number,source_mode,
                    processing_status,extracted_text_key,extracted_text_sha256,
                    warning_json,candidate_count)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    uid(), document_id, run_id, page.page_number, page.source_mode,
                    page.processing_status, text_key, text_hash,
                    json.dumps(page_warning, ensure_ascii=False),
                    page_counts.get(page.page_number, 0),
                ),
            )
            self.conn.execute(
                """UPDATE ei_document_pages
                   SET source_mode=?,processing_status=?,extracted_text_key=?,
                       extracted_text_sha256=?,warning_json=?,candidate_count=?
                   WHERE document_id=? AND page_number=?""",
                (
                    page.source_mode, page.processing_status, text_key, text_hash,
                    json.dumps(page_warning, ensure_ascii=False),
                    page_counts.get(page.page_number, 0), document_id, page.page_number,
                ),
            )

        for issue in issues:
            self.conn.execute(
                """INSERT INTO ei_extraction_issues
                   (id,document_id,extraction_run_id,page_number,category,severity,
                    evidence,status,created_at)
                   VALUES(?,?,?,?,?,?,?,'open',?)""",
                (
                    issue["id"], document_id, run_id, issue["page_number"],
                    issue["category"], issue["severity"], issue["evidence"],
                    issue["created_at"],
                ),
            )

        method = (
            "ocr" if any(page.source_mode == "ocr" for page in parsed.pages)
            else "generic" if parsed.profile_name == "generic" or parsed.used_generic_fallback
            else "specialized"
        )
        metrics = {
            **report.checks,
            "profile": parsed.profile_name,
            "used_generic_fallback": bool(parsed.used_generic_fallback),
            "parsed_transactions": len(parsed.transactions),
            "persisted_transactions": persisted_transactions,
            "persisted_checkpoints": persisted_checkpoints,
            "discarded_blocks": len(parsed.discarded),
            "status": report.status,
            "reasons": list(report.reasons),
        }
        finished = now()
        with self.conn:
            self.conn.execute(
                """UPDATE ei_extraction_runs
                   SET method=?,status='completed',finished_at=?,metrics_json=?,warnings_json=?
                   WHERE id=?""",
                (
                    method, finished,
                    json.dumps(metrics, ensure_ascii=False, sort_keys=True),
                    json.dumps(warnings, ensure_ascii=False),
                    run_id,
                ),
            )
            self.conn.execute(
                """UPDATE ei_statement_documents
                   SET status=?,institution=?,statement_start=?,statement_end=?
                   WHERE id=?""",
                (
                    report.status, parsed.metadata.institution or None,
                    _iso(parsed.metadata.period_start), _iso(parsed.metadata.period_end),
                    document_id,
                ),
            )
            self._maybe_finish_batch(document, actor)
            self._audit(
                document, actor, run_id, "extraction_finished",
                {"document_status": report.status, "metrics": metrics},
            )

        return {
            "document_id": document_id,
            "extraction_run_id": run_id,
            "status": report.status,
            "metrics": metrics,
            "reasons": list(report.reasons),
        }

    def _safe_balance(self, value, page_number, issues):
        if value is None:
            return None
        try:
            return _decimal_text(value)
        except (InvalidOperation, ValueError, TypeError):
            issues.append({
                "page_number": page_number,
                "category": "transaction_balance_unusable",
                "severity": "blocking",
                "evidence": "Saldo da movimentação não pôde ser normalizado.",
            })
            return None

    def _finish_failure(self, document, run_id: str, actor: str, exc: Exception) -> dict:
        stamp = now()
        reason_code = exc.code if isinstance(exc, DocumentStorageError) else type(exc).__name__
        issue_id = uid()
        metrics = {
            "expected_pages": document["page_count"],
            "pages_with_outcome": 0,
            "persisted_transactions": 0,
            "status": "incomplete",
            "failure_code": reason_code,
        }
        with self.conn:
            for page_number in range(1, document["page_count"] + 1):
                self.conn.execute(
                    """INSERT INTO ei_extraction_page_results
                       (id,document_id,extraction_run_id,page_number,source_mode,
                        processing_status,warning_json)
                       VALUES(?,?,?,?,'unreadable','failed',?)""",
                    (
                        uid(), document["id"], run_id, page_number,
                        json.dumps([reason_code]),
                    ),
                )
                self.conn.execute(
                    """UPDATE ei_document_pages
                       SET source_mode='unreadable',processing_status='failed',
                           warning_json=?,candidate_count=0
                       WHERE document_id=? AND page_number=?""",
                    (json.dumps([reason_code]), document["id"], page_number),
                )
            self.conn.execute(
                """INSERT INTO ei_extraction_issues
                   (id,document_id,extraction_run_id,category,severity,evidence,
                    status,created_at)
                   VALUES(?,?,?,'document_extraction_failed','blocking',?,'open',?)""",
                (issue_id, document["id"], run_id, reason_code, stamp),
            )
            self.conn.execute(
                """UPDATE ei_extraction_runs
                   SET status='failed',finished_at=?,metrics_json=?,warnings_json=?
                   WHERE id=?""",
                (
                    stamp, json.dumps(metrics, sort_keys=True),
                    json.dumps([reason_code]), run_id,
                ),
            )
            self.conn.execute(
                "UPDATE ei_statement_documents SET status='incomplete' WHERE id=?",
                (document["id"],),
            )
            self._maybe_finish_batch(document, actor)
            self._audit(
                document, actor, run_id, "extraction_failed",
                {"failure_code": reason_code},
            )
        return {
            "document_id": document["id"],
            "extraction_run_id": run_id,
            "status": "incomplete",
            "metrics": metrics,
            "reasons": ["A extração falhou; o documento precisa de revisão."],
        }


    def _maybe_finish_batch(self, document, actor):
        pending = self.conn.execute(
            """SELECT COUNT(*) FROM ei_statement_documents
               WHERE batch_id=? AND status IN ('uploaded','queued','processing')""",
            (document["batch_id"],),
        ).fetchone()[0]
        batch = self.conn.execute(
            "SELECT status FROM ei_processing_batches WHERE id=?",
            (document["batch_id"],),
        ).fetchone()
        if pending == 0 and batch and batch["status"] == "processing":
            self.conn.execute(
                "UPDATE ei_processing_batches SET status='review',updated_at=? WHERE id=?",
                (now(), document["batch_id"]),
            )
            self._audit(
                document, actor, None, "batch_status_changed",
                {"from": "processing", "to": "review"},
            )

    def _audit(self, document, actor, run_id, event_type, detail):
        self.conn.execute(
            """INSERT INTO ei_audit_events
               (id,company_id,batch_id,document_id,actor,event_type,detail_json,occurred_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                uid(), document["company_id"], document["batch_id"],
                document["id"], actor, event_type,
                json.dumps(detail, ensure_ascii=False, sort_keys=True), now(),
            ),
        )

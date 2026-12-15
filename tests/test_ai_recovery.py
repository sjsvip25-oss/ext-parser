import json
import sqlite3

import pytest

from ai_recovery import AIRecoveryError, AIRecoveryService, migrate_ai_schema
from document_engine import DocumentEngine
from test_document_engine import QueueParser, parsed_result, setup_document


def test_ai_schema_v3_is_additive_and_idempotent():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users(username TEXT PRIMARY KEY);
        CREATE TABLE companies(id TEXT PRIMARY KEY, owner TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE banks(id TEXT PRIMARY KEY, company TEXT, active INTEGER DEFAULT 1);
    """)
    from storage import migrate
    migrate(conn)
    migrate_ai_schema(conn)
    migrate_ai_schema(conn)
    assert conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()[-1][0] == 3
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='ei_ai_recovery_requests'").fetchone()


def test_preview_is_local_only_redacts_identifiers_and_hashes_payload(tmp_path, monkeypatch):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    parsed = parsed_result()
    parsed.pages[0].text = "EXTRATO\nPIX RECEBIDO 10,00\nCPF 123.456.789-00\nConta: 12345678"
    DocumentEngine(conn, storage, parser=QueueParser([parsed])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)

    def forbidden_provider_call(*_args, **_kwargs):
        raise AssertionError("preview must never call a provider")

    monkeypatch.setattr(service, "_call_provider", forbidden_provider_call)
    preview = service.preview(document_id, "contabil", "openai", [1])
    assert preview["provider"] == "openai"
    assert preview["payload_sha256"] and len(preview["payload_sha256"]) == 64
    assert set(preview["redactions"]) == {"cpf", "identificador_bancario"}
    assert conn.execute("SELECT COUNT(*) FROM ei_ai_recovery_requests").fetchone()[0] == 0


def test_confirmation_requires_explicit_boolean_before_provider_configuration(tmp_path):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    preview = service.preview(document_id, "contabil", "gemini", [1])
    with pytest.raises(AIRecoveryError) as error:
        service.confirm(document_id, "contabil", preview["preview_id"],
                        preview["payload_sha256"], "gemini", False, "idem-key-0001")
    assert error.value.code == "explicit_confirmation_required"
    assert conn.execute("SELECT COUNT(*) FROM ei_ai_recovery_requests").fetchone()[0] == 0


def test_ai_response_requires_literal_source_evidence_and_selected_page():
    service = object.__new__(AIRecoveryService)
    source_pages = [{"page": 2, "statement_text": "05/12/2026 PIX RECEBIDO 150,00"}]
    valid = {
        "schema_version": "1",
        "transactions": [{
            "page": 2, "date": "2026-12-05", "description": "PIX RECEBIDO",
            "amount": "150.00", "currency": "BRL", "balance": None,
            "counterparty": None, "reference": None,
            "evidence": "05/12/2026 PIX RECEBIDO 150,00",
            "uncertain": True, "uncertainty_reason": "Revisão humana necessária"
        }],
        "checkpoints": []
    }
    normalized = service._validate_response(json.dumps(valid), [2], source_pages)
    assert normalized["transactions"][0]["amount"] == "150.00"

    invalid_evidence = json.loads(json.dumps(valid))
    invalid_evidence["transactions"][0]["evidence"] = "PIX RECEBIDO 999,00"
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(invalid_evidence), [2], source_pages)
    assert error.value.code == "provider_evidence_invalid"

    invalid_page = json.loads(json.dumps(valid))
    invalid_page["transactions"][0]["page"] = 1
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(invalid_page), [2], source_pages)
    assert error.value.code == "provider_page_scope_invalid"


def test_ai_response_rejects_duplicate_transactions():
    service = object.__new__(AIRecoveryService)
    tx = {
        "page": 1, "date": None, "description": "TARIFA",
        "amount": "-10.00", "currency": "BRL", "balance": None,
        "counterparty": None, "reference": None, "evidence": "TARIFA 10,00",
        "uncertain": True, "uncertainty_reason": None
    }
    data = {"schema_version": "1", "transactions": [tx, dict(tx)], "checkpoints": []}
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(data), [1], [{"page": 1, "statement_text": "TARIFA 10,00"}])
    assert error.value.code == "provider_duplicate_candidate"



def test_ai_response_rejects_amount_not_present_in_source_evidence():
    service = object.__new__(AIRecoveryService)
    data = {
        "schema_version": "1",
        "transactions": [{
            "page": 1, "date": None, "description": "PIX RECEBIDO",
            "amount": "999.00", "currency": "BRL", "balance": None,
            "counterparty": None, "reference": None,
            "evidence": "PIX RECEBIDO 150,00",
            "uncertain": True, "uncertainty_reason": None
        }],
        "checkpoints": []
    }
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(data), [1], [{"page": 1, "statement_text": "PIX RECEBIDO 150,00"}])
    assert error.value.code == "provider_amount_evidence_mismatch"


def test_ai_candidate_matching_deterministic_transaction_is_blocked(tmp_path):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    candidate = [{
        "date": "2026-12-02",
        "description": "PIX RECEBIDO",
        "amount": "10.00",
    }]
    with pytest.raises(AIRecoveryError) as error:
        service._reject_deterministic_collisions(
            document_id,
            conn.execute("SELECT id FROM ei_extraction_runs WHERE document_id=?", (document_id,)).fetchone()[0],
            candidate,
        )
    assert error.value.code == "provider_deterministic_collision"

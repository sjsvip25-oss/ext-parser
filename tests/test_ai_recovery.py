import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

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
    assert "[CPF REDIGIDO]" in preview["page_previews"][0]["text"]
    assert "123.456.789-00" not in preview["page_previews"][0]["text"]
    assert conn.execute("SELECT COUNT(*) FROM ei_ai_recovery_requests").fetchone()[0] == 0


def test_confirmation_requires_explicit_boolean_before_provider_configuration(tmp_path):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    preview = service.preview(document_id, "contabil", "gemini", [1])
    with pytest.raises(AIRecoveryError) as error:
        service.confirm(document_id, "contabil", preview["preview_id"],
                        preview["payload_sha256"], "gemini", False, preview["consent_version"], "idem-key-0001")
    assert error.value.code == "explicit_confirmation_required"
    assert conn.execute("SELECT COUNT(*) FROM ei_ai_recovery_requests").fetchone()[0] == 0


def test_ai_response_requires_literal_source_evidence_and_selected_page():
    service = object.__new__(AIRecoveryService)
    source_pages = [{"page": 2, "statement_text": "05/12/2026 PIX RECEBIDO 150,00"}]
    valid = {
        "schema_version": "1",
        "transactions": [{
            "page": 2, "date": "2026-12-05", "description": "PIX RECEBIDO",
            "amount": "150.00", "currency": None, "balance": None,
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
        "counterparty": None, "reference": None, "evidence": "TARIFA R$ 10,00",
        "uncertain": True, "uncertainty_reason": None
    }
    data = {"schema_version": "1", "transactions": [tx, dict(tx)], "checkpoints": []}
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(data), [1], [{"page": 1, "statement_text": "TARIFA R$ 10,00"}])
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



def test_provider_adapters_use_server_key_and_never_put_gemini_key_in_url():
    from unittest.mock import patch
    from ai_recovery import AIRecoveryService

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, _limit):
            return self.payload

    service = object.__new__(AIRecoveryService)
    payload = {"schema_version": "1", "pages": []}
    envelope = json.dumps({"output_text": "{}", "id": "resp_test", "usage": {"input_tokens": 4}}).encode()
    captured = {}
    def fake_openai(request, timeout):
        captured["openai_url"] = request.full_url
        captured["openai_auth"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return FakeResponse(envelope)
    class FakeOpener:
        def open(self, request, timeout):
            return fake_openai(request, timeout)
    with patch("ai_recovery.urllib.request.build_opener", return_value=FakeOpener()):
        text, response_id, usage = service._call_provider("openai", "gpt-4.1-mini", "secret-openai", payload)
    assert text == "{}" and response_id == "resp_test" and usage["input_tokens"] == 4
    assert captured["openai_auth"] == "Bearer secret-openai"
    assert "secret-openai" not in captured["openai_url"]

    gemini_envelope = json.dumps({"responseId": "gemini_resp_test", "candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode()
    def fake_gemini(request, timeout):
        captured["gemini_url"] = request.full_url
        captured["gemini_key"] = request.get_header("X-goog-api-key")
        captured["gemini_body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse(gemini_envelope)
    class FakeGeminiOpener:
        def open(self, request, timeout):
            return fake_gemini(request, timeout)
    with patch("ai_recovery.urllib.request.build_opener", return_value=FakeGeminiOpener()):
        text, response_id, usage = service._call_provider("gemini", "gemini-3.8-flash", "secret-gemini", payload)
    assert text == "{}" and response_id == "gemini_resp_test"
    assert captured["gemini_key"] == "secret-gemini"
    assert "systemInstruction" in captured["gemini_body"]
    assert captured["gemini_body"]["generationConfig"]["responseJsonSchema"]
    assert "secret-gemini" not in captured["gemini_url"]
    assert "?" not in captured["gemini_url"]


def test_confirm_without_provider_key_records_consent_but_does_not_call_provider(tmp_path, monkeypatch):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    preview = service.preview(document_id, "contabil", "openai", [1])
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AIRecoveryError) as error:
        service.confirm(document_id, "contabil", preview["preview_id"],
                        preview["payload_sha256"], "openai", True, preview["consent_version"], "idem-no-key-0001")
    assert error.value.code == "provider_not_configured"
    request = conn.execute("SELECT status,error_code FROM ei_ai_recovery_requests").fetchone()
    assert tuple(request) == ("failed", "provider_not_configured")
    events = [r[0] for r in conn.execute("SELECT event_type FROM ei_audit_events WHERE document_id=?", (document_id,))]
    assert "ai_recovery_confirmed" in events
    assert "ai_recovery_submission_started" not in events


def test_validated_ai_proposal_is_saved_as_separate_review_run(tmp_path, monkeypatch):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    parsed = parsed_result()
    parsed.pages[0].text = "EXTRATO DE TESTE\nPIX RECEBIDO 10,00\n04/12/2026 TARIFA 3,00"
    DocumentEngine(conn, storage, parser=QueueParser([parsed])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    preview = service.preview(document_id, "contabil", "openai", [1])
    response = {
        "schema_version": "1",
        "transactions": [{
            "page": 1, "date": "2026-12-04", "description": "TARIFA",
            "amount": "-3.00", "currency": None, "balance": None,
            "counterparty": None, "reference": None,
            "evidence": "04/12/2026 TARIFA 3,00",
            "uncertain": True, "uncertainty_reason": "Revisar no PDF"
        }],
        "checkpoints": []
    }
    monkeypatch.setenv("OPENAI_API_KEY", "test-only-key")
    monkeypatch.setattr(service, "_call_provider", lambda *_args: (json.dumps(response), "resp_mock", {"input_tokens": 12}))
    result = service.confirm(document_id, "contabil", preview["preview_id"],
                             preview["payload_sha256"], "openai", True, preview["consent_version"], "idem-proposal-0001")
    assert result["status"] == "proposed"
    assert result["proposal_preview"]["transactions"][0]["description"] == "TARIFA"
    replay = service.confirm(document_id, "contabil", preview["preview_id"],
                             preview["payload_sha256"], "openai", True,
                             preview["consent_version"], "idem-proposal-0001")
    assert replay["request_id"] == result["request_id"]
    with pytest.raises(AIRecoveryError) as duplicate:
        service.confirm(document_id, "contabil", preview["preview_id"],
                        preview["payload_sha256"], "openai", True,
                        preview["consent_version"], "idem-proposal-0002")
    assert duplicate.value.code == "preview_already_submitted"
    assert duplicate.value.request_id == result["request_id"]
    accepted = service.accept_for_review(result["request_id"], "contabil")
    assert accepted["status"] == "accepted_for_review"
    assert accepted["extraction_run_id"]
    ai_tx = conn.execute(
        "SELECT extraction_origin,is_candidate,amount_decimal FROM ei_extracted_transactions WHERE extraction_run_id=?",
        (accepted["extraction_run_id"],),
    ).fetchone()
    assert tuple(ai_tx) == ("ai", 1, "-3.00")
    run = conn.execute("SELECT method,status FROM ei_extraction_runs WHERE id=?", (accepted["extraction_run_id"],)).fetchone()
    assert tuple(run) == ("ai_recovery", "review_required")
    assert conn.execute("SELECT status FROM ei_statement_documents WHERE id=?", (document_id,)).fetchone()[0] == "review_required"


def test_ai_response_rejects_inconsistent_consecutive_running_balances():
    service = object.__new__(AIRecoveryService)
    data = {
        "schema_version": "1",
        "transactions": [
            {"page": 1, "date": None, "description": "PIX", "amount": "10.00",
             "currency": None, "balance": "110.00", "counterparty": None, "reference": None,
             "evidence": "PIX 10,00 SALDO 110,00", "uncertain": True, "uncertainty_reason": None},
            {"page": 1, "date": None, "description": "PAGAMENTO", "amount": "-5.00",
             "currency": None, "balance": "104.00", "counterparty": None, "reference": None,
             "evidence": "PAGAMENTO 5,00 SALDO 104,00", "uncertain": True, "uncertainty_reason": None},
        ],
        "checkpoints": []
    }
    with pytest.raises(AIRecoveryError) as error:
        service._validate_response(json.dumps(data), [1], [{
            "page": 1,
            "statement_text": "PIX 10,00 SALDO 110,00\nPAGAMENTO 5,00 SALDO 104,00"
        }])
    assert error.value.code == "provider_balance_inconsistent"



def test_provider_redirects_are_disabled():
    from ai_recovery import _NoRedirectHandler
    handler = _NoRedirectHandler()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://attacker.invalid/") is None


def test_preview_enforces_document_ownership_and_page_scope(tmp_path):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    with pytest.raises(AIRecoveryError) as error:
        service.preview(document_id, "intruso", "openai", [1])
    assert error.value.code == "document_not_found"
    with pytest.raises(AIRecoveryError) as error:
        service.preview(document_id, "contabil", "openai", [2])
    assert error.value.code == "page_selection_invalid"


def test_confirmation_rejects_stale_consent_version(tmp_path):
    conn, storage, _batch, document_id, *_ = setup_document(tmp_path)
    DocumentEngine(conn, storage, parser=QueueParser([parsed_result()])).extract(document_id, "contabil")
    service = AIRecoveryService(conn, storage)
    preview = service.preview(document_id, "contabil", "openai", [1])
    with pytest.raises(AIRecoveryError) as error:
        service.confirm(document_id, "contabil", preview["preview_id"],
                        preview["payload_sha256"], "openai", True,
                        "obsolete-consent-version", "idem-consent-0001")
    assert error.value.code == "consent_version_mismatch"
    assert conn.execute("SELECT COUNT(*) FROM ei_ai_recovery_requests").fetchone()[0] == 0


def test_redaction_extended_keeps_monetary_values():
    from ai_recovery import _redact
    source = ('Nome: PESSOA FICTICIA\nCPF: 12345678901\nCNPJ: 12345678901234\n'
              'email teste@example.com\nChave Pix: chave-ficticia\nTelefone: 999999999\n'
              'Conta: 123456\nPIX RECEBIDO R$ 1.234,56')
    safe, labels = _redact(source)
    assert set(labels) == {'titular','cpf','cnpj','email','contato','identificador_bancario'}
    for secret in ('PESSOA FICTICIA','12345678901','12345678901234','teste@example.com','chave-ficticia','999999999','123456'):
        assert secret not in safe
    assert 'PIX RECEBIDO R$ 1.234,56' in safe


def test_ai_response_rejects_unsupported_currency_independently():
    service = object.__new__(AIRecoveryService)
    tx = {'page':1,'date':None,'description':'TARIFA','amount':'-10.00','currency':'BRL',
          'balance':None,'counterparty':None,'reference':None,'evidence':'TARIFA 10,00',
          'uncertain':True,'uncertainty_reason':None}
    with pytest.raises(AIRecoveryError) as err:
        service._validate_response(json.dumps({'schema_version':'1','transactions':[tx],'checkpoints':[]}),
                                   [1],[{'page':1,'statement_text':'TARIFA 10,00'}])
    assert err.value.code=='provider_currency_invalid'

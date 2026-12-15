import hashlib

import fitz
import pytest

from document_storage import DocumentStorage, DocumentStorageError, safe_original_filename


def make_pdf(pages=1):
    doc = fitz.open()
    for index in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"EXTRATO TESTE PAGINA {index + 1}")
    raw = doc.tobytes()
    doc.close()
    return raw


def test_stores_original_bytes_immutably_and_verifies_hash(tmp_path):
    raw = make_pdf(2)
    storage = DocumentStorage(tmp_path / "private", max_bytes=100_000, max_pages=5)
    result = storage.store_chunks([raw[:17], raw[17:]], filename="../../extrato.pdf")
    path = storage.verify(result.storage_key, result.sha256, result.byte_size)
    assert path.read_bytes() == raw
    assert result.sha256 == hashlib.sha256(raw).hexdigest()
    assert result.byte_size == len(raw)
    assert result.page_count == 2
    assert result.original_filename == "extrato.pdf"
    # Re-uploading identical content reuses the same immutable object.
    again = storage.store_chunks([raw], filename="outro-nome.pdf")
    assert again.storage_key == result.storage_key
    assert storage.resolve(result.storage_key).read_bytes() == raw


def test_rejects_empty_wrong_signature_and_malformed_pdf(tmp_path):
    storage = DocumentStorage(tmp_path / "private")
    for chunks, code in [([], "file_empty"), ([b"not a pdf"], "not_pdf"),
                         ([b"%PDF-not-actually-a-pdf"], "pdf_malformed")]:
        with pytest.raises(DocumentStorageError) as error:
            storage.store_chunks(chunks, filename="bad.pdf")
        assert error.value.code == code


def test_enforces_byte_and_page_limits(tmp_path):
    raw = make_pdf(2)
    small = DocumentStorage(tmp_path / "small", max_bytes=len(raw) - 1)
    with pytest.raises(DocumentStorageError) as error:
        small.store_chunks([raw])
    assert error.value.code == "file_too_large"

    pages = DocumentStorage(tmp_path / "pages", max_pages=1)
    with pytest.raises(DocumentStorageError) as error:
        pages.store_chunks([raw])
    assert error.value.code == "pdf_too_many_pages"


def test_rejects_storage_key_traversal_and_detects_corruption(tmp_path):
    raw = make_pdf()
    storage = DocumentStorage(tmp_path / "private")
    result = storage.store_chunks([raw])
    with pytest.raises(DocumentStorageError):
        storage.resolve("../../etc/passwd")
    path = storage.resolve(result.storage_key)
    path.write_bytes(b"tampered")
    with pytest.raises(DocumentStorageError) as error:
        storage.verify(result.storage_key, result.sha256, result.byte_size)
    assert error.value.code == "stored_size_mismatch"


def test_filename_normalization_handles_windows_paths_and_controls():
    assert safe_original_filename(r"C:\\fakepath\\extrato.pdf") == "extrato.pdf"
    assert safe_original_filename("../../") == "documento.pdf"


def test_page_text_is_stored_separately_and_content_addressed(tmp_path):
    storage = DocumentStorage(tmp_path / "private")
    document_id = "a" * 32
    run_id = "b" * 32
    stored = storage.store_page_text(document_id, run_id, 1, "TEXTO EXTRAÍDO")
    path = storage.root / stored.storage_key
    assert path.read_text(encoding="utf-8") == "TEXTO EXTRAÍDO"
    assert stored.sha256 == hashlib.sha256("TEXTO EXTRAÍDO".encode("utf-8")).hexdigest()
    same = storage.store_page_text(document_id, run_id, 1, "TEXTO EXTRAÍDO")
    assert same.storage_key == stored.storage_key
    with pytest.raises(DocumentStorageError):
        storage.store_page_text("../escape", run_id, 1, "texto")

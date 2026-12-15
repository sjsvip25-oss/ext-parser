import fitz

from extrato_engine.pdf_source import load_pdf


def make_mixed_pdf():
    doc = fitz.open()
    digital = doc.new_page()
    digital.insert_text((72, 72), "EXTRATO DIGITAL - PAGINA UM")
    scanned = doc.new_page()
    # A blank page has no digital text and is treated as a scanned page for
    # this focused OCR-routing test; the injected OCR function supplies text.
    raw = doc.tobytes()
    doc.close()
    return raw


def test_ocr_is_decided_per_page_for_mixed_document(tmp_path):
    path = tmp_path / "mixed.pdf"
    path.write_bytes(make_mixed_pdf())
    calls = []

    def fake_ocr(page):
        calls.append(page.number)
        return "TEXTO OCR DA PAGINA DOIS"

    pages, full_text = load_pdf(str(path), ocr_page=fake_ocr)
    assert calls == [2]
    assert [page.source_mode for page in pages] == ["digital_text", "ocr"]
    assert pages[0].ocr_error is None
    assert pages[1].ocr_used is True
    assert "TEXTO OCR DA PAGINA DOIS" in full_text


def test_ocr_failure_is_retained_as_page_level_failure(tmp_path):
    path = tmp_path / "scanned.pdf"
    path.write_bytes(make_mixed_pdf()[0:0] if False else make_mixed_pdf())
    # Replace page one with a blank page to force the OCR path.
    doc = fitz.open()
    doc.new_page()
    raw = doc.tobytes()
    doc.close()
    path.write_bytes(raw)

    def broken_ocr(_page):
        raise RuntimeError("ocr unavailable")

    pages, _ = load_pdf(str(path), ocr_page=broken_ocr)
    assert len(pages) == 1
    assert pages[0].source_mode == "unreadable"
    assert pages[0].ocr_error == "Falha no OCR: RuntimeError"

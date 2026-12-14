from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import fitz

@dataclass
class PdfPage:
    number: int
    text: str
    lines: list[str]
    words: list[tuple]
    width: float
    height: float
    ocr_used: bool = False


def load_pdf(path: str) -> tuple[list[PdfPage], str]:
    try:
        doc = fitz.open(path)
    except Exception as e:
        raise ValueError(f"PDF inválido ou não pôde ser aberto: {e}") from e
    if doc.is_encrypted and not doc.authenticate(""):
        raise ValueError("PDF protegido por senha")
    pages = []
    texts = []
    raw_texts=[]
    for page in doc:
        raw_texts.append(page.get_text("text") or "")
    use_ocr = not any(t.strip() for t in raw_texts)
    for i, page in enumerate(doc):
        text = raw_texts[i]
        words = page.get_text("words") or []
        ocr_used=False
        if use_ocr:
            try:
                from PIL import Image, ImageEnhance, ImageFilter
                import pytesseract, io
                pix = page.get_pixmap(matrix=fitz.Matrix(2.3,2.3), alpha=False)
                img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
                img = ImageEnhance.Contrast(img).enhance(1.7)
                img = img.filter(ImageFilter.SHARPEN)
                text = pytesseract.image_to_string(img, config="--psm 6") or ""
                words=[]
                ocr_used=True
            except Exception:
                text = ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        pages.append(PdfPage(i+1, text, lines, words, page.rect.width, page.rect.height, ocr_used))
        texts.append(text)
    return pages, "\n".join(texts)

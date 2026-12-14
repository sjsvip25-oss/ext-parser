from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import subprocess
import tempfile

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # optional: OCR still works without OpenCV preprocessing
    cv2 = None
    np = None

import fitz  # PyMuPDF
import pdfplumber

from .models import PageStructure, TextBlock, VisualElement, WordBox


class PdfReadError(RuntimeError):
    pass


class PdfProtectedError(PdfReadError):
    pass


class PdfNoTextError(PdfReadError):
    pass


class PdfExtractor:
    """Physical extraction only. No banking semantics live in this layer."""

    def __init__(self, allow_ocr: bool = True, debug: bool = False):
        self.allow_ocr = allow_ocr
        self.debug = debug

    def extract(self, path: str | Path) -> list[PageStructure]:
        path = str(path)
        try:
            doc = fitz.open(path)
        except Exception as e:
            raise PdfReadError(f"não foi possível abrir o PDF: {e}") from e
        try:
            if doc.needs_pass:
                raise PdfProtectedError("PDF protegido por senha")
            pages = self._extract_digital(doc, path)
        finally:
            doc.close()
        total_words = sum(len(p.words) for p in pages)
        if total_words < max(5, 2 * len(pages)):
            if not self.allow_ocr:
                raise PdfNoTextError("PDF sem camada textual utilizável; OCR desativado")
            return self._extract_via_ocr(path)
        return pages

    def _extract_digital(self, doc: fitz.Document, path: str) -> list[PageStructure]:
        visual_by_page: dict[int, list[VisualElement]] = defaultdict(list)
        tables_by_page: dict[int, list[list[list[str | None]]]] = defaultdict(list)
        warnings_by_page: dict[int, list[str]] = defaultdict(list)
        # pdfplumber is deliberately complementary: drawings + explicit table attempts.
        try:
            with pdfplumber.open(path) as pp:
                for idx, page in enumerate(pp.pages, 1):
                    for ln in page.lines:
                        visual_by_page[idx].append(VisualElement("line", ln["x0"], ln["top"], ln["x1"], ln["bottom"]))
                    for r in page.rects:
                        visual_by_page[idx].append(VisualElement("rect", r["x0"], r["top"], r["x1"], r["bottom"]))
                    try:
                        found = page.find_tables()
                        found_tables = found.tables if hasattr(found, "tables") else found
                        for table in found_tables:
                            data = table.extract()
                            if data:
                                tables_by_page[idx].append(data)
                    except Exception as e:
                        # Table heuristics are optional evidence; record the failure instead of hiding it.
                        warnings_by_page[idx].append(f"detecção de tabela falhou: {type(e).__name__}: {e}")
        except Exception as e:
            # A pdfplumber failure must not discard a valid PyMuPDF text layer, but it is diagnosable.
            for idx in range(1, len(doc) + 1):
                warnings_by_page[idx].append(f"extração visual complementar falhou: {type(e).__name__}: {e}")

        out: list[PageStructure] = []
        for pno in range(len(doc)):
            page = doc[pno]
            raw_words = page.get_text("words", sort=True)
            words = [
                WordBox(
                    page=pno + 1, text=w[4], x0=float(w[0]), y0=float(w[1]), x1=float(w[2]), y1=float(w[3]),
                    block_no=int(w[5]), line_no=int(w[6]), word_no=int(w[7]),
                ) for w in raw_words
            ]
            by_block: dict[int, list[WordBox]] = defaultdict(list)
            for w in words:
                by_block[w.block_no].append(w)
            blocks = [TextBlock(pno + 1, b, sorted(ws, key=lambda z: (z.line_no, z.x0))) for b, ws in sorted(by_block.items())]
            out.append(PageStructure(
                page=pno + 1,
                width=float(page.rect.width), height=float(page.rect.height), words=words, blocks=blocks,
                elements=visual_by_page.get(pno + 1, []), plain_text=page.get_text("text", sort=True),
                explicit_tables=tables_by_page.get(pno + 1, []), extraction_warnings=warnings_by_page.get(pno + 1, []),
            ))
        return out

    def _extract_via_ocr(self, path: str) -> list[PageStructure]:
        """OCR fallback for image-only PDFs.

        Prefer the dominant embedded scan when one exists: re-rasterizing a 72-dpi JPEG at
        300 dpi only enlarges compression artifacts.  A light OpenCV preprocessing pass
        (when available) improves contrast/sharpness before a single Tesseract TSV pass.
        Coordinates are mapped back to PDF points, so downstream layout strategies remain
        identical to digital-PDF processing.
        """
        with tempfile.TemporaryDirectory(prefix="extrato_ocr_") as td:
            pages: list[PageStructure] = []
            try:
                doc = fitz.open(path)
            except Exception as e:
                raise PdfNoTextError(f"PDF sem texto e não foi possível abrir para OCR: {e}") from e
            try:
                for pno, page in enumerate(doc, 1):
                    image_path = Path(td) / f"page-{pno}.png"
                    transform = None  # (offset_x, offset_y, point_per_pixel_x, point_per_pixel_y)

                    # If a scan image covers most of the page, OCR the original image bytes.
                    # This preserves more information than rendering an already-compressed scan.
                    dominant = None
                    for info in page.get_images(full=True):
                        xref = info[0]
                        rects = page.get_image_rects(xref)
                        if not rects:
                            continue
                        rect = max(rects, key=lambda r: r.width * r.height)
                        coverage = (rect.width * rect.height) / max(1.0, page.rect.width * page.rect.height)
                        if dominant is None or coverage > dominant[0]:
                            dominant = (coverage, xref, rect)

                    if dominant and dominant[0] >= 0.60 and cv2 is not None and np is not None:
                        _, xref, rect = dominant
                        raw = doc.extract_image(xref)["image"]
                        img = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
                        if img is not None and img.size:
                            # Target roughly 288 dpi for low-resolution scans; cap enlargement.
                            native_ppp = max(img.shape[1] / max(1.0, rect.width), img.shape[0] / max(1.0, rect.height))
                            factor = 4.0 if native_ppp < 1.6 else (2.0 if native_ppp < 3.0 else 1.0)
                            if factor != 1.0:
                                img = cv2.resize(img, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
                            img = cv2.fastNlMeansDenoising(img, None, 8, 7, 21)
                            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                            img = clahe.apply(img)
                            blur = cv2.GaussianBlur(img, (0, 0), 1.0)
                            img = cv2.addWeighted(img, 1.8, blur, -0.8, 0)
                            cv2.imwrite(str(image_path), img)
                            transform = (rect.x0, rect.y0, rect.width / img.shape[1], rect.height / img.shape[0])

                    if transform is None:
                        # General scan fallback: render at 300 dpi.
                        zoom = 300.0 / 72.0
                        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                        pix.save(str(image_path))
                        transform = (0.0, 0.0, page.rect.width / pix.width, page.rect.height / pix.height)

                    tsv = Path(td) / f"ocr-{pno}.tsv"
                    base = str(tsv.with_suffix(""))
                    cmd = ["tesseract", str(image_path), base, "-l", "por+eng", "--psm", "4", "tsv"]
                    try:
                        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    except (FileNotFoundError, subprocess.CalledProcessError):
                        try:
                            subprocess.run(["tesseract", str(image_path), base, "-l", "eng", "--psm", "4", "tsv"],
                                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                        except (FileNotFoundError, subprocess.CalledProcessError) as e:
                            raise PdfNoTextError(f"OCR não pôde ser executado na página {pno}: {e}") from e

                    if not tsv.exists():
                        raise PdfNoTextError(f"OCR não produziu TSV na página {pno}")
                    lines = tsv.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
                    words: list[WordBox] = []
                    ox, oy, sx, sy = transform
                    block_map: dict[tuple[int, int, int], int] = {}
                    next_block = 0
                    for row in lines:
                        cols = row.split("\t")
                        if len(cols) < 12 or not cols[11].strip():
                            continue
                        try:
                            left, top, width, height = map(int, cols[6:10])
                            block_num, par_num, line_num, word_num = map(int, (cols[2], cols[3], cols[4], cols[5]))
                        except ValueError:
                            continue
                        key = (block_num, par_num, line_num)
                        if key not in block_map:
                            block_map[key] = next_block
                            next_block += 1
                        words.append(WordBox(
                            page=pno, text=cols[11].strip(),
                            x0=ox + left * sx, y0=oy + top * sy,
                            x1=ox + (left + width) * sx, y1=oy + (top + height) * sy,
                            block_no=block_map[key], line_no=0, word_no=word_num,
                        ))
                    if not words:
                        raise PdfNoTextError(f"OCR não encontrou texto na página {pno}")
                    by_block: dict[int, list[WordBox]] = defaultdict(list)
                    for w in words:
                        by_block[w.block_no].append(w)
                    blocks = [TextBlock(pno, b, sorted(ws, key=lambda z: z.x0)) for b, ws in sorted(by_block.items())]
                    pages.append(PageStructure(
                        pno, float(page.rect.width), float(page.rect.height), words, blocks,
                        plain_text="\n".join(b.text for b in blocks),
                        extraction_warnings=["OCR aplicado: PDF sem camada textual utilizável"],
                    ))
            finally:
                doc.close()
            return pages


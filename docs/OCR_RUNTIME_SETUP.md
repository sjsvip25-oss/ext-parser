# OCR runtime setup (optional)

The deterministic PDF pipeline works with digital-text PDFs without OCR. Scanned pages require the optional Python packages and the native Tesseract OCR executable.

## Python packages

From the repository root:

```bash
python -m pip install -r requirements-ocr.txt
```

## Native OCR runtime

Install Tesseract OCR separately for the operating system. Ensure the executable is available on `PATH`, or set `TESSERACT_CMD` to its full executable path.

Install the Portuguese language data and ensure Tesseract can locate it. The default language is `por`; override it with `ESCRITURA_OCR_LANG` only when the corresponding trained data is installed.

## Configuration

- `TESSERACT_CMD`: optional full path to the Tesseract executable.
- `ESCRITURA_OCR_LANG`: OCR language code; defaults to `por`.
- `ESCRITURA_PDF_MAX_BYTES`: maximum original PDF size; defaults to 25 MiB.
- `ESCRITURA_PDF_MAX_PAGES`: maximum physical page count; defaults to 500.

If the OCR runtime or Portuguese language data is unavailable, the parser records a page-level OCR failure. It must not silently treat that page as successfully extracted. The document will remain incomplete or require review.

Before enabling OCR in a production environment, verify the executable and language data on the actual target machine and run the mixed digital/scanned PDF regression tests. OCR is not a substitute for human review of extracted accounting movements.

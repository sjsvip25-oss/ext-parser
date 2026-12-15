"""Non-destructive audit of document storage references and orphaned files."""
from __future__ import annotations

from pathlib import Path
import sqlite3


def audit_document_storage(conn, storage_root: str | Path) -> dict:
    root = Path(storage_root).expanduser().resolve()
    referenced: set[str] = set()
    unsafe_references: list[str] = []

    queries = (
        "SELECT storage_key AS storage_key FROM ei_statement_documents WHERE storage_key IS NOT NULL",
        "SELECT extracted_text_key AS storage_key FROM ei_document_pages WHERE extracted_text_key IS NOT NULL",
        "SELECT extracted_text_key AS storage_key FROM ei_extraction_page_results WHERE extracted_text_key IS NOT NULL",
    )
    for sql in queries:
        for row in conn.execute(sql):
            key = str(row["storage_key"])
            candidate = (root / key).resolve()
            if root not in candidate.parents:
                unsafe_references.append(key)
            else:
                referenced.add(key)

    actual: set[str] = set()
    temporary: list[str] = []
    unsafe_files: list[str] = []
    if root.exists():
        for path in root.rglob("*"):
            if not path.is_file() and not path.is_symlink():
                continue
            relative = path.relative_to(root).as_posix()
            if relative == ".tmp" or relative.startswith(".tmp/"):
                temporary.append(relative)
                continue
            resolved = path.resolve()
            if root not in resolved.parents:
                unsafe_files.append(relative)
                continue
            actual.add(relative)

    return {
        "referenced_files": len(referenced),
        "stored_files": len(actual),
        "orphaned_files": sorted(actual - referenced),
        "missing_files": sorted(referenced - actual),
        "temporary_files": sorted(temporary),
        "unsafe_references": sorted(unsafe_references),
        "unsafe_files": sorted(unsafe_files),
    }


if __name__ == "__main__":
    import json
    import os

    data_root = Path(os.environ.get("ESCRITURA_DATA", Path(__file__).resolve().parent / "dados"))
    database = data_root / "base.sqlite3"
    storage = Path(os.environ.get("ESCRITURA_DOCUMENTS", data_root / "documentos_originais"))
    if not database.is_file():
        raise SystemExit(f"Banco SQLite não encontrado: {database}")
    connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        result = audit_document_storage(connection, storage)
    finally:
        connection.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))

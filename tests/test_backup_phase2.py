import json
import sqlite3

from backup_phase2 import create_backup, verify_backup


def test_backup_captures_database_and_original_plus_derived_files(tmp_path):
    database = tmp_path / "base.sqlite3"
    conn = sqlite3.connect(database)
    conn.execute("CREATE TABLE example(value TEXT)")
    conn.execute("INSERT INTO example VALUES('preservar')")
    conn.commit()
    conn.close()

    storage = tmp_path / "documents"
    (storage / "sha256" / "ab").mkdir(parents=True)
    (storage / "derived_text" / "a" * 0 if False else storage / "derived_text").mkdir(parents=True)
    (storage / "sha256" / "ab" / "original.pdf").write_bytes(b"%PDF-original")
    (storage / "derived_text" / "page.txt").write_text("texto extraído", encoding="utf-8")

    backup = create_backup(database, storage, tmp_path / "backups")
    result = verify_backup(backup)
    assert result["verified"] is True
    assert result["file_count"] == 2

    restored = sqlite3.connect(backup / "base.sqlite3")
    assert restored.execute("SELECT value FROM example").fetchone()[0] == "preservar"
    restored.close()

    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["file_count"] == 2


def test_backup_verification_detects_changed_document_file(tmp_path):
    database = tmp_path / "base.sqlite3"
    conn = sqlite3.connect(database)
    conn.execute("CREATE TABLE example(value TEXT)")
    conn.commit()
    conn.close()
    storage = tmp_path / "documents"
    storage.mkdir()
    (storage / "original.pdf").write_bytes(b"%PDF-original")

    backup = create_backup(database, storage, tmp_path / "backups")
    (backup / "documents" / "original.pdf").write_bytes(b"tampered")
    try:
        verify_backup(backup)
    except ValueError as exc:
        assert "diverge" in str(exc) or "Hash" in str(exc)
    else:
        raise AssertionError("Backup verification must detect modified files.")

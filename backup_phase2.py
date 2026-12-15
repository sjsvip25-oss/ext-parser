"""Offline, verifiable backup of the SQLite database and document objects.

Stop the Escritura application before running this script so the database
snapshot and the filesystem tree represent one consistent application state.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def create_backup(
    database_path: str | Path,
    storage_root: str | Path,
    backup_root: str | Path,
) -> Path:
    database = Path(database_path).expanduser().resolve()
    storage = Path(storage_root).expanduser().resolve()
    root = Path(backup_root).expanduser().resolve()
    if not database.is_file():
        raise FileNotFoundError(f"Banco SQLite não encontrado: {database}")

    _private_directory(root)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = root / f"escritura-backup-{stamp}"
    if destination.exists():
        raise FileExistsError(destination)
    _private_directory(destination)

    try:
        temp_db = destination / "base.sqlite3.part"
        source_conn = sqlite3.connect(str(database), timeout=30)
        target_conn = sqlite3.connect(str(temp_db), timeout=30)
        try:
            source_conn.backup(target_conn)
        finally:
            target_conn.close()
            source_conn.close()
        os.replace(temp_db, destination / "base.sqlite3")

        document_copy = destination / "documents"
        if storage.exists():
            shutil.copytree(storage, document_copy, copy_function=shutil.copy2)
        else:
            _private_directory(document_copy)

        files = []
        for path in sorted(document_copy.rglob("*")):
            if path.is_file():
                relative = path.relative_to(destination).as_posix()
                files.append({
                    "path": relative,
                    "byte_size": path.stat().st_size,
                    "sha256": sha256_file(path),
                })

        manifest = {
            "format_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database": {
                "path": "base.sqlite3",
                "byte_size": (destination / "base.sqlite3").stat().st_size,
                "sha256": sha256_file(destination / "base.sqlite3"),
            },
            "document_storage_source": str(storage),
            "files": files,
            "file_count": len(files),
        }
        temp_manifest = destination / "manifest.json.part"
        temp_manifest.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temp_manifest, destination / "manifest.json")
        return destination
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def verify_backup(backup_path: str | Path) -> dict:
    root = Path(backup_path).expanduser().resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Manifesto de backup não encontrado.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1:
        raise ValueError("Versão de manifesto de backup não suportada.")

    db_entry = manifest.get("database") or {}
    db_path = root / db_entry.get("path", "")
    if not db_path.is_file():
        raise ValueError("Banco SQLite não encontrado no backup.")
    if db_path.stat().st_size != db_entry.get("byte_size"):
        raise ValueError("Tamanho do banco no backup diverge do manifesto.")
    if sha256_file(db_path) != db_entry.get("sha256"):
        raise ValueError("Hash do banco no backup diverge do manifesto.")

    verified = 0
    for entry in manifest.get("files", []):
        relative = Path(entry["path"])
        candidate = (root / relative).resolve()
        if root not in candidate.parents or not candidate.is_file():
            raise ValueError("Arquivo ausente ou caminho inválido no backup.")
        if candidate.stat().st_size != entry["byte_size"]:
            raise ValueError(f"Tamanho divergente no arquivo: {relative.name}")
        if sha256_file(candidate) != entry["sha256"]:
            raise ValueError(f"Hash divergente no arquivo: {relative.name}")
        verified += 1

    if verified != manifest.get("file_count"):
        raise ValueError("Quantidade de arquivos diverge do manifesto.")
    return {"verified": True, "file_count": verified, "database": str(db_path)}


if __name__ == "__main__":
    data_root = Path(os.environ.get("ESCRITURA_DATA", Path(__file__).resolve().parent / "dados"))
    database_path = data_root / "base.sqlite3"
    storage_root = Path(
        os.environ.get("ESCRITURA_DOCUMENTS", data_root / "documentos_originais")
    )
    backup_root = Path(
        os.environ.get("ESCRITURA_BACKUP_DIR", Path.home() / "EscrituraInteligenteBackups")
    )
    backup_path = create_backup(database_path, storage_root, backup_root)
    result = verify_backup(backup_path)
    print(f"Backup criado e verificado: {backup_path}")
    print(f"Arquivos verificados: {result['file_count']}")

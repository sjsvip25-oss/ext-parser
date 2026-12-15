"""Private, immutable storage for original statement PDFs.

Files are content-addressed and never overwritten. This module deliberately
keeps the original PDF bytes outside SQLite and outside public/static paths.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import fitz


logger = logging.getLogger(__name__)
_WINDOWS = os.name == "nt"


class DocumentStorageError(ValueError):
    """A stable, user-safe document storage/validation failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StoredPageText:
    storage_key: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class StoredDocument:
    storage_key: str
    sha256: str
    byte_size: int
    page_count: int
    original_filename: str
    media_type: str = "application/pdf"


def safe_original_filename(value: str | None) -> str:
    # Treat both POSIX and Windows separators as path separators.
    raw = str(value or "documento.pdf").replace("\\", "/").split("/")[-1]
    raw = "".join(ch for ch in raw if ch >= " " and ch not in "\x7f")
    raw = raw.strip().strip(".")
    if not raw:
        raw = "documento.pdf"
    return raw[:180]


def inspect_pdf(path: str | Path, *, max_pages: int) -> int:
    """Open the PDF structurally and return its physical page count."""
    try:
        with fitz.open(str(path)) as doc:
            if doc.is_encrypted and not doc.authenticate(""):
                raise DocumentStorageError(
                    "pdf_encrypted", "PDF protegido por senha não é aceito."
                )
            count = doc.page_count
            if count < 1:
                raise DocumentStorageError("pdf_empty", "O PDF não contém páginas.")
            if count > max_pages:
                raise DocumentStorageError(
                    "pdf_too_many_pages",
                    f"O PDF excede o limite de {max_pages} páginas.",
                )
            # Force page-tree access while the file is still in the validation
            # boundary; page_count alone may not expose every malformed object.
            for index in range(count):
                doc.load_page(index)
            return count
    except DocumentStorageError:
        raise
    except Exception as exc:
        raise DocumentStorageError(
            "pdf_malformed", "Não foi possível abrir ou validar este PDF."
        ) from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class DocumentStorage:
    """Content-addressed storage with bounded streaming and atomic publication."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_bytes: int = 25 * 1024 * 1024,
        max_pages: int = 500,
    ):
        if max_bytes < 1 or max_pages < 1:
            raise ValueError("Limites de armazenamento devem ser positivos.")
        self.root = Path(root).expanduser().resolve()
        self.max_bytes = int(max_bytes)
        self.max_pages = int(max_pages)
        self.objects = self.root / "sha256"
        self.temporary = self.root / ".tmp"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.objects.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.root.chmod(0o700)
            self.objects.chmod(0o700)
            self.temporary.chmod(0o700)
        except OSError:
            # Some filesystems do not implement POSIX permission bits.
            pass

    def _target_for(self, digest: str) -> tuple[str, Path]:
        key = f"sha256/{digest[:2]}/{digest}.pdf"
        target = (self.root / key).resolve()
        if self.root not in target.parents:
            raise DocumentStorageError("storage_path_invalid", "Caminho de armazenamento inválido.")
        return key, target

    def store_chunks(
        self, chunks: Iterable[bytes], *, filename: str | None = None
    ) -> StoredDocument:
        try:
            fd, temp_name = tempfile.mkstemp(prefix="upload-", suffix=".part", dir=self.temporary)
        except OSError as exc:
            raise DocumentStorageError(
                "storage_unavailable", "Não foi possível preparar o armazenamento do documento."
            ) from exc
        temp_path = Path(temp_name)
        digest = hashlib.sha256()
        size = 0
        prefix = bytearray()
        try:
            with os.fdopen(fd, "wb") as handle:
                for chunk in chunks:
                    if not isinstance(chunk, (bytes, bytearray, memoryview)):
                        raise DocumentStorageError("upload_invalid", "Conteúdo enviado inválido.")
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise DocumentStorageError(
                            "file_too_large",
                            f"O arquivo excede o limite de {self.max_bytes} bytes.",
                        )
                    if len(prefix) < 5:
                        prefix.extend(chunk[: 5 - len(prefix)])
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())

            if size == 0:
                raise DocumentStorageError("file_empty", "O arquivo enviado está vazio.")
            if b"%PDF-" not in prefix:
                raise DocumentStorageError("not_pdf", "O arquivo enviado não é um PDF válido.")

            page_count = inspect_pdf(temp_path, max_pages=self.max_pages)
            sha = digest.hexdigest()
            key, target = self._target_for(sha)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                target.parent.chmod(0o700)
            except OSError:
                pass

            # Hard-link publication is atomic and fails rather than replacing
            # an existing immutable content-addressed object.
            try:
                os.link(temp_path, target)
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
            except FileExistsError:
                if not target.is_file() or target.stat().st_size != size:
                    raise DocumentStorageError(
                        "storage_collision", "Conflito ao armazenar o documento."
                    )
                existing_hash = _sha256_file(target)
                if existing_hash != sha:
                    raise DocumentStorageError(
                        "storage_collision", "Conflito ao verificar o documento armazenado."
                    )

            return StoredDocument(
                storage_key=key,
                sha256=sha,
                byte_size=size,
                page_count=page_count,
                original_filename=safe_original_filename(filename),
            )
        except OSError as exc:
            raise DocumentStorageError(
                "storage_unavailable", "Não foi possível armazenar o documento com segurança."
            ) from exc
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


    def store_page_text(
        self,
        document_id: str,
        run_id: str,
        page_number: int,
        text: str,
        *,
        max_text_bytes: int = 10 * 1024 * 1024,
    ) -> StoredPageText:
        """Store derived page text separately from the immutable source PDF."""
        if not re.fullmatch(r"[a-f0-9]{32}", str(document_id or "")):
            raise DocumentStorageError("derived_id_invalid", "Identificador de documento inválido.")
        if not re.fullmatch(r"[a-f0-9]{32}", str(run_id or "")):
            raise DocumentStorageError("derived_id_invalid", "Identificador de processamento inválido.")
        if type(page_number) is not int or page_number < 1:
            raise DocumentStorageError("derived_page_invalid", "Número de página inválido.")
        raw = str(text or "").encode("utf-8")
        if not raw:
            raise DocumentStorageError("derived_text_empty", "Não há texto extraído para armazenar.")
        if len(raw) > max_text_bytes:
            raise DocumentStorageError("derived_text_too_large", "Texto extraído excede o limite permitido.")

        digest = hashlib.sha256(raw).hexdigest()
        # Keep document/run/page isolation without nesting two UUIDs in the
        # filename. The old layout can exceed Windows MAX_PATH in normal installs.
        object_id = hashlib.sha256(
            f"{document_id}:{run_id}:{page_number}:{digest}".encode("ascii")
        ).hexdigest()
        key = f"derived_text/{object_id}.txt"
        target = (self.root / key).resolve()
        if self.root not in target.parents:
            raise DocumentStorageError("storage_path_invalid", "Caminho de armazenamento inválido.")
        try:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix="page-", suffix=".part", dir=self.temporary)
        except OSError as exc:
            logger.warning("Derived page text preparation failed: errno=%s winerror=%s path_length=%d", exc.errno, getattr(exc, "winerror", None), len(str(target)))
            raise DocumentStorageError(
                "storage_unavailable", "Não foi possível preparar o armazenamento do texto extraído."
            ) from exc
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                # Windows rename is atomic on the same volume and refuses to
                # replace an existing destination; it needs no hard-link support.
                # On POSIX rename can overwrite, so retain exclusive hard linking.
                if _WINDOWS:
                    os.rename(temp_path, target)
                else:
                    os.link(temp_path, target)
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
            except FileExistsError:
                if not target.is_file() or target.stat().st_size != len(raw) or _sha256_file(target) != digest:
                    raise DocumentStorageError("storage_collision", "Conflito ao armazenar texto derivado.")
            return StoredPageText(key, digest, len(raw))
        except OSError as exc:
            logger.warning("Derived page text publication failed: errno=%s winerror=%s path_length=%d", exc.errno, getattr(exc, "winerror", None), len(str(target)))
            raise DocumentStorageError(
                "storage_unavailable", "Não foi possível armazenar o texto extraído."
            ) from exc
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def resolve_page_text(self, storage_key: str) -> Path:
        """Resolve a derived page-text key without permitting path traversal."""
        pattern = r"derived_text/(?:[a-f0-9]{64}|[a-f0-9]{32}/[a-f0-9]{32}/page-[0-9]{4,}-[a-f0-9]{64})\.txt"
        if not re.fullmatch(pattern, str(storage_key or "")):
            raise DocumentStorageError("derived_key_invalid", "Referência de texto derivado inválida.")
        path = (self.root / storage_key).resolve()
        if self.root not in path.parents or not path.is_file():
            raise DocumentStorageError("derived_text_missing", "Texto extraído não encontrado.")
        return path

    def resolve(self, storage_key: str) -> Path:
        """Resolve only an internally generated storage key inside this root."""
        if not re.fullmatch(r"sha256/[0-9a-f]{2}/[0-9a-f]{64}\.pdf", str(storage_key or "")):
            raise DocumentStorageError("storage_key_invalid", "Referência de arquivo inválida.")
        path = (self.root / storage_key).resolve()
        if self.root not in path.parents or not path.is_file():
            raise DocumentStorageError("storage_missing", "Documento original não encontrado.")
        return path

    def verify(self, storage_key: str, expected_sha256: str, expected_size: int) -> Path:
        path = self.resolve(storage_key)
        if path.stat().st_size != int(expected_size):
            raise DocumentStorageError("stored_size_mismatch", "O tamanho do documento armazenado diverge.")
        actual = _sha256_file(path)
        if actual != expected_sha256:
            raise DocumentStorageError("stored_hash_mismatch", "A integridade do documento armazenado falhou.")
        return path

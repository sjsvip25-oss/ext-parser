"""Application services for processing-batch lifecycle and immutable documents."""
from __future__ import annotations
import hashlib, json, uuid
from datetime import datetime, timezone
from pathlib import Path
from domain import validate_batch_transition

uid = lambda: uuid.uuid4().hex
now = lambda: datetime.now(timezone.utc).isoformat()

class WorkflowError(ValueError): pass

class BatchService:
    def __init__(self, conn): self.conn = conn

    def create(self, company_id: str, bank_id: str, actor: str) -> str:
        if not self.conn.execute('SELECT 1 FROM companies WHERE id=? AND owner=? AND active=1',(company_id,actor)).fetchone():
            raise WorkflowError('Empresa não encontrada ou sem acesso.')
        if not self.conn.execute('SELECT 1 FROM banks WHERE id=? AND company=? AND active=1',(bank_id,company_id)).fetchone():
            raise WorkflowError('Conta bancária não encontrada nesta empresa.')
        batch_id, stamp = uid(), now()
        self.conn.execute('INSERT INTO ei_processing_batches(id,company_id,bank_id,created_by,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                          (batch_id,company_id,bank_id,actor,'created',stamp,stamp))
        self._audit(actor,company_id,batch_id,None,'batch_created',{})
        return batch_id

    def add_document(self, batch_id: str, actor: str, filename: str, content: bytes,
                     storage_key: str, media_type: str) -> str:
        batch = self.conn.execute('SELECT * FROM ei_processing_batches WHERE id=?',(batch_id,)).fetchone()
        if not batch: raise WorkflowError('Lote não encontrado.')
        if batch['created_by'] != actor: raise WorkflowError('Lote não pertence ao usuário autenticado.')
        if batch['status'] not in ('created','receiving'): raise WorkflowError('O lote não aceita novos documentos.')
        if not content: raise WorkflowError('O documento está vazio.')
        digest = hashlib.sha256(content).hexdigest()
        if self.conn.execute('SELECT 1 FROM ei_statement_documents WHERE batch_id=? AND content_sha256=?',(batch_id,digest)).fetchone():
            raise WorkflowError('Este arquivo já foi adicionado ao lote.')
        doc_id, stamp = uid(), now()
        self.conn.execute('INSERT INTO ei_statement_documents(id,batch_id,company_id,bank_id,original_filename,content_sha256,storage_key,media_type,byte_size,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (doc_id,batch_id,batch['company_id'],batch['bank_id'],Path(filename).name,digest,storage_key,media_type,len(content),'uploaded',actor,stamp))
        self.conn.execute("UPDATE ei_processing_batches SET status='receiving',document_count=document_count+1,updated_at=? WHERE id=?",(stamp,batch_id))
        self._audit(actor,batch['company_id'],batch_id,doc_id,'document_registered',{'filename':Path(filename).name,'sha256':digest,'bytes':len(content)})
        return doc_id


    def assert_can_receive_document(self, batch_id: str, actor: str) -> None:
        """Authorize and validate the intake scope before consuming file bytes."""
        batch = self.conn.execute(
            """SELECT b.*, c.owner AS company_owner, c.active AS company_active,
                      k.company AS bank_company, k.active AS bank_active
               FROM ei_processing_batches b
               JOIN companies c ON c.id=b.company_id
               JOIN banks k ON k.id=b.bank_id
               WHERE b.id=?""",
            (batch_id,),
        ).fetchone()
        if not batch:
            raise WorkflowError("Lote não encontrado.")
        if batch["created_by"] != actor or batch["company_owner"] != actor:
            raise WorkflowError("Lote não pertence ao usuário autenticado.")
        if not batch["company_active"] or not batch["bank_active"] or batch["bank_company"] != batch["company_id"]:
            raise WorkflowError("Empresa ou conta bancária inativa ou inválida.")
        if batch["status"] not in ("created", "receiving"):
            raise WorkflowError("O lote não aceita novos documentos.")

    def add_stored_document(
        self,
        batch_id: str,
        actor: str,
        filename: str,
        *,
        content_sha256: str,
        storage_key: str,
        media_type: str,
        byte_size: int,
        page_count: int,
    ) -> str:
        """Register an already validated immutable PDF and pre-create page rows."""
        import re

        if not re.fullmatch(r"[0-9a-f]{64}", str(content_sha256 or "")):
            raise WorkflowError("Hash do documento inválido.")
        expected_key = f"sha256/{content_sha256[:2]}/{content_sha256}.pdf"
        if storage_key != expected_key:
            raise WorkflowError("Referência de armazenamento inválida.")
        if not isinstance(byte_size, int) or byte_size < 1:
            raise WorkflowError("Tamanho do documento inválido.")
        if not isinstance(page_count, int) or page_count < 1:
            raise WorkflowError("Quantidade de páginas inválida.")
        if media_type != "application/pdf":
            raise WorkflowError("Tipo de documento não permitido.")

        batch = self.conn.execute(
            """SELECT b.*, c.owner AS company_owner, c.active AS company_active,
                      k.company AS bank_company, k.active AS bank_active
               FROM ei_processing_batches b
               JOIN companies c ON c.id=b.company_id
               JOIN banks k ON k.id=b.bank_id
               WHERE b.id=?""",
            (batch_id,),
        ).fetchone()
        if not batch:
            raise WorkflowError("Lote não encontrado.")
        if batch["created_by"] != actor or batch["company_owner"] != actor:
            raise WorkflowError("Lote não pertence ao usuário autenticado.")
        if not batch["company_active"] or not batch["bank_active"] or batch["bank_company"] != batch["company_id"]:
            raise WorkflowError("Empresa ou conta bancária inativa ou inválida.")
        if batch["status"] not in ("created", "receiving"):
            raise WorkflowError("O lote não aceita novos documentos.")
        if self.conn.execute(
            "SELECT 1 FROM ei_statement_documents WHERE batch_id=? AND content_sha256=?",
            (batch_id, content_sha256),
        ).fetchone():
            raise WorkflowError("Este arquivo já foi adicionado ao lote.")

        doc_id, stamp = uid(), now()
        self.conn.execute(
            """INSERT INTO ei_statement_documents
               (id,batch_id,company_id,bank_id,original_filename,content_sha256,
                storage_key,media_type,byte_size,page_count,status,created_by,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,'uploaded',?,?)""",
            (doc_id, batch_id, batch["company_id"], batch["bank_id"], filename,
             content_sha256, storage_key, media_type, byte_size, page_count, actor, stamp),
        )
        for page_number in range(1, page_count + 1):
            self.conn.execute(
                """INSERT INTO ei_document_pages
                   (id,document_id,page_number,source_mode,processing_status)
                   VALUES(?,?,?,'pending','pending')""",
                (uid(), doc_id, page_number),
            )
        self.conn.execute(
            """UPDATE ei_processing_batches
               SET status='receiving',document_count=document_count+1,updated_at=?
               WHERE id=?""",
            (stamp, batch_id),
        )
        self._audit(
            actor, batch["company_id"], batch_id, doc_id, "document_registered",
            {"filename": filename, "sha256": content_sha256, "bytes": byte_size,
             "pages": page_count, "storage_key": storage_key},
        )
        return doc_id

    def transition(self, batch_id: str, actor: str, target: str) -> None:
        row = self.conn.execute('SELECT * FROM ei_processing_batches WHERE id=?',(batch_id,)).fetchone()
        if not row: raise WorkflowError('Lote não encontrado.')
        if row['created_by'] != actor: raise WorkflowError('Lote não pertence ao usuário autenticado.')
        try: validate_batch_transition(row['status'],target)
        except ValueError as exc: raise WorkflowError(str(exc)) from exc
        if target in ('processing','review','ready_to_export','exported') and row['document_count']==0:
            raise WorkflowError('Não é possível avançar um lote sem documentos.')
        stamp=now()
        self.conn.execute('UPDATE ei_processing_batches SET status=?,updated_at=? WHERE id=?',(target,stamp,batch_id))
        self._audit(actor,row['company_id'],batch_id,None,'batch_status_changed',{'from':row['status'],'to':target})

    def _audit(self, actor, company_id, batch_id, document_id, event, detail):
        self.conn.execute('INSERT INTO ei_audit_events(id,company_id,batch_id,document_id,actor,event_type,detail_json,occurred_at) VALUES(?,?,?,?,?,?,?,?)',
            (uid(),company_id,batch_id,document_id,actor,event,json.dumps(detail,ensure_ascii=False,sort_keys=True),now()))

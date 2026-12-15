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

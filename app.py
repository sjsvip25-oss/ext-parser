import os, sqlite3, json, uuid, hashlib, secrets, re, time, sys
from pathlib import Path
REPO_BASE=Path(__file__).resolve().parent
LEGACY_APP_DIR=REPO_BASE/'Escritura_Inteligente'
if str(LEGACY_APP_DIR) not in sys.path:
    sys.path.insert(0, str(LEGACY_APP_DIR))
from contextlib import contextmanager
from datetime import datetime,timezone
from fastapi import FastAPI, Request, UploadFile, File, Depends, HTTPException
from fastapi.responses import FileResponse, Response, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from auth_store import (SESSION_COOKIE, SESSION_SECONDS, username, password, encode, verify, token_hash, initialize, record)
from engine import Book, Invalid, account, pair, norm, keyword_norm, suggest, MAX

from rule_text import validate_rule, dump_rules, parse_rules, evaluate, key, classification
from storage import migrate as migrate_workflow_schema
from orchestration import BatchService, WorkflowError
from document_storage import DocumentStorage, DocumentStorageError
from document_engine import DocumentEngine, DocumentEngineError
from ai_recovery import AIRecoveryService, AIRecoveryError, migrate_ai_schema
from workspace import overview, layout_catalog
import fpa
import exports
from accounting import AccountingService, AccountingError, migrate_accounting, MAX_PDC

BASE=REPO_BASE; STATIC_DIR=LEGACY_APP_DIR/'static'; DATA=Path(os.environ.get('ESCRITURA_DATA',BASE/'dados')); DATA.mkdir(mode=0o700,parents=True,exist_ok=True)
DB=DATA/'base.sqlite3'; USER=username(os.environ.get('ESCRITURA_USER','contador'))
PDF_STORAGE=DocumentStorage(
    os.environ.get('ESCRITURA_DOCUMENTS', DATA/'documentos_originais'),
    max_bytes=int(os.environ.get('ESCRITURA_PDF_MAX_BYTES', 25*1024*1024)),
    max_pages=int(os.environ.get('ESCRITURA_PDF_MAX_PAGES', 500)),
)
SECURE_COOKIE=os.environ.get('ESCRITURA_SECURE_COOKIE')=='1'


class RequestBodyTooLarge(Exception):
    pass


class UploadBodyLimitMiddleware:
    """Reject oversized multipart request bodies before Starlette spools uploads."""

    def __init__(self, app, max_bytes: int, overhead: int = 1024 * 1024):
        self.app = app
        self.limit = int(max_bytes) + int(overhead)
        self.pdc_limit = MAX_PDC + int(overhead)

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or not re.fullmatch(r"/api/(?:batches/[^/]+/documents|companies/[^/]+/charts/(?:import-preview|activate))", scope.get("path", ""))
        ):
            return await self.app(scope, receive, send)

        limit = self.pdc_limit if "/charts/" in scope.get("path", "") else self.limit
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        if raw_length:
            try:
                if int(raw_length) > limit:
                    return await self._reject(send)
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestBodyTooLarge()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestBodyTooLarge:
            await self._reject(send)

    async def _reject(self, send):
        body = b'{"detail":{"code":"request_too_large","message":"O envio excede o limite permitido."}}'
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})


def initial_password():
    if os.environ.get('ESCRITURA_PASSWORD'):return os.environ['ESCRITURA_PASSWORD']
    p=DATA/'senha-local.txt'
    if not p.exists():
        p.write_text(secrets.token_urlsafe(18)); p.chmod(0o600)
    print('Primeiro acesso:',USER,'/ senha em',p,flush=True)
    return p.read_text().strip()
app=FastAPI(title='Escritura',docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(UploadBodyLimitMiddleware, max_bytes=PDF_STORAGE.max_bytes)
def csrf(req):
    if req.method not in ('GET','HEAD') and req.headers.get('x-escritura')!='1':raise HTTPException(403,'Requisição não autorizada.')
def session_user(req):
    token=req.cookies.get(SESSION_COOKIE,'')
    if not token or len(token)>128:return None
    with db() as c:
        r=c.execute('SELECT u.username,u.role FROM sessions s JOIN users u ON u.username=s.username WHERE s.token_hash=? AND s.expires>? AND u.active=1',(token_hash(token),int(time.time()))).fetchone()
        return dict(r) if r else None
def auth(req:Request):
    csrf(req);u=session_user(req)
    if not u:raise HTTPException(401,'Faça login para continuar.')
    return u['username']
def admin(u=Depends(auth)):
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE username=? AND role='admin' AND active=1",(u,)).fetchone():raise HTTPException(403,'Acesso exclusivo do administrador.')
    return u
@app.exception_handler(Invalid)
async def invalid_handler(req,e):return JSONResponse({'detail':str(e)},status_code=400)
@app.middleware('http')
async def headers(req,call):
    res=await call(req);res.headers['Cache-Control']='no-store';res.headers['X-Content-Type-Options']='nosniff';res.headers['X-Frame-Options']='DENY';res.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'";return res
@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
    try:
        with c:yield c
    finally:c.close()
with db() as c:
    c.executescript('''CREATE TABLE IF NOT EXISTS companies(id TEXT PRIMARY KEY,legal TEXT NOT NULL,trade TEXT,cnpj TEXT,internal TEXT,active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS banks(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),code TEXT NOT NULL,label TEXT,active INTEGER DEFAULT 1,UNIQUE(company,code));
CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),bank TEXT REFERENCES banks(id),history TEXT,normalized TEXT,sign INTEGER,debit TEXT,credit TEXT,status TEXT,created TEXT,approved TEXT,actor TEXT,origin TEXT);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),bank TEXT REFERENCES banks(id),name TEXT,original BLOB,sha TEXT,created TEXT,mode TEXT,sheet TEXT,header INTEGER,mapping TEXT,review TEXT,exported BLOB,status TEXT DEFAULT 'uploaded');
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,company TEXT,job TEXT,event TEXT,detail TEXT,actor TEXT,at TEXT);''')
    if 'kind' not in {r['name'] for r in c.execute('PRAGMA table_info(rules)')}:
        c.execute("ALTER TABLE rules ADD COLUMN kind TEXT NOT NULL DEFAULT 'similar'")
    initialize(c,USER,initial_password)
    migrate_workflow_schema(c)
    migrate_ai_schema(c)
    migrate_accounting(c)
    fpa.migrate(c)
    exports.migrate(c)
try:DB.chmod(0o600)
except OSError:pass
uid=lambda:uuid.uuid4().hex
now=lambda:datetime.now(timezone.utc).isoformat()
def audit(c,u,company,job,event,detail):c.execute('INSERT INTO audit(company,job,event,detail,actor,at) VALUES(?,?,?,?,?,?)',(company,job,event,json.dumps(detail,ensure_ascii=False),u,now()))
def one(c,sql,args):
    r=c.execute(sql,args).fetchone()
    if not r:raise HTTPException(404,'Registro não encontrado.')
    return dict(r)
def own(c,u,company):return one(c,'SELECT * FROM companies WHERE id=? AND owner=? AND active=1',(company,u))
def scope(c,u,company,bank):return one(c,'SELECT b.* FROM banks b JOIN companies e ON e.id=b.company WHERE b.id=? AND b.company=? AND b.active=1 AND e.active=1 AND e.owner=?',(bank,company,u))
def job(c,u,j):return one(c,'SELECT j.* FROM jobs j JOIN companies e ON e.id=j.company WHERE j.id=? AND e.owner=? AND e.active=1',(j,u))
def rules(c,j):return [dict(x) for x in c.execute("SELECT * FROM rules WHERE company=? AND bank=? AND status='active'",(j['company'],j['bank']))]
def public(j):return {k:v for k,v in j.items() if k not in ('original','exported')}
def clean(s,n=200):return str(s or '').strip()[:n]
@app.get('/')
def home(req:Request):return FileResponse(STATIC_DIR/'workspace.html') if session_user(req) else RedirectResponse('/login',status_code=303)
@app.get('/login')
def login_page(req:Request):return RedirectResponse('/',status_code=303) if session_user(req) else FileResponse(STATIC_DIR/'login.html')
@app.get('/ai-recovery')
def ai_recovery_page(req:Request):return FileResponse(STATIC_DIR/'ai-recovery.html') if session_user(req) else RedirectResponse('/login',status_code=303)
app.mount('/static',StaticFiles(directory=STATIC_DIR),name='static')
@app.get('/api/workspace/overview')
def workspace_overview(company_id:str, bank_id:str|None=None, page:int=1, page_size:int=100, status:str|None=None, q:str|None=None, u=Depends(auth)):
    if not 1<=page<=100000 or not 1<=page_size<=100 or status not in (None,'uploaded','queued','processing','reconciled','review_required','incomplete','failed') or (q is not None and len(q)>200):raise Invalid('Filtro ou paginação inválidos.')
    with db() as c:
        own(c,u,company_id)
        if bank_id: scope(c,u,company_id,bank_id)
        c.execute('BEGIN')
        return overview(c,u,company_id,bank_id,page,page_size,status,q or None)

@app.get('/exports')
def exports_page(req:Request):
    return FileResponse(STATIC_DIR/'exports.html') if session_user(req) else RedirectResponse('/login',status_code=303)

@app.exception_handler(exports.ExportError)
async def export_error_handler(req,exc):
    return JSONResponse({'detail':str(exc)},status_code=409)

@app.get('/api/exports/{company}/preview')
def export_preview(company:str,start:str,end:str,bank:str|None=None,u=Depends(auth)):
    with db() as c:
        own(c,u,company);c.execute('BEGIN')
        return exports.preview(c,u,company,start,end,bank)

@app.post('/api/exports/{company}')
def export_create(company:str,body:dict,u=Depends(auth)):
    with db() as c:
        own(c,u,company);c.execute('BEGIN IMMEDIATE')
        batch=exports.create(c,u,company,body)
        audit(c,u,company,None,'accounting_export_generated',{'batch_id':batch})
        return {'id':batch}

@app.get('/api/exports/{company}')
def export_history(company:str,u=Depends(auth)):
    with db() as c:return exports.list_batches(c,u,company)

@app.get('/api/exports/{company}/{batch}/details')
def export_details(company:str,batch:str,u=Depends(auth)):
    with db() as c:
        r=exports.get_batch(c,u,company,batch)
        return {'status':r['status'],'snapshot':json.loads(r['snapshot'])}

@app.get('/api/exports/{company}/{batch}/download/{kind}')
def export_download(company:str,batch:str,kind:str,u=Depends(auth)):
    if kind not in ('txt','xlsx'):raise HTTPException(404,'Formato indisponível.')
    with db() as c:
        r=exports.get_batch(c,u,company,batch)
        if r['status']=='cancelled':raise exports.ExportError('Lote cancelado; download desabilitado para evitar importação indevida.')
        raw=r[kind]
        if exports.digest(raw)!=r[kind+'_sha']:raise exports.ExportError('Arquivo armazenado não passou na verificação de integridade.')
        audit(c,u,company,None,'accounting_export_downloaded',{'batch_id':batch,'format':kind})
        filename=f"escritura_{r['cnpj']}_{batch[:10]}.{kind}"
        return Response(raw,media_type='application/octet-stream' if kind=='txt' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':f'attachment; filename="{filename}"'})

@app.post('/api/exports/{company}/{batch}/status')
def export_status(company:str,batch:str,body:dict,u=Depends(auth)):
    with db() as c:
        own(c,u,company);c.execute('BEGIN IMMEDIATE')
        if body.get('action')=='cancel' and body.get('confirmed_external_reversal') is not True:raise exports.ExportError('Confirme que o arquivo não foi importado ou foi estornado no Domínio.')
        status=exports.transition(c,u,company,batch,body.get('action'),body.get('reason'))
        audit(c,u,company,None,'accounting_export_'+status,{'batch_id':batch,'reason':body.get('reason')})
        return {'status':status}

@app.get('/fpa')
def fpa_page(req:Request):
    return FileResponse(STATIC_DIR/'fpa.html') if session_user(req) else RedirectResponse('/login',status_code=303)

@app.get('/api/fpa/{company}')
def fpa_report(company:str,start:str|None=None,end:str|None=None,bank:str|None=None,account:str|None=None,category:str|None=None,metric:str|None=None,page:int=1,view:str|None=None,u=Depends(auth)):
    if not 1<=page<=100000: raise Invalid('Página inválida.')
    with db() as c:
        c.execute('BEGIN');own(c,u,company)
        try:return fpa.report(c,u,company,start,end,bank,account,category,metric,page,view=view)
        except fpa.FPAError as exc:raise Invalid(str(exc)) from exc

@app.put('/api/fpa/{company}/mapping/{chart}/{code}')
def fpa_mapping(company:str,chart:str,code:str,body:dict,u=Depends(auth)):
    if 'category' not in body:raise Invalid('Informe a natureza ou null para restaurar a sugestão.')
    with db() as c:
        c.execute('BEGIN IMMEDIATE');own(c,u,company)
        try:fpa.save_mapping(c,u,company,chart,code,body['category'])
        except fpa.FPAError as exc:raise Invalid(str(exc)) from exc
    return {'ok':True}

@app.get('/api/workspace/layouts')
def workspace_layouts(u=Depends(auth)):
    return layout_catalog()

@app.get('/api/workspace/audit/{company}')
def workspace_audit(company:str,u=Depends(auth)):
    with db() as c:
        own(c,u,company)
        return [dict(r) for r in c.execute("""SELECT event_type event,actor,occurred_at at,detail_json detail
            FROM ei_audit_events WHERE company_id=? AND actor=?
            UNION ALL SELECT event,actor,at,detail FROM audit WHERE company=? AND actor=?
            ORDER BY at DESC LIMIT 200""",(company,u,company,u))]

@app.get('/api/companies')
def companies(u=Depends(auth)):
    with db() as c:return [dict(x) for x in c.execute('SELECT * FROM companies WHERE active=1 AND owner=? ORDER BY legal',(u,))]
@app.post('/api/companies')
def save_company(b:dict,u=Depends(auth)):
    vals=[clean(b.get(k)) for k in ('legal','trade','cnpj','internal')]; i=b.get('id') or uid()
    if not vals[0]:raise Invalid('Razão social obrigatória.')
    with db() as c:
        if b.get('id'):own(c,u,i);c.execute('UPDATE companies SET legal=?,trade=?,cnpj=?,internal=? WHERE id=?',(*vals,i))
        else:c.execute('INSERT INTO companies(id,legal,trade,cnpj,internal,owner) VALUES(?,?,?,?,?,?)',(i,*vals,u))
        audit(c,u,i,None,'company_saved',{'id':i})
    return {'id':i}
@app.delete('/api/companies/{i}')
def archive_company(i,u=Depends(auth)):
    with db() as c:
        own(c,u,i);c.execute('UPDATE companies SET active=0 WHERE id=?',(i,));audit(c,u,i,None,'company_archived',{})
    return {'ok':True}
@app.post('/api/batches')
def create_processing_batch(b:dict,u=Depends(auth)):
    company=clean(b.get('company_id'),80);bank=clean(b.get('bank_id'),80)
    if not company or not bank:raise Invalid('Selecione a empresa e a conta bancária.')
    try:
        with db() as c:batch_id=BatchService(c).create(company,bank,u)
    except WorkflowError as exc:raise Invalid(str(exc))
    return {'id':batch_id,'status':'created'}

@app.get('/api/batches')
def list_processing_batches(company_id:str,u=Depends(auth)):
    with db() as c:
        own(c,u,company_id)
        return [dict(r) for r in c.execute('SELECT id,company_id,bank_id,status,document_count,created_at,updated_at FROM ei_processing_batches WHERE company_id=? AND created_by=? ORDER BY created_at DESC LIMIT 100',(company_id,u))]

@app.get('/api/batches/{batch_id}')
def get_processing_batch(batch_id,u=Depends(auth)):
    with db() as c:
        row=c.execute('SELECT b.* FROM ei_processing_batches b JOIN companies e ON e.id=b.company_id WHERE b.id=? AND b.created_by=? AND e.owner=? AND e.active=1',(batch_id,u,u)).fetchone()
        if not row:raise HTTPException(404,'Lote não encontrado.')
        result=dict(row)
        result['documents']=[dict(r) for r in c.execute('SELECT id,original_filename,content_sha256,media_type,byte_size,page_count,status,created_at FROM ei_statement_documents WHERE batch_id=? ORDER BY created_at',(batch_id,))]
        return result


@app.post('/api/batches/{batch_id}/documents')
async def upload_statement_document(batch_id: str, file: UploadFile = File(...), u=Depends(auth)):
    # Authorize the batch/company/bank scope before consuming disk space.
    try:
        with db() as c:
            BatchService(c).assert_can_receive_document(batch_id, u)
        # Starlette has already parsed multipart at this point. The storage
        # layer enforces the actual file-size limit while reading bounded chunks.
        stored = PDF_STORAGE.store_chunks(
            iter(lambda: file.file.read(64 * 1024), b''),
            filename=file.filename,
        )
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            doc_id = BatchService(c).add_stored_document(
                batch_id,
                u,
                stored.original_filename,
                content_sha256=stored.sha256,
                storage_key=stored.storage_key,
                media_type='application/pdf',
                byte_size=stored.byte_size,
                page_count=stored.page_count,
            )
    except DocumentStorageError as exc:
        status = 413 if exc.code == 'file_too_large' or exc.code == 'pdf_too_many_pages' else 400
        raise HTTPException(status, {'code': exc.code, 'message': str(exc)})
    except WorkflowError as exc:
        raise Invalid(str(exc))
    except sqlite3.IntegrityError as exc:
        raise Invalid('Este arquivo já foi adicionado ao lote ou o registro conflitou.') from exc
    finally:
        await file.close()
    return {
        'id': doc_id,
        'filename': stored.original_filename,
        'sha256': stored.sha256,
        'byte_size': stored.byte_size,
        'page_count': stored.page_count,
        'status': 'uploaded',
    }


@app.post('/api/documents/{document_id}/extraction-runs')
def create_document_extraction_run(document_id: str, u=Depends(auth)):
    try:
        with db() as c:
            result = DocumentEngine(c, PDF_STORAGE).extract(document_id, u)
    except DocumentEngineError as exc:
        raise HTTPException(exc.status_code, str(exc))
    return result


@app.get('/api/documents/{document_id}')
def get_statement_document(document_id: str, u=Depends(auth)):
    with db() as c:
        row = c.execute(
            """SELECT d.id,d.batch_id,d.company_id,d.bank_id,d.original_filename,
                      d.content_sha256,d.media_type,d.byte_size,d.page_count,
                      d.institution,d.statement_start,d.statement_end,d.status,d.created_at
               FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not row:
            raise HTTPException(404, 'Documento não encontrado.')
        return dict(row)


@app.get('/api/documents/{document_id}/file')
def download_statement_document_original(document_id: str, u=Depends(auth)):
    with db() as c:
        row = c.execute(
            """SELECT d.storage_key FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not row:
            raise HTTPException(404, 'Documento não encontrado.')
        try:
            original_path = PDF_STORAGE.resolve(row["storage_key"])
        except DocumentStorageError as exc:
            raise HTTPException(404, 'Arquivo original não encontrado.') from exc
        c.execute(
            """INSERT INTO ei_audit_events
               (id,company_id,batch_id,document_id,actor,event_type,detail_json,occurred_at)
               SELECT ?,company_id,batch_id,id,?,'document_original_opened','{}',?
               FROM ei_statement_documents WHERE id=?""",
            (uid(), u, now(), document_id),
        )
    return FileResponse(original_path, media_type='application/pdf')


@app.get('/api/documents/{document_id}/pages/{page_number}/preview')
def preview_statement_page(document_id:str,page_number:int,u=Depends(auth)):
    """Render a bounded PNG instead of embedding an active PDF in the app."""
    import fitz
    import math
    with db() as c:
        row=c.execute("""SELECT d.storage_key,d.page_count FROM ei_statement_documents d
          JOIN ei_processing_batches b ON b.id=d.batch_id JOIN companies e ON e.id=d.company_id
          JOIN banks k ON k.id=d.bank_id AND k.company=d.company_id
          WHERE d.id=? AND d.created_by=? AND b.created_by=? AND e.owner=? AND e.active=1 AND k.active=1""",(document_id,u,u,u)).fetchone()
        if not row:raise HTTPException(404,'Documento não encontrado.')
        if not 1<=page_number<=(row['page_count'] or 0):raise HTTPException(404,'Página não encontrada.')
        try: path=PDF_STORAGE.resolve(row['storage_key'])
        except DocumentStorageError as exc:raise HTTPException(404,'Arquivo original não encontrado.') from exc
    try:
        with fitz.open(str(path)) as pdf:
            if pdf.is_encrypted and not pdf.authenticate(''):raise ValueError('encrypted')
            page=pdf.load_page(page_number-1); w,h=page.rect.width,page.rect.height
            if not all(math.isfinite(x) and x>0 for x in (w,h)):raise ValueError('dimensions')
            scale=min(2,1200/w,1600/h)
            if not math.isfinite(scale) or scale<=0:raise ValueError('scale')
            pix=page.get_pixmap(matrix=fitz.Matrix(scale,scale),colorspace=fitz.csRGB,alpha=False)
            if pix.width>1202 or pix.height>1602:raise ValueError('dimensions')
            return Response(pix.tobytes('png'),media_type='image/png')
    except Exception as exc:raise HTTPException(422,'Não foi possível gerar a prévia desta página.') from exc

@app.get('/api/documents/{document_id}/pages')
def list_statement_document_pages(
    document_id: str, extraction_run_id: str | None = None, u=Depends(auth)
):
    with db() as c:
        owned = c.execute(
            """SELECT 1 FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not owned:
            raise HTTPException(404, 'Documento não encontrado.')
        latest = c.execute(
            "SELECT id FROM ei_extraction_runs WHERE document_id=? AND method!='ai_recovery' ORDER BY started_at DESC LIMIT 1",
            (document_id,),
        ).fetchone()
        selected_run = extraction_run_id or (latest["id"] if latest else None)
        if selected_run:
            run = c.execute(
                "SELECT 1 FROM ei_extraction_runs WHERE id=? AND document_id=?",
                (selected_run, document_id),
            ).fetchone()
            if not run:
                raise HTTPException(404, 'Processamento não encontrado.')
            return [
                dict(row) for row in c.execute(
                    """SELECT page_number,source_mode,processing_status,
                              warning_json,candidate_count,extracted_text_sha256
                       FROM ei_extraction_page_results
                       WHERE document_id=? AND extraction_run_id=? ORDER BY page_number""",
                    (document_id, selected_run),
                )
            ]
        return [
            dict(row) for row in c.execute(
                """SELECT page_number,source_mode,processing_status,
                          warning_json,candidate_count,extracted_text_sha256
                   FROM ei_document_pages WHERE document_id=? ORDER BY page_number""",
                (document_id,),
            )
        ]


@app.get('/api/documents/{document_id}/transactions')
def list_statement_document_transactions(
    document_id: str,
    extraction_run_id: str | None = None,
    page: int = 1,
    page_size: int = 100,
    u=Depends(auth),
):
    if page < 1 or page_size < 1 or page_size > 200:
        raise Invalid('Paginação inválida.')
    with db() as c:
        owned = c.execute(
            """SELECT 1 FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not owned:
            raise HTTPException(404, 'Documento não encontrado.')
        latest = c.execute(
            """SELECT id FROM ei_extraction_runs WHERE document_id=? AND method!='ai_recovery'
               ORDER BY started_at DESC LIMIT 1""",
            (document_id,),
        ).fetchone()
        selected_run = extraction_run_id or (latest['id'] if latest else None)
        if not selected_run:
            return {'items': [], 'page': page, 'page_size': page_size, 'total': 0}
        run = c.execute(
            "SELECT 1 FROM ei_extraction_runs WHERE id=? AND document_id=?",
            (selected_run, document_id),
        ).fetchone()
        if not run:
            raise HTTPException(404, 'Processamento não encontrado.')
        total = c.execute(
            "SELECT COUNT(*) FROM ei_extracted_transactions WHERE extraction_run_id=?",
            (selected_run,),
        ).fetchone()[0]
        items = [
            dict(row) for row in c.execute(
                """SELECT id,source_order,transaction_date,original_description,
                          normalized_description,amount_decimal,currency,direction,
                          running_balance_decimal,counterparty,reference,source_page,
                          extraction_origin,uncertainty_json,is_candidate
                   FROM ei_extracted_transactions
                   WHERE extraction_run_id=? ORDER BY source_order LIMIT ? OFFSET ?""",
                (selected_run, page_size, (page - 1) * page_size),
            )
        ]
        return {
            'extraction_run_id': selected_run,
            'items': items,
            'page': page,
            'page_size': page_size,
            'total': total,
        }


@app.get('/api/documents/{document_id}/extraction-runs')
def list_document_extraction_runs(document_id: str, u=Depends(auth)):
    with db() as c:
        owned = c.execute(
            """SELECT 1 FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not owned:
            raise HTTPException(404, 'Documento não encontrado.')
        return [
            dict(row) for row in c.execute(
                """SELECT id,method,parser_name,parser_version,profile_version_id,
                          status,started_at,finished_at,metrics_json,warnings_json,
                          supersedes_run_id
                   FROM ei_extraction_runs WHERE document_id=?
                   ORDER BY started_at DESC""",
                (document_id,),
            )
        ]


@app.get('/api/documents/{document_id}/issues')
def list_document_extraction_issues(
    document_id: str,
    extraction_run_id: str | None = None,
    page: int = 1,
    page_size: int = 100,
    u=Depends(auth),
):
    if page < 1 or page_size < 1 or page_size > 200:
        raise Invalid('Paginação inválida.')
    with db() as c:
        owned = c.execute(
            """SELECT 1 FROM ei_statement_documents d
               JOIN ei_processing_batches b ON b.id=d.batch_id
               JOIN companies e ON e.id=d.company_id
               JOIN banks k ON k.id=d.bank_id
               WHERE d.id=? AND d.created_by=? AND b.created_by=?
                 AND e.owner=? AND e.active=1 AND k.active=1 AND k.company=d.company_id""",
            (document_id, u, u, u),
        ).fetchone()
        if not owned:
            raise HTTPException(404, 'Documento não encontrado.')
        if extraction_run_id:
            run = c.execute(
                "SELECT id FROM ei_extraction_runs WHERE id=? AND document_id=?",
                (extraction_run_id, document_id),
            ).fetchone()
            if not run:
                raise HTTPException(404, 'Processamento não encontrado.')
            run_id = extraction_run_id
        else:
            latest = c.execute(
                """SELECT id FROM ei_extraction_runs WHERE document_id=? AND method!='ai_recovery'
                   ORDER BY started_at DESC LIMIT 1""",
                (document_id,),
            ).fetchone()
            if not latest:
                return {'items': [], 'page': page, 'page_size': page_size, 'total': 0}
            run_id = latest['id']
        total = c.execute(
            "SELECT COUNT(*) FROM ei_extraction_issues WHERE document_id=? AND extraction_run_id=?",
            (document_id, run_id),
        ).fetchone()[0]
        items = [
            dict(row) for row in c.execute(
                """SELECT id,page_number,category,severity,evidence,status,
                          resolved_by,resolution,created_at,resolved_at
                   FROM ei_extraction_issues
                   WHERE document_id=? AND extraction_run_id=?
                   ORDER BY created_at,id LIMIT ? OFFSET ?""",
                (document_id, run_id, page_size, (page - 1) * page_size),
            )
        ]
        return {
            'extraction_run_id': run_id,
            'items': items,
            'page': page,
            'page_size': page_size,
            'total': total,
        }


def _ai_recovery_error(exc: AIRecoveryError):
    raise HTTPException(exc.status_code, {"code": exc.code, "message": str(exc), "request_id": exc.request_id})


@app.post('/api/v1/documents/{document_id}/ai-recovery/preview')
@app.post('/api/documents/{document_id}/ai-recovery/preview')
def preview_ai_recovery(document_id: str, body: dict, u=Depends(auth)):
    try:
        with db() as c:
            return AIRecoveryService(c, PDF_STORAGE).preview(
                document_id, u, body.get('provider'), body.get('pages')
            )
    except AIRecoveryError as exc:
        _ai_recovery_error(exc)


@app.post('/api/v1/documents/{document_id}/ai-recovery/confirm')
@app.post('/api/documents/{document_id}/ai-recovery/confirm')
def confirm_ai_recovery(document_id: str, body: dict, u=Depends(auth)):
    try:
        with db() as c:
            return AIRecoveryService(c, PDF_STORAGE).confirm(
                document_id=document_id, actor=u,
                preview_id=body.get('preview_id'),
                payload_sha256=body.get('payload_sha256'),
                provider=body.get('provider'),
                confirmed=body.get('confirmed'),
                consent_version=body.get('consent_version'),
                idempotency_key=body.get('idempotency_key'),
            )
    except AIRecoveryError as exc:
        _ai_recovery_error(exc)


@app.get('/api/v1/ai-recovery/{request_id}')
@app.get('/api/ai-recovery/{request_id}')
def get_ai_recovery(request_id: str, u=Depends(auth)):
    try:
        with db() as c:
            return AIRecoveryService(c, PDF_STORAGE).get_request(request_id, u)
    except AIRecoveryError as exc:
        _ai_recovery_error(exc)


@app.post('/api/v1/ai-recovery/{request_id}/accept-for-review')
@app.post('/api/ai-recovery/{request_id}/accept-for-review')
def accept_ai_recovery_for_review(request_id: str, u=Depends(auth)):
    try:
        with db() as c:
            return AIRecoveryService(c, PDF_STORAGE).accept_for_review(request_id, u)
    except AIRecoveryError as exc:
        _ai_recovery_error(exc)


@app.post('/api/v1/ai-recovery/{request_id}/reject')
@app.post('/api/ai-recovery/{request_id}/reject')
def reject_ai_recovery(request_id: str, body: dict, u=Depends(auth)):
    try:
        with db() as c:
            return AIRecoveryService(c, PDF_STORAGE).reject(
                request_id, u, clean(body.get('reason'), 300)
            )
    except AIRecoveryError as exc:
        _ai_recovery_error(exc)

@app.exception_handler(AccountingError)
async def accounting_error_handler(req, exc):
    return JSONResponse({'detail':str(exc)},status_code=400)

@app.get('/accounting')
def accounting_page(req:Request):
    return FileResponse(STATIC_DIR/'accounting.html') if session_user(req) else RedirectResponse('/login',status_code=303)

@app.get('/api/companies/{company}/charts')
def accounting_charts(company:str,u=Depends(auth)):
    with db() as c: return AccountingService(c,u).charts(company)

@app.post('/api/companies/{company}/charts/import-preview')
def accounting_preview(company:str,file:UploadFile=File(...),encoding:str='utf-8-sig',u=Depends(auth)):
    with db() as c: return AccountingService(c,u).preview(company,file.file.read(MAX_PDC+1),encoding)

@app.post('/api/companies/{company}/charts/activate')
def accounting_activate(company:str,sha256:str,encoding:str='utf-8-sig',file:UploadFile=File(...),u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        return AccountingService(c,u).activate(company,file.file.read(MAX_PDC+1),encoding,sha256)

@app.get('/api/companies/{company}/charts/{chart}/accounts')
def accounting_accounts(company:str,chart:str,u=Depends(auth)):
    with db() as c:return AccountingService(c,u).accounts(company,chart)

@app.get('/api/documents/{document}/classifications')
def accounting_suggestions(document:str,chart_version_id:str,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN')
        return AccountingService(c,u).suggestions(document,chart_version_id)

@app.post('/api/documents/{document}/decisions')
def accounting_decisions(document:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        return AccountingService(c,u).approve(document,body.get('chart_version_id'),body.get('extraction_run_id'),body.get('decisions'))

@app.post('/api/documents/{document}/group-decisions')
def accounting_group_decisions(document:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        return AccountingService(c,u).approve_group(document,body.get('chart_version_id'),body.get('extraction_run_id'),body.get('items'))

@app.post('/api/documents/{document}/entries/{entry}/revoke')
def accounting_revoke(document:str,entry:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');AccountingService(c,u).revoke(document,entry,body.get('reason'))
    return {'ok':True}

@app.get('/api/companies/{company}/banks/{bank}/memory')
def accounting_memory(company:str,bank:str,u=Depends(auth)):
    with db() as c:return AccountingService(c,u).memory(company,bank)

@app.post('/api/companies/{company}/banks/{bank}/memory/{rule}/deactivate')
def accounting_deactivate(company:str,bank:str,rule:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');AccountingService(c,u).deactivate(company,bank,rule,body.get('reason'))
    return {'ok':True}

@app.get('/api/companies/{company}/banks/{bank}/managed-rules')
def managed_rules(company:str,bank:str,u=Depends(auth)):
    with db() as c:return AccountingService(c,u).managed_rules(company,bank)

@app.post('/api/companies/{company}/banks/{bank}/managed-rules')
def managed_rule_create(company:str,bank:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');return AccountingService(c,u).save_managed_rule(company,bank,body)

@app.put('/api/companies/{company}/banks/{bank}/managed-rules/{source}/{rule}')
def managed_rule_edit(company:str,bank:str,source:str,rule:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');return AccountingService(c,u).save_managed_rule(company,bank,body,source,rule)

@app.post('/api/companies/{company}/banks/{bank}/managed-rules/{source}/{rule}/delete')
def managed_rule_delete(company:str,bank:str,source:str,rule:str,body:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');AccountingService(c,u).delete_managed_rule(company,bank,source,rule,body.get('reason'))
    return {'ok':True}

@app.get('/api/companies/{i}/banks')
def banks(i,u=Depends(auth)):
    with db() as c:own(c,u,i);return [dict(x) for x in c.execute('SELECT * FROM banks WHERE company=? AND active=1 ORDER BY code',(i,))]
@app.post('/api/companies/{i}/banks')
def save_bank(i,b:dict,u=Depends(auth)):
    bid=uid()
    with db() as c:
        own(c,u,i);code=account(b.get('code'))
        try:c.execute('INSERT INTO banks(id,company,code,label) VALUES(?,?,?,?)',(bid,i,code,clean(b.get('label'))))
        except sqlite3.IntegrityError:raise Invalid('Conta já cadastrada nesta empresa.')
        audit(c,u,i,None,'bank_created',{'bank':bid,'code':code})
    return {'id':bid}
@app.get('/api/companies/{i}/jobs')
def history(i,u=Depends(auth)):
    with db() as c:own(c,u,i);return [dict(x) for x in c.execute('SELECT j.id,j.name,j.created,j.status,j.mode,b.code FROM jobs j JOIN banks b ON j.bank=b.id WHERE j.company=? ORDER BY j.created DESC LIMIT 100',(i,))]
@app.get('/api/jobs/{i}/review')
def resume_review(i,u=Depends(auth)):
    with db() as c:
        j=job(c,u,i);bank=scope(c,u,j['company'],j['bank'])['code']
        if j['status']!='review' or not j['review']:
            raise Invalid('Esta escrituração não está disponível para continuar a revisão.')
        event=c.execute("SELECT detail FROM audit WHERE job=? AND event='processed' ORDER BY at DESC,id DESC LIMIT 1",(i,)).fetchone()
        skipped=0
        if event:
            try: skipped=int(json.loads(event['detail']).get('skipped',0))
            except (TypeError,ValueError): skipped=0
        return {'id':i,'name':j['name'],'mode':j['mode'],'rows':json.loads(j['review']),'skipped':skipped,'bank':bank}
@app.delete('/api/jobs/{i}')
def delete_job(i,u=Depends(auth)):
    with db() as c:
        j=job(c,u,i);scope(c,u,j['company'],j['bank'])
        c.execute('DELETE FROM audit WHERE job=?',(i,))
        c.execute('DELETE FROM jobs WHERE id=?',(i,))
        audit(c,u,j['company'],None,'job_deleted',{'job':i,'name':j['name'],'status':j['status']})
    return {'ok':True}

@app.post('/api/upload/{company}/{bank}')
async def upload(company,bank,file:UploadFile=File(...),u=Depends(auth)):
    name=Path(file.filename or '').name
    if not name.lower().endswith('.xlsx'):raise Invalid('Envie um arquivo .xlsx.')
    with db() as c:scope(c,u,company,bank)
    raw=await file.read(MAX+1);book=Book(raw);i=uid()
    with db() as c:
        scope(c,u,company,bank);c.execute('INSERT INTO jobs(id,company,bank,name,original,sha,created) VALUES(?,?,?,?,?,?,?)',(i,company,bank,name,raw,hashlib.sha256(raw).hexdigest(),now()));audit(c,u,company,i,'upload',{'name':name,'sha256':hashlib.sha256(raw).hexdigest()})
    return {'id':i,'sheets':list(book.sheets),'name':name}
@app.get('/api/jobs/{i}/inspect')
def inspect(i,sheet:str,u=Depends(auth)):
    with db() as c:j=job(c,u,i);scope(c,u,j['company'],j['bank']);return Book(j['original']).inspect(sheet)
@app.post('/api/jobs/{i}/process')
def process(i,b:dict,u=Depends(auth)):
    with db() as c:
        j=job(c,u,i);bank=scope(c,u,j['company'],j['bank'])['code'];rs=rules(c,j);mode=b.get('mode');sheet=b.get('sheet');mapping=b.get('mapping',{});header=int(b.get('header',1))
        if j['status'] not in ('uploaded','review'):raise Invalid('Processamento já encerrado.')
        if mode not in ('learn','write'):raise Invalid('Modo inválido.')
        rows,skipped=Book(j['original']).rows(sheet,header,mapping)
        if not rows:raise Invalid('Nenhuma movimentação válida encontrada.')
        for r in rows:
            r['originalDebit']=r['debit'];r['originalCredit']=r['credit'];s=suggest(r,rs)
            if mode=='learn':
                try:
                    if r['blocked']:raise Invalid('Fórmula na classificação.')
                    d,cr=pair(bank,r['sign'],r['debit'],r['credit']);exact=[x for x in rs if x['kind']=='similar' and x['normalized']==norm(r['history']) and x['sign']==r['sign']];same=any((x['debit'],x['credit'])==(d,cr) for x in exact);different=any((x['debit'],x['credit'])!=(d,cr) for x in exact)
                    r.update(status='conflict' if different or s.get('status')=='conflict' or (s.get('score',0)>=94 and (s.get('debit'),s.get('credit'))!=(d,cr)) else 'known' if same else 'candidate',score=s.get('score',0),origin=s.get('origin',''),rule=s.get('rule'))
                except Invalid:r.update(status='blocked',score=0)
            elif r['debit'] or r['credit']:
                try:pair(bank,r['sign'],r['debit'],r['credit']);r.update(status='existing',score=0)
                except Invalid:r.update(status='blocked',score=0)
            else:r.update(s)
            # In write mode, prefill the bank side even when no counter-account
            # was found. This is only a review-screen default: the user must
            # complete the counterpart and approve the row before export.
            # Never alter rows blocked by formulas or pre-existing values.
            if mode=='write' and r['status'] not in ('blocked','existing'):
                if r['sign']>0 and not r.get('debit'):
                    r['debit']=bank
                elif r['sign']<0 and not r.get('credit'):
                    r['credit']=bank
        if mode=='learn':
            groups={}
            for r in rows:
                if r['status'] in ('candidate','conflict','known'):groups.setdefault((norm(r['history']),r['sign']),[]).append(r)
            for group in groups.values():
                if len({(r['debit'],r['credit']) for r in group})>1:
                    for r in group:r['status']='conflict'
        c.execute("UPDATE jobs SET mode=?,sheet=?,header=?,mapping=?,review=?,status='review' WHERE id=?",(mode,sheet,header,json.dumps(mapping),json.dumps(rows,ensure_ascii=False),i));audit(c,u,j['company'],i,'processed',{'mode':mode,'rows':len(rows),'skipped':skipped,'suggestions':[{k:r.get(k) for k in ('row','status','rule','score')} for r in rows]})
        return {'rows':rows,'skipped':skipped,'bank':bank}
def create_rule(c,u,j,r,d,cr,action):
    n=norm(r['history']);existing=[x for x in rules(c,j) if x['kind']=='similar' and x['normalized']==n and x['sign']==r['sign']]
    if not n:raise Invalid('Histórico vazio após normalização.')
    if action=='replace':
        # explicit replacement of exact pattern, or the strong rule identified in review
        for x in rules(c,j):
            if x in existing or (x['kind']=='similar' and x['id']==r.get('rule')):
                c.execute("UPDATE rules SET status='inactive' WHERE id=?",(x['id'],));audit(c,u,j['company'],j['id'],'rule_deactivated',x)
    elif any((x['debit'],x['credit'])!=(d,cr) for x in existing):raise Invalid('Conflito literal: escolha atualizar a regra ou usar somente neste lançamento.')
    elif any((x['debit'],x['credit'])==(d,cr) for x in existing):return
    if any(x['kind']=='similar' and x['normalized']==n and x['sign']==r['sign'] and (x['debit'],x['credit'])==(d,cr) for x in rules(c,j)):return
    rid=uid();c.execute('INSERT INTO rules(id,company,bank,history,normalized,sign,debit,credit,status,created,approved,actor,origin) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,j['company'],j['bank'],r['history'],n,r['sign'],d,cr,'active',now(),now(),u,f"{j['name']} / linha {r['row']}"));audit(c,u,j['company'],j['id'],'rule_approved',{'id':rid,'history':r['history'],'debit':d,'credit':cr,'action':action})
@app.post('/api/jobs/{i}/approve')
def approve(i,b:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');j=job(c,u,i);bank=scope(c,u,j['company'],j['bank'])['code']
        if j['status']!='review':raise Invalid('Importação não está em revisão.')
        rows=json.loads(j['review']); decisions=b.get('decisions',[]); chosen={x['row']:x for x in decisions};mapping=json.loads(j['mapping']);changes={};count=0
        if len(chosen)!=len(decisions) or not set(chosen).issubset({r['row'] for r in rows}):raise Invalid('Decisões inválidas.')
        for r in rows:
            dec=chosen.get(r['row'],{}); action=dec.get('action','skip')
            if action=='skip':
                if j['mode']=='learn':audit(c,u,j['company'],i,'rule_rejected',{'row':r['row'],'history':r['history']})
                continue
            if r['status'] in ('blocked','existing','known'):raise Invalid(f"Linha {r['row']} não pode ser alterada.")
            if action not in ('once','learn','replace'):raise Invalid('Ação inválida.')
            d,cr=pair(bank,r['sign'],dec.get('debit'),dec.get('credit'))
            if action in ('learn','replace'):create_rule(c,u,j,r,d,cr,action)
            if j['mode']=='write':
                changes[mapping['debit']+str(r['row'])]=d;changes[mapping['credit']+str(r['row'])]=cr
            count+=1;audit(c,u,j['company'],i,'classification_approved',{'row':r['row'],'history':r['history'],'debit':d,'credit':cr,'action':action,'source_rule':r.get('rule'),'manual':(d,cr)!=(r.get('debit'),r.get('credit'))})
        result=None
        if j['mode']=='write':
            if hashlib.sha256(j['original']).hexdigest()!=j['sha']:raise Invalid('Original alterado.')
            result=Book(j['original']).export(j['sheet'],changes)
        status='exported' if result is not None else 'learned';c.execute('UPDATE jobs SET status=?,exported=? WHERE id=?',(status,result,i));audit(c,u,j['company'],i,status,{'approved':count,'cells':len(changes),'sha256':hashlib.sha256(result).hexdigest() if result else None})
        return {'approved':count,'status':status,'id':i}
@app.get('/api/jobs/{i}/download/{kind}')
def download(i,kind,u=Depends(auth)):
    with db() as c:
        j=job(c,u,i);scope(c,u,j['company'],j['bank']);raw=j['original'] if kind=='original' else j['exported'] if kind=='final' else None
        if raw is None:raise HTTPException(404,'Arquivo não disponível.')
        name=j['name'] if kind=='original' else j['name'][:-5]+'_ESCRITURADO.xlsx';from urllib.parse import quote
        return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name,safe='')})
@app.get('/api/rules/{company}/{bank}')
def list_rules(company,bank,u=Depends(auth)):
    with db() as c:scope(c,u,company,bank);return [dict(x) for x in c.execute('SELECT * FROM rules WHERE company=? AND bank=? ORDER BY created DESC',(company,bank))]
def insert_custom(c,u,company,bank,r,origin):
    rid=uid();c.execute('INSERT INTO rules(id,company,bank,history,normalized,sign,debit,credit,status,created,approved,actor,origin,kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,company,bank,r['history'],r['normalized'],r['sign'],r['debit'],r['credit'],r['status'],now(),now(),u,origin,r['kind']));audit(c,u,company,None,'rule_created',{'id':rid,'bank':bank,'origin':origin,**r});return rid

def all_rules(c,company,bank):return [dict(x) for x in c.execute('SELECT * FROM rules WHERE company=? AND bank=? ORDER BY created,id',(company,bank))]

@app.post('/api/rules/{company}/{bank}')
def manual_rule(company,bank,b:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');code=scope(c,u,company,bank)['code'];r=validate_rule({**b,'kind':'contains','status':'active'},code)
        state=evaluate(r,all_rules(c,company,bank))
        if state!='ready':raise Invalid('Regra duplicada.' if state=='duplicate' else 'Já existe uma regra ativa conflitante para este critério.')
        return {'id':insert_custom(c,u,company,bank,r,'Cadastro manual')}

@app.get('/api/rules/{company}/{bank}/export')
def export_rules(company,bank,u=Depends(auth)):
    with db() as c:
        code=scope(c,u,company,bank)['code'];text=dump_rules(all_rules(c,company,bank));audit(c,u,company,None,'rules_exported',{'bank':bank})
        return Response(text,media_type='text/plain; charset=utf-8',headers={'Content-Disposition':f'attachment; filename="regras_conta_{code}.txt"'})

def import_preview(text,code,existing):
    rows=parse_rules(text,code);pending={}
    for item in rows:
        if 'rule' in item:
            r=item['rule']
            if r['status']=='active':pending.setdefault(key(r),set()).add(classification(r))
    seen=list(existing)
    for item in rows:
        if 'error' in item:item['state']='invalid';continue
        r=item['rule'];state=evaluate(r,seen)
        if r['status']=='active' and len(pending[key(r)])>1:state='conflict'
        item['state']=state
        if state=='ready':seen.append(r)
    return rows

@app.post('/api/rules/{company}/{bank}/preview')
def preview_rules(company,bank,b:dict,u=Depends(auth)):
    with db() as c:
        code=scope(c,u,company,bank)['code'];return {'rows':import_preview(b.get('text'),code,all_rules(c,company,bank))}

@app.post('/api/rules/{company}/{bank}/import')
def import_rules(company,bank,b:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');code=scope(c,u,company,bank)['code'];existing=all_rules(c,company,bank);rows=import_preview(b.get('text'),code,existing);selected=b.get('lines')
        if not isinstance(selected,list) or not selected or any(type(i)!=int for i in selected) or len(set(selected))!=len(selected):raise Invalid('Selecione as linhas a importar.')
        ready={r['line']:r['rule'] for r in rows if r['state']=='ready'}
        if not set(selected).issubset(ready):raise Invalid('Há regras inválidas, duplicadas ou conflitantes. Revise a importação novamente.')
        for line in selected:insert_custom(c,u,company,bank,ready[line],'Importação de texto / linha '+str(line))
        audit(c,u,company,None,'rules_imported',{'bank':bank,'count':len(selected)});return {'imported':len(selected)}

@app.post('/api/rule/{i}')
def update_rule(i,b:dict,u=Depends(auth)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE');r=one(c,'SELECT r.* FROM rules r JOIN companies e ON e.id=r.company WHERE r.id=? AND e.owner=? AND e.active=1',(i,u));bank=scope(c,u,r['company'],r['bank'])['code']
        updates={k:b[k] for k in ('debit','credit','status') if k in b}
        if r['kind']=='contains':updates.update({k:b[k] for k in ('history','sign') if k in b})
        new=validate_rule({**r,**updates},bank);others=[x for x in all_rules(c,r['company'],r['bank']) if x['id']!=i]
        if new['status']=='active' and evaluate(new,others)!='ready':raise Invalid('Outra regra ativa duplicada ou conflitante.')
        c.execute('UPDATE rules SET history=?,normalized=?,sign=?,debit=?,credit=?,status=?,approved=?,actor=? WHERE id=?',(new['history'],new['normalized'],new['sign'],new['debit'],new['credit'],new['status'],now(),u,i));audit(c,u,r['company'],None,'rule_changed',{'before':r,'after':new})
    return {'ok':True}
@app.get('/api/audit/{company}')
def logs(company,u=Depends(auth)):
    with db() as c:own(c,u,company);return [dict(x) for x in c.execute('SELECT * FROM audit WHERE company=? ORDER BY id DESC LIMIT 200',(company,))]

# Individual accounts. Administrative permissions never bypass company ownership.
DUMMY_HASH=encode(secrets.token_urlsafe(32))
@app.post('/api/login')
def login(req:Request,b:dict):
    csrf(req);name=str(b.get('username') or '').strip().lower()[:80];secret=b.get('password');t=int(time.time());ip=req.client.host if req.client else 'local'
    keys=['ip:'+ip,'user:'+name];limits=[30,8];blocked=False;valid=False;token=None
    with db() as c:
        c.execute('BEGIN IMMEDIATE');c.execute('DELETE FROM login_limits WHERE expires<=?',(t,));c.execute('DELETE FROM sessions WHERE expires<=?',(t,))
        for k,limit in zip(keys,limits):
            r=c.execute('SELECT attempts FROM login_limits WHERE key=?',(k,)).fetchone()
            if r and r['attempts']>=limit:blocked=True
        if not blocked:
            r=c.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
            matches=verify(secret,r['password_hash'] if r else DUMMY_HASH)
            valid=bool(r and r['active'] and matches)
            if valid:
                c.execute('DELETE FROM login_limits WHERE key=?',(keys[1],))
                old=req.cookies.get(SESSION_COOKIE,'')
                if old and len(old)<=128:c.execute('DELETE FROM sessions WHERE token_hash=?',(token_hash(old),))
                token=secrets.token_urlsafe(32);c.execute('INSERT INTO sessions VALUES(?,?,?)',(token_hash(token),name,t+SESSION_SECONDS))
            else:
                for k in keys:c.execute('INSERT INTO login_limits VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET attempts=attempts+1',(k,t+300))
    if blocked:raise HTTPException(429,'Muitas tentativas. Aguarde alguns minutos antes de tentar novamente.')
    if not valid:raise HTTPException(401,'Usuário ou senha inválidos.')
    res=JSONResponse({'ok':True});res.set_cookie(SESSION_COOKIE,token,max_age=SESSION_SECONDS,httponly=True,samesite='strict',secure=SECURE_COOKIE,path='/');return res
@app.post('/api/logout')
def logout(req:Request):
    csrf(req);token=req.cookies.get(SESSION_COOKIE,'')
    if token and len(token)<=128:
        with db() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(token_hash(token),))
    res=JSONResponse({'ok':True});res.delete_cookie(SESSION_COOKIE,path='/',httponly=True,samesite='strict',secure=SECURE_COOKIE);return res
@app.get('/api/me')
def me(u=Depends(auth)):
    with db() as c:return one(c,'SELECT username,role FROM users WHERE username=? AND active=1',(u,))
@app.post('/api/me/password')
def change_password(b:dict,u=Depends(auth)):
    new=password(b.get('password'))
    with db() as c:
        c.execute('BEGIN IMMEDIATE');r=one(c,'SELECT password_hash FROM users WHERE username=? AND active=1',(u,))
        if not verify(b.get('current'),r['password_hash']):raise HTTPException(400,'Senha atual incorreta.')
        c.execute('UPDATE users SET password_hash=? WHERE username=?',(encode(new),u));c.execute('DELETE FROM sessions WHERE username=?',(u,));record(c,u,u,'password_changed')
    res=JSONResponse({'ok':True});res.delete_cookie(SESSION_COOKIE,path='/',httponly=True,samesite='strict',secure=SECURE_COOKIE);return res
@app.get('/api/users')
def list_users(u=Depends(admin)):
    with db() as c:return [dict(r) for r in c.execute('SELECT username,role,active,created FROM users ORDER BY username')]
@app.post('/api/users')
def add_user(b:dict,u=Depends(admin)):
    name=username(b.get('username'));secret=password(b.get('password'))
    with db() as c:
        try:c.execute("INSERT INTO users(username,password_hash,role,created) VALUES(?,?,'user',?)",(name,encode(secret),now()))
        except sqlite3.IntegrityError:raise HTTPException(400,'Este nome de usuário já existe.')
        record(c,u,name,'user_created')
    return {'username':name}
@app.post('/api/users/{name}/password')
def reset_user(name,b:dict,u=Depends(admin)):
    secret=password(b.get('password'))
    with db() as c:
        c.execute('BEGIN IMMEDIATE');one(c,"SELECT username FROM users WHERE username=? AND role='user'",(name,));c.execute('UPDATE users SET password_hash=? WHERE username=?',(encode(secret),name));c.execute('DELETE FROM sessions WHERE username=?',(name,));c.execute('DELETE FROM login_limits WHERE key=?',('user:'+name,));record(c,u,name,'password_reset')
    return {'ok':True}
@app.post('/api/users/{name}/active')
def activate_user(name,b:dict,u=Depends(admin)):
    active=b.get('active')
    if type(active) is not bool:raise HTTPException(400,'Status inválido.')
    with db() as c:
        c.execute('BEGIN IMMEDIATE');one(c,"SELECT username FROM users WHERE username=? AND role='user'",(name,));c.execute('UPDATE users SET active=? WHERE username=?',(int(active),name));c.execute('DELETE FROM sessions WHERE username=?',(name,));record(c,u,name,'user_activated' if active else 'user_disabled')
    return {'ok':True}

import io, os, tempfile, sys, zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ['ESCRITURA_DATA']=tempfile.mkdtemp(prefix='escritura-test-');os.environ['ESCRITURA_PASSWORD']='test-only-password'
from fastapi.testclient import TestClient
from app import app
from engine import Book, Invalid
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Border, Side
import pytest
client=TestClient(app);client.headers.update({'X-Escritura':'1'});assert client.post('/api/login',json={'username':'contador','password':'test-only-password'}).status_code==200

def req(method,url,**kw):
    r=client.request(method,url,**kw);assert r.status_code==200,r.text;return r.json()
def setup(name):
    c=req('POST','/api/companies',json={'legal':name})['id'];b=req('POST',f'/api/companies/{c}/banks',json={'code':'8'})['id'];return c,b

def sample(entries):
    w=Workbook();s=w.active;s.title='Extrato';s['A1']='Extrato mensal';s.merge_cells('A1:E1');s.append([]);s.append(['Data','Histórico','Valor','Débito','Crédito','Observação']);s.freeze_panes='A4';s.auto_filter.ref='A3:F20';s.column_dimensions['B'].width=40;s.row_dimensions[4].height=27
    for h,a,d,c in entries:
        s.append(['10/01/2026',h,a,d,c,'=C'+str(s.max_row+1)+'*2']);i=s.max_row;s.cell(i,4).fill=PatternFill('solid',fgColor='DDEEDD');s.cell(i,5).font=Font(bold=True);s.cell(i,3).number_format='#,##0.00';s.cell(i,4).border=Border(bottom=Side(style='thin'))
    s.append(['10/01/2026','SALDO FINAL',1000,None,None,None]);other=w.create_sheet('Outra');other['A1']='=1+2';other['B2']='Intocado';b=io.BytesIO();w.save(b);return b.getvalue()

def process(c,b,raw,mode):
    j=req('POST',f'/api/upload/{c}/{b}',files={'file':('extrato.xlsx',raw)})['id'];i=req('GET',f'/api/jobs/{j}/inspect',params={'sheet':'Extrato'});assert i['header']==3;assert len(i['mapping'])==5
    p=req('POST',f'/api/jobs/{j}/process',json={'mode':mode,'sheet':'Extrato','header':i['header'],'mapping':i['mapping']});return j,p['rows']
def approve(j,rows,action='learn'):
    return req('POST',f'/api/jobs/{j}/approve',json={'decisions':[{'row':r['row'],'debit':r['debit'],'credit':r['credit'],'action':action} for r in rows]})

def test_end_to_end():
    c,b=setup('Empresa A');c2,b2=setup('Empresa B');b3=req('POST',f'/api/companies/{c}/banks',json={'code':'9'})['id']
    j,r=process(c,b,sample([('DÉBITO PACOTE SERVIÇOS',-150,2623,8),('PIX RECEBIDO CLIENTE',500,8,120),('TARIFA NÃO APROVADA',-20,2624,8)]),'learn');assert [x['status'] for x in r]==['candidate']*3;approve(j,r[:2]);assert len(req('GET',f'/api/rules/{c}/{b}'))==2
    raw=sample([('DÉBITO PACOTE SERVIÇOS FEV',-150,None,None),('PIX RECEBIDO CLIENTE',500,None,None),('TARIFA NÃO APROVADA',-20,None,None),('COMPRA NÃO IDENTIFICADA',-100,None,None),('PIX RECEBIDO CLIENTE',-100,None,None)])
    j,r=process(c,b,raw,'write');assert [x['status'] for x in r]==['suggested','suggested','pending','pending','pending'];assert (r[0]['debit'],r[0]['credit'])==('2623','8');assert (r[1]['debit'],r[1]['credit'])==('8','120')
    for cc,bb in [(c2,b2),(c,b3)]:
        _,rr=process(cc,bb,raw,'write');assert all(x['status']=='pending' for x in rr)
    approve(j,r[:2],'once');final=client.get(f'/api/jobs/{j}/download/final').content;original=client.get(f'/api/jobs/{j}/download/original').content;assert original==raw
    wo=load_workbook(io.BytesIO(raw));wf=load_workbook(io.BytesIO(final));assert wf.sheetnames==wo.sheetnames;assert wf['Extrato']['D4'].value==2623;assert wf['Extrato']['E4'].value==8;assert wf['Extrato']['D5'].value==8;assert wf['Extrato']['E5'].value==120;assert wf['Extrato']['D6'].value is None
    for s in wo:
        for row in s:
            for cell in row:
                other=wf[s.title][cell.coordinate];assert cell._style==other._style
                if (s.title,cell.coordinate) not in [('Extrato',x) for x in ('D4','E4','D5','E5')]:assert cell.value==other.value
    assert wf['Extrato'].auto_filter.ref==wo['Extrato'].auto_filter.ref;assert wf['Extrato'].merged_cells==wo['Extrato'].merged_cells
    with zipfile.ZipFile(io.BytesIO(raw)) as z,zipfile.ZipFile(io.BytesIO(final)) as zz:assert [x for x in z.namelist() if z.read(x)!=zz.read(x)]==['xl/worksheets/sheet1.xml']
    j,r=process(c,b,sample([('DÉBITO PACOTE SERVIÇOS',-150,2625,8)]),'learn');assert r[0]['status']=='conflict';assert req('GET',f'/api/rules/{c}/{b}')[1]['debit']=='2623' or any(x['debit']=='2623' for x in req('GET',f'/api/rules/{c}/{b}'));approve(j,r,'replace');assert any(x['debit']=='2625' and x['status']=='active' for x in req('GET',f'/api/rules/{c}/{b}'))

def test_bank_side_prefilled_for_pending_rows():
    c,b=setup('Pré-preenchimento bancário')
    j,rows=process(c,b,sample([('HISTÓRICO DESCONHECIDO',150,None,None),('OUTRA SAÍDA DESCONHECIDA',-75,None,None)]),'write')
    assert [r['status'] for r in rows]==['pending','pending']
    assert rows[0]['debit']=='8' and rows[0]['credit'] in ('',None)
    assert rows[1]['credit']=='8' and rows[1]['debit'] in ('',None)
    # A pendência continua sem aprovação automática: a contrapartida ainda é obrigatória.
    bad=client.post(f'/api/jobs/{j}/approve',json={'decisions':[{'row':rows[0]['row'],'action':'once','debit':rows[0]['debit'],'credit':rows[0]['credit']}]})
    assert bad.status_code==400
    approve(j,[],'once')
    final=load_workbook(io.BytesIO(client.get(f'/api/jobs/{j}/download/final').content))
    assert final['Extrato']['D4'].value is None and final['Extrato']['E5'].value is None



def test_resume_and_delete_job():
    c,b=setup('Retomar e remover')
    j,rows=process(c,b,sample([('HISTÓRICO PENDENTE',125,None,None)]),'write')
    resumed=req('GET',f'/api/jobs/{j}/review')
    assert resumed['id']==j and resumed['mode']=='write' and resumed['bank']=='8'
    assert resumed['rows']==rows and resumed['rows'][0]['debit']=='8'
    assert resumed['skipped']==1
    assert req('DELETE',f'/api/jobs/{j}')=={'ok':True}
    assert client.get(f'/api/jobs/{j}/review').status_code==404
    assert client.get(f'/api/jobs/{j}/download/original').status_code==404


def test_protection_and_formula():
    raw=sample([('PAGAMENTO',-10,None,None)]);book=Book(raw)
    with pytest.raises(Invalid):book.export('Extrato',{'F4':'8'})
    with pytest.raises(Invalid):book.export('Extrato',{'B1':'8'})
    with pytest.raises(Invalid):Book(b'not xlsx')

def test_auth_and_approval():
    assert TestClient(app).get('/api/companies').status_code==401
    c,b=setup('Empresa C');j,r=process(c,b,sample([('PAGAMENTO',-10,None,None)]),'write');bad=client.post(f'/api/jobs/{j}/approve',json={'decisions':[{'row':4,'action':'once','debit':'8','credit':'123'}]});assert bad.status_code==400;assert client.get(f'/api/jobs/{j}/download/final').status_code==404
    approve(j,[],'once');final=client.get(f'/api/jobs/{j}/download/final').content;assert load_workbook(io.BytesIO(final))['Extrato']['D4'].value is None

def test_manual_rules_and_conflicts():
    c,b=setup('Manual');url=f'/api/rules/{c}/{b}'
    r=req('POST',url,json={'history':'COPEL','sign':-1,'debit':'354','credit':'8'})
    assert client.post(url,json={'history':'COPEL','sign':-1,'debit':'8','credit':'354'}).status_code==400
    assert client.post(url,json={'history':'cópel','sign':-1,'debit':'354','credit':'8'}).status_code==400
    _,rows=process(c,b,sample([('PAGAMENTO CÓPEL 123',-100,None,None),('COPEL 456',100,None,None),('SCOPELAR',-100,None,None),('COPEL PAGAMENTO',-20,None,None)]),'write')
    assert [x['status'] for x in rows]==['suggested','pending','pending','suggested'];assert rows[0]['debit']=='354' and rows[0]['credit']=='8'
    j,rows=process(c,b,sample([('PAGAMENTO COPEL',-100,None,None)]),'write');approve(j,rows,'once');assert load_workbook(io.BytesIO(client.get(f'/api/jobs/{j}/download/final').content))['Extrato']['D4'].value==354
    c2,b2=setup('Isolamento manual');_,rows=process(c2,b2,sample([('COPEL',-100,None,None)]),'write');assert rows[0]['status']=='pending'
    req('POST',url,json={'history':'PAGAMENTO COPEL','sign':-1,'debit':'777','credit':'8'});_,rows=process(c,b,sample([('PAGAMENTO COPEL',-100,None,None)]),'write');assert rows[0]['status']=='conflict' and not rows[0].get('debit')
    req('POST','/api/rule/'+r['id'],json={'history':'ENERGIA','sign':1,'debit':'8','credit':'354'});_,rows=process(c,b,sample([('ENERGIA RECEBIDA',100,None,None)]),'write');assert rows[0]['debit']=='8' and rows[0]['credit']=='354'

def test_rule_text_exchange():
    c,b=setup('Exportacao');url=f'/api/rules/{c}/{b}'
    rid=req('POST',url,json={'history':'COPEL','sign':-1,'debit':'354','credit':'8'})['id']
    req('POST','/api/rule/'+rid,json={'status':'inactive'})
    j,rows=process(c,b,sample([('PIX CLIENTE',50,8,120)]),'learn');approve(j,rows)
    text=client.get(url+'/export').text;assert 'CONTEM|COPEL|NEGATIVO|354|8|INATIVA' in text and 'SIMILAR|PIX CLIENTE|POSITIVO|8|120|ATIVA' in text
    c2,b2=setup('Importacao');url2=f'/api/rules/{c2}/{b2}'
    preview=req('POST',url2+'/preview',json={'text':text})['rows'];assert all(x['state']=='ready' for x in preview);assert req('GET',url2)==[]
    req('POST',url2+'/import',json={'text':text,'lines':[x['line'] for x in preview]});assert len(req('GET',url2))==2
    assert all(x['state']=='duplicate' for x in req('POST',url2+'/preview',json={'text':text})['rows'])
    _,rows=process(c2,b2,sample([('COPEL',-100,None,None),('PIX CLIENTE',50,None,None)]),'write');assert [x['status'] for x in rows]==['pending','suggested']
    mixed='TIPO|TEXTO|SINAL|DEBITO|CREDITO|STATUS\nCONTEM|COPEL|NEGATIVO|354|8|ATIVA\nCONTEM|AGUA|NEGATIVO|8|200|ATIVA\nCONTEM|LUZ|NEGATIVO|300|8|ATIVA\nCONTEM|LUZ|NEGATIVO|301|8|ATIVA'
    preview=req('POST',url2+'/preview',json={'text':mixed})['rows'];assert [x['state'] for x in preview]==['ready','invalid','conflict','conflict']
    assert client.post(url2+'/import',json={'text':mixed,'lines':[2,3]}).status_code==400;assert len(req('GET',url2))==2
    req('POST',url2+'/import',json={'text':mixed,'lines':[2]});_,rows=process(c2,b2,sample([('COPEL FATURA',-100,None,None)]),'write');assert rows[0]['debit']=='354'
    assert req('POST',url2+'/preview',json={'text':mixed})['rows'][0]['state']=='duplicate'

def test_exact_learned_conflicts_with_keyword():
    c,b=setup('Conflito literal');url=f'/api/rules/{c}/{b}'
    j,rows=process(c,b,sample([('FATURA COPEL',-100,999,8)]),'learn');approve(j,rows)
    req('POST',url,json={'history':'COPEL','sign':-1,'debit':'354','credit':'8'})
    _,rows=process(c,b,sample([('FATURA COPEL',-100,None,None)]),'write');assert rows[0]['status']=='conflict'


def login_as(name,secret):
    c=TestClient(app);c.headers.update({'X-Escritura':'1'});r=c.post('/api/login',json={'username':name,'password':secret});assert r.status_code==200,r.text;assert 'HttpOnly' in r.headers['set-cookie'] and 'SameSite=strict' in r.headers['set-cookie'];return c

def test_user_isolation_all_accounting_routes():
    for name in ('alice','bruno'):
        req('POST','/api/users',json={'username':name,'password':'password-unique-'+name})
    a=login_as('alice','password-unique-alice');b=login_as('bruno','password-unique-bruno')
    assert a.get('/api/companies').json()==[] and b.get('/api/companies').json()==[]
    assert a.get('/api/users').status_code==403
    assert a.post('/api/users',json={'username':'intruso','password':'password-intruso'}).status_code==403
    c=a.post('/api/companies',json={'legal':'Empresa comum','owner':'bruno'}).json()['id'];bank=a.post(f'/api/companies/{c}/banks',json={'code':'8'}).json()['id']
    other=b.post('/api/companies',json={'legal':'Empresa comum'}).json()['id'];otherbank=b.post(f'/api/companies/{other}/banks',json={'code':'8'}).json()['id']
    assert [r['id'] for r in a.get('/api/companies').json()]==[c];assert [r['id'] for r in b.get('/api/companies').json()]==[other];assert c not in [r['id'] for r in client.get('/api/companies').json()]
    rule={'history':'COPEL','sign':-1,'debit':'354','credit':'8'};url=f'/api/rules/{c}/{bank}';rid=a.post(url,json=rule).json()['id'];assert a.get(url).json()[0]['actor']=='alice'
    raw=sample([('COPEL',-25,None,None)]);j=a.post(f'/api/upload/{c}/{bank}',files={'file':('extrato.xlsx',raw)}).json()['id'];i=a.get(f'/api/jobs/{j}/inspect',params={'sheet':'Extrato'}).json();payload={'mode':'write','sheet':'Extrato','header':i['header'],'mapping':i['mapping']};rows=a.post(f'/api/jobs/{j}/process',json=payload).json()['rows'];assert rows[0]['debit']=='354'
    decisions={'decisions':[{'row':rows[0]['row'],'action':'once','debit':'354','credit':'8'}]};assert a.post(f'/api/jobs/{j}/approve',json=decisions).status_code==200
    text='TIPO|TEXTO|SINAL|DEBITO|CREDITO|STATUS\nCONTEM|AGUA|NEGATIVO|355|8|ATIVA'
    checks=[('GET',f'/api/companies/{c}/banks',{}),('POST',f'/api/companies/{c}/banks',{'json':{'code':'9'}}),('GET',f'/api/companies/{c}/jobs',{}),('POST','/api/companies',{'json':{'id':c,'legal':'Ataque'}}),('DELETE',f'/api/companies/{c}',{}),('GET',f'/api/audit/{c}',{}),('GET',url,{}),('POST',url,{'json':rule}),('GET',url+'/export',{}),('POST',url+'/preview',{'json':{'text':text}}),('POST',url+'/import',{'json':{'text':text,'lines':[2]}}),('POST','/api/rule/'+rid,{'json':{'status':'deleted'}}),('POST',f'/api/upload/{c}/{bank}',{'files':{'file':('a.xlsx',raw)}}),('POST',f'/api/upload/{other}/{bank}',{'files':{'file':('a.xlsx',raw)}}),('GET',f'/api/jobs/{j}/inspect',{'params':{'sheet':'Extrato'}}),('POST',f'/api/jobs/{j}/process',{'json':payload}),('POST',f'/api/jobs/{j}/approve',{'json':decisions}),('GET',f'/api/jobs/{j}/download/original',{}),('GET',f'/api/jobs/{j}/download/final',{})]
    for outsider in (b,client):
        for method,path,kwargs in checks:
            r=outsider.request(method,path,**kwargs);assert r.status_code==404,(method,path,r.status_code,r.text)
    assert a.get(f'/api/jobs/{j}/download/original').content==raw;assert a.get(f'/api/jobs/{j}/download/final').status_code==200;assert a.get(url).json()[0]['status']=='active';assert all(x['actor']=='alice' for x in a.get(f'/api/audit/{c}').json())
    jb=b.post(f'/api/upload/{other}/{otherbank}',files={'file':('b.xlsx',raw)}).json()['id'];assert b.post(f'/api/jobs/{jb}/process',json=payload).json()['rows'][0]['status']=='pending'


def test_sessions_user_lifecycle_and_password():
    req('POST','/api/users',json={'username':'carla','password':'initial-password-carla'});u=login_as('carla','initial-password-carla');u2=login_as('carla','initial-password-carla')
    assert u.get('/api/me').json()=={'username':'carla','role':'user'};assert 'password_hash' not in str(req('GET','/api/users'))
    assert u.post('/api/companies',headers={'X-Escritura':'0'},json={'legal':'csrf'}).status_code==403
    c=u.post('/api/companies',json={'legal':'Empresa Carla'}).json()['id']
    token=u.cookies.get('escritura_session');assert u.post('/api/logout').status_code==200;assert u.get('/api/companies').status_code==401
    replay=TestClient(app);replay.cookies.set('escritura_session',token);assert replay.get('/api/companies').status_code==401
    assert u2.post('/api/me/password',json={'current':'errada','password':'new-password-carla'}).status_code==400
    assert u2.post('/api/me/password',json={'current':'initial-password-carla','password':'new-password-carla'}).status_code==200;assert u2.get('/api/me').status_code==401
    assert u2.post('/api/login',json={'username':'carla','password':'initial-password-carla'}).status_code==401
    u=login_as('carla','new-password-carla');req('POST','/api/users/carla/password',json={'password':'reset-password-carla'});assert u.get('/api/me').status_code==401
    u=login_as('carla','reset-password-carla');req('POST','/api/users/carla/active',json={'active':False});assert u.get('/api/me').status_code==401;assert u.post('/api/login',json={'username':'carla','password':'reset-password-carla'}).status_code==401
    req('POST','/api/users/carla/active',json={'active':True});u=login_as('carla','reset-password-carla');assert u.get('/api/companies').json()[0]['id']==c
    assert client.post('/api/users/contador/active',json={'active':False}).status_code==404;assert client.post('/api/users/contador/password',json={'password':'cannot-reset-admin'}).status_code==404
    from app import db
    with db() as conn:
        assert conn.execute("SELECT password_hash FROM users WHERE username='carla'").fetchone()[0]!='reset-password-carla';assert conn.execute('SELECT token_hash FROM sessions WHERE username=?',('carla',)).fetchone()[0]!=u.cookies.get('escritura_session')
        conn.execute("UPDATE sessions SET expires=0 WHERE username='carla'")
    assert u.get('/api/me').status_code==401


def test_legacy_database_migration(tmp_path):
    # Exact previous table layout, with related accounting data and archived company.
    import sqlite3, subprocess
    p=tmp_path/'base.sqlite3'
    with sqlite3.connect(p) as c:
        c.executescript('''CREATE TABLE companies(id TEXT PRIMARY KEY,legal TEXT NOT NULL,trade TEXT,cnpj TEXT,internal TEXT,active INTEGER DEFAULT 1);
        CREATE TABLE banks(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),code TEXT NOT NULL,label TEXT,active INTEGER DEFAULT 1,UNIQUE(company,code));
        CREATE TABLE rules(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),bank TEXT REFERENCES banks(id),history TEXT,normalized TEXT,sign INTEGER,debit TEXT,credit TEXT,status TEXT,created TEXT,approved TEXT,actor TEXT,origin TEXT,kind TEXT NOT NULL DEFAULT 'similar');
        CREATE TABLE jobs(id TEXT PRIMARY KEY,company TEXT REFERENCES companies(id),bank TEXT REFERENCES banks(id),name TEXT,original BLOB,sha TEXT,created TEXT,mode TEXT,sheet TEXT,header INTEGER,mapping TEXT,review TEXT,exported BLOB,status TEXT DEFAULT 'uploaded');
        CREATE TABLE audit(id INTEGER PRIMARY KEY,company TEXT,job TEXT,event TEXT,detail TEXT,actor TEXT,at TEXT);
        INSERT INTO companies(id,legal) VALUES('legacy','Empresa antiga'); INSERT INTO companies(id,legal,active) VALUES('archived','Arquivo',0);
        INSERT INTO banks(id,company,code) VALUES('bank','legacy','8'); INSERT INTO rules(id,company,bank,history,normalized,sign,debit,credit,status,kind) VALUES('rule','legacy','bank','COPEL','COPEL',-1,'354','8','active','contains');
        INSERT INTO jobs(id,company,bank,name,original,exported,status) VALUES('job','legacy','bank','antigo.xlsx',X'010203',X'040506','exported');
        INSERT INTO audit(company,event,actor) VALUES('legacy','old','contador');''')
    (tmp_path/'senha-local.txt').write_text('senha-antiga-local')
    env={**os.environ,'ESCRITURA_DATA':str(tmp_path)};env.pop('ESCRITURA_PASSWORD',None)
    code="""from app import app,db
from fastapi.testclient import TestClient
c=TestClient(app);c.headers.update({'X-Escritura':'1'});assert c.post('/api/login',json={'username':'contador','password':'senha-antiga-local'}).status_code==200
assert c.get('/api/companies').json()[0]['id']=='legacy'
assert c.get('/api/rules/legacy/bank').json()[0]['debit']=='354'
assert c.get('/api/jobs/job/download/original').content==bytes([1,2,3])
assert c.get('/api/jobs/job/download/final').content==bytes([4,5,6])
assert c.get('/api/audit/legacy').json()[0]['event']=='old'
with db() as conn: assert conn.execute("SELECT owner FROM companies WHERE id='archived'").fetchone()[0]=='contador'
"""
    for _ in range(2):subprocess.run([sys.executable,'-c',code],cwd=Path(__file__).resolve().parents[1],env=env,check=True,capture_output=True)


def test_login_page_and_footer():
    anon=TestClient(app);r=anon.get('/',follow_redirects=False);assert r.status_code==303 and r.headers['location']=='/login'
    r=anon.get('/login');assert r.status_code==200 and 'id="login-form"' in r.text and 'class="signature">Sone</strong>' in r.text
    r=client.get('/');assert r.status_code==200 and 'id="nav-users" hidden' in r.text and 'class="signature">Sone</strong>' in r.text
    assert client.get('/login',follow_redirects=False).status_code==303
    assert anon.post('/api/login',json={'username':'contador','password':'test-only-password'}).status_code==403

def test_processing_batch_api_is_company_scoped():
    c,b=setup('Lote unificado')
    created=req('POST','/api/batches',json={'company_id':c,'bank_id':b})
    assert created['status']=='created'
    detail=req('GET',f"/api/batches/{created['id']}")
    assert detail['document_count']==0 and detail['documents']==[]
    assert any(x['id']==created['id'] for x in req('GET','/api/batches',params={'company_id':c}))
    other,_=setup('Outra empresa para lote')
    assert client.post('/api/batches',json={'company_id':other,'bank_id':b}).status_code==400

def test_pdf_batch_upload_validates_stores_and_registers_every_page(tmp_path, monkeypatch):
    import fitz
    import app as app_module
    from document_storage import DocumentStorage
    from app import db

    company, bank = setup('Upload PDF seguro')
    batch = req('POST', '/api/batches', json={'company_id': company, 'bank_id': bank})
    doc = fitz.open()
    for index in range(2):
        page = doc.new_page()
        page.insert_text((72, 72), f'EXTRATO TESTE {index + 1}')
    raw = doc.tobytes()
    doc.close()

    storage = DocumentStorage(tmp_path / 'private-documents', max_bytes=100_000, max_pages=5)
    monkeypatch.setattr(app_module, 'PDF_STORAGE', storage)
    response = client.post(
        f"/api/batches/{batch['id']}/documents",
        files={'file': ('extrato.pdf', raw, 'application/pdf')},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['page_count'] == 2
    assert result['byte_size'] == len(raw)
    assert storage.verify(
        f"sha256/{result['sha256'][:2]}/{result['sha256']}.pdf",
        result['sha256'],
        len(raw),
    ).read_bytes() == raw

    with db() as conn:
        document = conn.execute(
            'SELECT * FROM ei_statement_documents WHERE id=?', (result['id'],)
        ).fetchone()
        assert document['storage_key'] == f"sha256/{result['sha256'][:2]}/{result['sha256']}.pdf"
        pages = conn.execute(
            'SELECT page_number,source_mode,processing_status FROM ei_document_pages '
            'WHERE document_id=? ORDER BY page_number',
            (result['id'],),
        ).fetchall()
        assert [tuple(row) for row in pages] == [
            (1, 'pending', 'pending'),
            (2, 'pending', 'pending'),
        ]

    bad = client.post(
        f"/api/batches/{batch['id']}/documents",
        files={'file': ('falso.pdf', b'not a pdf', 'application/pdf')},
    )
    assert bad.status_code == 400
    duplicate = client.post(
        f"/api/batches/{batch['id']}/documents",
        files={'file': ('copia.pdf', raw, 'application/pdf')},
    )
    assert duplicate.status_code == 400

def test_document_extraction_api_returns_conservative_review_and_preserves_retry(tmp_path, monkeypatch):
    import fitz
    import app as app_module
    from document_storage import DocumentStorage

    company, bank = setup('API de extração PDF')
    batch = req('POST', '/api/batches', json={'company_id': company, 'bank_id': bank})
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), 'EXTRATO BANCARIO - DOCUMENTO DE TESTE')
    raw = doc.tobytes()
    doc.close()
    storage = DocumentStorage(tmp_path / 'private-documents')
    monkeypatch.setattr(app_module, 'PDF_STORAGE', storage)

    upload = client.post(
        f"/api/batches/{batch['id']}/documents",
        files={'file': ('extrato.pdf', raw, 'application/pdf')},
    )
    assert upload.status_code == 200, upload.text
    document_id = upload.json()['id']

    first = client.post(f'/api/documents/{document_id}/extraction-runs')
    assert first.status_code == 200, first.text
    first_result = first.json()
    assert first_result['status'] == 'review_required', 'failure_code=' + str(first_result['metrics'].get('failure_code'))
    first_run = first_result['extraction_run_id']

    detail = client.get(f'/api/documents/{document_id}')
    assert detail.status_code == 200
    assert 'storage_key' not in detail.json()
    pages = client.get(f'/api/documents/{document_id}/pages')
    assert pages.status_code == 200
    assert pages.json()[0]['processing_status'] == 'processed'
    first_run_pages = client.get(
        f'/api/documents/{document_id}/pages',
        params={'extraction_run_id': first_run},
    )
    assert first_run_pages.status_code == 200
    assert first_run_pages.json()[0]['source_mode'] == 'digital_text'

    second = client.post(f'/api/documents/{document_id}/extraction-runs')
    assert second.status_code == 200, second.text
    assert second.json()['extraction_run_id'] != first_run
    transactions = client.get(f'/api/documents/{document_id}/transactions')
    assert transactions.status_code == 200
    assert transactions.json()['extraction_run_id'] == second.json()['extraction_run_id']
    historical_transactions = client.get(
        f'/api/documents/{document_id}/transactions',
        params={'extraction_run_id': first_run},
    )
    assert historical_transactions.status_code == 200
    assert historical_transactions.json()['extraction_run_id'] == first_run
    runs = client.get(f'/api/documents/{document_id}/extraction-runs')
    assert runs.status_code == 200
    assert len(runs.json()) == 2
    issues = client.get(f'/api/documents/{document_id}/issues')
    assert issues.status_code == 200
    assert issues.json()['extraction_run_id'] == second.json()['extraction_run_id']

def test_document_and_extraction_apis_enforce_user_ownership():
    import fitz

    req('POST', '/api/users', json={'username':'doc_owner','password':'password-doc-owner'})
    req('POST', '/api/users', json={'username':'doc_intruder','password':'password-doc-intruder'})
    owner = login_as('doc_owner', 'password-doc-owner')
    intruder = login_as('doc_intruder', 'password-doc-intruder')

    company = owner.post('/api/companies', json={'legal':'Empresa do proprietário'}).json()['id']
    bank = owner.post(f'/api/companies/{company}/banks', json={'code':'8'}).json()['id']
    batch = owner.post('/api/batches', json={'company_id':company,'bank_id':bank}).json()
    pdf = fitz.open()
    pdf.new_page().insert_text((72,72),'EXTRATO TESTE')
    raw = pdf.tobytes()
    pdf.close()
    uploaded = owner.post(
        f"/api/batches/{batch['id']}/documents",
        files={'file':('extrato.pdf',raw,'application/pdf')},
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()['id']

    protected_paths = [
        f'/api/documents/{document_id}',
        f'/api/documents/{document_id}/pages',
        f'/api/documents/{document_id}/transactions',
        f'/api/documents/{document_id}/issues',
        f'/api/documents/{document_id}/extraction-runs',
    ]
    for path in protected_paths:
        assert intruder.get(path).status_code == 404
    assert intruder.post(
        f'/api/documents/{document_id}/extraction-runs'
    ).status_code == 404
    assert owner.get(f'/api/documents/{document_id}').status_code == 200

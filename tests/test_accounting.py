"""Phase 4 regression: synthetic charts and documents, no real customer data."""
import hashlib
from decimal import Decimal
import pytest
from accounting import AccountingService, AccountingError, parse_pdc, migrate_accounting
from storage import migrate
from ai_recovery import migrate_ai_schema
from orchestration import BatchService
import sqlite3


def pdc(*accounts, encoding='utf-8'):
    def row(record, values):
        fields=['']*21;fields[0]=record;fields[13:17]=values
        return '\t'.join(fields)
    return ('\r\n'.join([row('1',['','','',''])]+[row('2',a) for a in accounts])+'\r\n').encode(encoding)

STANDARD=(('8','11101','Banco','A'),('120','31101','Receita','A'),('354','41101','Energia elétrica','A'),('355','41102','Tarifa','A'),('999','41','Despesas','S'))

@pytest.fixture
def conn():
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
    c.executescript('''CREATE TABLE users(username TEXT PRIMARY KEY);CREATE TABLE companies(id TEXT PRIMARY KEY,owner TEXT,active INTEGER);
    CREATE TABLE banks(id TEXT PRIMARY KEY,company TEXT,code TEXT,active INTEGER);
    CREATE TABLE rules(id TEXT PRIMARY KEY,company TEXT,bank TEXT,history TEXT,normalized TEXT,sign INTEGER,debit TEXT,credit TEXT,status TEXT,kind TEXT);
    INSERT INTO users VALUES('alice'),('bob');INSERT INTO companies VALUES('c','alice',1),('c2','alice',1),('c3','bob',1);
    INSERT INTO banks VALUES('b','c','8',1),('b2','c','8',1),('b3','c2','8',1),('b4','c3','8',1);''')
    migrate(c);migrate_ai_schema(c);migrate_accounting(c);migrate_accounting(c)
    yield c
    c.close()

def chart(c, company='c', actor='alice', raw=None):
    raw=raw or pdc(*STANDARD)
    with c:return AccountingService(c,actor).activate(company,raw,'utf-8-sig',hashlib.sha256(raw).hexdigest())['id']

def document(c, suffix='1', company='c', bank='b', actor='alice', status='reconciled', rows=None, content=None):
    rows=rows or [('PIX CLIENTE 001','20.00'),('TARIFA','-3.00')]
    batch=BatchService(c).create(company,bank,actor);doc=BatchService(c).add_document(batch,actor,'fixture.pdf',content or suffix.encode(),'fixture','application/pdf')
    run='run-'+suffix;c.execute('UPDATE ei_statement_documents SET status=? WHERE id=?',(status,doc));c.execute("INSERT INTO ei_extraction_runs(id,document_id,method,status,started_at) VALUES(?,?,'specialized','completed','2026-12-01')",(run,doc))
    ids=[]
    for i,(desc,amount) in enumerate(rows):
        tid=f'{suffix}-{i}';ids.append(tid);c.execute('''INSERT INTO ei_extracted_transactions(id,document_id,extraction_run_id,source_order,transaction_date,original_description,amount_decimal,currency,direction,source_page,extraction_origin)
        VALUES(?,?,?,?,?,?,?,'BRL',?,1,'digital_text')''',(tid,doc,run,i,'2026-12-01',desc,amount,'credit' if Decimal(amount)>0 else 'debit'))
    c.commit();return doc,run,ids

def decision(tx, debit='8',credit='120', amount='20.00', mode='approve_once'):
    return {'transaction_id':tx,'mode':mode,'lines':[{'side':'debit','account':debit,'amount':amount},{'side':'credit','account':credit,'amount':amount}]}

def approve(c, doc, chart_id, run, *ds):
    with c:return AccountingService(c,'alice').approve(doc,chart_id,run,list(ds))

def test_pdc_preserves_identifiers_types_and_encoding():
    raw=pdc(('008','11101','Banco','A'),('9','11','Patrimônio','S'),encoding='cp1252');p=parse_pdc(raw,'cp1252')
    assert not p['errors'] and p['non_account_count']==1 and p['analytical_count']==p['synthetic_count']==1
    assert p['accounts'][0]['reduced_code']=='008' and p['accounts'][0]['classification_code']=='11101'
    assert 'Patrimônio' in p['accounts'][1]['raw_record'];assert p['sha256']==hashlib.sha256(raw).hexdigest()
    with pytest.raises(AccountingError):parse_pdc(raw,'utf-8-sig')

@pytest.mark.parametrize('raw',[pdc(('8','11','A','A'),('8','12','B','A')),pdc(('8','11','A','X')),pdc(('0','11','A','A')),b'3\tbad',b''])
def test_invalid_chart_cannot_activate(conn,raw):
    s=AccountingService(conn,'alice');old=chart(conn)
    with pytest.raises(AccountingError):
        with conn:s.activate('c',raw,'utf-8-sig',hashlib.sha256(raw).hexdigest())
    assert s.charts('c')[0]['id']==old


def test_chart_versioning_idempotence_and_ownership(conn):
    s=AccountingService(conn,'alice');first=chart(conn);assert chart(conn)==first
    with pytest.raises(AccountingError):s.activate('c',pdc(*STANDARD),'utf-8-sig','incorrect')
    second=chart(conn,raw=pdc(*STANDARD,('356','41103','Outras','A')))
    assert second!=first and [r['active'] for r in s.charts('c')]==[1,0]
    assert len(s.accounts('c',first))==5
    assert conn.execute('SELECT original FROM ei_chart_versions WHERE id=?',(first,)).fetchone()[0]==pdc(*STANDARD)
    with pytest.raises(AccountingError):AccountingService(conn,'bob').accounts('c',first)
    with pytest.raises(AccountingError):s.accounts('c2',first)
    assert [r[0] for r in conn.execute('SELECT version FROM schema_migrations ORDER BY version')]==[1,2,3,4,5,6]


def test_approve_once_does_not_learn_and_source_unchanged(conn):
    ch=chart(conn);doc,run,ids=document(conn);s=AccountingService(conn,'alice');before=[dict(r) for r in conn.execute('SELECT * FROM ei_extracted_transactions')]
    assert s.suggestions(doc,ch)['items'][0]['status']=='pending'
    approve(conn,doc,ch,run,decision(ids[0]));assert s.memory('c','b')==[]
    assert s.suggestions(doc,ch)['items'][0]['status']=='approved'
    assert [dict(r) for r in conn.execute('SELECT * FROM ei_extracted_transactions')]==before
    assert conn.execute('SELECT chart_version_id FROM ei_accounting_entries').fetchone()[0]==ch


def test_learn_and_reuse_scoped_by_company_bank_and_sign(conn):
    ch=chart(conn);ch2=chart(conn,'c2');doc,run,ids=document(conn)
    approve(conn,doc,ch,run,decision(ids[0],mode='approve_and_learn'))
    s=AccountingService(conn,'alice');assert len(s.memory('c','b'))==1
    for suffix,co,bank,chart_id,expected in [('2','c','b',ch,'suggested'),('3','c','b2',ch,'pending'),('4','c2','b3',ch2,'pending')]:
        d,r,t=document(conn,suffix,co,bank);assert s.suggestions(d,chart_id)['items'][0]['status']==expected
        if suffix=='2':approve(conn,d,ch,r,decision(t[0]));assert s.memory('c','b')[0]['reuse_count']==1
    d,r,t=document(conn,'5',rows=[('PIX CLIENTE 001','-20.00'),('PIX CLIENTE 002','20.00')]);assert [i['status'] for i in s.suggestions(d,ch)['items']]==['pending','pending']


def test_legacy_keyword_conflict_and_similarity(conn):
    ch=chart(conn);doc,run,ids=document(conn);s=AccountingService(conn,'alice')
    approve(conn,doc,ch,run,decision(ids[0],mode='approve_and_learn'))
    conn.execute("INSERT INTO rules VALUES('r','c','b','PIX','PIX',1,'8','354','active','contains')")
    d,r,t=document(conn,'2');assert s.suggestions(d,ch)['items'][0]['status']=='conflict'
    conn.execute("DELETE FROM rules");d,r,t=document(conn,'3',rows=[('PIX CLIENTES 001','20.00')]);assert s.suggestions(d,ch)['items'][0]['status']=='review'


@pytest.mark.parametrize('change', ['synthetic','unknown','wrong_direction','fraction','unbalanced','zero','foreign_tx','malformed'])
def test_approval_rejects_invalid_entries_atomically(conn,change):
    ch=chart(conn);doc,run,ids=document(conn);a=decision(ids[0]);b=decision(ids[1],'354','8','3.00')
    if change=='synthetic':b['lines'][0]['account']='999'
    if change=='unknown':b['lines'][0]['account']='1234'
    if change=='wrong_direction':b['lines'][0]['account']='8';b['lines'][1]['account']='354'
    if change=='fraction':b['lines'][0]['amount']='3.001'
    if change=='unbalanced':b['lines'][0]['amount']='2.99'
    if change=='zero':b['lines'][0]['amount']='0'
    if change=='foreign_tx':b['transaction_id']='unknown'
    if change=='malformed':b['lines'][0]['side']=[]
    with pytest.raises(AccountingError):approve(conn,doc,ch,run,a,b)
    assert conn.execute('SELECT COUNT(*) FROM ei_accounting_entries').fetchone()[0]==0
    assert conn.execute('SELECT COUNT(*) FROM ei_accounting_entry_lines').fetchone()[0]==0


def test_split_uses_exact_decimal_and_cannot_learn(conn):
    ch=chart(conn);doc,run,ids=document(conn);d=decision(ids[0]);d['lines']=[{'side':'debit','account':'8','amount':'20.00'},{'side':'credit','account':'120','amount':'19.99'},{'side':'credit','account':'354','amount':'0.01'}]
    d['mode']='approve_and_learn'
    with pytest.raises(AccountingError):approve(conn,doc,ch,run,d)
    d['mode']='approve_once';approve(conn,doc,ch,run,d)
    assert [r[0] for r in conn.execute('SELECT amount_decimal FROM ei_accounting_entry_lines ORDER BY line_order')]==['20.00','19.99','0.01']


def test_duplicate_approval_and_pdf_rejected(conn):
    ch=chart(conn);doc,run,ids=document(conn);approve(conn,doc,ch,run,decision(ids[0]))
    with pytest.raises(AccountingError):approve(conn,doc,ch,run,decision(ids[0]))
    d,r,t=document(conn,'2',content=b'1')
    with pytest.raises(AccountingError):approve(conn,d,ch,r,decision(t[0]))


def test_stale_chart_run_unreconciled_and_ai_candidate(conn):
    ch=chart(conn);doc,run,ids=document(conn);s=AccountingService(conn,'alice');new=chart(conn,raw=pdc(*STANDARD,('356','41103','Outras','A')))
    with pytest.raises(AccountingError):approve(conn,doc,ch,run,decision(ids[0]))
    with pytest.raises(AccountingError):approve(conn,doc,new,'stale',decision(ids[0]))
    conn.execute("UPDATE ei_statement_documents SET status='incomplete' WHERE id=?",(doc,))
    with pytest.raises(AccountingError):s.suggestions(doc,new)
    conn.execute("UPDATE ei_statement_documents SET status='reconciled' WHERE id=?",(doc,));conn.execute("UPDATE ei_extracted_transactions SET is_candidate=1 WHERE id=?",(ids[0],));conn.commit()
    with pytest.raises(AccountingError):approve(conn,doc,new,run,decision(ids[0]))


def test_revocation_disables_memory_and_retains_audit(conn):
    ch=chart(conn);doc,run,ids=document(conn);s=AccountingService(conn,'alice');entry=approve(conn,doc,ch,run,decision(ids[0],mode='approve_and_learn'))['entry_ids'][0]
    with conn:s.revoke(doc,entry,'Correção contábil')
    assert s.memory('c','b')[0]['active']==0 and s.suggestions(doc,ch)['items'][0]['status']=='pending'
    assert conn.execute('SELECT decision_status FROM ei_accounting_entries WHERE id=?',(entry,)).fetchone()[0]=='superseded'
    assert conn.execute("SELECT COUNT(*) FROM ei_audit_events WHERE event_type='accounting_revoked'").fetchone()[0]==1
    approve(conn,doc,ch,run,decision(ids[0],credit='354',mode='approve_and_learn'))
    assert len(s.memory('c','b'))==2


def test_no_cross_user_access(conn):
    ch=chart(conn);doc,run,ids=document(conn);s=AccountingService(conn,'bob')
    with pytest.raises(AccountingError):s.suggestions(doc,ch)
    with pytest.raises(AccountingError):s.approve(doc,ch,run,[decision(ids[0])])
    with pytest.raises(AccountingError):s.memory('c','b')


def group_payload(review, ids):
    return [{'transaction_id':t['id'],**{k:t[k] for k in ('debit','credit','amount_decimal','reason','rule_ids')}} for t in review['items'] if t['id'] in ids]


def test_phase5_group_approval_preserves_entries_and_does_not_learn(conn):
    ch=chart(conn);doc,run,ids=document(conn,rows=[('PIX CLIENTE 001','20.00'),('PIX CLIENTE 001','11.00'),('PIX CLIENTE 001','4.00')]);approve(conn,doc,ch,run,decision(ids[0],mode='approve_and_learn'))
    service=AccountingService(conn,'alice');review=service.suggestions(doc,ch);payload=group_payload(review,ids[1:]);assert len(payload)==2
    with conn: result=service.approve_group(doc,ch,run,payload)
    assert len(result['entry_ids'])==2 and len(set(result['entry_ids']))==2
    assert [r['status'] for r in service.suggestions(doc,ch)['items']]==['approved']*3
    assert conn.execute('SELECT COUNT(*) FROM ei_approved_memory').fetchone()[0]==1
    assert sorted(r[0] for r in conn.execute("SELECT l.amount_decimal FROM ei_accounting_entry_lines l JOIN ei_accounting_entries e ON e.id=l.entry_id WHERE l.side='debit'"))==['11.00','20.00','4.00']

@pytest.mark.parametrize('mutation',['stale_amount','changed_account','rule_change','duplicate','stale_run','malformed_rules','different_description'])
def test_phase5_group_rejects_invalid_atomically(conn,mutation):
    ch=chart(conn);doc,run,ids=document(conn,rows=[('PIX CLIENTE 001','20.00'),('PIX CLIENTE 001','11.00'),('PIX CLIENTE 001','4.00')]);approve(conn,doc,ch,run,decision(ids[0],mode='approve_and_learn'))
    service=AccountingService(conn,'alice');payload=group_payload(service.suggestions(doc,ch),ids[1:]);assert len(payload)==2
    if mutation=='stale_amount':payload[1]['amount_decimal']='5.00'
    elif mutation=='changed_account':payload[1]['credit']='354'
    elif mutation=='rule_change':
        conn.execute('UPDATE ei_approved_memory SET active=0');conn.commit()
    elif mutation=='duplicate':payload[1]=payload[0]
    elif mutation=='stale_run':run='stale'
    elif mutation=='malformed_rules':payload[1]['rule_ids']={'x':1}
    elif mutation=='different_description':
        conn.execute("UPDATE ei_extracted_transactions SET original_description='PIX CLIENTE 002' WHERE id=?",(ids[2],));conn.commit()
    with pytest.raises(AccountingError),conn:service.approve_group(doc,ch,run,payload)
    assert conn.execute("SELECT COUNT(*) FROM ei_accounting_entries WHERE decision_status='approved'").fetchone()[0]==1

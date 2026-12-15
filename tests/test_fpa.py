import sqlite3, hashlib
from pathlib import Path
import pytest
from accounting import AccountingService, migrate_accounting
from storage import migrate
from ai_recovery import migrate_ai_schema
from orchestration import BatchService
import fpa

@pytest.fixture
def db():
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
    c.executescript('''CREATE TABLE users(username TEXT PRIMARY KEY);CREATE TABLE companies(id TEXT PRIMARY KEY,owner TEXT,active INTEGER);CREATE TABLE banks(id TEXT PRIMARY KEY,company TEXT,code TEXT,label TEXT,active INTEGER);CREATE TABLE jobs(id TEXT PRIMARY KEY,company TEXT,status TEXT);CREATE TABLE rules(id TEXT PRIMARY KEY,company TEXT,bank TEXT,history TEXT,normalized TEXT,sign INTEGER,debit TEXT,credit TEXT,status TEXT,kind TEXT);INSERT INTO users VALUES('alice'),('bob');INSERT INTO companies VALUES('c','alice',1),('other','bob',1);INSERT INTO banks VALUES('b','c','8','Banco 1',1),('b2','c','9','Banco 2',1),('b3','other','8','Outro',1);''')
    migrate(c);migrate_ai_schema(c);migrate_accounting(c);fpa.migrate(c);fpa.migrate(c)
    yield c;c.close()

def makechart(c):
    accounts=[('1','1','ATIVO','S'),('2','11','CAIXA E EQUIVALENTES DE CAIXA','S'),('8','111','Banco 1','A'),('9','111','Banco 2','A'),('10','12','CLIENTES','S'),('11','121','Cliente A','A'),('20','2','PASSIVO','S'),('21','21','FORNECEDORES','S'),('22','211','Fornecedor A','A'),('30','3','RECEITAS OPERACIONAIS','S'),('31','311','Vendas','A'),('32','32','(-) DEDUÇÕES DA RECEITA BRUTA','S'),('33','321','Impostos','A'),('40','4','DESPESAS OPERACIONAIS','S'),('41','411','Energia','A'),('42','42','CUSTO DAS MERCADORIAS VENDIDAS','S'),('43','421','CMV','A'),('50','5','RECEITAS FINANCEIRAS','S'),('51','511','Juros','A'),('60','6','DESCONHECIDO','A')]
    lines=[]
    for a in accounts:
        fields=['']*21;fields[0]='2';fields[13:17]=a;lines.append('\t'.join(fields))
    raw='\n'.join(lines).encode();return AccountingService(c,'alice').activate('c',raw,'utf-8-sig',hashlib.sha256(raw).hexdigest())['id']

def doc(c,tag,day,amounts,bank='b',actor='alice',company='c',status='reconciled'):
    s=BatchService(c);batch=s.create(company,bank,actor);d=s.add_document(batch,actor,tag+'.pdf',tag.encode(),'fixture','application/pdf');r='r'+tag
    c.execute('UPDATE ei_statement_documents SET status=?,statement_start=?,statement_end=? WHERE id=?',(status,day,day,d));c.execute("INSERT INTO ei_extraction_runs(id,document_id,method,status,started_at) VALUES(?,?,'specialized','completed','2026-12-01')",(r,d));ids=[]
    for i,a in enumerate(amounts):
        tid=tag+str(i);ids.append(tid);c.execute('''INSERT INTO ei_extracted_transactions(id,document_id,extraction_run_id,source_order,transaction_date,original_description,amount_decimal,direction,source_page,extraction_origin) VALUES(?,?,?,?,?,?,?,?,1,'digital_text')''',(tid,d,r,i,day,'Movimento '+tid,a,'debit' if a.startswith('-') else 'credit'))
    c.commit();return d,r,ids

def approve(c,ch,d,r,ids,parts):
    decisions=[]
    for tid,lines in zip(ids,parts):
        if not lines:continue
        decisions.append({'transaction_id':tid,'mode':'approve_once','lines':[{'side':side,'account':code,'amount':a} for side,code,a in lines]})
    with c:AccountingService(c,'alice').approve(d,ch,r,decisions)

def pair(debit,credit,a):return [('debit',debit,a),('credit',credit,a)]

def test_result_cash_drill_and_transfer(db):
    ch=makechart(db);d,r,ids=doc(db,'dec','2026-12-01',['100.00','-40.00','-10.00','50.00','-20.00','-30.00','7.00','3.00','-2.00'])
    approve(db,ch,d,r,ids,[pair('8','31','100'),pair('43','8','40'),[('debit','41','6'),('debit','33','4'),('credit','8','10')],pair('8','11','50'),pair('22','8','20'),pair('9','8','30'),None,pair('8','51','3'),pair('60','8','2')]);d2,r2,ids2=doc(db,'otherbank','2026-12-02',['30.00'],bank='b2');approve(db,ch,d2,r2,ids2,[pair('9','8','30')])
    a=fpa.report(db,'alice','c','2026-12-01','2026-12-31');s=a['summary'];assert s['count']==10 and s['approved']==9
    assert (s['net_revenue'],s['cost'],s['opex'],s['operating_result'],s['result'])==('9600','4000','600','5000','5300')
    assert (s['inflow'],s['outflow'],s['net_cash'])==('19000','10200','8800')
    assert (s['transfer_in'],s['transfer_out'],s['customer_receipts'],s['supplier_payments'],s['unknown_lines'])==('3000','3000','5000','2000',1)
    for metric in ('result','net_revenue','cost_expenses','inflow','outflow','net_cash','customer_receipts','supplier_payments'):
        detail=fpa.report(db,'alice','c',metric=metric);assert detail['contribution']==s[metric]
    assert fpa.report(db,'alice','c',metric='transfer')['contribution']=='6000'
    assert fpa.report(db,'alice','c',account=ch+':41',metric='account_net')['contribution']=='600'
    assert fpa.report(db,'alice','c',bank='b2')['summary']['result']=='0'

def test_no_approval_null_overlap_and_scope(db):
    makechart(db);doc(db,'a','2026-12-01',['10.00']);doc(db,'b','2026-12-01',['10.00']);doc(db,'c','2026-12-02',['5.00']);doc(db,'foreign','2026-12-02',['999.00'],bank='b3',actor='bob',company='other')
    s=fpa.report(db,'alice','c');assert len(s['excluded'])==2 and s['summary']['inflow']=='500' and s['summary']['result'] is None
    with pytest.raises(fpa.FPAError):fpa.report(db,'alice','other')
    with pytest.raises(fpa.FPAError):fpa.report(db,'alice','c',bank='b3')
    with pytest.raises(fpa.FPAError):fpa.report(db,'alice','c',start='2026-02-30')

def test_monthly_comparison_balances_version_and_mapping(db):
    ch=makechart(db);d,r,ids=doc(db,'nov','2026-11-30',['80.00']);approve(db,ch,d,r,ids,[pair('8','31','80')]);d2,r2,ids2=doc(db,'dec','2026-12-31',['100.00']);approve(db,ch,d2,r2,ids2,[pair('8','31','100')]);
    for idx,dd,rr,day,amt in [('p',d,r,'2026-11-30','80.00'),('q',d2,r2,'2026-12-31','180.00')]:db.execute("INSERT INTO ei_balance_checkpoints(id,document_id,extraction_run_id,checkpoint_date,amount_decimal,checkpoint_type) VALUES(?,?,?,?,?,'closing')",(idx,dd,rr,day,amt))
    db.commit();s=fpa.report(db,'alice','c','2026-12-01','2026-12-31',view='monthly');assert s['previous']['result']=='8000' and s['summary']['result']=='10000' and len(s['trend'])==2;assert s['snapshots'][-1]['amount']=='18000'
    before=db.execute('SELECT * FROM ei_accounting_entry_lines').fetchall();fpa.save_mapping(db,'alice','c',ch,'31','customer');assert fpa.report(db,'alice','c')['summary']['result']=='0';assert db.execute('SELECT * FROM ei_accounting_entry_lines').fetchall()==before
    fpa.save_mapping(db,'alice','c',ch,'31',None);assert fpa.report(db,'alice','c')['summary']['result']=='18000'
    with pytest.raises(fpa.FPAError):fpa.save_mapping(db,'alice','c',ch,'8','revenue')
    with pytest.raises(fpa.FPAError):fpa.save_mapping(db,'bob','c',ch,'31','customer')

def test_revocation_and_superseded_run(db):
    ch=makechart(db);d,r,ids=doc(db,'a','2026-12-01',['10.00']);approve(db,ch,d,r,ids,[pair('8','31','10')]);e=db.execute('SELECT id FROM ei_accounting_entries').fetchone()[0];AccountingService(db,'alice').revoke(d,e,'Teste de reversão');assert fpa.report(db,'alice','c')['summary']['result'] is None
    db.execute("INSERT INTO ei_extraction_runs(id,document_id,method,status,started_at) VALUES('latest',?,'specialized','failed','2026-12-02')",(d,));assert fpa.report(db,'alice','c')['summary']['count']==0

def test_conflicting_snapshot_not_guessed(db):
    makechart(db);d,r,ids=doc(db,'a','2026-12-01',['10.00']);
    for i,v in enumerate(['10.00','11.00']):db.execute("INSERT INTO ei_balance_checkpoints(id,document_id,extraction_run_id,checkpoint_date,amount_decimal,checkpoint_type) VALUES(?,?,?,?,?,'closing')",(str(i),d,r,'2026-12-01',v))
    s=fpa.report(db,'alice','c');assert s['balance_conflicts']==1 and not s['snapshots']

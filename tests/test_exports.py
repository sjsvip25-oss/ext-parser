import hashlib,json
import pytest
from accounting import AccountingService,AccountingError
from test_fpa import db,makechart,doc,approve,pair
import exports

@pytest.fixture
def setup(db):
    db.execute('ALTER TABLE companies ADD COLUMN cnpj TEXT');db.execute("UPDATE companies SET cnpj='11.222.333/0001-81' WHERE id='c'");exports.migrate(db);exports.migrate(db);ch=makechart(db);db.commit();return db,ch

def generate(c,ids=None,bank=None,transfer=False):
    p=exports.preview(c,'alice','c','2026-12-01','2026-12-31',bank)
    ids=ids or [r['entry_id'] for r in p['rows'] if not r.get('blocked')]
    with c:return exports.create(c,'alice','c',dict(start=p['start'],end=p['end'],bank=bank,entry_ids=ids,token=p['token'],confirm_transfers=transfer))

def test_simple_and_both_split_directions(setup):
    c,ch=setup;d,r,ids=doc(c,'a','2026-12-01',['100.00','-30.00','50.00','9.00']);c.execute("UPDATE ei_extracted_transactions SET original_description='=HISTÓRICO | TESTE' WHERE id=?",(ids[0],));approve(c,ch,d,r,ids,[pair('8','31','100'),[('debit','41','20'),('debit','43','10'),('credit','8','30')],[('debit','8','50'),('credit','31','40'),('credit','51','10')],None]);p=exports.preview(c,'alice','c','2026-12-01','2026-12-31');assert p['counts']['pending_or_invalid']==1;assert {x['type'] for x in p['rows']}=={'X','C','D'}
    b=generate(c);row=exports.get_batch(c,'alice','c',b);s=json.loads(row['snapshot']);assert (row['entry_count'],row['pair_count'],row['total_cents'])==(3,5,'18000');assert b'|0000|11222333000181|\r\n' in row['txt'];assert 'HISTÓRICO TESTE' in row['txt'].decode('cp1252');exports.validate_txt(row['txt'],s);exports.validate_xlsx(row['xlsx'],s);assert exports.digest(row['txt'])==row['txt_sha'];assert exports.preview(c,'alice','c','2026-12-01','2026-12-31')['counts']['already_exported']==3
    with pytest.raises(exports.ExportError):exports.validate_txt(row['txt'].replace(b'100,00',b'100,01'),s)
    with pytest.raises(exports.ExportError):exports.get_batch(c,'bob','c',b)
    with pytest.raises(AccountingError):AccountingService(c,'alice').revoke(d,s['rows'][0]['entry_id'],'teste')
    with c:assert exports.transition(c,'alice','c',b,'confirm',None)=='confirmed';assert exports.transition(c,'alice','c',b,'cancel','Estornado externamente')=='cancelled'
    assert exports.get_batch(c,'alice','c',b)['txt']==row['txt'];assert generate(c)!=b

def test_stale_preview_and_duplicate_selection(setup):
    c,ch=setup;d,r,ids=doc(c,'a','2026-12-01',['10.00']);approve(c,ch,d,r,ids,[pair('8','31','10')]);p=exports.preview(c,'alice','c','2026-12-01','2026-12-31');i=p['rows'][0]['entry_id'];body=dict(start=p['start'],end=p['end'],entry_ids=[i,i],token=p['token'])
    with pytest.raises(exports.ExportError):exports.create(c,'alice','c',body)
    body['entry_ids']=[i];generate(c)
    with pytest.raises(exports.ExportError):exports.create(c,'alice','c',body)
    assert len(exports.list_batches(c,'alice','c'))==1

def test_transfer_guard_and_overlap(setup):
    c,ch=setup;d,r,ids=doc(c,'a','2026-12-01',['-30.00']);approve(c,ch,d,r,ids,[pair('9','8','30')]);d2,r2,ids2=doc(c,'b','2026-12-01',['30.00'],bank='b2');approve(c,ch,d2,r2,ids2,[pair('9','8','30')]);p=exports.preview(c,'alice','c','2026-12-01','2026-12-31');assert all(r['transfer'] for r in p['rows']);
    with pytest.raises(exports.ExportError):generate(c,transfer=True)
    with pytest.raises(exports.ExportError):generate(c,bank='b')
    generate(c,bank='b',transfer=True)
    with pytest.raises(exports.ExportError):generate(c,bank='b2',transfer=True)
    doc(c,'overlap','2026-12-01',['2.00'],bank='b2');p=exports.preview(c,'alice','c','2026-12-01','2026-12-31');assert len(p['excluded'])==2 and not p['rows']

def test_cnpj_and_changed_chart(setup):
    c,ch=setup;d,r,ids=doc(c,'a','2026-12-01',['10.00']);approve(c,ch,d,r,ids,[pair('8','31','10')]);c.execute("UPDATE companies SET cnpj='123' WHERE id='c'");c.commit()
    with pytest.raises(exports.ExportError):generate(c)
    c.execute("UPDATE companies SET cnpj='11222333000181' WHERE id='c'");c.execute("UPDATE ei_chart_versions SET active=0 WHERE id=?",(ch,));c.commit();p=exports.preview(c,'alice','c','2026-12-01','2026-12-31');assert p['rows'][0]['blocked']

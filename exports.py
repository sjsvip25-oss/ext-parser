"""Phase 6: immutable, validated accounting export batches (Domínio + XLSX)."""
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json, re, uuid
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
import fpa

class ExportError(ValueError): pass
MAX_ENTRIES = 10000
LAYOUT = 'dominio-separador-0000-6000-6100-v1'
def now(): return datetime.now(timezone.utc).isoformat()
def digest(b): return sha256(b).hexdigest()
def canonical(obj): return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
def money(n): return f'{n//100},{n%100:02d}'
def cnpj_number(v):
    n=re.sub(r'[./\-\s]','',v or '')
    if not re.fullmatch(r'[0-9]{14}',n) or len(set(n))==1: return None
    for i,weights in [(12,[5,4,3,2,9,8,7,6,5,4,3,2]),(13,[6,5,4,3,2,9,8,7,6,5,4,3,2])]:
        r=sum(int(a)*b for a,b in zip(n[:i],weights))%11
        if int(n[i])!=(0 if r<2 else 11-r):return None
    return n

def migrate(c):
    c.executescript('''CREATE TABLE IF NOT EXISTS ei_export_batches (
    id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES companies(id), actor TEXT NOT NULL REFERENCES users(username),
    created_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('generated','confirmed','cancelled')),
    start_date TEXT NOT NULL,end_date TEXT NOT NULL, bank_id TEXT REFERENCES banks(id), cnpj TEXT NOT NULL,
    layout TEXT NOT NULL, entry_count INTEGER NOT NULL, pair_count INTEGER NOT NULL, total_cents TEXT NOT NULL,
    txt BLOB NOT NULL,xlsx BLOB NOT NULL,txt_sha TEXT NOT NULL,xlsx_sha TEXT NOT NULL, snapshot TEXT NOT NULL,
    updated_at TEXT,reason TEXT);
    CREATE TABLE IF NOT EXISTS ei_export_items (
    batch_id TEXT NOT NULL REFERENCES ei_export_batches(id),entry_id TEXT NOT NULL REFERENCES ei_accounting_entries(id),
    transaction_id TEXT NOT NULL REFERENCES ei_extracted_transactions(id),active INTEGER NOT NULL CHECK(active IN (0,1)),
    PRIMARY KEY(batch_id,entry_id));
    CREATE UNIQUE INDEX IF NOT EXISTS ei_export_entry_active ON ei_export_items(entry_id) WHERE active=1;
    CREATE UNIQUE INDEX IF NOT EXISTS ei_export_transaction_active ON ei_export_items(transaction_id) WHERE active=1;
    CREATE INDEX IF NOT EXISTS ei_export_company ON ei_export_batches(company_id,created_at);
    ''')

def owned(c,actor,company):
    row=c.execute('SELECT * FROM companies WHERE id=? AND owner=? AND active=1',(company,actor)).fetchone()
    if not row:raise ExportError('Empresa não encontrada ou sem acesso.')
    return dict(row)
def history_text(s):
    # No delimiter injection. Preserve original in XLSX and snapshot; report changed text.
    if re.search(r'[\x00-\x08\x0b-\x0c\x0e-\x1f]',s):raise ExportError('Histórico contém caracteres de controle inválidos.')
    h=' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f|]', ' ',s).split())
    if not h: raise ExportError('Histórico vazio após normalização.')
    try:h.encode('cp1252','strict')
    except UnicodeEncodeError:raise ExportError('Histórico contém caractere incompatível com Windows-1252.')
    if len(h)>255:raise ExportError('Histórico excede 255 caracteres; revise antes de exportar.')
    return h

def collect(c,actor,company,start,end,bank=None):
    co=owned(c,actor,company)
    if not fpa.valid_date(start) or not fpa.valid_date(end) or start>end:raise ExportError('Informe um período válido.')
    if bank and not c.execute('SELECT 1 FROM banks WHERE id=? AND company=? AND active=1',(bank,company)).fetchone():raise ExportError('Conta bancária inválida.')
    cnpj=cnpj_number(co.get('cnpj'))
    movements,_,docs,excluded,_=fpa.collect(c,actor,company)
    docs_by={d['id']:d for d in docs}
    active={r['reduced_code']:dict(r) for r in c.execute('''SELECT a.* FROM ei_chart_accounts a JOIN ei_chart_versions v ON v.id=a.chart_version_id WHERE v.company_id=? AND v.active=1''',(company,))}
    old={(r['chart_version_id'],r['reduced_code']):dict(r) for r in c.execute('''SELECT a.* FROM ei_chart_accounts a JOIN ei_chart_versions v ON v.id=a.chart_version_id WHERE v.company_id=?''',(company,))}
    entries=defaultdict(list)
    for r in c.execute('''SELECT e.id entry_id,e.transaction_id,e.document_id,e.bank_id,e.chart_version_id,l.* FROM ei_accounting_entries e LEFT JOIN ei_accounting_entry_lines l ON l.entry_id=e.id WHERE e.company_id=? AND e.approved_by=? AND e.decision_status='approved' ORDER BY l.line_order,l.id''',(company,actor)):
        entries[r['transaction_id']].append(dict(r))
    exported={r[0] for r in c.execute('''SELECT i.transaction_id FROM ei_export_items i JOIN ei_export_batches b ON b.id=i.batch_id WHERE b.company_id=? AND i.active=1''',(company,))}
    candidates=[];counts=Counter();bank_codes={r[0] for r in c.execute('SELECT code FROM banks WHERE company=?',(company,))}
    for m in movements:
        if not start<=m['date']<=end or (bank and m['bank_id']!=bank):continue
        if m['id'] in exported:counts['already_exported']+=1;continue
        if not m['approved'] or not m['bank_active']:
            counts['pending_or_invalid']+=1;continue
        raw=entries[m['id']]
        try:
            if not raw or len({l['entry_id'] for l in raw})!=1:raise ExportError('Aprovação inválida.')
            h=history_text(m['description']); deb=Counter();cred=Counter()
            for l in raw:
                code=l['reduced_account_code']; orig=old.get((l['chart_version_id'],code)); current=active.get(code)
                if not orig or not current or orig['kind']!='A' or current['kind']!='A' or orig['classification_code']!=current['classification_code'] or orig['description'].strip()!=current['description'].strip():raise ExportError('Conta alterada ou ausente no plano ativo; revise a aprovação.')
                if not re.fullmatch(r'[0-9]{1,30}',code) or not int(code):raise ExportError('Código reduzido inválido para o leiaute.')
                if any(l[k] for k in ('cost_center','branch_code','history_code','history_complement')):raise ExportError('Partida com dimensões adicionais não suportadas pelo leiaute atual.')
                n=fpa.cents(l['amount_decimal'])
                if n<=0 or l['side'] not in ('debit','credit'):raise ExportError('Partida inválida.')
                (deb if l['side']=='debit' else cred)[code]+=n
            if set(deb)&set(cred) or sum(deb.values())!=abs(m['amount']) or sum(cred.values())!=abs(m['amount']) or abs(m['amount'])>999999999999999:raise ExportError('Partida desequilibrada ou valor fora da precisão segura do XLSX.')
            if len(deb)>1 and len(cred)>1:raise ExportError('Partida vários para vários sem vínculo explícito de rateio.')
            pairs=[]
            if len(deb)==1:
                d=next(iter(deb));pairs=[{'debit':d,'credit':k,'cents':n} for k,n in cred.items()]
            else:
                cr=next(iter(cred));pairs=[{'debit':k,'credit':cr,'cents':n} for k,n in deb.items()]
            transfer=any(p['debit'] in bank_codes and p['credit'] in bank_codes for p in pairs)
            candidates.append({'entry_id':raw[0]['entry_id'],'transaction_id':m['id'],'document_id':m['document'],'filename':m['filename'],'page':m['page'],'bank_id':m['bank_id'],'bank':m['bank'],'date':m['date'],'original_history':m['description'],'history':h,'changed_history':h!=m['description'],'cents':abs(m['amount']),'type':'X' if len(pairs)==1 else 'D' if len(deb)==1 else 'C','pairs':pairs,'transfer':transfer,'chart':raw[0]['chart_version_id'],'accounts':{k:{'description':old[(raw[0]['chart_version_id'],k)]['description'],'classification':old[(raw[0]['chart_version_id'],k)]['classification_code']} for k in set(deb)|set(cred)}})
        except (ExportError,fpa.FPAError) as exc:
            counts['blocked']+=1
            candidates.append({'entry_id':raw[0]['entry_id'] if raw else m['id'],'date':m['date'],'original_history':m['description'],'filename':m['filename'],'cents':abs(m['amount']),'blocked':str(exc)})
    candidates.sort(key=lambda r:(r['date'],r['entry_id']))
    if len(candidates)>MAX_ENTRIES:raise ExportError('Mais de 10.000 registros. Reduza o período.')
    excluded=[d for d in excluded if (not bank or d['bank_id']==bank) and (not d['start'] or not d['end'] or d['start']<=end and d['end']>=start)]
    return {'company':company,'cnpj':cnpj,'start':start,'end':end,'bank':bank,'rows':candidates,'counts':dict(counts),'excluded':excluded}

def transfer_keys(row, bank_codes):
    for p in row['pairs']:
        if p['debit'] in bank_codes and p['credit'] in bank_codes:
            # Same directional journal pair from opposite bank statement: likely duplicate.
            yield (row['date'],p['debit'],p['credit'],p['cents']),row['bank']

def select(c,actor,company,body):
    if not isinstance(body,dict):raise ExportError('Seleção inválida.')
    report=collect(c,actor,company,body.get('start'),body.get('end'),body.get('bank') or None)
    ids=body.get('entry_ids')
    if not isinstance(ids,list) or not 1<=len(ids)<=MAX_ENTRIES or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids):raise ExportError('Selecione lançamentos válidos e sem repetição.')
    byid={r['entry_id']:r for r in report['rows'] if not r.get('blocked')}
    selected=set(ids)
    if any(i not in byid for i in ids):raise ExportError('A seleção mudou ou contém lançamentos indisponíveis. Atualize a prévia.')
    rows=[r for r in report['rows'] if r['entry_id'] in selected];report['rows']=rows
    bank_codes={r[0] for r in c.execute('SELECT code FROM banks WHERE company=?',(company,))}
    seen=defaultdict(set)
    for b in c.execute("SELECT snapshot FROM ei_export_batches WHERE company_id=? AND status!='cancelled'",(company,)):
        for r in json.loads(b[0])['rows']:
            for k,v in transfer_keys(r,bank_codes):seen[k].add(v)
    for r in rows:
        for k,v in transfer_keys(r,bank_codes):
            if seen[k]-{v}:raise ExportError('Possível transferência duplicada entre extratos de bancos diferentes na mesma data e valor. Exporte apenas uma ponta; confira os lotes anteriores.')
            seen[k].add(v)
    if not report['cnpj']:raise ExportError('Cadastre um CNPJ numérico válido na empresa antes de gerar o TXT e o XLSX do lote.')
    return report

def preview(c,actor,company,start,end,bank=None):
    r=collect(c,actor,company,start,end,bank)
    r['token']=digest(canonical(r));return r

def make_txt(snapshot):
    lines=[f"|0000|{snapshot['cnpj']}|"]
    for r in snapshot['rows']:
        lines.append(f"|6000|{r['type']}||||")
        d=date.fromisoformat(r['date']).strftime('%d/%m/%Y')
        for p in r['pairs']:lines.append(f"|6100|{d}|{p['debit']}|{p['credit']}|{money(p['cents'])}||{r['history']}||||")
    return ('\r\n'.join(lines)+'\r\n').encode('cp1252')

def validate_txt(raw,snapshot):
    # Parse independently and reconstruct exact per-group debit/credit balances, date and history.
    if not raw.endswith(b'\r\n') or b'\n' in raw.replace(b'\r\n',b''):raise ExportError('Quebra de linha inválida no TXT.')
    lines=raw.decode('cp1252').split('\r\n')[:-1]
    if lines[0].split('|')!=['','0000',snapshot['cnpj'],'']:raise ExportError('Cabeçalho TXT inválido.')
    groups=[]
    for line in lines[1:]:
        f=line.split('|')
        if len(f)==7 and f[1]=='6000' and f[0]=='' and f[3:]==['']*4 and f[2] in ('X','D','C'):groups.append([f[2],[]]);continue
        if len(f)!=12 or f[0]!='' or f[1]!='6100' or f[6]!='' or f[8:]!=['']*4 or not groups:raise ExportError('Registro TXT inválido.')
        if not re.fullmatch(r'[0-9]+,[0-9]{2}',f[5]) or not all(re.fullmatch(r'[0-9]+',v) and int(v) for v in f[3:5]):raise ExportError('Valor ou conta TXT inválidos.')
        n=int(f[5].replace(',',''));day=datetime.strptime(f[2],'%d/%m/%Y').date().isoformat()
        if n<=0 or f[3]==f[4]:raise ExportError('Partida TXT inválida.')
        groups[-1][1].append((day,f[3],f[4],n,f[7]))
    if len(groups)!=len(snapshot['rows']):raise ExportError('Quantidade de grupos TXT divergente.')
    for (kind,pairs),r in zip(groups,snapshot['rows']):
        expected=[(r['date'],p['debit'],p['credit'],p['cents'],r['history']) for p in r['pairs']]
        if kind!=r['type'] or pairs!=expected or sum(p[3] for p in pairs)!=r['cents']:raise ExportError('Conferência independente do TXT divergente.')
        nd=len({p[1] for p in pairs});nc=len({p[2] for p in pairs})
        if kind!=('X' if nd==nc==1 and len(pairs)==1 else 'D' if nd==1 and nc>1 else 'C' if nc==1 and nd>1 else '?'):raise ExportError('Tipo de partida TXT divergente.')

def make_xlsx(s,batch):
    w=Workbook();ws=w.active;ws.title='Lançamentos'; ws.append(['Data','Débito','Crédito','Valor (R$)','Histórico','Grupo','Tipo','Banco origem','Documento','Página','ID lançamento','Conta débito - descrição','Conta crédito - descrição'])
    for i,r in enumerate(s['rows'],1):
        for p in r['pairs']:
            ws.append([date.fromisoformat(r['date']),p['debit'],p['credit'],float(Decimal(p['cents'])/100),r['original_history'],i,r['type'],r['bank'],r['filename'],r['page'],r['entry_id'],r['accounts'][p['debit']]['description'],r['accounts'][p['credit']]['description']])
    summary=w.create_sheet('Controle');summary.append(['Campo','Informação']);summary.append(['Lote',batch]);summary.append(['CNPJ',s['cnpj']]);summary.append(['Início',s['start']]);summary.append(['Fim',s['end']]);summary.append(['Lançamentos',len(s['rows'])]);summary.append(['Partidas',sum(len(r['pairs']) for r in s['rows'])]);summary.append(['Total a débito',float(Decimal(sum(r['cents'] for r in s['rows']))/100)]);summary.append(['Total a crédito',summary['B8'].value]);summary.append(['Aviso','TXT e XLSX representam o mesmo lote; não importe ambos.']);summary.append(['Leiaute',LAYOUT]);summary.append(['Históricos normalizados no TXT',sum(r['changed_history'] for r in s['rows'])]);
    for sheet,widths in [(ws,[14,14,14,18,65,10,10,16,40,10,34,36,36]),(summary,[32,75])]:
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for i,width in enumerate(widths,1):sheet.column_dimensions[get_column_letter(i)].width=width
        for cell in sheet[1]:cell.fill=PatternFill('solid',fgColor='176B55');cell.font=Font(bold=True,color='FFFFFF')
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                # Source text is always literal, never an Excel formula.
                if isinstance(cell.value,str):cell.data_type='s'
    for row in ws.iter_rows(min_row=2):row[0].number_format='dd/mm/yyyy';row[3].number_format='#,##0.00'
    summary['B8'].number_format=summary['B9'].number_format='#,##0.00'
    buf=BytesIO();w.save(buf);return buf.getvalue()

def validate_xlsx(raw,s):
    w=load_workbook(BytesIO(raw),read_only=True,data_only=False)
    try:
        summary=w['Controle'];total=sum(r['cents'] for r in s['rows'])
        if summary['B3'].value!=s['cnpj'] or summary['B4'].value!=s['start'] or summary['B5'].value!=s['end'] or summary['B6'].value!=len(s['rows']) or summary['B7'].value!=sum(len(r['pairs']) for r in s['rows']) or fpa.cents(str(summary['B8'].value))!=total or fpa.cents(str(summary['B9'].value))!=total:raise ExportError('Controle XLSX divergente.')
        expected=[(r,p,i) for i,r in enumerate(s['rows'],1) for p in r['pairs']];rows=list(w['Lançamentos'].iter_rows(min_row=2))
        if len(rows)!=len(expected):raise ExportError('Quantidade de partidas XLSX divergente.')
        for cells,(r,p,i) in zip(rows,expected):
            v=[x.value for x in cells]
            if any(x.data_type=='f' for x in cells) or (v[0].date().isoformat(),v[1],v[2],fpa.cents(str(v[3])),v[4],v[5],v[6],v[7],v[8],v[9],v[10],v[11],v[12])!=(r['date'],p['debit'],p['credit'],p['cents'],r['original_history'],i,r['type'],r['bank'],r['filename'],r['page'],r['entry_id'],r['accounts'][p['debit']]['description'],r['accounts'][p['credit']]['description']):raise ExportError('Conferência independente do XLSX divergente.')
    finally:w.close()

def create(c,actor,company,body):
    # Caller owns BEGIN IMMEDIATE + commit/rollback. Recheck preview and all entries in same lock.
    p=preview(c,actor,company,body.get('start'),body.get('end'),body.get('bank') or None)
    if body.get('token')!=p['token']:raise ExportError('Prévia alterada. Atualize e confira novamente.')
    s=select(c,actor,company,body)
    if any(r['transfer'] for r in s['rows']) and body.get('confirm_transfers') is not True:raise ExportError('Confirme a conferência das transferências entre contas bancárias.')
    total=sum(r['cents'] for r in s['rows']);pairs=sum(len(r['pairs']) for r in s['rows'])
    if total>999999999999999:raise ExportError('Total excede precisão segura do XLSX. Divida o período.')
    batch=uuid.uuid4().hex;txt=make_txt(s);validate_txt(txt,s);xlsx=make_xlsx(s,batch);validate_xlsx(xlsx,s)
    c.execute('''INSERT INTO ei_export_batches(id,company_id,actor,created_at,status,start_date,end_date,bank_id,cnpj,layout,entry_count,pair_count,total_cents,txt,xlsx,txt_sha,xlsx_sha,snapshot) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(batch,company,actor,now(),'generated',s['start'],s['end'],s['bank'],s['cnpj'],LAYOUT,len(s['rows']),pairs,str(total),txt,xlsx,digest(txt),digest(xlsx),canonical(s).decode()))
    c.executemany('INSERT INTO ei_export_items VALUES(?,?,?,1)',[(batch,r['entry_id'],r['transaction_id']) for r in s['rows']]);return batch

def list_batches(c,actor,company):
    owned(c,actor,company)
    return [dict(r) for r in c.execute('''SELECT id,actor,created_at,status,start_date,end_date,cnpj,entry_count,pair_count,total_cents,txt_sha,xlsx_sha,updated_at,reason FROM ei_export_batches WHERE company_id=? ORDER BY created_at DESC,id DESC''',(company,))]
def get_batch(c,actor,company,batch):
    owned(c,actor,company);r=c.execute('SELECT * FROM ei_export_batches WHERE company_id=? AND id=?',(company,batch)).fetchone()
    if not r:raise ExportError('Lote não encontrado.')
    return r

def transition(c,actor,company,batch,action,reason):
    r=get_batch(c,actor,company,batch)
    if action=='confirm' and r['status']=='generated':status='confirmed';reason='Importação informada pelo usuário (não verificada no Domínio).'
    elif action=='cancel' and r['status'] in ('generated','confirmed') and isinstance(reason,str) and 5<=len(reason.strip())<=500:
        status='cancelled';c.execute('UPDATE ei_export_items SET active=0 WHERE batch_id=?',(batch,))
    else:raise ExportError('Transição inválida ou justificativa ausente.')
    c.execute('UPDATE ei_export_batches SET status=?,updated_at=?,reason=? WHERE id=?',(status,now(),reason,batch));return status

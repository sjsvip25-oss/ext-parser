"""FP&A on reconciled PDF movements and immutable, approved journal lines.
All monetary aggregation is integer cents. No mutation of accounting entries.
"""
from collections import defaultdict
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
from accounting import literal

LABELS = {'revenue':'Receita bruta / outras receitas operacionais','deduction':'Deduções da receita','cost':'Custos','opex':'Despesas operacionais','fin_income':'Receitas financeiras','fin_expense':'Despesas financeiras','other_income':'Outras receitas não operacionais','other_expense':'Outras despesas não operacionais','income_tax':'Tributos sobre o resultado','customer':'Clientes / recebíveis','supplier':'Fornecedores','cash':'Caixa e equivalentes','debt':'Empréstimos e financiamentos','asset':'Outros ativos','liability':'Outros passivos','equity':'Patrimônio líquido','unknown':'Natureza não identificada'}
RESULT = ('revenue','deduction','cost','opex','fin_income','fin_expense','other_income','other_expense','income_tax')
EXPENSE = {'deduction','cost','opex','fin_expense','other_expense','income_tax'}
METRICS = {'net_revenue':{'revenue':1,'deduction':-1},'gross_result':{'revenue':1,'deduction':-1,'cost':-1},'operating_result':{'revenue':1,'deduction':-1,'cost':-1,'opex':-1},'result':{k:-1 if k in EXPENSE else 1 for k in RESULT},'expenses':{'opex':1,'fin_expense':1,'other_expense':1},'cost_expenses':{'cost':1,'opex':1,'fin_expense':1,'other_expense':1,'income_tax':1}}
class FPAError(ValueError): pass

def cents(v):
    try:
        d=Decimal(v)
        if not d.is_finite() or d!=d.quantize(Decimal('.01')): raise ValueError()
        return int(d*100)
    except (ValueError,TypeError,InvalidOperation,OverflowError): raise FPAError('Valor monetário inválido na origem.')

def valid_date(v):
    try: return date.fromisoformat(v).isoformat() if len(v)==10 else None
    except (TypeError,ValueError): return None

def classify_name(name):
    n=literal(name)
    if 'PATRIMONIO LIQUIDO' in n: return 'equity'
    if 'DEDUCOES' in n and 'RECEITA' in n: return 'deduction'
    if n in ('IMPOSTO DE RENDA E CONTRIBUICAO SOCIAL','TRIBUTOS SOBRE O RESULTADO','IMPOSTO DE RENDA SOBRE O LUCRO','CONTRIBUICAO SOCIAL SOBRE O LUCRO'): return 'income_tax'
    if 'NAO OPERACIONA' in n:
        if 'RECEITA' in n: return 'other_income'
        if 'DESPESA' in n: return 'other_expense'
    if 'RECEITAS FINANCEIRAS' in n: return 'fin_income'
    if 'DESPESAS FINANCEIRAS' in n: return 'fin_expense'
    if n.startswith(('CUSTO DAS','CUSTOS DOS','CUSTO DOS','CUSTOS DAS','CUSTOS OPERACIONAIS')): return 'cost'
    if n.startswith(('DESPESAS OPERACIONAIS','DESPESAS ADMINISTRATIVAS','DESPESAS COM VENDAS','DESPESAS COMERCIAIS')): return 'opex'
    if n.startswith(('RECEITAS OPERACIONAIS','RECEITA BRUTA','RECEITAS BRUTAS')): return 'revenue'
    if n in ('CLIENTES','DUPLICATAS A RECEBER','CONTAS A RECEBER DE CLIENTES'): return 'customer'
    if n in ('FORNECEDORES','FORNECEDORES NACIONAIS','FORNECEDORES ESTRANGEIROS'): return 'supplier'
    if n in ('CAIXA','CAIXA E EQUIVALENTES DE CAIXA','BANCOS CONTA MOVIMENTO','DISPONIBILIDADES','APLICACOES FINANCEIRAS LIQUIDEZ IMEDIATA'): return 'cash'
    if n in ('EMPRESTIMOS E FINANCIAMENTOS','EMPRESTIMOS','FINANCIAMENTOS'): return 'debt'
    if n in ('ATIVO','ATIVO CIRCULANTE','ATIVO NAO CIRCULANTE'): return 'asset'
    if n in ('PASSIVO','PASSIVO CIRCULANTE','PASSIVO NAO CIRCULANTE'): return 'liability'
    return None

def codekey(v): return re.sub(r'[^0-9]','',v)

def map_accounts(c,company):
    rows=[dict(r) for r in c.execute('''SELECT a.*,v.version FROM ei_chart_accounts a JOIN ei_chart_versions v ON v.id=a.chart_version_id WHERE v.company_id=? ORDER BY v.version,a.source_line''',(company,))]
    synth=defaultdict(list)
    for r in rows:
        if r['kind']=='S' and classify_name(r['description']): synth[r['chart_version_id']].append((codekey(r['classification_code']),classify_name(r['description']),r['description']))
    overrides={(r['chart_version_id'],r['account_code']):r['category'] for r in c.execute('SELECT * FROM ei_fpa_mapping WHERE company_id=?',(company,))}
    bank_codes={r[0] for r in c.execute('SELECT code FROM banks WHERE company=?',(company,))}
    out={}
    for r in rows:
        if r['kind']!='A': continue
        key=(r['chart_version_id'],r['reduced_code']); cls=codekey(r['classification_code']); options=[x for x in synth[key[0]] if x[0] and cls.startswith(x[0])]
        # Only infer from named synthetic ancestors, never a universal 3/4 convention.
        best=[x for x in options if len(x[0])==max(map(lambda x:len(x[0]),options),default=0)]
        cat=best[0][1] if best and len({x[1] for x in best})==1 else 'unknown'
        roots=[x for x in options if x[1] in ('asset','liability','equity')]
        if roots and cat in RESULT:cat='unknown'
        if key in overrides: cat=overrides[key]; source='manual'
        else: source='hierarchy' if cat!='unknown' else 'unknown'
        if key[1] in bank_codes:cat='cash';source='bank'
        out[key]={'key':key[0]+':'+key[1],'chart_version_id':key[0],'version':r['version'],'code':key[1],'classification':r['classification_code'],'name':r['description'],'category':cat,'source':source,'basis':' / '.join(sorted({x[2] for x in best})) if best else ''}
    return out

def migrate(c):
    c.execute('''CREATE TABLE IF NOT EXISTS ei_fpa_mapping(company_id TEXT NOT NULL REFERENCES companies(id),chart_version_id TEXT NOT NULL REFERENCES ei_chart_versions(id),account_code TEXT NOT NULL,category TEXT NOT NULL,actor TEXT NOT NULL REFERENCES users(username),updated_at TEXT NOT NULL,PRIMARY KEY(chart_version_id,account_code))''')

def save_mapping(c,actor,company,chart,code,category):
    if not c.execute('SELECT 1 FROM companies WHERE id=? AND owner=? AND active=1',(company,actor)).fetchone():raise FPAError('Empresa não encontrada ou sem acesso.')
    if c.execute('SELECT 1 FROM banks WHERE company=? AND code=?',(company,code)).fetchone() and category not in (None,'cash'):raise FPAError('Conta bancária cadastrada: natureza de caixa obrigatória.')
    if category is not None and (not isinstance(category,str) or category not in LABELS): raise FPAError('Natureza inválida.')
    if not c.execute('''SELECT 1 FROM ei_chart_accounts a JOIN ei_chart_versions v ON v.id=a.chart_version_id WHERE v.company_id=? AND a.chart_version_id=? AND a.reduced_code=? AND a.kind='A' ''',(company,chart,code)).fetchone(): raise FPAError('Conta não encontrada.')
    old=c.execute('SELECT category FROM ei_fpa_mapping WHERE chart_version_id=? AND account_code=?',(chart,code)).fetchone()
    if category is None: c.execute('DELETE FROM ei_fpa_mapping WHERE company_id=? AND chart_version_id=? AND account_code=?',(company,chart,code))
    else: c.execute('''INSERT INTO ei_fpa_mapping VALUES(?,?,?,?,?,datetime('now')) ON CONFLICT(chart_version_id,account_code) DO UPDATE SET category=excluded.category,actor=excluded.actor,updated_at=excluded.updated_at''',(company,chart,code,category,actor))
    from accounting import AccountingService
    AccountingService(c,actor).audit(company,'fpa_mapping_changed',{'chart':chart,'account':code,'before':old[0] if old else None,'after':category})

def collect(c,actor,company):
    docs=[dict(r) for r in c.execute('''SELECT d.*,b.code bank_code,b.label bank_label,b.active bank_active,r.id run_id,r.status run_status
    FROM ei_statement_documents d JOIN companies e ON e.id=d.company_id JOIN banks b ON b.id=d.bank_id AND b.company=d.company_id JOIN ei_processing_batches p ON p.id=d.batch_id
    LEFT JOIN ei_extraction_runs r ON r.id=(SELECT id FROM ei_extraction_runs WHERE document_id=d.id AND method!='ai_recovery' ORDER BY started_at DESC,id DESC LIMIT 1)
    WHERE d.company_id=? AND e.owner=? AND e.active=1 AND d.created_by=? AND p.created_by=?''',(company,actor,actor,actor))]
    byid={d['id']:d for d in docs}; txs=defaultdict(list); issues=set()
    for r in c.execute('''SELECT i.document_id,i.extraction_run_id FROM ei_extraction_issues i JOIN ei_statement_documents d ON d.id=i.document_id WHERE d.company_id=? AND i.status='open' AND i.severity IN ('error','blocking')''',(company,)):
        if r['document_id'] in byid and r['extraction_run_id'] in (None,byid[r['document_id']]['run_id']): issues.add(r['document_id'])
    for r in c.execute('''SELECT t.* FROM ei_extracted_transactions t JOIN ei_statement_documents d ON d.id=t.document_id WHERE d.company_id=?''',(company,)):
        d=byid.get(r['document_id'])
        if d and r['extraction_run_id']==d['run_id']: txs[d['id']].append(dict(r))
    excluded={}; spans=defaultdict(list)
    for d in docs:
        i=d['id']; rows=txs[i]
        if d['status']!='reconciled' or d['run_status']!='completed' or i in issues: excluded[i]='Extração não conciliada ou com pendência'; continue
        try:
            if any(not valid_date(t['transaction_date']) or t['currency']!='BRL' or t['is_candidate'] or t['extraction_origin']=='ai' or not cents(t['amount_decimal']) or t['direction']!=('credit' if cents(t['amount_decimal'])>0 else 'debit') for t in rows): raise FPAError('invalid')
        except FPAError: excluded[i]='Movimentação sem data, valor ou direção confiável';continue
        dates=sorted(t['transaction_date'] for t in rows)
        a=valid_date(d['statement_start']); b=valid_date(d['statement_end']); explicit=bool(a and b and (not dates or a<=dates[0]<=dates[-1]<=b))
        if dates: a=min([a] + [dates[0]]) if a else dates[0]; b=max([b]+[dates[-1]]) if b else dates[-1]
        if not a or not b or a>b: excluded[i]='Período do extrato não identificável';continue
        d['start']=a;d['end']=b;d['range_source']='statement' if explicit else 'transactions';spans[d['bank_id']].append(d)
    for group in spans.values():
        group.sort(key=lambda d:d['start']); active=[]
        for d in group:
            active=[p for p in active if p['end']>=d['start']]
            for p in active:
                excluded[p['id']]=excluded[d['id']]='Sobreposição de períodos da mesma conta; conferir duplicidade'
            active.append(d)
    accounts=map_accounts(c,company)
    bank_codes={r[0] for r in c.execute('SELECT code FROM banks WHERE company=?',(company,))}
    entries=defaultdict(list)
    for r in c.execute('''SELECT e.id entry_id,e.transaction_id,e.chart_version_id,e.document_id,e.bank_id,e.approved_by,l.id line_id,l.side,l.reduced_account_code,l.amount_decimal,l.line_order FROM ei_accounting_entries e JOIN ei_accounting_entry_lines l ON l.entry_id=e.id WHERE e.company_id=? AND e.decision_status='approved' AND e.approved_by=? ORDER BY l.line_order''',(company,actor)):
        entries[r['transaction_id']].append(dict(r))
    movements=[]; balances=[]; eligible=[d for d in docs if d['id'] not in excluded]
    for d in eligible:
        for t in txs[d['id']]:
            v=cents(t['amount_decimal']); lines=[]; transfer=0; valid=False
            raw=entries[t['id']]
            if raw:
                try:
                    debit=credit=bank_total=0; ids=set(); bank_side='debit' if v>0 else 'credit'
                    for l in raw:
                        n=cents(l['amount_decimal']); account=accounts.get((l['chart_version_id'],l['reduced_account_code']))
                        if not account or n<=0 or l['document_id']!=d['id'] or l['bank_id']!=d['bank_id']: raise FPAError('invalid')
                        ids.add(l['entry_id']);side=l['side']; code=l['reduced_account_code']; cat='cash' if code in bank_codes else account['category']; isbank=code==d['bank_code']
                        if side=='debit': debit+=n
                        elif side=='credit': credit+=n
                        else: raise FPAError('invalid')
                        if isbank:
                            if side!=bank_side: raise FPAError('invalid')
                            bank_total+=n
                        elif side==bank_side: raise FPAError('invalid')
                        else:
                            if code in bank_codes: transfer+=n
                            # Expense/debit normal; income/credit normal; balance accounts use debit-credit.
                            normal=(n if side=='debit' else -n) * (-1 if cat in RESULT and cat not in EXPENSE else 1)
                            lines.append({'account':account['key'],'code':code,'name':account['name'],'category':cat,'side':side,'cents':n,'normal':normal,'line_id':l['line_id']})
                    if len(ids)!=1 or debit!=abs(v) or credit!=abs(v) or bank_total!=abs(v): raise FPAError('invalid')
                    valid=True
                except FPAError: lines=[];transfer=0
            movements.append({'id':t['id'],'document':d['id'],'filename':d['original_filename'],'bank_id':d['bank_id'],'bank':d['bank_code'],'date':t['transaction_date'],'description':t['original_description'],'counterparty':t['counterparty'],'page':t['source_page'],'amount':v,'approved':valid,'invalid_approval':bool(raw) and not valid,'lines':lines,'transfer':transfer,'bank_active':d['bank_active']})
        ordered=sorted(txs[d['id']],key=lambda t:t['source_order'])
        # A running balance can represent the last observed transaction of a month,
        # but only when source order and every adjacent balance equation agree.
        if len(ordered)>=2:
            try:
                chain=[(t,cents(t['running_balance_decimal'])) for t in ordered]
                if all(a[0]['transaction_date']<=b[0]['transaction_date'] and a[1]+cents(b[0]['amount_decimal'])==b[1] for a,b in zip(chain,chain[1:])):
                    last_by_day={t['transaction_date']:(t,n) for t,n in chain}
                    for day,(t,n) in last_by_day.items():balances.append({'bank_id':d['bank_id'],'bank':d['bank_code'],'date':day,'amount':n,'document':d['id'],'page':t['source_page'],'type':'running'})
            except FPAError:pass
        for p in c.execute('SELECT * FROM ei_balance_checkpoints WHERE document_id=? AND extraction_run_id=? AND checkpoint_type IN (\'daily\',\'closing\')',(d['id'],d['run_id'])):
            day=valid_date(p['checkpoint_date'])
            if not day or not d['start']<=day<=d['end']:continue
            try: amount=cents(p['amount_decimal'])
            except FPAError:continue
            balances.append({'bank_id':d['bank_id'],'bank':d['bank_code'],'date':day,'amount':amount,'document':d['id'],'page':p['source_page'],'type':p['checkpoint_type']})
    return movements,balances,eligible,[{'id':d['id'],'name':d['original_filename'],'bank_id':d['bank_id'],'reason':excluded[d['id']],'start':d.get('start') or d['statement_start'],'end':d.get('end') or d['statement_end']} for d in docs if d['id'] in excluded],accounts

def aggregate(rows):
    s={k:0 for k in LABELS}; totals=dict(inflow=0,outflow=0,transfer_in=0,transfer_out=0,approved=0,count=len(rows),unknown_lines=0,invalid_approvals=0,customer_receipts=0,supplier_payments=0,customer_reverse=0,supplier_reverse=0)
    for t in rows:
        a=t['amount']; totals['inflow' if a>0 else 'outflow']+=abs(a);totals['transfer_in' if a>0 else 'transfer_out']+=t['transfer'];totals['approved']+=int(t['approved']);totals['invalid_approvals']+=int(t['invalid_approval'])
        for l in t['lines']:
            cat=l['category'];s[cat]+=l['normal'];totals['unknown_lines']+=int(cat=='unknown')
            if cat=='customer':totals['customer_receipts' if l['side']=='credit' else 'customer_reverse']+=l['cents']
            if cat=='supplier':totals['supplier_payments' if l['side']=='debit' else 'supplier_reverse']+=l['cents']
    totals['net_cash']=totals['inflow']-totals['outflow']
    totals['net_without_identified_transfers']=totals['net_cash']-totals['transfer_in']+totals['transfer_out']
    for key,formula in METRICS.items():totals[key]=sum(s[k]*v for k,v in formula.items())
    totals.update({k:s[k] for k in RESULT})
    totals['margin']=round(totals['operating_result']*100/totals['net_revenue'],2) if totals['net_revenue']>0 and totals['approved'] else None
    # No apparent zero result where there are no valid approved entries.
    if not totals['approved']:
        for k in (*RESULT,*METRICS):totals[k]=None
    return totals
COUNT_KEYS={'approved','count','unknown_lines','invalid_approvals','margin'}
def pack(t): return {k:(v if k in COUNT_KEYS or v is None else str(v)) for k,v in t.items()}

def detail_rows(rows,metric,account=None):
    out=[]
    for t in rows:
        a=t['amount']; matched=[]; contribution=None
        if metric=='all': contribution=a
        elif metric=='inflow' and a>0: contribution=a
        elif metric=='outflow' and a<0: contribution=-a
        elif metric=='net_cash': contribution=a
        elif metric=='pending' and not t['approved']: contribution=a
        elif metric=='account_net' and account:
            matched=[l for l in t['lines'] if l['account']==account]
            if matched:contribution=sum(l['normal'] for l in matched)
        elif metric=='transfer' and t['transfer']: contribution=t['transfer']
        elif metric in ('customer_receipts','supplier_payments'):
            cat,side=('customer','credit') if metric=='customer_receipts' else ('supplier','debit');matched=[l for l in t['lines'] if l['category']==cat and l['side']==side]
            if matched:contribution=sum(l['cents'] for l in matched)
        elif metric in METRICS or metric in LABELS:
            formula=METRICS.get(metric,{metric:1});matched=[l for l in t['lines'] if l['category'] in formula]
            if matched: contribution=sum(l['normal']*formula[l['category']] for l in matched)
        if contribution is not None:
            out.append({**{k:v for k,v in t.items() if k not in ('lines','amount','transfer')},'amount':str(a),'contribution':str(contribution),'lines':[{**l,'cents':str(l['cents']),'normal':str(l['normal'])} for l in (matched or t['lines'])]})
    return sorted(out,key=lambda t:(t['date'],t['id']),reverse=True)

def report(c,actor,company,start=None,end=None,bank=None,account=None,category=None,metric=None,page=1,page_size=50,view=None):
    if not c.execute('SELECT 1 FROM companies WHERE id=? AND owner=? AND active=1',(company,actor)).fetchone():raise FPAError('Empresa não encontrada ou sem acesso.')
    if view not in (None,'monthly','historical'):raise FPAError('Visão inválida.')
    if (start and not valid_date(start)) or (end and not valid_date(end)) or (start and end and start>end): raise FPAError('Período inválido.')
    if category and category not in LABELS: raise FPAError('Categoria inválida.')
    if metric and metric not in set(LABELS)|set(METRICS)|{'all','inflow','outflow','net_cash','pending','transfer','customer_receipts','supplier_payments','account_net'}:raise FPAError('Indicador inválido.')
    rows,balances,docs,excluded,accounts=collect(c,actor,company)
    bankrows=[dict(r) for r in c.execute('SELECT id,code,label,active FROM banks WHERE company=? ORDER BY code',(company,))]
    if bank and bank not in {b['id'] for b in bankrows}:raise FPAError('Conta bancária inválida.')
    if account and account not in {a['key'] for a in accounts.values()}:raise FPAError('Conta contábil inválida.')
    scoped=[t for t in rows if (not bank or t['bank_id']==bank) and (not account or any(l['account']==account for l in t['lines'])) and (not category or any(l['category']==category for l in t['lines']))]
    selected=[t for t in scoped if (not start or t['date']>=start) and (not end or t['date']<=end)]
    if metric:
        details=detail_rows(selected,metric,account);return {'total':len(details),'page':page,'rows':details[(page-1)*page_size:page*page_size],'contribution':str(sum(int(t['contribution']) for t in details))}
    trend_rows=selected
    trend_start=start
    if view=='monthly' and start and end and start[:7]==end[:7]:
        y,m=map(int,start[:7].split('-'));index=max(12,y*12+m-1-11);first=f'{index//12:04d}-{index%12+1:02d}-01'
        trend_start=first;trend_rows=[t for t in scoped if first<=t['date']<=end]
    bymonth=defaultdict(list)
    for t in trend_rows:bymonth[t['date'][:7]].append(t)
    trends=[{'month':m,**pack(aggregate(rr))} for m,rr in sorted(bymonth.items())]
    prior=None;previous_label=None
    if start and end and start>'0001-01-01' and start[:7]==end[:7] and start.endswith('-01') and end==start[:8]+str(monthrange(int(start[:4]),int(start[5:7]))[1]).zfill(2):
        p_end=(date.fromisoformat(start)-timedelta(days=1)).isoformat();p_start=p_end[:7]+'-01';prev=[t for t in scoped if p_start<=t['date']<=p_end];prior=pack(aggregate(prev)) if prev else None;previous_label=p_start[:7]
    ranking=defaultdict(lambda:{'net':0,'debit':0,'credit':0,'count':0})
    for t in selected:
        seen=set()
        for l in t['lines']:
            r=ranking[l['account']];r['net']+=l['normal'];r[l['side']]+=l['cents'];r['count']+=int(l['account'] not in seen);seen.add(l['account'])
    bykey={a['key']:{**a,'category':'cash' if a['code'] in {b['code'] for b in bankrows} else a['category']} for a in accounts.values()}; ranks=[{**bykey[k],**{x:str(v) if x!='count' else v for x,v in r.items()}} for k,r in ranking.items()]
    ranks.sort(key=lambda r:abs(int(r['net'])),reverse=True)
    # Bank snapshots are actual dated closing/daily checkpoints; never sum different dates.
    eligible_bal=[p for p in balances if (not bank or p['bank_id']==bank) and (not trend_start or p['date']>=trend_start) and (not end or p['date']<=end)]
    monthly=defaultdict(list)
    for p in eligible_bal:monthly[(p['bank_id'],p['date'][:7])].append(p)
    snapshots=[];conflicts=0
    for key,rr in sorted(monthly.items()):
        last=max(p['date'] for p in rr);at=[p for p in rr if p['date']==last]
        if len({p['amount'] for p in at})!=1:conflicts+=1;continue
        p=sorted(at,key=lambda p:0 if p['type']=='closing' else 1 if p['type']=='daily' else 2)[0];snapshots.append({**p,'month':key[1],'amount':str(p['amount'])})
    exclusions=[d for d in excluded if (not bank or d['bank_id']==bank) and (not start or not d['end'] or d['end']>=start) and (not end or not d['start'] or d['start']<=end)]
    documents=[d for d in docs if (not bank or d['bank_id']==bank) and (not start or d['end']>=start) and (not end or d['start']<=end)]
    calendar_coverage=[]
    if view=='monthly' and start and end:
        expected=(date.fromisoformat(end)-date.fromisoformat(start)).days+1
        for bankrow in bankrows:
            if bank and bankrow['id']!=bank or not bankrow['active']:continue
            intervals=sorted((max(start,d['start']),min(end,d['end'])) for d in documents if d['bank_id']==bankrow['id'] and d['range_source']=='statement')
            merged=[]
            for a,b in intervals:
                if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(merged[-1][1],b))
                else:merged.append((a,b))
            covered=sum((date.fromisoformat(b)-date.fromisoformat(a)).days+1 for a,b in merged)
            calendar_coverage.append({'bank':bankrow['code'],'days':covered,'expected':expected})
    legacy=c.execute("SELECT COUNT(*) FROM jobs WHERE company=? AND status IN ('exported','learned')",(company,)).fetchone()[0]
    return {'summary':pack(aggregate(selected)),'previous':prior,'previous_month':previous_label,'trend':trends,'ranking':ranks,'snapshots':snapshots,'balance_conflicts':conflicts,'calendar_coverage':calendar_coverage,'accounts':list(accounts.values()),'banks':bankrows,'categories':LABELS,'excluded':exclusions,'documents':len(documents),'coverage':[{'bank_id':d['bank_id'],'start':d['start'],'end':d['end'],'range_source':d['range_source'],'document':d['id']} for d in documents],'legacy_jobs':legacy,'min_date':min((t['date'] for t in rows),default=None),'max_date':max((t['date'] for t in rows),default=None)}

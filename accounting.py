"""Phase 4: versioned PDC charts and human-approved accounting for PDF transactions.
No extraction mutation, external AI calls or Domínio export occurs here.
"""
from __future__ import annotations
import hashlib, json, re
from datetime import date
from decimal import Decimal, InvalidOperation
from orchestration import uid, now
from rapidfuzz import fuzz
import unicodedata

MAX_PDC = 5 * 1024 * 1024
class AccountingError(ValueError): pass

def literal(value):
    text = ''.join(c for c in unicodedata.normalize('NFKD', value.upper()) if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[A-Z0-9]+', text))

def parse_pdc(raw: bytes, encoding: str = 'utf-8-sig') -> dict:
    """Only the 21-field sample-derived PDC variant is accepted; never infer fields."""
    if not raw or len(raw) > MAX_PDC: raise AccountingError('PDC vazio ou maior que 5 MB.')
    if encoding not in ('utf-8-sig', 'cp1252'): raise AccountingError('Codificação não suportada.')
    try: text = raw.decode(encoding, errors='strict')
    except UnicodeError as e: raise AccountingError('Codificação inválida. Selecione a codificação correta.') from e
    if any(ord(c) < 32 and c not in '\r\n\t' for c in text): raise AccountingError('PDC contém caracteres de controle.')
    rows, errors, reduced = [], [], set()
    non_account = 0
    for no, line in enumerate(text.splitlines(), 1):
        if not line.strip(): continue
        fields = line.split('\t')
        if len(fields) != 21 or fields[0] not in ('1','2'):
            errors.append(f'Linha {no}: formato ou tipo de registro não reconhecido.'); continue
        if fields[0] == '1': non_account += 1; continue
        code, cls, desc, kind = (x.strip() for x in fields[13:17])
        if (not re.fullmatch(r'[0-9]{1,30}', code) or not re.fullmatch(r'[0-9]+(?:[.\-][0-9]+)*\.?', cls)
            or not int(code) or len(cls)>120 or not desc or len(desc)>500 or kind not in ('A','S')):
            errors.append(f'Linha {no}: código, descrição ou tipo de conta inválido.'); continue
        if code in reduced:
            errors.append(f'Linha {no}: código reduzido duplicado.'); continue
        reduced.add(code)
        rows.append(dict(reduced_code=code, classification_code=cls, description=desc, kind=kind, source_line=no, raw_record=line))
    if not rows: errors.append('Nenhuma conta válida localizada.')
    return dict(sha256=hashlib.sha256(raw).hexdigest(), encoding=encoding, accounts=rows, errors=errors,
                non_account_count=non_account, analytical_count=sum(r['kind']=='A' for r in rows),
                synthetic_count=sum(r['kind']=='S' for r in rows))

DDL = '''
CREATE TABLE IF NOT EXISTS ei_chart_versions (
 id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES companies(id), version INTEGER NOT NULL,
 sha256 TEXT NOT NULL, encoding TEXT NOT NULL, original BLOB NOT NULL,
 created_by TEXT NOT NULL REFERENCES users(username), created_at TEXT NOT NULL,
 active INTEGER NOT NULL CHECK(active IN (0,1)), UNIQUE(company_id,version));
CREATE UNIQUE INDEX IF NOT EXISTS ei_chart_active ON ei_chart_versions(company_id) WHERE active=1;
CREATE TABLE IF NOT EXISTS ei_chart_accounts (
 chart_version_id TEXT NOT NULL REFERENCES ei_chart_versions(id), reduced_code TEXT NOT NULL,
 classification_code TEXT NOT NULL, description TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('A','S')),
 source_line INTEGER NOT NULL, raw_record TEXT NOT NULL,
 PRIMARY KEY(chart_version_id,reduced_code), UNIQUE(chart_version_id,classification_code));
CREATE TABLE IF NOT EXISTS ei_approved_memory (
 id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES companies(id), bank_id TEXT NOT NULL REFERENCES banks(id),
 normalized TEXT NOT NULL, original_description TEXT NOT NULL, sign INTEGER NOT NULL CHECK(sign IN (-1,1)),
 debit TEXT NOT NULL, credit TEXT NOT NULL, chart_version_id TEXT NOT NULL REFERENCES ei_chart_versions(id),
 entry_id TEXT NOT NULL REFERENCES ei_accounting_entries(id), approved_by TEXT NOT NULL REFERENCES users(username),
 approved_at TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)), reuse_count INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ei_memory_active ON ei_approved_memory(company_id,bank_id,normalized,sign) WHERE active=1;
CREATE UNIQUE INDEX IF NOT EXISTS ei_entry_approved_once ON ei_accounting_entries(transaction_id) WHERE decision_status='approved';
'''
def migrate_accounting(conn):
    if not conn.execute('SELECT 1 FROM schema_migrations WHERE version=4').fetchone():
        try:
            conn.executescript('BEGIN IMMEDIATE;\n'+DDL+"\nINSERT OR IGNORE INTO schema_migrations VALUES(4,datetime('now'));\nCOMMIT;")
        except Exception:
            conn.rollback(); raise
    # Classification is not a unique identifier in actual Domínio PDC files.
    # Rebuild only the account table, preserving every existing record.
    if not conn.execute('SELECT 1 FROM schema_migrations WHERE version=5').fetchone():
        try:
            conn.executescript("""BEGIN IMMEDIATE;
            CREATE TABLE ei_chart_accounts_pdc_new (
              chart_version_id TEXT NOT NULL REFERENCES ei_chart_versions(id), reduced_code TEXT NOT NULL,
              classification_code TEXT NOT NULL, description TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('A','S')),
              source_line INTEGER NOT NULL, raw_record TEXT NOT NULL,
              PRIMARY KEY(chart_version_id,reduced_code));
            INSERT INTO ei_chart_accounts_pdc_new SELECT * FROM ei_chart_accounts;
            DROP TABLE ei_chart_accounts;
            ALTER TABLE ei_chart_accounts_pdc_new RENAME TO ei_chart_accounts;
            INSERT INTO schema_migrations VALUES(5,datetime('now'));
            COMMIT;""")
        except Exception:
            conn.rollback(); raise
    if not conn.execute('SELECT 1 FROM schema_migrations WHERE version=6').fetchone():
        try:
            conn.executescript("""BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS ei_manual_memory (
              id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES companies(id),
              bank_id TEXT NOT NULL REFERENCES banks(id), normalized TEXT NOT NULL,
              original_description TEXT NOT NULL, sign INTEGER NOT NULL CHECK(sign IN (-1,1)),
              debit TEXT NOT NULL, credit TEXT NOT NULL, chart_version_id TEXT NOT NULL REFERENCES ei_chart_versions(id),
              match_kind TEXT NOT NULL CHECK(match_kind IN ('exact','keyword')),
              approved_by TEXT NOT NULL REFERENCES users(username), approved_at TEXT NOT NULL,
              active INTEGER NOT NULL CHECK(active IN (0,1)), reuse_count INTEGER NOT NULL DEFAULT 0);
            CREATE UNIQUE INDEX IF NOT EXISTS ei_manual_memory_active ON ei_manual_memory(company_id,bank_id,normalized,sign,match_kind) WHERE active=1;
            INSERT INTO schema_migrations VALUES(6,datetime('now'));
            COMMIT;""")
        except Exception:
            conn.rollback(); raise


class AccountingService:
    def __init__(self, conn, actor): self.c, self.actor = conn, actor
    def company(self, company):
        if not self.c.execute('SELECT 1 FROM companies WHERE id=? AND owner=? AND active=1',(company,self.actor)).fetchone():
            raise AccountingError('Empresa não encontrada ou sem acesso.')
    def audit(self, company, event, detail, document=None):
        self.c.execute('INSERT INTO ei_audit_events(id,company_id,document_id,actor,event_type,detail_json,occurred_at) VALUES(?,?,?,?,?,?,?)',
                       (uid(),company,document,self.actor,event,json.dumps(detail,ensure_ascii=False),now()))
    def charts(self, company):
        self.company(company)
        return [dict(r) for r in self.c.execute('SELECT id,version,sha256,encoding,created_by,created_at,active FROM ei_chart_versions WHERE company_id=? ORDER BY version DESC',(company,))]
    def preview(self, company, raw, encoding):
        self.company(company); return parse_pdc(raw,encoding)
    def activate(self, company, raw, encoding, expected_hash):
        p=self.preview(company,raw,encoding)
        if p['errors']: raise AccountingError('Importação bloqueada: '+ '; '.join(p['errors'][:5]))
        if p['sha256']!=expected_hash: raise AccountingError('Arquivo alterado após a prévia.')
        old=self.c.execute('SELECT * FROM ei_chart_versions WHERE company_id=? AND active=1',(company,)).fetchone()
        if old and old['sha256']==expected_hash and old['encoding']==encoding: return {'id':old['id'],'version':old['version'],'unchanged':True}
        version=self.c.execute('SELECT COALESCE(MAX(version),0)+1 FROM ei_chart_versions WHERE company_id=?',(company,)).fetchone()[0]
        chart=uid(); self.c.execute('UPDATE ei_chart_versions SET active=0 WHERE company_id=?',(company,))
        self.c.execute('INSERT INTO ei_chart_versions VALUES(?,?,?,?,?,?,?,?,1)',(chart,company,version,p['sha256'],encoding,raw,self.actor,now()))
        self.c.executemany('INSERT INTO ei_chart_accounts VALUES(?,?,?,?,?,?,?)',[(chart,r['reduced_code'],r['classification_code'],r['description'],r['kind'],r['source_line'],r['raw_record']) for r in p['accounts']])
        self.audit(company,'chart_activated',{'chart_id':chart,'version':version,'sha256':expected_hash,'count':len(p['accounts'])})
        return {'id':chart,'version':version,'unchanged':False}
    def accounts(self, company, chart):
        self.company(company)
        if not self.c.execute('SELECT 1 FROM ei_chart_versions WHERE id=? AND company_id=?',(chart,company)).fetchone(): raise AccountingError('Plano não encontrado.')
        return [dict(r) for r in self.c.execute('SELECT reduced_code,classification_code,description,kind,source_line FROM ei_chart_accounts WHERE chart_version_id=? ORDER BY source_line',(chart,))]
    def _active_chart(self, company, chart):
        if not self.c.execute('SELECT 1 FROM ei_chart_versions WHERE id=? AND company_id=? AND active=1',(chart,company)).fetchone(): raise AccountingError('Selecione a versão ativa do plano de contas.')
        return {r['reduced_code']:dict(r) for r in self.c.execute('SELECT * FROM ei_chart_accounts WHERE chart_version_id=?',(chart,))}
    def _document(self, doc):
        r=self.c.execute('''SELECT d.*,k.code AS bank_code FROM ei_statement_documents d JOIN companies c ON c.id=d.company_id
          JOIN banks k ON k.id=d.bank_id AND k.company=d.company_id JOIN ei_processing_batches b ON b.id=d.batch_id
          WHERE d.id=? AND c.owner=? AND d.created_by=? AND b.created_by=? AND c.active=1 AND k.active=1''',(doc,self.actor,self.actor,self.actor)).fetchone()
        if not r: raise AccountingError('Documento não encontrado ou sem acesso.')
        return r
    def _run(self, doc):
        run=self.c.execute("SELECT * FROM ei_extraction_runs WHERE document_id=? AND method!='ai_recovery' ORDER BY started_at DESC,id DESC LIMIT 1",(doc['id'],)).fetchone()
        if not run or run['status']!='completed' or doc['status']!='reconciled': raise AccountingError('Extração não conciliada. Resolva as pendências antes da classificação.')
        if self.c.execute("SELECT 1 FROM ei_extraction_issues WHERE document_id=? AND (extraction_run_id=? OR extraction_run_id IS NULL) AND status='open' AND severity IN ('blocking','error')",(doc['id'],run['id'])).fetchone(): raise AccountingError('Há pendências de extração impeditivas.')
        return run['id']
    def _amount(self, tx):
        try:
            a=Decimal(tx['amount_decimal']); d=date.fromisoformat(tx['transaction_date'])
            if not a.is_finite() or a==0 or abs(a)>Decimal('999999999999999.99') or a!=a.quantize(Decimal('.01')): raise ValueError()
        except (ValueError,TypeError,InvalidOperation): raise AccountingError('Data ou valor inválido na extração.')
        if tx['currency']!='BRL' or tx['direction']!=('credit' if a>0 else 'debit') or tx['is_candidate'] or tx['extraction_origin']=='ai': raise AccountingError('Movimentação não elegível para aprovação contábil.')
        return a
    @staticmethod
    def _pair_ok(accounts, bank, sign, debit, credit):
        return debit!=credit and all(x in accounts and accounts[x]['kind']=='A' for x in (debit,credit)) and (debit if sign>0 else credit)==bank
    def suggestions(self, document, chart):
        doc=self._document(document); run=self._run(doc); accounts=self._active_chart(doc['company_id'],chart); bank=doc['bank_code']
        if bank not in accounts or accounts[bank]['kind']!='A': raise AccountingError('Conta bancária não consta como analítica no plano ativo.')
        memory=[dict(r) for r in self.c.execute('SELECT * FROM ei_approved_memory WHERE company_id=? AND bank_id=? AND active=1',(doc['company_id'],doc['bank_id']))]
        manual=[dict(r) for r in self.c.execute('SELECT * FROM ei_manual_memory WHERE company_id=? AND bank_id=? AND active=1',(doc['company_id'],doc['bank_id']))]
        legacy=[dict(r) for r in self.c.execute("SELECT * FROM rules WHERE company=? AND bank=? AND status='active'",(doc['company_id'],doc['bank_id']))]
        # Never reuse a memory from an older chart without explicit reapproval.
        result=[]
        for tx in self.c.execute('SELECT * FROM ei_extracted_transactions WHERE extraction_run_id=? ORDER BY source_order',(run,)):
            item={k:tx[k] for k in ('id','transaction_date','original_description','amount_decimal','source_page','extraction_origin')}
            existing=self.c.execute("SELECT id,chart_version_id,decision_mode FROM ei_accounting_entries WHERE transaction_id=? AND decision_status='approved'",(tx['id'],)).fetchone()
            if existing:
                item.update(status='approved',entry=dict(existing),lines=[dict(x) for x in self.c.execute('SELECT side,reduced_account_code,amount_decimal FROM ei_accounting_entry_lines WHERE entry_id=? ORDER BY line_order',(existing['id'],))]);result.append(item);continue
            try:a=self._amount(tx)
            except AccountingError as e:item.update(status='blocked',reason=str(e));result.append(item);continue
            sign=1 if a>0 else -1; n=literal(tx['original_description']); item.update(status='pending',debit=bank if sign>0 else None,credit=bank if sign<0 else None,reason='Sem regra aprovada.')
            exact=[m for m in memory+[x for x in manual if x['match_kind']=='exact'] if m['sign']==sign and m['normalized']==n]
            keywords=[m for m in legacy if m['kind']=='contains' and m['sign']==sign and literal(m['history']) and (' '+literal(m['history'])+' ') in (' '+n+' ')]
            keywords += [m for m in manual if m['match_kind']=='keyword' and m['sign']==sign and (' '+m['normalized']+' ') in (' '+n+' ')]
            candidates=exact+keywords; basis='exact' if exact else 'keyword'
            if not candidates and n:
                scored=[]
                for m in memory+[x for x in manual if x['match_kind']=='exact']+[x for x in legacy if x['kind']=='similar']:
                    if m['sign']!=sign: continue
                    other=literal(m.get('original_description',m.get('history','')))
                    if re.findall(r'\d+',n)!=re.findall(r'\d+',other): continue
                    score=fuzz.ratio(n,other)
                    if score>=85: scored.append((score,m))
                if scored:
                    top=max(s for s,_ in scored);candidates=[m for s,m in scored if s>=top-5];basis='similarity'
            if candidates:
                pairs={(m['debit'],m['credit']) for m in candidates}
                if len(pairs)>1: item.update(status='conflict',reason='Regras divergentes; revisão manual.')
                elif any(m.get('chart_version_id',chart)!=chart for m in candidates): item.update(status='review',reason='Regra de versão anterior; confirme manualmente.')
                else:
                    d,c=next(iter(pairs))
                    if not self._pair_ok(accounts,bank,sign,d,c):item.update(status='blocked_rule',reason='Regra contém conta inválida ou direção incompatível.')
                    else:item.update(status='suggested' if basis!='similarity' else 'review',debit=d,credit=c,reason=basis,rule_ids=[m['id'] for m in candidates])
            result.append(item)
        return {'chart_version_id':chart,'extraction_run_id':run,'items':result}
    def approve_group(self, document, chart, run_id, items):
        """Re-evaluate compatible suggestions inside the same write transaction."""
        if not isinstance(items,list) or not 2<=len(items)<=600:
            raise AccountingError('Selecione entre 2 e 600 movimentações para o grupo.')
        if any(not isinstance(x,dict) or not isinstance(x.get('transaction_id'),str) for x in items):
            raise AccountingError('Grupo inválido.')
        if len({x['transaction_id'] for x in items})!=len(items):
            raise AccountingError('Movimentações duplicadas no grupo.')
        review=self.suggestions(document,chart)
        if review['extraction_run_id']!=run_id:raise AccountingError('Extração alterada. Reabra a revisão.')
        by_id={t['id']:t for t in review['items']};signature=None;decisions=[]
        for expected in items:
            t=by_id.get(expected['transaction_id'])
            if not t or t['status']!='suggested' or t['reason'] not in ('exact','keyword') or not t.get('rule_ids'):
                raise AccountingError('Grupo contém movimentação sem sugestão compatível.')
            if not isinstance(expected.get('rule_ids'),list) or not all(isinstance(r,str) for r in expected['rule_ids']) or any(expected.get(k)!=t.get(k) for k in ('debit','credit','amount_decimal','reason')) or sorted(expected['rule_ids'])!=sorted(t['rule_ids']):
                raise AccountingError('Sugestões alteradas. Reabra a revisão.')
            sig=(t['amount_decimal'].startswith('-'),t['debit'],t['credit'],t['reason'],tuple(sorted(t['rule_ids'])),literal(t['original_description']))
            if signature is not None and sig!=signature:raise AccountingError('Grupo possui classificações ou históricos incompatíveis.')
            signature=sig; amount=t['amount_decimal'].lstrip('-')
            decisions.append({'transaction_id':t['id'],'mode':'approve_once','lines':[{'side':'debit','account':t['debit'],'amount':amount},{'side':'credit','account':t['credit'],'amount':amount}]})
        return self.approve(document,chart,run_id,decisions)

    def approve(self, document, chart, run_id, decisions):
        if not isinstance(chart,str) or not isinstance(run_id,str): raise AccountingError('Selecione o plano e processamento.')
        doc=self._document(document); run=self._run(doc); accounts=self._active_chart(doc['company_id'],chart); bank=doc['bank_code']
        if run!=run_id: raise AccountingError('Extração alterada. Reabra a revisão.')
        if not isinstance(decisions,list) or not 1<=len(decisions)<=600: raise AccountingError('Selecione de 1 a 600 decisões.')
        if any(not isinstance(x,dict) or not isinstance(x.get('transaction_id'),str) for x in decisions): raise AccountingError('Decisão inválida.')
        if len({x['transaction_id'] for x in decisions})!=len(decisions): raise AccountingError('Decisões duplicadas.')
        if self.c.execute('''SELECT 1 FROM ei_accounting_entries e JOIN ei_statement_documents d ON d.id=e.document_id
           WHERE d.company_id=? AND d.content_sha256=? AND d.id!=? AND e.decision_status='approved' ''',(doc['company_id'],doc['content_sha256'],document)).fetchone(): raise AccountingError('Mesmo PDF já possui aprovação em outro documento.')
        entries=[]; learned_count=0
        for decision in decisions:
            tx=self.c.execute('SELECT * FROM ei_extracted_transactions WHERE id=? AND extraction_run_id=? AND document_id=?',(decision['transaction_id'],run,document)).fetchone()
            if not tx: raise AccountingError('Movimentação fora do processamento selecionado.')
            a=self._amount(tx); mode=decision.get('mode'); lines=decision.get('lines')
            if mode not in ('approve_once','approve_and_learn') or not isinstance(lines,list) or not 2<=len(lines)<=100: raise AccountingError('Modo ou partidas inválidas.')
            existing=self.c.execute("SELECT id FROM ei_accounting_entries WHERE transaction_id=? AND decision_status='approved'",(tx['id'],)).fetchone()
            if existing: raise AccountingError('Movimentação já aprovada. Revogue antes de corrigir.')
            validated=[]; totals={'debit':Decimal(0),'credit':Decimal(0)}; bank_side='debit' if a>0 else 'credit'; bank_total=Decimal(0)
            for line in lines:
                if not isinstance(line,dict):raise AccountingError('Partida inválida.')
                side,code,v=line.get('side'),line.get('account'),line.get('amount')
                if not isinstance(side,str) or side not in totals or not isinstance(code,str) or code not in accounts or accounts[code]['kind']!='A':raise AccountingError('Conta inexistente, sintética ou lado inválido.')
                if not isinstance(v,str) or not re.fullmatch(r'[0-9]{1,15}(?:\.[0-9]{1,2})?',v):raise AccountingError('Informe valor decimal positivo com até duas casas.')
                value=Decimal(v)
                if value<=0:raise AccountingError('Valor deve ser positivo.')
                if code==bank:
                    if side!=bank_side:raise AccountingError('Direção da conta bancária incorreta.')
                    bank_total+=value
                elif side==bank_side:raise AccountingError('A partida no lado bancário deve usar a conta bancária selecionada.')
                totals[side]+=value;validated.append((side,code,value))
            if bank_total!=abs(a) or totals['debit']!=abs(a) or totals['credit']!=abs(a):raise AccountingError('Débitos, créditos e valor bancário devem coincidir exatamente.')
            if mode=='approve_and_learn' and len(validated)!=2:raise AccountingError('Aprendizado disponível somente para partidas simples.')
            entry=uid(); self.c.execute('INSERT INTO ei_accounting_entries(id,company_id,bank_id,document_id,transaction_id,decision_status,decision_mode,chart_version_id,approved_by,approved_at,created_at) VALUES(?,?,?,?,?,\'approved\',?,?,?,?,?)',(entry,doc['company_id'],doc['bank_id'],document,tx['id'],mode,chart,self.actor,now(),now()))
            for i,(side,code,value) in enumerate(validated):self.c.execute('INSERT INTO ei_accounting_entry_lines(id,entry_id,side,reduced_account_code,amount_decimal,line_order) VALUES(?,?,?,?,?,?)',(uid(),entry,side,code,format(value,'.2f'),i))
            n=literal(tx['original_description']); sign=1 if a>0 else -1
            if len(validated)==2 and n:
                d=next(code for side,code,_ in validated if side=='debit'); cr=next(code for side,code,_ in validated if side=='credit')
                old=self.c.execute('SELECT * FROM ei_approved_memory WHERE company_id=? AND bank_id=? AND normalized=? AND sign=? AND active=1',(doc['company_id'],doc['bank_id'],n,sign)).fetchone()
                manual_matches=[m for m in self._managed_active(doc['company_id'],doc['bank_id']) if m['source']=='manual' and m['sign']==sign and self._matches(m,n)]
                if mode=='approve_and_learn':
                    self._check_rule_overlap(doc['company_id'],doc['bank_id'],n,sign,d,cr,'exact',chart,allow_existing_exact=True)
                    if old and (old['debit'],old['credit'])!=(d,cr):raise AccountingError('Memória conflitante. Desative a regra anterior explicitamente.')
                    if old and old['chart_version_id']!=chart:
                        self.c.execute('UPDATE ei_approved_memory SET active=0 WHERE id=?',(old['id'],));old=None
                    if not old and not any(m['match_kind']=='exact' and m['chart_version_id']==chart for m in manual_matches):
                        rule_id=uid(); learned_count+=1
                        self.c.execute('INSERT INTO ei_approved_memory VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,0)',(rule_id,doc['company_id'],doc['bank_id'],n,tx['original_description'],sign,d,cr,chart,entry,self.actor,now()))
                        self.audit(doc['company_id'],'memory_learned',{'entry_id':entry,'rule_id':rule_id},document)
                if old and old['chart_version_id']==chart and (old['debit'],old['credit'])==(d,cr):self.c.execute('UPDATE ei_approved_memory SET reuse_count=reuse_count+1 WHERE id=?',(old['id'],))
                for m in manual_matches:
                    if m['chart_version_id']==chart and (m['debit'],m['credit'])==(d,cr):self.c.execute('UPDATE ei_manual_memory SET reuse_count=reuse_count+1 WHERE id=?',(m['id'],))
            elif mode=='approve_and_learn':raise AccountingError('Histórico sem conteúdo para aprendizado.')
            self.audit(doc['company_id'],'accounting_approved',{'entry_id':entry,'transaction_id':tx['id'],'chart_id':chart,'mode':mode},document);entries.append(entry)
        return {'entry_ids':entries,'learned_count':learned_count}
    def memory(self, company, bank):
        self.company(company)
        if not self.c.execute('SELECT 1 FROM banks WHERE id=? AND company=? AND active=1',(bank,company)).fetchone():raise AccountingError('Conta bancária não encontrada.')
        return [dict(x) for x in self.c.execute('SELECT * FROM ei_approved_memory WHERE company_id=? AND bank_id=? ORDER BY approved_at DESC',(company,bank))]
    def _bank(self, company, bank):
        self.company(company)
        row=self.c.execute('SELECT code FROM banks WHERE id=? AND company=? AND active=1',(bank,company)).fetchone()
        if not row: raise AccountingError('Conta bancária não encontrada.')
        return row['code']
    def managed_rules(self, company, bank):
        self._bank(company,bank)
        learned=[{**r,'source':'learned','match_kind':'exact'} for r in self.memory(company,bank)]
        manual=[{**dict(r),'source':'manual'} for r in self.c.execute('SELECT * FROM ei_manual_memory WHERE company_id=? AND bank_id=?',(company,bank))]
        # Excel rules are shared with a separate workflow; display them, but do not mutate them here.
        legacy=[{'id':r['id'],'source':'legacy','match_kind':'keyword' if r['kind']=='contains' else 'similar',
                 'original_description':r['history'],'normalized':literal(r['history']),'sign':r['sign'],
                 'debit':r['debit'],'credit':r['credit'],'active':int(r['status']=='active'),
                 'chart_version_id':None,'reuse_count':None,'approved_at':''}
                for r in self.c.execute('SELECT * FROM rules WHERE company=? AND bank=?',(company,bank))]
        return sorted(learned+manual+legacy,key=lambda r:(r['active'],r['approved_at'],r['id']),reverse=True)
    def _managed_active(self, company, bank):
        return [r for r in self.managed_rules(company,bank) if r['active']]
    @staticmethod
    def _matches(rule, normalized):
        return rule['normalized']==normalized if rule['match_kind']=='exact' else rule['match_kind']=='keyword' and (' '+rule['normalized']+' ') in (' '+normalized+' ')
    def _check_rule_overlap(self, company, bank, n, sign, debit, credit, kind, chart, exclude=None, allow_existing_exact=False):
        candidate={'normalized':n,'match_kind':kind}
        for r in self._managed_active(company,bank):
            if (r['source'],r['id'])==exclude or r['sign']!=sign or r['match_kind']=='similar':continue
            if not (self._matches(r,n) or self._matches(candidate,r['normalized'])):continue
            same=(r['debit'],r['credit'])==(debit,credit)
            if not same:raise AccountingError('Memória ou regra conflitante: '+r['original_description']+'. Edite ou exclua a regra anterior antes de continuar.')
            if allow_existing_exact and r['source']=='manual' and r['chart_version_id']!=chart:
                raise AccountingError('Regra manual de plano anterior: '+r['original_description']+'. Edite a regra no plano ativo.')
            if r['normalized']==n and r['match_kind']==kind and not allow_existing_exact:
                raise AccountingError('Já existe uma regra ativa com este histórico e sentido. Edite a regra existente.')
    def save_managed_rule(self, company, bank, body, source=None, rule=None):
        bank_code=self._bank(company,bank)
        chart=body.get('chart_version_id');history=body.get('history');sign=body.get('sign');kind=body.get('match_kind');debit=body.get('debit');credit=body.get('credit')
        if not isinstance(chart,str) or not isinstance(history,str) or not 1<=len(history.strip())<=500 or not literal(history) or type(sign) is not int or sign not in (-1,1) or kind not in ('exact','keyword') or not isinstance(debit,str) or not isinstance(credit,str):raise AccountingError('Informe histórico, tipo, sentido e contas válidas.')
        history=history.strip();n=literal(history);accounts=self._active_chart(company,chart)
        if not self._pair_ok(accounts,bank_code,sign,debit,credit):raise AccountingError('Use contas analíticas distintas e a conta bancária no lado correto.')
        old=None
        if source is not None:
            if source not in ('learned','manual'):raise AccountingError('Regra não editável nesta tela.')
            old=next((r for r in self._managed_active(company,bank) if r['source']==source and r['id']==rule),None)
            if not old:raise AccountingError('Regra ativa não encontrada. Atualize a lista.')
        self._check_rule_overlap(company,bank,n,sign,debit,credit,kind,chart,exclude=(source,rule))
        if old:
            self._disable_managed(company,bank,source,rule)
        rid=uid();self.c.execute('INSERT INTO ei_manual_memory VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,0)',(rid,company,bank,n,history,sign,debit,credit,chart,kind,self.actor,now()))
        self.audit(company,'managed_rule_edited' if old else 'managed_rule_created',{'rule_id':rid,'bank_id':bank,'previous_id':rule,'previous_source':source,'history':history,'sign':sign,'debit':debit,'credit':credit,'match_kind':kind,'chart_id':chart})
        return {'id':rid}
    def _disable_managed(self, company, bank, source, rule):
        table={'learned':'ei_approved_memory','manual':'ei_manual_memory'}.get(source)
        if not table or not self.c.execute('UPDATE '+table+' SET active=0 WHERE id=? AND company_id=? AND bank_id=? AND active=1',(rule,company,bank)).rowcount:raise AccountingError('Regra ativa não encontrada ou não editável.')
    def delete_managed_rule(self, company, bank, source, rule, reason):
        self._bank(company,bank)
        if not isinstance(reason,str) or not reason.strip() or len(reason)>500:raise AccountingError('Informe o motivo da exclusão.')
        self._disable_managed(company,bank,source,rule)
        self.audit(company,'managed_rule_deleted',{'rule_id':rule,'source':source,'bank_id':bank,'reason':reason.strip()})

    def deactivate(self, company, bank, rule, reason):
        if not isinstance(reason,str) or not reason.strip() or len(reason)>500:raise AccountingError('Informe o motivo da desativação.')
        self.memory(company,bank)
        if not self.c.execute('UPDATE ei_approved_memory SET active=0 WHERE id=? AND company_id=? AND bank_id=? AND active=1',(rule,company,bank)).rowcount:raise AccountingError('Regra ativa não encontrada.')
        self.audit(company,'memory_deactivated',{'rule_id':rule,'reason':reason})
    def revoke(self, document, entry, reason):
        doc=self._document(document)
        if not isinstance(reason,str) or not reason.strip() or len(reason)>500:raise AccountingError('Informe o motivo da revogação.')
        if self.c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ei_export_items'").fetchone() and self.c.execute('SELECT 1 FROM ei_export_items WHERE entry_id=? AND active=1',(entry,)).fetchone():raise AccountingError('Lançamento vinculado a lote de exportação ativo. Cancele o lote após conferir o estorno externo antes de revogar.')
        if not self.c.execute("UPDATE ei_accounting_entries SET decision_status='superseded' WHERE id=? AND document_id=? AND decision_status='approved'",(entry,document)).rowcount:raise AccountingError('Aprovação ativa não encontrada.')
        self.c.execute('UPDATE ei_approved_memory SET active=0 WHERE entry_id=?',(entry,))
        self.audit(doc['company_id'],'accounting_revoked',{'entry_id':entry,'reason':reason},document)

import io, zipfile, re, unicodedata, posixpath, math
from decimal import Decimal, InvalidOperation
from copy import deepcopy
from lxml import etree as E
from rapidfuzz import fuzz

NS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
Q=lambda x:f'{{{NS}}}{x}'
MAX=25*1024*1024
class Invalid(ValueError): pass

def parse(b):
    try:
        root=E.fromstring(b, parser=E.XMLParser(resolve_entities=False,no_network=True,remove_blank_text=False))
        if root.getroottree().docinfo.doctype: raise Invalid('XML com DTD não permitido.')
        return root
    except E.XMLSyntaxError as e: raise Invalid('XML inválido.') from e

def norm(s):
    s=''.join(c for c in unicodedata.normalize('NFKD',str(s).upper()) if not unicodedata.combining(c))
    s=re.sub(r'\b(?:JANEIRO|FEVEREIRO|MARCO|ABRIL|MAIO|JUNHO|JULHO|AGOSTO|SETEMBRO|OUTUBRO|NOVEMBRO|DEZEMBRO|JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)\b',' ',s)
    s=re.sub(r'\b(?:REF\.?\s*)?\d{1,2}[/.-]\d{2,4}\b',' ',s)
    return ' '.join(re.findall(r'[A-Z0-9]+',s))

def account(v):
    s=str(v or '').strip()
    if re.fullmatch(r'\d+\.0+',s): s=s.split('.')[0]
    if not re.fullmatch(r'\d{1,30}',s) or not int(s): raise Invalid('Informe um código de conta positivo, apenas números.')
    return s

def amount(v):
    s=str(v or '').strip().replace('R$','').replace('\u00a0','').replace(' ','')
    if ',' in s: s=s.replace('.','').replace(',','.')
    if s.startswith('(') and s.endswith(')'): s='-'+s[1:-1]
    try:
        d=Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation: return None

def pair(bank, sign, debit, credit):
    d,c=account(debit),account(credit)
    if d==c or (sign>0 and d!=bank) or (sign<0 and c!=bank) or not sign: raise Invalid('Débito/crédito incompatíveis com a conta bancária e o sentido da movimentação.')
    return d,c

def colnum(s):
    n=0
    for c in s: n=n*26+ord(c)-64
    return n

def cellcol(s): return re.match(r'^[A-Z]+',s or '').group() if re.match(r'^[A-Z]+',s or '') else ''

class Book:
    def __init__(self, data):
        if len(data)>MAX: raise Invalid('Arquivo acima de 25 MB.')
        self.data=data
        try:
            z=zipfile.ZipFile(io.BytesIO(data)); infos=z.infolist()
            if len(infos)>3000 or sum(i.file_size for i in infos)>150*1024*1024: raise Invalid('Arquivo excede os limites de descompactação.')
            names=[i.filename for i in infos]
            if len(set(names))!=len(names) or any(i.flag_bits&1 for i in infos): raise Invalid('Arquivo protegido ou estrutura ambígua.')
            if any(n.startswith('_xmlsignatures/') or 'vbaProject' in n for n in names): raise Invalid('Arquivo assinado ou com macros não suportado.')
            self.parts={n:z.read(n) for n in names}; self.infos=infos; self.comment=z.comment
            wb=parse(self.parts['xl/workbook.xml']); rels=parse(self.parts['xl/_rels/workbook.xml.rels']); targets={r.get('Id'):r.get('Target') for r in rels if r.get('TargetMode')!='External'}
            prot=wb.find(Q('workbookProtection'))
            if prot is not None and any(v not in ('0','false','') for v in prot.attrib.values()): raise Invalid('Pasta de trabalho protegida.')
            self.sheets={}
            for s in wb.findall('.//'+Q('sheet')):
                t=targets.get(s.get('{'+REL+'}id'),''); p=t.lstrip('/') if t.startswith('/') else posixpath.normpath(posixpath.join('xl',t))
                if p in self.parts and parse(self.parts[p]).tag==Q('worksheet'): self.sheets[s.get('name')]=p
            if not self.sheets: raise Invalid('Nenhuma aba de dados compatível.')
            self.shared=[]
            if 'xl/sharedStrings.xml' in self.parts:
                self.shared=[''.join(t.text or '' for t in si.iter(Q('t'))) for si in parse(self.parts['xl/sharedStrings.xml']).findall(Q('si'))]
        except (zipfile.BadZipFile,KeyError,RuntimeError,NotImplementedError) as e: raise Invalid('Arquivo .xlsx inválido, protegido ou corrompido.') from e
    def sheet(self,name):
        if name not in self.sheets: raise Invalid('Selecione uma aba válida.')
        r=parse(self.parts[self.sheets[name]])
        if r.find(Q('sheetProtection')) is not None: raise Invalid('Aba protegida; exportação bloqueada.')
        return r
    def val(self,c):
        if c is None: return ''
        if c.find(Q('f')) is not None: return None
        v=c.findtext(Q('v')) or ''
        if c.get('t')=='s':
            try:return self.shared[int(v)]
            except (ValueError,IndexError):raise Invalid('Referência de texto inválida.')
        if c.get('t')=='inlineStr':return ''.join(t.text or '' for t in c.iter(Q('t')))
        return v
    def cells(self,r):return {c.get('r'):c for c in r.findall(Q('c'))}
    def inspect(self,name):
        root=self.sheet(name); rows=root.findall('.//'+Q('sheetData')+'/'+Q('row'))
        aliases={'date':{'DATA','DATA MOVIMENTO','DATA MOVIMENTACAO','DATA LANCAMENTO','DT MOVIMENTO'},'history':{'HISTORICO','DESCRICAO','HISTORICO DESCRICAO','LANCAMENTO','DETALHE','DESCRICAO HISTORICO'},'value':{'VALOR','VALOR R','VALOR MOVIMENTO','VALOR MOVIMENTACAO','VALOR LANCAMENTO'},'debit':{'DEBITO','CONTA DEBITO','CTA DEBITO','CONTA DE DEBITO'},'credit':{'CREDITO','CONTA CREDITO','CTA CREDITO','CONTA DE CREDITO'}}
        best={}; header=1; preview=[]
        for r in rows[:100]:
            rn=int(r.get('r')); vals={cellcol(k):self.val(c) for k,c in self.cells(r).items()}; m={}
            for col,v in vals.items():
                for key,opts in aliases.items():
                    if norm(v) in opts and key not in m:m[key]=col
            if len(m)>len(best):best=m;header=rn
            if len(preview)<15:preview.append({'row':rn,'cells':vals})
        return {'header':header,'mapping':best,'preview':preview}
    def rows(self,name,header,mapping):
        if set(mapping)!={'date','history','value','debit','credit'} or len(set(mapping.values()))!=5 or any(not re.fullmatch('[A-Z]{1,3}',c) or colnum(c)>16384 for c in mapping.values()):raise Invalid('Mapeie cinco colunas distintas e válidas.')
        if not 1<=header<=1048576:raise Invalid('Linha de cabeçalho inválida.')
        root=self.sheet(name); out=[]; skipped=0
        for r in root.findall('.//'+Q('sheetData')+'/'+Q('row')):
            rn=int(r.get('r'))
            if rn<=header:continue
            cells=self.cells(r); vs={k:self.val(cells.get(c+str(rn))) for k,c in mapping.items()}; a=amount(vs['value']); hist=str(vs['history'] or '').strip()
            if not hist or not vs['date'] or a is None or not a or re.match(r'^(SALDO|TOTAL|SUBTOTAL)\b',norm(hist)):
                if any(v for v in vs.values()):skipped+=1
                continue
            out.append({'row':rn,'date':vs['date'],'history':hist,'value':str(a),'sign':1 if a>0 else -1,'debit':vs['debit'],'credit':vs['credit'],'blocked':vs['debit'] is None or vs['credit'] is None})
        if len(out)>20000:raise Invalid('Limite de 20.000 movimentações por importação.')
        return out,skipped
    def export(self,name,changes):
        path=self.sheets[name]; original=self.sheet(name); root=deepcopy(original); data=root.find(Q('sheetData')); rows={int(r.get('r')):r for r in data.findall(Q('row'))}; prior={}
        for addr,value in changes.items():
            value=account(value); col=cellcol(addr); rn=int(addr[len(col):]); r=rows.get(rn)
            if r is None:raise Invalid('Linha de destino não existe.')
            for merge in root.findall('.//'+Q('mergeCell')):
                bounds=merge.get('ref').split(':'); a,b=bounds[0],bounds[-1]; ca,cb=cellcol(a),cellcol(b)
                if colnum(ca)<=colnum(col)<=colnum(cb) and int(a[len(ca):])<=rn<=int(b[len(cb):]):raise Invalid('Célula mesclada; exportação bloqueada.')
            c=self.cells(r).get(addr); prior[addr]=deepcopy(c) if c is not None else None
            if c is not None:
                if self.val(c) not in ('',) or c.get('t') not in (None,'n','inlineStr','s','str') or any(ch.tag not in (Q('v'),Q('is')) for ch in c):raise Invalid('Destino contém valor, fórmula ou recurso incompatível: '+addr)
                for ch in list(c):c.remove(ch)
            else:
                c=E.Element(Q('c'),r=addr); idx=next((i for i,ch in enumerate(r) if ch.tag!=Q('c') or colnum(cellcol(ch.get('r')))>colnum(col)),len(r));r.insert(idx,c)
            # store codes as numeric only if Excel can represent them exactly, otherwise inline text
            if len(value)<=15 and not value.startswith('0'):
                c.set('t','n'); E.SubElement(c,Q('v')).text=value
            else:
                c.set('t','inlineStr'); E.SubElement(E.SubElement(c,Q('is')),Q('t')).text=value
        xml=E.tostring(root,encoding='UTF-8',xml_declaration=True)
        check=parse(xml)
        for addr,old in prior.items():
            col=cellcol(addr); rn=int(addr[len(col):]); r=next(r for r in check.find(Q('sheetData')).findall(Q('row')) if int(r.get('r'))==rn); c=self.cells(r)[addr]
            if self.val(c)!=changes[addr]:raise Invalid('Falha na conferência do código exportado.')
            if old is None:r.remove(c)
            else:r.replace(c,old)
        if E.tostring(check,method='c14n')!=E.tostring(original,method='c14n'):raise Invalid('Falha na validação de integridade da aba.')
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:
            z.comment=self.comment
            for i in self.infos:z.writestr(i,xml if i.filename==path and changes else self.parts[i.filename])
        result=buf.getvalue(); validated=Book(result)
        if set(validated.parts)!=set(self.parts) or any(validated.parts[n]!=b for n,b in self.parts.items() if n!=path):raise Invalid('Falha na preservação dos componentes do Excel.')
        return result

def keyword_norm(s):
    """Literal tokens: ignore accents, case and punctuation, not dates or identifiers."""
    s=''.join(c for c in unicodedata.normalize('NFKD',str(s).upper()) if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[A-Z0-9]+',s))

def suggest(row,rules):
    if row['blocked']:return {'status':'blocked','score':0}
    n=norm(row['history']); literal=keyword_norm(row['history']); matches=[]; direct=[]; exact=[]
    for rule in rules:
        if rule['sign']!=row['sign']:continue
        other=rule['normalized']
        if rule.get('kind','similar')=='contains':
            if other and (' '+other+' ') in (' '+literal+' '):direct.append(rule)
            continue
        if not n:continue
        score=100 if n==other else round(fuzz.ratio(n,other))
        if re.findall(r'\d+',n)!=re.findall(r'\d+',other):score=min(score,69)
        if score==100:exact.append(rule)
        if score>=80:matches.append((score,rule))
    if direct:
        # Explicit criteria take priority over fuzzy similarity, but not over a contradictory exact match.
        contenders=direct+exact
        if len({(r['debit'],r['credit']) for r in contenders})>1:
            return {'status':'conflict','score':100,'origin':'Regras divergentes: '+'; '.join(r['history'] for r in contenders)[:500]}
        r=sorted(direct,key=lambda x:(-len(x['normalized']),x['id']))[0]
        return {'status':'suggested','score':100,'debit':r['debit'],'credit':r['credit'],'rule':r['id'],'origin':'Contém: '+r['history']}
    matches.sort(key=lambda x:x[0],reverse=True)
    if not matches:return {'status':'pending','score':0}
    score,r=matches[0]
    if any(s>=score-5 and (rr['debit'],rr['credit'])!=(r['debit'],r['credit']) for s,rr in matches[1:]):return {'status':'conflict','score':score}
    return {'status':'suggested' if score>=94 else 'review','score':score,'debit':r['debit'],'credit':r['credit'],'rule':r['id'],'origin':r['history']}

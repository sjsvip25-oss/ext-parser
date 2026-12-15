"""Human/AI-readable rule exchange, no executable expressions."""
import csv, io
from engine import Invalid, norm, keyword_norm, pair
HEADER=['TIPO','TEXTO','SINAL','DEBITO','CREDITO','STATUS']
KINDS={'CONTEM':'contains','SIMILAR':'similar'}
SIGNS={'NEGATIVO':-1,'POSITIVO':1}
STATES={'ATIVA':'active','INATIVA':'inactive','EXCLUIDA':'deleted'}
LIMIT=10000
MAX_TEXT=4*1024*1024

def validate_rule(b,bank):
    kind=b.get('kind','contains');history=b.get('history');sign=b.get('sign');status=b.get('status','active')
    if kind not in KINDS.values() or type(sign)!=int or sign not in (-1,1) or status not in STATES.values():raise Invalid('Tipo, sinal ou status inválido.')
    if not isinstance(history,str) or not history.strip() or len(history)>(1000 if kind=='contains' else 32767) or '\x00' in history or (kind=='contains' and any(ch in history for ch in '\r\n')):raise Invalid('Texto vazio, excessivamente longo ou com caracteres inválidos.')
    history=history.strip();normalized=(keyword_norm if kind=='contains' else norm)(history)
    if not normalized:raise Invalid('Texto vazio após normalização.')
    d,cr=pair(bank,sign,b.get('debit'),b.get('credit'))
    return dict(kind=kind,history=history,normalized=normalized,sign=sign,debit=d,credit=cr,status=status)

def dump_rules(rules):
    buf=io.StringIO();w=csv.writer(buf,delimiter='|',lineterminator='\n');w.writerow(HEADER)
    rev=lambda mapping,value:next(k for k,v in mapping.items() if v==value)
    for r in rules:w.writerow([rev(KINDS,r['kind']),' '.join(r['history'].splitlines()),rev(SIGNS,r['sign']),r['debit'],r['credit'],rev(STATES,r['status'])])
    return buf.getvalue()

def parse_rules(text,bank):
    if not isinstance(text,str) or len(text.encode('utf-8'))>MAX_TEXT:raise Invalid('Texto inválido ou acima de 4 MB.')
    lines=[(i,line) for i,line in enumerate(text.lstrip('\ufeff').splitlines(),1) if line.strip() and not line.lstrip().startswith('#')]
    if not lines or len(lines)>LIMIT+1:raise Invalid('Informe até 10.000 regras por importação.')
    def fields(line):return [v.strip() for v in next(csv.reader([line],delimiter='|',strict=True))]
    try:
        if [x.upper() for x in fields(lines[0][1])]!=HEADER:raise Invalid('Cabeçalho obrigatório: '+'|'.join(HEADER))
    except csv.Error:raise Invalid('Cabeçalho inválido.')
    result=[]
    for i,line in lines[1:]:
        try:
            f=fields(line)
            if len(f)!=6:raise Invalid('Esperadas 6 colunas separadas por |.')
            k,h,s,d,c,t=f
            r=validate_rule(dict(kind=KINDS.get(k.upper()),history=h,sign=SIGNS.get(s.upper()),debit=d,credit=c,status=STATES.get(t.upper())),bank)
            result.append(dict(line=i,rule=r))
        except (Invalid,csv.Error) as e:result.append(dict(line=i,error=str(e)))
    return result

def key(r):return (r['kind'],r['normalized'],r['sign'])
def classification(r):return (r['debit'],r['credit'])
def evaluate(r,existing):
    same=[x for x in existing if key(x)==key(r)]
    if r['status']=='active' and any(x['status']=='active' and classification(x)!=classification(r) for x in same):return 'conflict'
    if any(x['status']==r['status'] and classification(x)==classification(r) for x in same):return 'duplicate'
    return 'ready'

"""BB clássico com período compacto e linhas horizontais delimitando registros.

A detecção é adicional e restrita ao layout; os perfis antigos permanecem intactos.
"""
from datetime import datetime
from decimal import Decimal
import re
import fitz
from .models import Checkpoint
from .normalize import upper_description
from .strategies import _make_tx

PERIOD = re.compile(r"Período:\s*(\d{2})\s+a\s+(\d{2}/\d{2}/\d{4})", re.I)
DATE = re.compile(r"\d{2}/\d{2}/\d{4}")
MONEY = re.compile(r"([\d.]+,\d{2})\s*(\([+-]\)|\*)")
HEADERS = ('Dia', 'Lote', 'Documento', 'Histórico', 'Valor')


def matches(pages):
    if not pages:
        return False
    text = pages[0].text
    return (bool(PERIOD.search(text)) and 'Extrato de Conta Corrente' in text
            and all(h in pages[0].lines for h in HEADERS))


def parse(path, pages, metadata):
    period = PERIOD.search(pages[0].text)
    end = datetime.strptime(period[2], '%d/%m/%Y').date()
    start = end.replace(day=int(period[1]))
    metadata.period_start, metadata.period_end = start, end
    holder = re.search(r'(?m)^Cliente:\s*([^\n]+)', pages[0].text)
    if holder:
        metadata.holder = holder[1].strip()
    txs, cps, discarded, checkpoints = [], [], [], []

    def join(words):
        return ' '.join(w[4] for w in sorted(words, key=lambda w: (round(w[1], 1), w[0])))

    with fitz.open(path) as doc:
        for page in doc:
            pg = page.number + 1
            words = page.get_text('words')
            header = next((w for w in words if w[4] == 'Histórico' and any(v[4] == 'Documento' and abs(v[1]-w[1]) < 2 for v in words)), None)
            if header is None:
                # Some BB exports append a final identification-only sheet after SALDO.
                # Skip only an exact repeat of the account header, with no other text,
                # after the final checkpoint; never skip an unrecognized transaction page.
                identity = pages[0].text.split('Lançamentos', 1)[0].split()
                if (pg == len(doc) and checkpoints and checkpoints[-1][1] == 'SALDO'
                        and checkpoints[-1][0] == len(txs)
                        and page.get_text().split() == identity):
                    continue
                raise ValueError(f'BB período compacto, página {pg}: cabeçalho ausente; revisão necessária.')
            hw = {w[4]: w for w in words if abs(w[1]-header[1]) < 2}
            if not all(h in hw for h in HEADERS):
                raise ValueError(f'BB período compacto, página {pg}: cabeçalho incompleto.')
            xl, xd, xh = (hw[h][0]-2 for h in ('Lote','Documento','Histórico'))
            right = hw['Valor'][2]
            # Use actual right-aligned monetary tokens, not the position of the label.
            vals = [w for w in words if w[1] > header[3] and re.fullmatch(r'[\d.]+,\d{2}', w[4]) and w[0] > xh and w[2] > right-40]
            if not vals:
                raise ValueError(f'BB período compacto, página {pg}: valores ausentes.')
            xv = min(w[0] for w in vals)-3
            edges = sorted({round(i[1].y, 2) for d in page.get_drawings() for i in d['items']
                            if i[0]=='l' and abs(i[1].y-i[2].y)<1 and abs(i[1].x-i[2].x)>page.rect.width*.75 and i[1].y>header[3]-1})
            if len(edges)<2:
                raise ValueError(f'BB período compacto, página {pg}: grade insuficiente.')
            for top, bottom in zip(edges, edges[1:]):
                row = [w for w in words if top <= (w[1]+w[3])/2 < bottom]
                if not row:
                    continue
                day = join([w for w in row if w[0]<xl])
                document = join([w for w in row if xd<=w[0]<xh])
                desc = upper_description(join([w for w in row if xh<=w[0]<xv]))
                val = join([w for w in row if w[0]>=xv])
                m = MONEY.fullmatch(val)
                if not DATE.fullmatch(day) or not m or not desc:
                    raise ValueError(f'BB período compacto, página {pg}, faixa {top}: registro não demonstrável: {day} | {desc} | {val}')
                dt = datetime.strptime(day, '%d/%m/%Y').date()
                amount = Decimal(m[1].replace('.','').replace(',','.')) * (-1 if m[2]=='(-)' else 1)
                if desc.replace(' ', '')=='SALDO':
                    desc='SALDO'
                if desc in ('SALDO ANTERIOR','SALDO DO DIA','SALDO') and m[2]!='*':
                    cps.append(Checkpoint(dt, amount, pg, desc))
                    checkpoints.append((len(txs),desc,amount))
                    continue
                if m[2]=='*' and 'DEPÓSITO BLOQUEAD' in desc:
                    discarded.append({'page':pg,'reason':'Depósito bloqueado; não altera saldo disponível','raw':join(row)})
                    continue
                if not document or not start<=dt<=end or m[2]=='*':
                    raise ValueError(f'BB período compacto, página {pg}: documento, sinal ou período não demonstrável.')
                txs.append(_make_tx(dt,desc,amount,'Banco do Brasil',pg,document=document,raw=join(row),strategy='bb_compact_grid'))
            outside = [w for w in words if w[1]>header[3] and not edges[0] <= (w[1]+w[3])/2 < edges[-1] and (DATE.fullmatch(w[4]) or re.fullmatch(r'[\d.]+,\d{2}',w[4]))]
            if outside:
                raise ValueError(f'BB período compacto, página {pg}: possível lançamento fora da grade.')
    # Validate by physical row order, including an opening balance from an older month.
    if not checkpoints or checkpoints[0][1]!='SALDO ANTERIOR' or checkpoints[-1][1]!='SALDO' or checkpoints[-1][0]!=len(txs):
        metadata.warnings.append('BB período compacto: saldo inicial/final incompleto; revisão necessária')
    for (a,_,v1),(b,_,v2) in zip(checkpoints,checkpoints[1:]):
        if v1+sum((t.value for t in txs[a:b]),Decimal(0))!=v2:
            metadata.warnings.append(f'BB período compacto: divergência de saldo entre lançamentos {a+1} e {b}; revisão necessária')
    if metadata.warnings:
        for t in txs:
            t.confidence=min(t.confidence,0.55)
            t.confidence_label='Média'
            t.alerts.append('Revisar alertas de validação do layout BB período compacto')
    return txs,cps,discarded

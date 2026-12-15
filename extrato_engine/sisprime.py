"""Conservative extraction of Sisprime's digital seven-column statement.

PDF reading order is not the visible column order. Use geometric rows and
printed column anchors; never infer debit/credit from transaction wording.
"""
from decimal import Decimal
import re
from statistics import median
from .models import Checkpoint, Transaction
from .normalize import parse_date, upper_description

HEADERS = ('DATA', 'DOCUMENTO', 'HISTÓRICO', 'DESCRIÇÃO', 'DÉBITO', 'CRÉDITO', 'SALDO')
MONEY = re.compile(r'(?:(?:R\$)?\s*)?([+-]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})')
DATE = re.compile(r'\d{2}/\d{2}/\d{4}')


def _money(s):
    m = MONEY.fullmatch(s.strip())
    return Decimal(m[1].replace('.', '').replace(',', '.')) if m else None


def _rows(words):
    rows = []
    for word in sorted(words, key=lambda w: ((w[1] + w[3])/2, w[0])):
        center = (word[1] + word[3])/2
        if rows and abs(center - median((w[1]+w[3])/2 for w in rows[-1])) <= 3:
            rows[-1].append(word)
        else:
            rows.append([word])
    return [sorted(row, key=lambda w: w[0]) for row in rows]


def parse(pages, metadata):
    txs, cps, discarded = [], [], []
    opening = closing = None
    closing_date = None
    last_balance = None
    previous_date = None
    for page in pages:
        anchors = None
        footer = False
        for row in _rows(page.words):
            raw = ' '.join(w[4] for w in row)
            upper = raw.upper()
            if 'SALDO ANTERIOR:' in upper:
                value = _money(re.split('saldo anterior:', raw, flags=re.I)[-1])
                if value is not None:
                    if opening is None and not txs:
                        opening = value
                        last_balance = value
                        cps.append(Checkpoint(metadata.period_start, value, page.number, 'Saldo anterior'))
                    elif last_balance is not None and value != last_balance:
                        discarded.append({'page': page.number, 'raw': raw, 'reason': 'Saldo anterior diverge do saldo precedente', 'severity': 'error'})
                continue
            if upper.startswith('POSIÇÃO EM '):
                footer = True
                closing_date = parse_date(raw)
                continue
            if footer and upper.startswith('SALDO:'):
                value = _money(raw.split(':', 1)[1])
                if value is not None:
                    closing = value
                    cps.append(Checkpoint(closing_date, value, page.number, 'Saldo final'))
                continue
            labels = {w[4].upper(): w for w in row}
            if all(h in labels for h in HEADERS):
                anchors = [labels[h] for h in HEADERS]
                if [w[0] for w in anchors] != sorted(w[0] for w in anchors):
                    anchors = None
                footer = False
                continue
            if not DATE.fullmatch(row[0][4]) or footer:
                continue
            def reject(reason, severity='warning'):
                discarded.append({'page': page.number, 'raw': raw, 'reason': reason, 'severity': severity})
            if anchors is None:
                reject('Linha datada sem cabeçalho Sisprime comprovado')
                continue
            dt = parse_date(row[0][4])
            if not dt or (metadata.period_start and dt < metadata.period_start) or (metadata.period_end and dt > metadata.period_end):
                reject('Data inválida ou fora do período'); continue
            # Amounts are right-aligned, text columns are left-aligned.
            # Match each complete monetary token to a printed right edge.
            edges = [w[2] for w in anchors[4:]]
            gap = min(b-a for a,b in zip(edges, edges[1:]))
            tolerance = min(12, gap * 0.20)
            values = [None, None, None]
            consumed = set()
            invalid = False
            for i, w in enumerate(row[1:], 1):
                value = _money(w[4])
                if value is None:
                    continue
                index = min(range(3), key=lambda j: abs(w[2]-edges[j]))
                if abs(w[2]-edges[index]) > tolerance:
                    continue
                if values[index] is not None:
                    invalid = True; break
                values[index] = value
                consumed.add(i)
                if i > 0 and row[i-1][4] == 'R$' and w[0]-row[i-1][2] < 8:
                    consumed.add(i-1)
            debit, credit, balance = values
            if invalid or (debit is None) == (credit is None) or balance is None or (debit is not None and debit < 0) or (credit is not None and credit < 0):
                reject('Colunas monetárias ambíguas ou incompletas'); continue
            fields = [[], [], []]
            for i, w in enumerate(row[1:], 1):
                if i in consumed:
                    continue
                if w[0] >= anchors[4][0] - tolerance:
                    invalid = True; break
                # Three textual columns, with a small tolerance for alignment.
                j = 2 if w[0] >= anchors[3][0]-2 else 1 if w[0] >= anchors[2][0]-2 else 0
                fields[j].append(w[4])
            doc, history, detail = [' '.join(f) for f in fields]
            if invalid or not history:
                reject('Conteúdo sem coluna comprovada ou histórico ausente'); continue
            amount = -debit if debit is not None else credit
            alerts = []
            if last_balance is not None and last_balance + amount != balance:
                alerts.append('Saldo da movimentação não fecha com o saldo anterior')
            if previous_date and dt < previous_date:
                alerts.append('Data fora da sequência cronológica')
            if alerts:
                reject('; '.join(alerts), 'error')
            txs.append(Transaction(dt, upper_description(' '.join(filter(None, (history, detail)))), amount,
                document=doc, debit=-debit if debit is not None else None, credit=credit,
                balance=balance, bank='Sisprime', page=page.number, counterparty=upper_description(detail),
                confidence=0.55 if alerts else 1.0, confidence_label='Média' if alerts else 'Alta',
                alerts=alerts, raw_text=raw, strategy='sisprime_geometry'))
            last_balance, previous_date = balance, dt
        if anchors is None:
            discarded.append({'page':page.number, 'raw':'', 'reason':'Cabeçalho Sisprime não identificado; revisão necessária'})
    if opening is None or closing is None:
        metadata.warnings.append('Sisprime: saldo inicial ou final não comprovado.')
    elif closing_date != metadata.period_end:
        metadata.warnings.append('Sisprime: data do saldo final diverge do período declarado.')
    if opening is not None and closing is not None and (opening + sum((t.value for t in txs), Decimal('0')) != closing or (txs and last_balance != closing)):
        metadata.warnings.append('Sisprime: divergência entre saldo inicial, movimentações e saldo final.')
        discarded.append({'page':None,'raw':'','reason':'Conciliação integral Sisprime não fechou', 'severity':'error'})
    return txs, cps, discarded

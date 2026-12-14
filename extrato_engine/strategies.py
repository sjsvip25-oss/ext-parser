from __future__ import annotations
import re
from datetime import date
from decimal import Decimal
from collections import defaultdict

from .models import Transaction, Checkpoint
from .normalize import parse_date, parse_money, money_tokens, upper_description, normalize_text

EXACT_FULL_DATE = re.compile(r"^\d{2}[/.\-]\d{2}[/.\-]\d{2,4}$")
EXACT_SHORT_DATE = re.compile(r"^\d{2}/\d{2}(?:/\d{2,4})?$")


def _make_tx(dt, desc, value, bank, page, balance=None, document="", raw="", strategy=""):
    desc = upper_description(desc)
    t = Transaction(dt, desc, value, document=document, balance=balance, bank=bank, page=page,
                    raw_text=raw, strategy=strategy)
    if value is not None:
        if value < 0:
            t.debit = value
        elif value > 0:
            t.credit = value
    if not dt or value is None or not desc:
        t.confidence = 0.55
        t.confidence_label = "Média"
        if not dt: t.alerts.append("data não demonstrável")
        if value is None: t.alerts.append("valor/sinal não demonstrável")
        if not desc: t.alerts.append("descrição ausente")
    return t


def parse_stone(pages, metadata):
    txs, cps, discarded = [], [], []
    for p in pages:
        lines = p.lines
        source_page = p.number
        for h in lines[:12]:
            mm = re.search(r"Página\s+(\d+)\s+de\s+(\d+)", h, re.I)
            if mm:
                source_page = int(mm.group(1))
                break
        i = 0
        while i < len(lines):
            if re.fullmatch(r"\d{2}/\d{2}/\d{2}", lines[i]):
                dt = parse_date(lines[i])
                j = i + 1
                while j < len(lines) and not re.fullmatch(r"\d{2}/\d{2}/\d{2}", lines[j]):
                    # stop on footer/header only if no transaction content follows
                    if lines[j].startswith("Página ") and " de " in lines[j]:
                        break
                    j += 1
                block = lines[i:j]
                typ = block[1] if len(block)>1 and block[1] in ("Entrada","Saída") else ""
                money_idx = [k for k,ln in enumerate(block) if re.match(r"^-?\s*R\$", ln)]
                if typ and len(money_idx) >= 2:
                    vi, bi = money_idx[0], money_idx[1]
                    v = parse_money(block[vi])
                    if typ == "Saída" and v is not None:
                        v = -abs(v)
                    elif typ == "Entrada" and v is not None:
                        v = abs(v)
                    bal = parse_money(block[bi])
                    desc_lines = block[2:vi]
                    desc = " ".join(desc_lines)
                    counter = " ".join(block[bi+1:])
                    tx = _make_tx(dt, desc, v, "Stone/Ton", source_page, bal, raw=" | ".join(block), strategy="stone_grid")
                    tx.counterparty = upper_description(counter)
                    txs.append(tx)
                else:
                    discarded.append({"page":source_page,"raw":" | ".join(block),"reason":"bloco Stone sem estrutura completa"})
                i = max(j, i+1)
            else:
                i += 1
    return txs, cps, discarded


def parse_pagseguro(pages, metadata):
    txs, cps, discarded = [], [], []
    # page-local parsing; header may repeat. Each transaction = exact date + description(s) + amount.
    for p in pages:
        lines = p.lines
        i = 0
        while i < len(lines):
            if EXACT_FULL_DATE.fullmatch(lines[i]):
                dt = parse_date(lines[i])
                # saldo checkpoint is signalled immediately before the date.
                prev = lines[i-1].lower() if i else ""
                j = i + 1
                while j < len(lines) and not EXACT_FULL_DATE.fullmatch(lines[j]) and lines[j].lower() != "saldo do dia":
                    if re.match(r"^R\$\s*-?[\d.,]+$", lines[j], re.I) or re.match(r"^-R\$\s*[\d.,]+$", lines[j], re.I):
                        break
                    j += 1
                # find first monetary line after date, allowing multiline description.
                k = i + 1
                while k < len(lines) and not EXACT_FULL_DATE.fullmatch(lines[k]) and lines[k].lower() != "saldo do dia":
                    if re.match(r"^-?R\$\s*[\d.,]+$", lines[k], re.I):
                        break
                    k += 1
                if k < len(lines) and re.match(r"^-?R\$\s*[\d.,]+$", lines[k], re.I):
                    val = parse_money(lines[k])
                    if prev == "saldo do dia":
                        if val is not None:
                            cps.append(Checkpoint(dt, val, p.number, "Saldo do dia"))
                    else:
                        desc = " ".join(lines[i+1:k])
                        # Filter known column headers if they got between page break and row.
                        desc = re.sub(r"^(Descrição\s+Data\s+Valor\s*)+", "", desc, flags=re.I).strip()
                        if desc:
                            txs.append(_make_tx(dt, desc, val, "PagBank/PagSeguro", p.number, raw=" | ".join(lines[i:k+1]), strategy="pagseguro_rows"))
                        else:
                            discarded.append({"page":p.number,"raw":" | ".join(lines[i:k+1]),"reason":"descrição ausente"})
                    i = k + 1
                    continue
            i += 1
    return txs, cps, discarded


def _looks_document(s: str) -> bool:
    s = s.strip()
    if not s or len(s) > 28:
        return False
    if re.fullmatch(r"[A-Z_]*\d+[A-Z0-9_\-./]*", s, re.I):
        return True
    if s.upper() in {"PIX_CRED","PIX_DEB","CAPTACAO","COPEL","TIMCEL-G","DETRANPR"}:
        return True
    return False


def parse_sicredi(pages, metadata):
    txs, cps, discarded = [], [], []
    # Concatenate with page markers so a row can cross a page boundary if necessary.
    seq = []
    for p in pages:
        for ln in p.lines:
            seq.append((p.number, ln))
    # initial balance
    for idx,(pg,ln) in enumerate(seq[:50]):
        if ln.upper() == "SALDO ANTERIOR" and idx+1 < len(seq):
            b = parse_money(seq[idx+1][1])
            if b is not None:
                cps.append(Checkpoint(metadata.period_start, b, pg, "Saldo anterior"))
                break
    indices = [i for i,(_,ln) in enumerate(seq) if EXACT_FULL_DATE.fullmatch(ln)]
    for n, start in enumerate(indices):
        end = indices[n+1] if n+1 < len(indices) else len(seq)
        pg = seq[start][0]
        dt = parse_date(seq[start][1])
        block = [ln for _,ln in seq[start+1:end]]
        # Don't let footer / future-launch sections leak into the row.
        cleaned=[]
        for ln in block:
            if re.match(r"^(Associado:|Cooperativa:|Conta:|Extrato \(|Data$|Descrição$|Documento$|Valor \(R\$\)|Saldo \(R\$\)|Página )", ln, re.I):
                continue
            if re.search(r"LANÇAMENTOS FUTUROS", ln, re.I):
                break
            cleaned.append(ln)
        block=cleaned
        vals=[]
        for k,ln in enumerate(block):
            v=parse_money(ln)
            # For Sicredi value/saldo cells are standalone monetary strings; avoid CPF/CNPJ-like text.
            if v is not None and re.fullmatch(r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2}", ln.strip()):
                vals.append((k,v))
        if len(vals)>=2:
            vi,v = vals[-2]
            bi,bal = vals[-1]
            pre = block[:vi]
            doc=""
            if len(pre)>=2 and _looks_document(pre[-1]):
                doc=pre[-1]
                pre=pre[:-1]
            desc=" ".join(pre)
            if desc:
                txs.append(_make_tx(dt, desc, v, "Sicredi", pg, bal, document=doc, raw=" | ".join([seq[start][1]]+block), strategy="sicredi_columns"))
            else:
                discarded.append({"page":pg,"raw":" | ".join(block),"reason":"descrição Sicredi ausente"})
        else:
            # dates in period/header should not count as candidates
            if block and not any(k in " ".join(block).lower() for k in ["período","periodo"]):
                discarded.append({"page":pg,"raw":" | ".join(block[:8]),"reason":"valor/saldo Sicredi não demonstráveis"})
    return txs, cps, discarded


def parse_santander(pages, metadata):
    txs,cps,discarded=[],[],[]
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))

    app_layout = any(re.match(r"^\d{2}/\d{2}/\d{4}\s+\S", ln) for _,ln in seq)
    if app_layout:
        # Santander Empresas app: date and first description fragment share the same line,
        # followed by optional continuation/document, then Valor and Saldo.
        idxs=[i for i,(_,ln) in enumerate(seq) if re.match(r"^\d{2}/\d{2}/\d{4}\b", ln)]
        for n,s in enumerate(idxs):
            e=idxs[n+1] if n+1<len(idxs) else len(seq)
            pg,first=seq[s]
            dt=parse_date(first)
            block=[first]+[ln for _,ln in seq[s+1:e]]
            filtered=[]
            for ln in block:
                if re.match(r"^\d+/\d+$",ln) or re.match(r"^(Saldo de ContaMax|Saldo Disponível|Saldo$|Posição em:|Entenda a composição|Central de Atendimento)",ln,re.I):
                    break
                filtered.append(ln)
            block=filtered
            vals=[]
            for k,ln in enumerate(block):
                if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2}", ln.strip()):
                    val=parse_money(ln)
                    if val is not None: vals.append((k,val))
            if len(vals)>=2:
                vi,v=vals[-2]; _,bal=vals[-1]
                pre=block[:vi]
                if pre: pre[0]=re.sub(r"^\d{2}/\d{2}/\d{4}\s+", "", pre[0])
                desc=" ".join(x for x in pre if x.strip())
                if desc:
                    txs.append(_make_tx(dt,desc,v,"Santander",pg,bal,raw=" | ".join(block),strategy="santander_app"))
    else:
        # Older Santander Internet Banking: parse each physical page independently so
        # footers/preambles from a later (possibly non-contiguous) source page cannot
        # become part of the last row of the previous page.
        for p in pages:
            lines=p.lines
            idxs=[i for i,ln in enumerate(lines) if EXACT_FULL_DATE.fullmatch(ln)]
            for n,s in enumerate(idxs):
                e=idxs[n+1] if n+1<len(idxs) else len(lines)
                first=lines[s]
                dt=parse_date(first)
                block=lines[s+1:e]
                block=[ln for ln in block if not re.match(r"^(Internet Banking|https?://|\d+/\d+$)",ln,re.I)]
                if not block: continue
                joined=" ".join(block)
                if re.search(r"SALDO ANTERIOR|SALDO DISPON|A - SALDO|POSIÇÃO EM|COMPOSIÇÃO DO SALDO", joined, re.I):
                    continue
                vals=[]
                for k,ln in enumerate(block):
                    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2}",ln.strip()):
                        val=parse_money(ln)
                        if val is not None: vals.append((k,val))
                if not vals: continue
                # Normal rows have one monetary cell. A rare closing row can include
                # an extra balance after the movement, so choose the first monetary cell.
                vi,v=vals[0]
                pre=block[:vi]
                document=""
                if len(pre)>=2 and re.fullmatch(r"[A-Z0-9._/-]{3,20}",pre[-1],re.I):
                    document=pre[-1]; pre=pre[:-1]
                desc=" ".join(pre)
                if desc:
                    txs.append(_make_tx(dt,desc,v,"Santander",p.number,document=document,raw=" | ".join([first]+block),strategy="santander_web"))
    return txs,cps,discarded

def parse_sicoob(pages, metadata):
    txs,cps,discarded=[],[],[]
    year = metadata.period_start.year if metadata.period_start else 2026
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    # Both Sicoob layouts are anchored by a DD/MM at the beginning of a transaction/checkpoint.
    starts=[]
    for i,(pg,ln) in enumerate(seq):
        if re.match(r"^\d{2}/\d{2}(?:/\d{4})?\b", ln):
            starts.append(i)
    for n,s in enumerate(starts):
        e=starts[n+1] if n+1<len(starts) else len(seq)
        pg, first=seq[s]
        dt=parse_date(first,year)
        block=[first]+[ln for _,ln in seq[s+1:e]]
        joined=" ".join(block)
        if re.search(r"SALDO (DO DIA|ANTERIOR|BLOQ)", joined, re.I):
            # Blocked balance is not the account balance and must never overwrite
            # the normal previous/daily balance checkpoint.
            if re.search(r"SALDO BLOQ", joined, re.I):
                continue
            vals=money_tokens(joined)
            if vals:
                b=parse_money(vals[-1])
                if b is not None: cps.append(Checkpoint(dt,b,pg,"Saldo"))
            continue
        # locate a value with C/D marker. In internet layout value may be on last line alone.
        candidates=[]
        for idx,ln in enumerate(block):
            for tok in money_tokens(ln):
                if re.search(r"[CD]\s*$", tok, re.I):
                    v=parse_money(tok)
                    if v is not None: candidates.append(v)
            # Some SISBR PDFs wrap the C/D marker onto its own line.
            if re.fullmatch(r"[\d.]+,\d{2}", ln.strip()) and idx+1 < len(block) and re.fullmatch(r"[CD]", block[idx+1].strip(), re.I):
                v=parse_money(ln + block[idx+1].strip().upper())
                if v is not None: candidates.append(v)
        if not candidates:
            continue
        v=candidates[-1]
        # description: remove leading date/doc and value tokens/footer.
        parts=[]
        for idx,ln in enumerate(block):
            x=ln
            x=re.sub(r"^\d{2}/\d{2}(?:/\d{4})?\s*", "", x)
            x=re.sub(r"\bR\$\s*[\d.,]+[CD*]?\b", "", x, flags=re.I)
            x=re.sub(r"\b\d{1,3}(?:\.\d{3})*,\d{2}[CD*]?\b", "", x, flags=re.I)
            if re.search(r"^(Consulta Posição|Periodo de|Página \d+ de|https?://|Data Documento Histórico Valor)", x, re.I):
                continue
            if x.strip(): parts.append(x.strip())
        desc=" ".join(parts)
        desc=re.sub(r"^\S+\s+", "", desc) if re.match(r"^(?:\d+|Pix)\s+",desc,re.I) else desc
        if desc:
            txs.append(_make_tx(dt,desc,v,"Sicoob",pg,raw=joined,strategy="sicoob_cd"))
    return txs,cps,discarded


def parse_cresol(pages, metadata):
    txs,cps,discarded=[],[],[]
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    # Cresol printout: transaction may span lines, but one line eventually contains full date and +/- R$ value.
    buffer=[]; bufpg=None
    for pg,ln in seq:
        if re.search(r"Saldo do Dia:\s*[+-]?\s*R\$",ln,re.I):
            d=parse_date(ln); vals=money_tokens(ln)
            if d and vals:
                b=parse_money(vals[-1]);
                if b is not None: cps.append(Checkpoint(d,b,pg,"Saldo do Dia"))
            buffer=[]; bufpg=None; continue
        if re.search(r"Saldo Anterior:\s*[+-]?\s*R\$",ln,re.I):
            vals=money_tokens(ln)
            if vals:
                b=parse_money(vals[-1]);
                if b is not None: cps.append(Checkpoint(metadata.period_start,b,pg,"Saldo anterior"))
            continue
        buffer.append(ln); bufpg = bufpg or pg
        joined=" ".join(buffer[-4:])
        d=parse_date(joined)
        # explicit sign is Cresol truth source
        m=re.search(r"([+-])\s*R\$\s*([\d.]+,\d{2})",joined)
        if d and m:
            v=parse_money(m.group(1)+" R$ "+m.group(2))
            # remove date/value/footer fragments; preserve transaction wording
            desc=re.sub(r"\b\d{2}/\d{2}/\d{4}\b", " ", joined)
            desc=re.sub(r"[+-]\s*R\$\s*[\d.]+,\d{2}", " ", desc)
            desc=re.sub(r"^.*?Lançamentos\s+", "", desc, flags=re.I)
            desc=normalize_text(desc)
            if desc and not re.search(r"Consulta Posição|Periodo de|Página \d+ de",desc,re.I):
                txs.append(_make_tx(d,desc,v,"Cresol",bufpg,raw=joined,strategy="cresol_signed"))
                buffer=[]; bufpg=None
            else:
                buffer=[]; bufpg=None
        if len(buffer)>6: buffer=buffer[-3:]
    return txs,cps,discarded


def parse_generic(pages, metadata, bank=""):
    txs,cps,discarded=[],[],[]
    default_year=metadata.period_start.year if metadata.period_start else None
    for p in pages:
        # First try same-line records with full date and an explicit signed value.
        for ln in p.lines:
            dt=parse_date(ln,default_year)
            if not dt: continue
            if re.search(r"SALDO",ln,re.I):
                vals=money_tokens(ln)
                if vals:
                    b=parse_money(vals[-1])
                    if b is not None: cps.append(Checkpoint(dt,b,p.number,"Saldo"))
                continue
            toks=money_tokens(ln)
            if not toks: continue
            # avoid metadata lines that happen to contain dates and money
            if re.search(r"Per[ií]odo|Saldo dispon[ií]vel|Total de entradas|Total de sa[ií]das",ln,re.I): continue
            val=parse_money(toks[-1])
            # if there are two values, the last may be balance; use penultimate as transaction
            bal=None
            if len(toks)>=2:
                v2=parse_money(toks[-2]); b2=parse_money(toks[-1])
                if v2 is not None and b2 is not None:
                    val=v2; bal=b2
            desc=ln
            desc=re.sub(r"\b\d{2}[/.\-]\d{2}[/.\-]\d{2,4}\b", " ", desc)
            for tok in toks:
                desc=desc.replace(tok," ")
            desc=normalize_text(desc)
            if desc:
                txs.append(_make_tx(dt,desc,val,bank or "Não identificado",p.number,bal,raw=ln,strategy="generic_line"))
    # de-duplicate exact same raw/date/value/description caused by overlapping patterns
    out=[]; seen=set()
    for t in txs:
        key=(t.date,t.description,t.value,t.page,t.raw_text)
        if key not in seen:
            seen.add(key); out.append(t)
    return out,cps,discarded

STRATEGIES = {
    "stone": parse_stone,
    "pagseguro": parse_pagseguro,
    "sicredi": parse_sicredi,
    "santander": parse_santander,
    "sicoob": parse_sicoob,
    "cresol": parse_cresol,
}

# ---- Restored specialized profiles from earlier revisions ----

def parse_c6(pages, metadata):
    txs,cps,discarded=[],[],[]
    year = metadata.period_start.year if metadata.period_start else 2026
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    i=0
    while i < len(seq):
        pg,ln=seq[i]
        sm=re.match(r"^Saldo do dia\s+(\d{2}/\d{2}/\d{2})",ln,re.I)
        if sm and i+1<len(seq):
            b=parse_money(seq[i+1][1])
            d=parse_date(sm.group(1))
            if d and b is not None: cps.append(Checkpoint(d,b,pg,"Saldo do dia"))
            i+=2; continue
        if re.fullmatch(r"\d{2}/\d{2}",ln) and i+3<len(seq) and re.fullmatch(r"\d{2}/\d{2}",seq[i+1][1]):
            dt=parse_date(ln,year)
            typ=seq[i+2][1]
            j=i+3
            desc=[]
            while j<len(seq):
                x=seq[j][1]
                if re.fullmatch(r"-?R\$\s*[\d.]+,\d{2}",x.replace('\u00a0',' '),re.I):
                    break
                if re.fullmatch(r"\d{2}/\d{2}",x) or x.lower().startswith("saldo do dia"):
                    break
                desc.append(x); j+=1
            if j<len(seq):
                val=parse_money(seq[j][1])
                if val is not None:
                    if re.search(r"Saída|Saida|Pagamento|Outros gastos",typ,re.I): val=-abs(val)
                    elif re.search(r"Entrada",typ,re.I): val=abs(val)
                    txs.append(_make_tx(dt," ".join(desc),val,"C6 Bank",pg,raw=" | ".join([ln,seq[i+1][1],typ]+desc+[seq[j][1]]),strategy="c6_rows"))
                    i=j+1; continue
        i+=1
    return txs,cps,discarded


def parse_mercado_pago(pages, metadata):
    txs,cps,discarded=[],[],[]
    for p in pages:
        lines=p.lines
        source_page=p.number
        for x in lines[:5]:
            mm=re.fullmatch(r"(\d+)/(\d+)",x)
            if mm:
                source_page=int(mm.group(1)); break
        idxs=[i for i,x in enumerate(lines) if re.fullmatch(r"\d{2}-\d{2}-\d{4}",x)]
        for n,s in enumerate(idxs):
            e=idxs[n+1] if n+1<len(idxs) else len(lines)
            dt=parse_date(lines[s]); block=lines[s+1:e]
            # find operation id followed by value and saldo; page headers may be absent on internal pages.
            id_idx=None
            for k,x in enumerate(block):
                if re.fullmatch(r"\d{9,15}",x): id_idx=k; break
            if id_idx is None: continue
            vals=[]
            for k in range(id_idx+1,min(len(block),id_idx+5)):
                if re.match(r"^R\$\s*-?[\d.]+,\d{2}$",block[k],re.I): vals.append((k,parse_money(block[k])))
            if len(vals)>=2:
                v=vals[0][1]; bal=vals[1][1]
                desc=" ".join(block[:id_idx])
                txs.append(_make_tx(dt,desc,v,"Mercado Pago",source_page,bal,document=block[id_idx],raw=" | ".join([lines[s]]+block[:vals[1][0]+1]),strategy="mercadopago_table"))
    return txs,cps,discarded


def parse_itau(pages, metadata):
    txs,cps,discarded=[],[],[]
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    idxs=[i for i,(_,x) in enumerate(seq) if EXACT_FULL_DATE.fullmatch(x)]
    for n,s in enumerate(idxs):
        e=idxs[n+1] if n+1<len(idxs) else len(seq)
        pg,first=seq[s]; dt=parse_date(first); block=[x for _,x in seq[s+1:e]]
        if not block: continue
        joined=" ".join(block)
        vals=[]
        for k,x in enumerate(block):
            if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2}",x):
                vv=parse_money(x)
                if vv is not None: vals.append((k,vv))
        if not vals: continue
        if re.search(r"SALDO (TOTAL DISPONÍVEL DIA|EM CONTA CORRENTE|ANTERIOR)",joined,re.I):
            cps.append(Checkpoint(dt,vals[-1][1],pg,"Saldo")); continue
        vi,v=vals[-1]
        pre=block[:vi]
        # strip CNPJ/CPF as structural counterparty field from description tail only if obvious
        desc=" ".join(pre)
        txs.append(_make_tx(dt,desc,v,"Itaú",pg,raw=" | ".join([first]+block[:vi+1]),strategy="itau_rows"))
    return txs,cps,discarded


def parse_caixa(pages, metadata):
    txs,cps,discarded=[],[],[]
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    idxs=[i for i,(_,x) in enumerate(seq) if EXACT_FULL_DATE.fullmatch(x)]
    for n,s in enumerate(idxs):
        e=idxs[n+1] if n+1<len(idxs) else len(seq)
        pg,first=seq[s]; dt=parse_date(first); block=[x for _,x in seq[s+1:e]]
        joined=" ".join(block)
        vals=[]
        for k,x in enumerate(block):
            if re.fullmatch(r"[\d.]+,\d{2}\s*[CD]",x,re.I):
                vv=parse_money(x)
                if vv is not None: vals.append((k,vv))
        if not vals: continue
        if re.search(r"SALDO DIA",joined,re.I):
            cps.append(Checkpoint(dt,vals[0][1],pg,"Saldo dia")); continue
        # first C/D amount is transaction; later one after 'Saldo' is balance
        vi,v=vals[0]; bal=vals[1][1] if len(vals)>1 else None
        pre=block[:vi]
        document=pre[0] if pre and re.fullmatch(r"\d+",pre[0]) else ""
        if document: pre=pre[1:]
        desc=" ".join(pre)
        if desc and desc.upper() not in {"SALDO ANTERIOR"}:
            txs.append(_make_tx(dt,desc,v,"Caixa",pg,bal,document=document,raw=" | ".join([first]+block),strategy="caixa_cd"))
    return txs,cps,discarded


def parse_bradesco(pages, metadata):
    txs,cps,discarded=[],[],[]
    seq=[]; prev_source=None
    for p in pages:
        source=p.number
        for x in p.lines:
            mm=re.match(r"^Folha\s+(\d+)/(\d+)$",x,re.I)
            if mm: source=int(mm.group(1)); break
        seq.append((source,f"__PAGE_START__:{source}"))
        for ln in p.lines: seq.append((source,ln))
    cur_date=None; buffer=[]; bufpg=None; i=0; section='main'; last_source=None
    def is_money(x): return bool(re.fullmatch(r"-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2}",x))
    def plausible_nodate(desc):
        return bool(re.search(r"RENTAB|TARIFA|PIX|PAGTO|PAGAMENTO|TRANSF|DÉB|DEB|CRÉD|CRED|BOLETO|COBRANCA|COBRANÇA", desc, re.I))
    while i<len(seq):
        pg,ln=seq[i]
        if ln.startswith('__PAGE_START__:'):
            source=int(ln.split(':',1)[1])
            if last_source is None or source != last_source+1:
                cur_date=None
            last_source=source
            buffer=[]; bufpg=None; i+=1; continue
        low=ln.strip().lower()
        if low.startswith('saldos invest fácil') or low.startswith('saldos invest facil'):
            break
        if low.startswith('últimos lançamentos') or low.startswith('ultimos lancamentos'):
            section='latest'; cur_date=None; buffer=[]; i+=1; continue
        if low=='total' or re.match(r"^Total\s+[+-]?[\d.,]",ln,re.I):
            if section=='main': section='after_main'
            elif section=='latest': section='after_latest'
            cur_date=None; buffer=[]; i+=1; continue
        if section in {'after_main','after_latest'}:
            i+=1; continue
        if re.search(r"^(Folha \d+/|Extrato Mensal / Por Período|TONETE E NAGI|Nome do usuário:|Data da operação:)",ln,re.I):
            i+=1; continue
        if EXACT_FULL_DATE.fullmatch(ln):
            cur_date=parse_date(ln); buffer=[]; bufpg=pg; i+=1; continue
        if is_money(ln) and i+1<len(seq) and is_money(seq[i+1][1]):
            v=parse_money(ln); bal=parse_money(seq[i+1][1])
            joined=" ".join(buffer)
            allowed = section!='latest' or metadata.period_end is None or cur_date is None or cur_date <= metadata.period_end
            if cur_date is None and not plausible_nodate(joined):
                allowed = False
            if allowed and joined and not re.search(r"SALDO ANTERIOR",joined,re.I):
                document=""; parts=buffer[:]
                if parts and re.fullmatch(r"\d{1,16}",parts[-1]): document=parts.pop()
                desc=" ".join(parts)
                if desc:
                    txs.append(_make_tx(cur_date,desc,v,"Bradesco",bufpg or pg,bal,document=document,raw=" | ".join(buffer+[ln,seq[i+1][1]]),strategy="bradesco_balance_rows"))
            elif allowed and cur_date and re.search(r"SALDO ANTERIOR",joined,re.I) and bal is not None:
                cps.append(Checkpoint(cur_date,bal,pg,"Saldo anterior"))
            buffer=[]; bufpg=None; i+=2; continue
        toks=money_tokens(ln)
        if len(toks)>=2:
            v=parse_money(toks[-2]); bal=parse_money(toks[-1])
            text=ln
            for tok in toks: text=text.replace(tok," ")
            desc=normalize_text(" ".join(buffer+[text]))
            allowed = section!='latest' or metadata.period_end is None or cur_date is None or cur_date <= metadata.period_end
            if cur_date is None and not plausible_nodate(desc):
                allowed = False
            if allowed and desc and not re.search(r"SALDO ANTERIOR",desc,re.I):
                txs.append(_make_tx(cur_date,desc,v,"Bradesco",bufpg or pg,bal,raw=" | ".join(buffer+[ln]),strategy="bradesco_inline"))
            buffer=[];bufpg=None;i+=1;continue
        if ln not in {"Data","Lançamento","Dcto.","Crédito (R$)","Débito (R$)","Saldo (R$)"}:
            if not buffer: bufpg=pg
            buffer.append(ln)
        i+=1
    return txs,cps,discarded

def parse_bb(pages, metadata):
    # Two known BB layouts.
    alltext="\n".join(p.text for p in pages)
    if "Dt. balancete" in alltext:
        txs,cps,discarded=[],[],[]
        seq=[]
        for p in pages:
            for ln in p.lines: seq.append((p.number,ln))
        idxs=[i for i,(_,x) in enumerate(seq) if EXACT_FULL_DATE.fullmatch(x)]
        for n,s in enumerate(idxs):
            e=idxs[n+1] if n+1<len(idxs) else len(seq)
            pg,first=seq[s]; dt=parse_date(first); block=[x for _,x in seq[s+1:e]]
            joined=" ".join(block)
            vals=[]
            for k,x in enumerate(block):
                toks=money_tokens(x)
                for tok in toks:
                    if re.search(r"[CD*]\s*$",tok,re.I):
                        vv=parse_money(tok)
                        if vv is not None: vals.append((k,vv,tok))
            if not vals: continue
            if re.search(r"Saldo Anterior|S A L D O",joined,re.I):
                cps.append(Checkpoint(dt,vals[-1][1],pg,"Saldo")); continue
            vi,v,_=vals[0]; bal=vals[1][1] if len(vals)>1 else None
            pre=block[:vi+1]
            # remove value/saldo tokens from the line that may also contain document text
            for _,_,tok in vals:
                pre[-1]=pre[-1].replace(tok, " ") if pre else ""
            desc=" ".join(pre)
            desc=re.sub(r"^0000\s+", "", desc)
            desc=normalize_text(desc)
            if desc:
                txs.append(_make_tx(dt,desc,v,"Banco do Brasil",pg,bal,raw=" | ".join([first]+block),strategy="bb_web"))
        return txs,cps,discarded
    # Classic BB print: each visible row begins with amount, then date/lote/document/history.
    txs,cps,discarded=[],[],[]
    seq=[]
    for p in pages:
        for ln in p.lines: seq.append((p.number,ln))
    i=0
    while i<len(seq):
        pg,ln=seq[i]
        if re.fullmatch(r"[\d.]+,\d{2}\s*(?:\(\+\)|\(-\)|\*)",ln):
            val=parse_money(ln)
            if i+1<len(seq) and EXACT_FULL_DATE.fullmatch(seq[i+1][1]):
                dt=parse_date(seq[i+1][1]); j=i+2; parts=[]
                while j<len(seq) and not re.fullmatch(r"[\d.]+,\d{2}\s*(?:\(\+\)|\(-\)|\*)",seq[j][1]):
                    # stop at next date only if a new monetary row will precede it; otherwise history can contain short dates
                    if re.match(r"^(Extrato de Conta Corrente|Cliente |Agência:|Lançamentos|Dia$|Lote$|Documento$|Histórico$|Valor$)",seq[j][1],re.I): break
                    parts.append(seq[j][1]); j+=1
                joined=" ".join(parts)
                if re.search(r"Saldo (Anterior|do dia)|S A L D O",joined,re.I):
                    if val is not None: cps.append(Checkpoint(dt,val,pg,"Saldo"))
                elif "Depósito bloquead" not in joined and val is not None:
                    # strip lote/document prefixes conservatively: first two numeric-only lines
                    descparts=parts[:]
                    while descparts and re.fullmatch(r"\d+",descparts[0]): descparts.pop(0)
                    desc=" ".join(descparts)
                    txs.append(_make_tx(dt,desc,val,"Banco do Brasil",pg,raw=" | ".join([ln,seq[i+1][1]]+parts),strategy="bb_classic"))
                i=max(j,i+1); continue
        i+=1
    return txs,cps,discarded


def parse_cora(pages, metadata):
    txs,cps,discarded=[],[],[]
    cur_date=None
    for p in pages:
        lines=p.lines; i=0
        while i<len(lines):
            ln=lines[i]
            if EXACT_FULL_DATE.fullmatch(ln):
                cur_date=parse_date(ln)
                if i+1<len(lines) and re.match(r"^Saldo do dia R\$",lines[i+1],re.I):
                    b=parse_money(lines[i+1]);
                    if b is not None: cps.append(Checkpoint(cur_date,b,p.number,"Saldo do dia"))
                    i+=2; continue
            if cur_date and re.fullmatch(r"[+-]\s*R\$\s*[\d.]+,\d{2}",ln):
                v=parse_money(ln); j=i+1; desc=[]
                while j<len(lines) and not EXACT_FULL_DATE.fullmatch(lines[j]) and not re.fullmatch(r"[+-]\s*R\$\s*[\d.]+,\d{2}",lines[j]):
                    if re.match(r"^(Transações|Extrato do período|Cora SCFI|Ouvidoria:|Extrato gerado)",lines[j],re.I): break
                    desc.append(lines[j]); j+=1
                if desc and v is not None: txs.append(_make_tx(cur_date," ".join(desc),v,"Cora",p.number,raw=" | ".join([ln]+desc),strategy="cora_blocks"))
                i=j; continue
            i+=1
    return txs,cps,discarded

# Update registry after definitions.
STRATEGIES.update({
    "c6": parse_c6,
    "mercado_pago": parse_mercado_pago,
    "itau": parse_itau,
    "caixa": parse_caixa,
    "bradesco": parse_bradesco,
    "bb": parse_bb,
    "cora": parse_cora,
})

MONTHS_PT={
    'JAN':1,'FEV':2,'MAR':3,'ABR':4,'MAI':5,'JUN':6,'JUL':7,'AGO':8,'SET':9,'OUT':10,'NOV':11,'DEZ':12
}

def _parse_nubank_heading(s):
    m=re.fullmatch(r"(\d{2})\s+([A-ZÇ]{3})\s+(20\d{2})",s.upper())
    if not m: return None
    d=int(m.group(1)); mo=MONTHS_PT.get(m.group(2)); y=int(m.group(3))
    if not mo: return None
    try: return date(y,mo,d)
    except ValueError: return None


def parse_nubank(pages, metadata):
    txs,cps,discarded=[],[],[]
    prev_source=None; current_date=None; section_sign=None
    tx_starts=("Depósito recebido","Transferência recebida pelo Pix","Transferência enviada pelo Pix","Transferência Recebida","Transferência recebida","Transferência enviada")
    for p in pages:
        source=p.number
        for ln in p.lines[-8:]:
            mm=re.fullmatch(r"(\d+) de (\d+)",ln,re.I)
            if mm: source=int(mm.group(1)); break
        if prev_source is not None and source != prev_source+1:
            current_date=None
        prev_source=source
        lines=p.lines; i=0
        while i<len(lines):
            ln=lines[i]
            hd=_parse_nubank_heading(ln)
            if hd:
                current_date=hd; section_sign=None; i+=1; continue
            if ln.lower()=="total de entradas":
                section_sign=1; i+=2; continue  # skip displayed section total
            if ln.lower()=="total de saídas" or ln.lower()=="total de saidas":
                section_sign=-1; i+=2; continue
            if any(ln.startswith(x) for x in tx_starts):
                desc=[ln]; j=i+1
                while j<len(lines):
                    x=lines[j]
                    if _parse_nubank_heading(x) or x.lower() in {"total de entradas","total de saídas","total de saidas","saldo do dia"}:
                        break
                    if re.fullmatch(r"[\d.]+,\d{2}",x):
                        val=parse_money(x)
                        if val is not None:
                            if section_sign is None:
                                val=None
                            else:
                                val=abs(val)*section_sign
                            txs.append(_make_tx(current_date," ".join(desc),val,"Nubank",source,raw=" | ".join(desc+[x]),strategy="nubank_sections"))
                        j+=1; break
                    desc.append(x); j+=1
                i=j; continue
            if ln.lower()=="saldo do dia" and i+1<len(lines):
                b=parse_money(lines[i+1])
                if b is not None: cps.append(Checkpoint(current_date,b,source,"Saldo do dia"))
                i+=2; continue
            i+=1
    return txs,cps,discarded


def parse_unicred(pages, metadata):
    txs,cps,discarded=[],[],[]
    prev_balance=None
    for p in pages:
        lines=p.lines
        starts=[i for i,x in enumerate(lines) if re.match(r"^\d{2}/\d{2}/\d{4}\b",x)]
        for n,s in enumerate(starts):
            e=starts[n+1] if n+1<len(starts) else len(lines)
            first=lines[s]; dt=parse_date(first); block=[first]+lines[s+1:e]
            # Footer/summary can be appended to the final row of a source page.
            # Trim it instead of discarding the real transaction that precedes it.
            cut=len(block)
            for kk,x in enumerate(block):
                if re.search(r"^(A Transportar|De Transporte|Posição em|Juros Adiant|Limite de Crédito|Saldo Bloqueado)", x, re.I):
                    cut=kk; break
            block=block[:cut]
            if not block: continue
            vals=[]
            for k,x in enumerate(block):
                if re.fullmatch(r"[\d.]+,\d{2}",x):
                    vv=parse_money(x)
                    if vv is not None: vals.append((k,vv))
            if not vals: continue
            amount=vals[0][1]
            bal=vals[1][1] if len(vals)>1 else None
            # strip date from first row; include remaining descriptive fragments, excluding one-letter layout noise
            head=re.sub(r"^\d{2}/\d{2}/\d{4}\s*", "", first)
            parts=[head]+[x for x in block[1:vals[0][0]] if not re.fullmatch(r"[A-Za-z]",x)]
            parts += [x for x in block[vals[0][0]+1:] if not re.fullmatch(r"[\d.]+,\d{2}|[A-Za-z]",x)]
            desc=normalize_text(" ".join(parts))
            up=desc.upper()
            sign=None
            if bal is not None and prev_balance is not None:
                delta=bal-prev_balance
                if abs(abs(delta)-amount) <= Decimal('0.01'):
                    sign=1 if delta>=0 else -1
            if sign is None:
                if re.search(r"\b(CRED|RECEBIMENTO|REND|RESG)\b",up): sign=1
                elif re.search(r"\b(DEB|PGTO|PAGAMENTO|COMPRA|LIQ TIT|INTEGR PARC|TARIFA)\b",up): sign=-1
            value=amount*sign if sign is not None else None
            txs.append(_make_tx(dt,desc,value,"Unicred",p.number,bal,raw=" | ".join(block),strategy="unicred_columns"))
            if bal is not None: prev_balance=bal
    return txs,cps,discarded

STRATEGIES.update({"nubank":parse_nubank,"unicred":parse_unicred})

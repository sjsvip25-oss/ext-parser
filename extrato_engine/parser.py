from __future__ import annotations
import re
from pathlib import Path
from datetime import date
from decimal import Decimal
from collections import defaultdict

from .models import Metadata, Validation, ParseResult, Transaction, Checkpoint, PageExtraction
from .normalize import parse_period, parse_date, normalize_text
from .pdf_source import load_pdf
from .profiles import detect_profile
from .strategies import STRATEGIES, parse_generic

PROFILE_BANK_NAMES = {
    "stone":"Stone/Ton", "pagseguro":"PagBank/PagSeguro", "sicredi":"Sicredi",
    "sicoob":"Sicoob", "santander":"Santander", "bradesco":"Bradesco",
    "mercado_pago":"Mercado Pago", "c6":"C6 Bank", "cresol":"Cresol",
    "itau":"Itaú", "nubank":"Nubank", "cora":"Cora", "unicred":"Unicred",
    "sisprime":"Sisprime", "bb":"Banco do Brasil", "caixa":"Caixa", "generic":"Não identificado",
}



def _merge_unique_checkpoints(*groups):
    merged = []
    seen = set()
    for group in groups:
        for item in group:
            key = (
                item.date,
                str(item.balance),
                item.page,
                item.label,
            )
            if key not in seen:
                seen.add(key)
                merged.append(item)
    return merged


def _merge_unique_discarded(*groups):
    merged = []
    seen = set()
    for group in groups:
        for item in group:
            key = (
                item.get("page"),
                item.get("reason"),
                item.get("raw"),
            )
            if key not in seen:
                seen.add(key)
                merged.append(item)
    return merged


def _extract_metadata(path: str, text: str, profile: str) -> Metadata:
    m=Metadata(institution=PROFILE_BANK_NAMES.get(profile, profile))
    m.period_start,m.period_end=parse_period(text)
    # Account/agency patterns by common labels.
    ag_patterns=[r"Ag[eê]ncia[:\s]+([0-9.-]+)",r"Ag\.?[:\s]+([0-9.-]+)",r"Agência\s+([0-9.-]+)"]
    acc_patterns=[r"Conta(?: corrente)?[:\s]+([0-9.-]+)",r"CC[:\s]+([0-9.-]+)"]
    for pat in ag_patterns:
        mm=re.search(pat,text,re.I)
        if mm: m.agency=mm.group(1); break
    for pat in acc_patterns:
        mm=re.search(pat,text,re.I)
        if mm: m.account=mm.group(1); break
    # Holder heuristics per common headings.
    holder_patterns=[
        r"Associado:\s*([^\n]+)", r"Cliente\s+([^\n]+)",
        r"EXTRATO DE CONTA CORRENTE\s+Conta:[^\n]+-\s*([^\n]+)",
        r"Extrato da conta\s+Emitido.*?\nPeriodo:[^\n]+\n([^\n]+)",
    ]
    if profile == "sisprime":
        holder_patterns.insert(0, r"(?m)^Nome:[ \t]*([^\n]+)")
    for pat in holder_patterns:
        mm=re.search(pat,text,re.I|re.S)
        if mm:
            h=normalize_text(mm.group(1))
            if h and len(h)<120: m.holder=h
            break
    # printed page numbers and gaps
    nums=[]; totals=[]
    for mm in re.finditer(r"(?:Página|Folha)\s+(\d+)\s*(?:de|/)\s*(\d+)",text,re.I):
        nums.append(int(mm.group(1))); totals.append(int(mm.group(2)))
    # Plain page labels such as Nubank "1 de 14".
    for mm in re.finditer(r"(?mi)^\s*(\d+)\s+de\s+(\d+)\s*$",text):
        n,t=map(int,mm.groups())
        if t>1: nums.append(n); totals.append(t)
    # Stone/Mercado Pago may use N/35 alone.
    for mm in re.finditer(r"(?m)^\s*(\d+)\s*/\s*(\d+)\s*$",text):
        n,t=map(int,mm.groups())
        if t>1: nums.append(n); totals.append(t)
    if nums:
        m.source_page_numbers=sorted(set(nums))
        total=max(totals) if totals else max(nums)
        m.missing_source_pages=[n for n in range(1,total+1) if n not in set(nums)]
        if m.missing_source_pages:
            m.warnings.append("PDF incompleto: páginas originais ausentes: "+", ".join(map(str,m.missing_source_pages)))
    return m


def _order(transactions: list[Transaction]) -> str:
    ds=[t.date for t in transactions if t.date]
    if len(ds)<2: return "desconhecida"
    inc=sum(1 for a,b in zip(ds,ds[1:]) if b>=a)
    dec=sum(1 for a,b in zip(ds,ds[1:]) if b<=a)
    if inc>dec: return "crescente"
    if dec>inc: return "decrescente"
    return "mista"


def _validate(transactions: list[Transaction], checkpoints: list[Checkpoint], *, chronological=False) -> Validation:
    v=Validation()
    v.order="crescente" if chronological else _order(transactions)
    for t in transactions:
        if t.value is not None:
            if t.value>0: v.total_credits += t.value
            elif t.value<0: v.total_debits += t.value
        if t.confidence_label=="Alta": v.high_confidence_count+=1
        elif t.confidence_label=="Média": v.medium_confidence_count+=1
        else: v.low_confidence_count+=1
    v.net=v.total_credits+v.total_debits

    # Adjacent transaction balance chains.
    if v.order=="crescente":
        for prev,cur in zip(transactions,transactions[1:]):
            if prev.balance is not None and cur.balance is not None and cur.value is not None:
                if prev.page is not None and cur.page is not None and abs(cur.page-prev.page) > 1:
                    continue
                v.balance_pairs_checked+=1
                if abs((prev.balance+cur.value)-cur.balance) <= Decimal("0.01"):
                    v.balance_pairs_closed+=1
    elif v.order=="decrescente":
        for cur,nxt in zip(transactions,transactions[1:]):
            if cur.balance is not None and nxt.balance is not None and cur.value is not None:
                if cur.page is not None and nxt.page is not None and abs(nxt.page-cur.page) > 1:
                    continue
                v.balance_pairs_checked+=1
                if abs((nxt.balance+cur.value)-cur.balance) <= Decimal("0.01"):
                    v.balance_pairs_closed+=1

    # Daily checkpoints. Keep one checkpoint per date, and use adjacent dates only.
    cp_by_date={}
    for cp in checkpoints:
        if cp.date: cp_by_date[cp.date]=cp.balance
    if len(cp_by_date)>=2:
        dates=sorted(cp_by_date)
        sums=defaultdict(lambda: Decimal("0"))
        for t in transactions:
            if t.date and t.value is not None: sums[t.date]+=t.value
        for prevd,curd in zip(dates,dates[1:]):
            # A very large date gap with no intermediate checkpoint usually means pages were removed.
            # Do not pretend this interval is auditable.
            if (curd-prevd).days > 7:
                continue
            # sum every transaction after prev checkpoint up to and including current checkpoint date.
            movement=sum((val for d,val in sums.items() if prevd < d <= curd), Decimal("0"))
            v.daily_checkpoints_checked+=1
            if abs((cp_by_date[prevd]+movement)-cp_by_date[curd]) <= Decimal("0.01"):
                v.daily_checkpoints_closed+=1
    if v.balance_pairs_checked and v.balance_pairs_closed != v.balance_pairs_checked:
        v.warnings.append(f"Encadeamento de saldo: {v.balance_pairs_closed}/{v.balance_pairs_checked} fechou")
    if v.daily_checkpoints_checked and v.daily_checkpoints_closed != v.daily_checkpoints_checked:
        v.warnings.append(f"Checkpoints diários: {v.daily_checkpoints_closed}/{v.daily_checkpoints_checked} fecharam")
    return v


class StatementParser:
    def __init__(self, debug: bool=False, allow_unreadable: bool=False):
        self.debug=debug
        self.allow_unreadable=allow_unreadable

    def parse(self, path: str) -> ParseResult:
        pages,text=load_pdf(path)
        if not any(p.text.strip() for p in pages):
            if not self.allow_unreadable:
                raise ValueError("PDF sem camada textual utilizável e OCR não produziu texto suficiente")
            metadata = Metadata(institution="Não identificado")
            metadata.warnings.append("Nenhuma página produziu texto utilizável.")
            page_results = [
                PageExtraction(
                    page_number=page.number,
                    source_mode="unreadable",
                    processing_status="failed",
                    warning=page.ocr_error or "Página sem texto utilizável.",
                    text=page.text,
                )
                for page in pages
            ]
            return ParseResult(
                str(path), [], [], metadata, Validation(), [], 0.0, "Baixa",
                pages=page_results, profile_name="generic",
            )
        profile=detect_profile(path,text)
        metadata=_extract_metadata(path,text,profile)
        for page in pages:
            if page.source_mode == "unreadable":
                metadata.warnings.append(
                    f"Página física {page.number} sem texto utilizável: "
                    f"{page.ocr_error or 'conteúdo não extraído'}"
                )
        if any(getattr(p, "ocr_used", False) for p in pages):
            metadata.warnings.append("PDF processado por OCR; revisão manual recomendada")
        from . import bb_compact
        if profile == "bb" and bb_compact.matches(pages):
            txs,cps,discarded=bb_compact.parse(path,pages,metadata)
        elif profile == "sisprime":
            from .sisprime import parse
            txs,cps,discarded=parse(pages,metadata)
        elif profile in STRATEGIES:
            txs,cps,discarded=STRATEGIES[profile](pages,metadata)
        else:
            txs,cps,discarded=parse_generic(pages,metadata,PROFILE_BANK_NAMES.get(profile,profile))
        # Never silently leave descriptions lowercase.
        for t in txs:
            t.description=(t.description or "").upper()
        used_generic_fallback = False
        if not txs and profile == "sisprime":
            metadata.warnings.append("Sisprime: nenhuma movimentação comprovada; revisão necessária.")
        elif not txs and profile != "generic":
            # A known profile that yields no movements gets one explicit
            # generic fallback attempt. The generic profile itself must not
            # parse the same pages twice or duplicate checkpoints/issues.
            used_generic_fallback = True
            txs2,cps2,disc2=parse_generic(pages,metadata,PROFILE_BANK_NAMES.get(profile,profile))
            txs = txs2
            cps = _merge_unique_checkpoints(cps, cps2)
            discarded = _merge_unique_discarded(discarded, disc2)
            metadata.warnings.append(f"Perfil {profile} não produziu transações; fallback genérico utilizado")
        elif not txs:
            metadata.warnings.append("O parser genérico não identificou movimentações neste documento.")
        # Sisprime checks opening and closing in its own strategy. They are
        # not end-of-day checkpoints (opening may share the first tx date).
        validation=_validate(txs, [] if profile == "sisprime" else cps, chronological=profile == "sisprime")
        low=validation.low_confidence_count; med=validation.medium_confidence_count
        total=max(1,len(txs))
        score=max(0.0,1.0-(med*0.35+low*0.7)/total)
        label="Alta" if score>=0.85 else "Média" if score>=0.60 else "Baixa"
        if profile == "sisprime" and (discarded or metadata.warnings):
            score=min(score,0.59); label="Baixa"
        if not txs: label="Baixa"; score=0.0
        page_results = [
            PageExtraction(
                page_number=page.number,
                source_mode=page.source_mode,
                processing_status="failed" if page.source_mode == "unreadable" else "processed",
                warning=page.ocr_error,
                text=page.text,
            )
            for page in pages
        ]
        return ParseResult(
            str(path), txs, cps, metadata, validation, discarded, score, label,
            pages=page_results,
            profile_name=profile,
            used_generic_fallback=used_generic_fallback,
        )

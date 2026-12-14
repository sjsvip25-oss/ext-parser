from __future__ import annotations

from datetime import date
import re

from .models import PageStructure, StatementMetadata
from .normalize import extract_period
from .profiles import BankProfile


def _full_text(pages: list[PageStructure]) -> str:
    return "\n".join(p.plain_text for p in pages)


def extract_metadata(pages: list[PageStructure], profile: BankProfile) -> StatementMetadata:
    text = _full_text(pages)
    meta = StatementMetadata(institution=None if profile.name == "Desconhecido" else profile.name,
                             statement_type=profile.statement_type)
    a, b = extract_period(text)
    meta.period_start, meta.period_end = a, b
    if "R$" in text or profile.name in {"Santander", "PagSeguro", "Stone/Ton", "Nubank", "Bradesco", "Sicredi", "Caixa", "Banco do Brasil", "Unicred", "Cora", "C6 Bank", "Mercado Pago"}:
        meta.currency = "BRL"

    # Account/agency - conservative: only explicit labels.
    ag = re.search(r"(?i)Ag[eê]ncia[ \t]*[:]?[/ \t]*(\d{1,8})", text)
    if ag:
        meta.agency = ag.group(1)
    acct = re.search(r"(?i)Conta[ \t]*[:]?[/ \t]*([\d.-]{4,20})", text)
    if acct:
        meta.account = acct.group(1)

    # Holder patterns from known headings, without pretending every capitalized line is a name.
    if profile.name == "C6 Bank":
        m = re.search(r"(?m)^\s*([A-ZÁÉÍÓÚÃÕÇ][A-ZÁÉÍÓÚÃÕÇ0-9 .&-]{5,})\s*[•·]\s*\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\s*$", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Mercado Pago":
        m = re.search(r"(?im)^\s*EXTRATO DE CONTA\s*$\s*^\s*(.+?)\s*$\s*^\s*CPF/CNPJ:", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Banco do Brasil":
        # Current BB Internet Banking header:
        # "Conta corrente 24350-7HIDRO PARANA COM EQUIP LT".
        # The account and holder may be glued together in the PDF text layer.
        m = re.search(
            r"(?im)^\s*Conta\s+corrente\s+([\d.-]{4,20})([A-ZÁÉÍÓÚÃÕÇ].+?)\s*$",
            text,
        )
        if m:
            meta.account = m.group(1).strip()
            meta.holder = m.group(2).strip()
        else:
            # Legacy BB header: "Cliente <nome> <CPF/CNPJ>".  Do not mistake
            # the label "Cliente - Conta atual" for the account holder.
            m = re.search(r"(?im)^\s*Cliente\s+(.+?)(?:\s+\d{11}|\s+\d{14})?\s*$", text)
            if m and "conta atual" not in m.group(1).lower():
                meta.holder = m.group(1).strip()
    elif profile.name == "Santander":
        m = re.search(r"(?im)^([A-Z][A-Z0-9 .&-]{5,})\s+Ag[eê]ncia", text)
        if not m:
            m = re.search(r"(?im)^([A-Z][A-Z0-9 .&-]{5,})\s+\d{3,6}\s+\d{5,}", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "PagSeguro":
        m = re.search(r"(?m)^([A-ZÁÉÍÓÚÃÕÇ][A-ZÁÉÍÓÚÃÕÇ ]{5,})\nCNPJ", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Stone/Ton":
        m = re.search(r"(?is)Nome\s*\n([^\n]+)", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Nubank":
        m = re.search(r"(?m)^\s*([A-ZÁÉÍÓÚÃÕÇ][A-ZÁÉÍÓÚÃÕÇ0-9 .&-]{5,})\s*$\n\s*CNPJ\b", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Bradesco":
        m = re.search(r"(?m)^\s*([A-ZÁÉÍÓÚÃÕÇ][A-ZÁÉÍÓÚÃÕÇ0-9 .&-]{5,})\s*\|\s*CNPJ:", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Sicredi":
        m = re.search(r"(?im)^\s*Associado:\s*(.+?)\s*$", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Unicred":
        # Header: "Conta: 857322-0 - R. SILVA VEICULOS LT".  The account is
        # parsed separately; the text after the separator is the account holder.
        m = re.search(r"(?im)^\s*EXTRATO DE CONTA CORRENTE\s+Conta:\s*[\d.-]+\s*-\s*(.+?)\s*$", text)
        if m:
            meta.holder = m.group(1).strip()
    elif profile.name == "Cora":
        m = re.search(r"(?m)^\s*([A-ZÁÉÍÓÚÃÕÇ][A-ZÁÉÍÓÚÃÕÇ0-9 .&-]{5,})\s*$\n\s*CNPJ\b", text)
        if m:
            meta.holder = m.group(1).strip()

    # Structural label/value extraction is more reliable than plain-text order for multi-column headers.
    if pages:
        first = pages[0]
        def below_label(label: str, x_window: float = 95.0, min_x: float = 0.0):
            labels = [w for w in first.words if w.text.lower().rstrip(":") == label.lower() and w.x0 >= min_x]
            if not labels:
                return None
            lab = min(labels, key=lambda w:w.y0)
            candidates = [w for w in first.words if w.y0 >= lab.y1 and w.y0 - lab.y1 <= 18
                          and abs(w.x0 - lab.x0) <= x_window]
            return min(candidates, key=lambda w:(w.y0, abs(w.x0-lab.x0))).text if candidates else None
        if not meta.agency:
            v = below_label("Agência", 45, first.width * .5)
            if v and re.fullmatch(r"\d{1,8}", v):
                meta.agency = v
        if not meta.account:
            v = below_label("Conta", 70, first.width * .5)
            if v and re.fullmatch(r"[\d.-]{4,20}", v):
                meta.account = v
        if not meta.holder:
            name_labels = [w for w in first.words if w.text.lower().rstrip(":") == "nome"]
            if name_labels:
                lab = name_labels[0]
                vals = [w for w in first.words if lab.y1 <= w.y0 <= lab.y1 + 28 and w.x0 >= lab.x0 - 2 and w.x0 < lab.x0 + 250 and w.y0 - lab.y1 <= 18]
                if vals:
                    meta.holder = " ".join(w.text for w in sorted(vals, key=lambda z:z.x0))
    if profile.name == "PagSeguro" and pages and not meta.holder:
        first = pages[0]
        cnpj_labels = [w for w in first.words if w.text.upper().startswith("CNPJ")]
        if cnpj_labels:
            lab = cnpj_labels[0]
            vals = [w for w in first.words if lab.y0 - 18 <= w.y0 < lab.y0 and 120 <= w.x0 < 390
                    and any(ch.isalpha() for ch in w.text)]
            if vals:
                meta.holder = " ".join(w.text for w in sorted(vals, key=lambda z:z.x0))

    if profile.name == "Santander" and pages:
        # This browser-generated Santander PDF omits the visual labels Agência/Conta from its text layer.
        # Infer only from the stable account-identification row: holder text followed by two numeric cells.
        first = pages[0]
        rows = {}
        for w in first.words:
            key = round(w.y0, 0)
            rows.setdefault(key, []).append(w)
        for ws in rows.values():
            ws = sorted(ws, key=lambda z:z.x0)
            nums = [w for w in ws if re.fullmatch(r"\d{4,12}", w.text)]
            alpha = [w for w in ws if any(c.isalpha() for c in w.text)]
            if len(nums) >= 2 and alpha and nums[-2].x0 > first.width * .65:
                meta.agency = meta.agency or nums[-2].text
                meta.account = meta.account or nums[-1].text
                meta.holder = meta.holder or " ".join(w.text for w in alpha if w.x0 < nums[-2].x0).strip()
                break


    if profile.name == "Nubank" and pages:
        first = pages[0]
        top_words = [w for w in first.words if w.y0 < first.height * 0.16]
        # Agency is printed on the same visual row immediately after the label.
        ag_labels = [w for w in top_words if w.text.lower().rstrip(":") in {"agência", "agencia"}]
        if ag_labels:
            lab = ag_labels[0]
            vals = [w for w in top_words if abs(w.cy-lab.cy) <= 3 and w.x0 > lab.x1 and re.fullmatch(r"\d{1,8}", w.text)]
            if vals:
                meta.agency = min(vals, key=lambda w:w.x0).text
        acct_labels = [w for w in top_words if w.text.lower().rstrip(":") == "conta"]
        if acct_labels:
            lab = acct_labels[0]
            vals = [w for w in top_words if w.y0 >= lab.y0-2 and w.y0 <= lab.y1+24 and w.x0 >= lab.x0-40
                    and re.fullmatch(r"[\d.-]{4,20}", w.text)]
            if vals:
                # Prefer a value rendered below the label; the agency number is on the same row.
                below = [w for w in vals if w.y0 > lab.y1 + 1]
                pool = below or vals
                meta.account = min(pool, key=lambda w:(abs(w.x0-lab.x0), w.y0)).text
        if not meta.holder:
            rows = {}
            for w in top_words:
                rows.setdefault(round(w.y0,1), []).append(w)
            for _, ws in sorted(rows.items()):
                alpha = [w for w in ws if any(c.isalpha() for c in w.text)]
                if alpha and not any(w.text.upper().startswith("CNPJ") for w in alpha):
                    candidate = " ".join(w.text for w in sorted(alpha,key=lambda z:z.x0))
                    if len(candidate) >= 6 and candidate.upper() == candidate:
                        meta.holder = candidate.strip(); break


    if profile.name == "Banco do Brasil":
        # Preserve agency/account check digits in both legacy and current BB headers.
        m = re.search(r"(?i)Ag[eê]ncia\s*:?\s*([\d.-]{1,12})", text)
        if m:
            meta.agency = m.group(1)
        m = re.search(r"(?i)Conta\s*:\s*([\d.-]{4,20})", text)
        if m:
            meta.account = m.group(1)
        else:
            m = re.search(r"(?im)^\s*Conta\s+corrente\s+([\d.-]{4,20})", text)
            if m:
                meta.account = m.group(1)

    if profile.name == "Bradesco":
        m = re.search(r"(?i)\bAg:\s*(\d{1,8})", text)
        if m:
            meta.agency = m.group(1)
        m = re.search(r"(?i)\bCC:\s*([\d.-]{4,20})", text)
        if m:
            meta.account = m.group(1)

    if profile.name == "Sicredi":
        m = re.search(r"(?i)\bConta:\s*([\d.-]{4,20})", text)
        if m:
            meta.account = m.group(1)

    if profile.name == "Unicred":
        m = re.search(r"(?i)\bConta:\s*([\d.-]{4,20})", text)
        if m:
            meta.account = m.group(1)
        m = re.search(r"(?i)\bAg[eê]ncia:\s*(\d{1,8})", text)
        if m:
            meta.agency = m.group(1)

    if profile.name == "Cora":
        m = re.search(r"(?i)Ag[eê]ncia:\s*([\d.-]{1,12})", text)
        if m:
            meta.agency = m.group(1)
        m = re.search(r"(?i)Conta:\s*([\d.-]{4,20})", text)
        if m:
            meta.account = m.group(1)

    # Detect pages removed from an original statement by printed pagination. Search only
    # explicit page labels or the tail of each page so transaction dates (e.g. 16/01) are
    # never mistaken for pagination.
    nums: list[int] = []
    totals: list[int] = []
    for p in pages:
        t = p.plain_text
        m = None
        if profile.name == "Unicred":
            # Unicred prints "Sistema de Automação Unicred 22 de 23" at the top,
            # rather than a conventional Página/Folha footer.
            m = re.search(r"(?i)Sistema de Automa[cç][aã]o Unicred\s+(\d{1,3})\s+de\s+(\d{1,3})", t)
        if not m:
            m = re.search(r"(?i)P[aá]gina\s+(\d+)\s+de\s+(\d+)", t)
        if not m:
            m = re.search(r"(?i)Folha\s+(\d{1,3})\s*/\s*(\d{1,3})", t)
        if not m:
            tail = t[-700:]
            matches = re.findall(r"(?im)(?:^|\s)(\d{1,3})\s+de\s+(\d{1,3})\s*$", tail)
            if matches:
                n,total = matches[-1]
                nums.append(int(n)); totals.append(int(total)); continue
            matches = re.findall(r"(?im)(?:^|\s)(\d{1,3})/(\d{1,3})\s*$", tail)
            if matches:
                n,total = matches[-1]
                nums.append(int(n)); totals.append(int(total)); continue
        if m:
            nums.append(int(m.group(1))); totals.append(int(m.group(2)))
    if nums:
        meta.source_page_numbers = nums
        if totals and len(set(totals)) == 1:
            meta.source_total_pages = totals[0]
            expected = set(range(1, totals[0] + 1))
            missing = sorted(expected - set(nums))
            if missing:
                meta.missing_source_pages = missing
                meta.warnings.append(f"PDF contém páginas selecionadas do extrato original; faltam páginas: {missing}")
    return meta

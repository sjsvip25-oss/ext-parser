from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import re
from statistics import median
from typing import Callable, Iterable

from .models import BalanceCheckpoint, DiscardedCandidate, PageStructure, StatementMetadata, Transaction, WordBox
from .normalize import DATE_FULL_RE, DATE_PT_ABBR_RE, NumberStyle, compact_space, parse_date_token, parse_money


@dataclass(slots=True)
class ProfileStrategyResult:
    transactions: list[Transaction] = field(default_factory=list)
    checkpoints: list[BalanceCheckpoint] = field(default_factory=list)
    discarded: list[DiscardedCandidate] = field(default_factory=list)
    quality: float = 0.0
    diagnostics: list[dict] = field(default_factory=list)


@dataclass(slots=True)
class VisualLine:
    page: int
    y0: float
    y1: float
    words: list[WordBox]

    @property
    def text(self) -> str:
        return compact_space(" ".join(w.text for w in sorted(self.words, key=lambda z: z.x0)))

    @property
    def x0(self) -> float:
        return min(w.x0 for w in self.words)

    @property
    def x1(self) -> float:
        return max(w.x1 for w in self.words)


_MONEY_TOKEN = re.compile(r"^[+\-]?(?:R\$)?\s*\d[\d.,]*[\-]?$", re.I)


def visual_lines(page: PageStructure) -> list[VisualLine]:
    """Rebuild geometric text rows without trusting PDF internal block order."""
    rows: list[list[WordBox]] = []
    for w in sorted(page.words, key=lambda z: (z.cy, z.x0)):
        if not rows:
            rows.append([w]); continue
        ref = median([q.cy for q in rows[-1]])
        heights = [max(1.0, q.y1-q.y0) for q in rows[-1]]
        tol = max(1.5, min(3.0, median(heights) * 0.28))
        if abs(w.cy-ref) <= tol:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [VisualLine(page.page, min(w.y0 for w in r), max(w.y1 for w in r), sorted(r, key=lambda z:z.x0)) for r in rows]


def _money_word(w: WordBox, style: NumberStyle) -> tuple[Decimal, bool] | None:
    raw = w.text.strip()
    if not _MONEY_TOKEN.match(raw) or not re.search(r"[.,]\d{1,2}-?$", raw):
        return None
    try:
        v, explicit, _ = parse_money(raw, style)
        return v, explicit
    except ValueError:
        return None


def _source_page_map(meta: StatementMetadata, pages: list[PageStructure]) -> dict[int, int]:
    if len(meta.source_page_numbers) == len(pages):
        return {p.page: n for p, n in zip(pages, meta.source_page_numbers)}
    return {p.page: p.page for p in pages}


def _pages_are_contiguous(prev_page: PageStructure | None, page: PageStructure, source_map: dict[int,int]) -> bool:
    if prev_page is None:
        return False
    return source_map.get(page.page, page.page) == source_map.get(prev_page.page, prev_page.page) + 1


def _semantic_nubank_sign(description: str) -> int | None:
    d = description.lower()
    positive = ("recebid" in d or "depósito" in d or "deposito" in d or "estorno recebido" in d or "rendimento" in d)
    negative = ("enviad" in d or "pagamento" in d or "compra" in d or "saque" in d)
    if positive and not negative:
        return 1
    if negative and not positive:
        return -1
    return None


def _parse_nubank(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    current_date: date | None = None
    section_sign: int | None = None
    prev_page: PageStructure | None = None

    for page in pages:
        if prev_page is not None and not _pages_are_contiguous(prev_page, page, source_map):
            current_date = None
            section_sign = None
        lines = visual_lines(page)
        if not lines:
            prev_page = page
            continue

        # Detect transaction/footer band from structural labels, not fixed absolute coordinates.
        body_start = 0.0
        mov = next((ln for ln in lines if ln.text.lower() == "movimentações"), None)
        if mov:
            body_start = mov.y1 + 4
        else:
            period_lines = [ln for ln in lines if ln.y0 < page.height * 0.30 and "VALORES EM R$" in ln.text.upper()
                            and re.search(r"(?i)\d{1,2}\s+DE\s+[A-ZÁÉÍÓÚÃÕÇ]+\s+DE\s+\d{4}", ln.text)]
            if period_lines:
                body_start = max(ln.y1 for ln in period_lines) + 5
        footer = next((ln for ln in lines if ln.text.lower().startswith("tem alguma dúvida")), None)
        body_end = footer.y0 - 4 if footer else page.height * 0.94
        body = [ln for ln in lines if body_start <= ln.y0 <= body_end]

        # Discover right-aligned amount column and the two textual starts from the document itself.
        money_ws = [w for ln in body for w in ln.words if _money_word(w, style)]
        right_money = [w for w in money_ws if w.x0 > page.width * 0.68]
        if not right_money:
            prev_page = page
            continue
        amount_x = median([w.x0 for w in right_money])

        trans_like_lines = []
        for ln in body:
            if not any(_money_word(w, style) and w.x0 >= amount_x - page.width*.08 for w in ln.words):
                continue
            t = ln.text.lower()
            if any(k in t for k in ("total de entradas","total de saídas","total de saidas","saldo do dia")):
                continue
            non_money = [w for w in ln.words if w.x0 < amount_x - 8 and not DATE_PT_ABBR_RE.fullmatch(w.text)]
            if non_money:
                trans_like_lines.append(ln)
        first_text_xs = [min(w.x0 for w in ln.words if w.x0 < amount_x-8) for ln in trans_like_lines if any(w.x0 < amount_x-8 for w in ln.words)]
        desc_x = median(first_text_xs) if first_text_xs else page.width * .20
        # Counterparty starts are a strong repeated vertical alignment to the right of description.
        candidate_xs = [w.x0 for ln in trans_like_lines for w in ln.words if desc_x + page.width*.18 < w.x0 < amount_x-page.width*.05]
        counter_x = None
        if candidate_xs:
            clusters: list[list[float]] = []
            for x in sorted(candidate_xs):
                if not clusters or x - median(clusters[-1]) > 7:
                    clusters.append([x])
                else:
                    clusters[-1].append(x)
            strong = [c for c in clusters if len(c) >= 2]
            if strong:
                counter_x = median(max(strong, key=len))
        if counter_x is None:
            counter_x = desc_x + (amount_x-desc_x) * .38

        # Precompute monetary anchor lines and midpoint bands for continuation text.
        anchors: list[VisualLine] = []
        for ln in body:
            if any(_money_word(w, style) and w.x0 >= amount_x - page.width*.08 for w in ln.words):
                txt = ln.text.lower()
                if not any(k in txt for k in ("total de entradas","total de saídas","total de saidas","saldo do dia")):
                    left_words = [w for w in ln.words if desc_x-15 <= w.x0 < counter_x]
                    if left_words:
                        anchors.append(ln)

        page_tx = 0
        for i, ln in enumerate(body):
            txt = ln.text
            lower = txt.lower()
            # Day label may share the line with a section total.
            dm = DATE_PT_ABBR_RE.search(txt)
            if dm:
                d = parse_date_token(dm.group(0), meta.period_start, meta.period_end, current_date)
                if d:
                    current_date = d
            if "total de entradas" in lower:
                section_sign = 1
                continue
            if "total de saídas" in lower or "total de saidas" in lower:
                section_sign = -1
                continue
            if "saldo do dia" in lower:
                vals = [_money_word(w, style) for w in ln.words if w.x0 >= amount_x-page.width*.08]
                vals = [v for v in vals if v]
                if vals:
                    out.checkpoints.append(BalanceCheckpoint(page.page, current_date, vals[-1][0], "Saldo do dia", ln.y0, txt))
                continue
            if ln not in anchors:
                continue

            amount_candidates = [(w, _money_word(w, style)) for w in ln.words if w.x0 >= amount_x-page.width*.08]
            amount_candidates = [(w,m) for w,m in amount_candidates if m]
            if not amount_candidates:
                continue
            amount = amount_candidates[-1][1][0]

            # Nubank continuation text follows its monetary anchor until the next monetary
            # movement/summary. Using forward ownership avoids attaching the last counterparty
            # line to the next transaction merely because it is geometrically closer to it.
            anchor_idx = anchors.index(ln)
            next_y = anchors[anchor_idx+1].y0 if anchor_idx+1 < len(anchors) else body_end + 1
            band_lines = [q for q in body if q.y0 >= ln.y0 - 1 and q.y0 < next_y - 1]
            left_parts: list[str] = []
            counter_parts: list[str] = []
            for q in band_lines:
                qlower = q.text.lower()
                if any(k in qlower for k in ("total de entradas","total de saídas","total de saidas","saldo do dia")):
                    continue
                left = [w.text for w in q.words if desc_x-15 <= w.x0 < counter_x-4 and not DATE_PT_ABBR_RE.fullmatch(w.text)]
                center = [w.text for w in q.words if counter_x-4 <= w.x0 < amount_x-8]
                if left:
                    left_parts.append(" ".join(left))
                if center:
                    counter_parts.append(" ".join(center))
            left_desc = compact_space(" ".join(left_parts))
            counterparty = compact_space(" ".join(counter_parts)) or None
            description = compact_space(" ".join(x for x in (left_desc, counterparty or "") if x))
            if not description:
                out.discarded.append(DiscardedCandidate(page.page, txt, "Nubank: linha monetária sem descrição", ln.y0))
                continue

            sign = section_sign
            sign_source = "section-total" if sign else None
            if sign is None:
                sign = _semantic_nubank_sign(left_desc)
                if sign:
                    sign_source = "profile-semantic"
            value = abs(amount) * sign if sign else None
            alerts: list[str] = []
            if current_date is None:
                alerts.append("data não demonstrável na página fornecida")
            if sign is None:
                alerts.append("sinal do valor não pôde ser demonstrado")
            out.transactions.append(Transaction(
                date=current_date,
                description=description,
                value=value,
                bank=meta.institution or "Nubank",
                page=page.page,
                strategy="profile:nubank-visual-sections",
                counterparty=counterparty,
                raw_text=" | ".join(q.text for q in band_lines),
                reconstructed_text=description,
                alerts=alerts,
                evidence={
                    "explicit_sign": sign is not None,
                    "sign_source": sign_source,
                    "layout_source": "profile-visual-discovered",
                    "layout_confidence": 0.94,
                    "visual_structure": True,
                    "amount_x": round(amount_x,2),
                    "description_x": round(desc_x,2),
                    "counterparty_x": round(counter_x,2),
                    "source_page": source_map.get(page.page),
                },
            ))
            page_tx += 1

        out.diagnostics.append({
            "page": page.page, "profile_strategy": "nubank-visual-sections", "records": page_tx,
            "body": [round(body_start,1), round(body_end,1)], "amount_x": round(amount_x,1),
            "description_x": round(desc_x,1), "counterparty_x": round(counter_x,1),
            "source_page": source_map.get(page.page),
        })
        prev_page = page

    # Strong layout if at least several movements were found and their amount column was stable.
    out.quality = 0.98 if len(out.transactions) >= 3 else 0.0
    return out


def _bradesco_header_positions(page: PageStructure, lines: list[VisualLine]) -> tuple[dict[str,float], float | None]:
    header_line = next((ln for ln in lines if "Data" in ln.text and "Crédito" in ln.text and "Débito" in ln.text and "Saldo" in ln.text), None)
    if not header_line:
        return {}, None
    mapping: dict[str,float] = {}
    for w in header_line.words:
        u = w.text.upper().rstrip(".")
        if u == "DATA": mapping["date"] = w.x0
        elif u in {"LANÇAMENTO","LANCAMENTO"}: mapping["description"] = w.x0
        elif u in {"DCTO","DOC","DOCUMENTO"}: mapping["document"] = w.x0
        elif u in {"CRÉDITO","CREDITO"}: mapping["credit"] = w.x0
        elif u in {"DÉBITO","DEBITO"}: mapping["debit"] = w.x0
        elif u == "SALDO": mapping["balance"] = w.x0
    return mapping, header_line.y0


def _bounds_from_positions(pos: dict[str,float], width: float) -> dict[str,tuple[float,float]]:
    """Use header starts as semantic separators.

    In dense Bradesco tables the description cell extends all the way to the Dcto. header;
    midpoint boundaries would cut legitimate text such as ``DES: ... N 05/01`` into the
    document column. Header-start boundaries model the printed cells more faithfully.
    """
    order = sorted(pos.items(), key=lambda kv:kv[1])
    bounds: dict[str,tuple[float,float]] = {}
    for i,(name,x) in enumerate(order):
        left = 0.0 if i==0 else x
        right = width if i==len(order)-1 else order[i+1][1]
        if name == "date":
            left = 0.0
        bounds[name]=(left,right)
    return bounds

def _amount_in_bounds(line: VisualLine, bounds: tuple[float,float] | None, style: NumberStyle) -> tuple[Decimal,bool] | None:
    if not bounds:
        return None
    vals=[]
    for w in line.words:
        if bounds[0] <= w.cx < bounds[1]:
            m=_money_word(w,style)
            if m: vals.append((w.x1,m))
    return max(vals,key=lambda q:q[0])[1] if vals else None


def _parse_bradesco(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    out=ProfileStrategyResult()
    source_map=_source_page_map(meta,pages)
    current_date: date|None=None
    inherited_bounds: dict[str,tuple[float,float]]|None=None
    prev_page: PageStructure|None=None

    for page in pages:
        contiguous=_pages_are_contiguous(prev_page,page,source_map)
        if prev_page is not None and not contiguous:
            current_date=None
        lines=visual_lines(page)
        pos,header_y=_bradesco_header_positions(page,lines)
        if pos and all(k in pos for k in ("date","description","document","credit","debit","balance")):
            bounds=_bounds_from_positions(pos,page.width)
            pad=max(5.0, page.width * 0.018)
            if "description" in bounds:
                dl0, dr0 = bounds["description"]
                date_right = bounds.get("date", (0.0, dl0))[1]
                bounds["description"] = (max(date_right - pad, 0.0), dr0)
            if "document" in bounds and "description" in bounds:
                dl,dr=bounds["document"]
                new_left=max(bounds["description"][0]+20, dl-pad)
                bounds["document"]=(new_left,dr)
                bounds["description"]=(bounds["description"][0],new_left)
            inherited_bounds=bounds
        elif inherited_bounds:
            bounds=inherited_bounds
        else:
            out.diagnostics.append({"page":page.page,"profile_strategy":"bradesco-columns","records":0,"error":"colunas não detectadas"})
            prev_page=page
            continue

        invest_header=next((ln for ln in lines if "Saldos Invest Fácil" in ln.text or "Saldos Invest Facil" in ln.text),None)
        latest_header=next((ln for ln in lines if re.search(r"(?i)Últimos\s+Lançamentos|Ultimos\s+Lancamentos", ln.text)), None)
        footer_candidates=[ln for ln in lines if re.match(r"(?i)^\s*Total\b", ln.text)]
        fol=next((ln for ln in lines if re.search(r"(?i)Folha\s+\d+/\d+",ln.text)),None)

        # A repeated header can belong to the secondary "Últimos Lançamentos" table.
        # Use it to learn x-coordinates, but never let it hide booked movements above it.
        late_aux_header = (header_y is not None and latest_header is not None and header_y >= latest_header.y0)
        if header_y is not None and not late_aux_header:
            main_start=header_y+8
        else:
            main_start=(fol.y1+8 if fol else page.height*.10)

        main_end=page.height*.98
        if latest_header is not None:
            main_end=min(main_end,latest_header.y0-3)
        if invest_header is not None:
            main_end=min(main_end,invest_header.y0-3)
        main_totals=[ln for ln in footer_candidates if main_start <= ln.y0 < main_end]
        if main_totals:
            main_end=min(main_end,min(ln.y0 for ln in main_totals)-1)

        def consume_section(body: list[VisualLine], section_name: str,
                            keep_date: Callable[[date|None], bool] | None = None) -> int:
            nonlocal current_date
            anchors=[]
            checkpoints_lines=[]
            for ln in body:
                if re.match(r"(?i)^\s*Total\b", ln.text):
                    continue
                bal=_amount_in_bounds(ln,bounds.get("balance"),style)
                cr=_amount_in_bounds(ln,bounds.get("credit"),style)
                db=_amount_in_bounds(ln,bounds.get("debit"),style)
                if bal and (cr or db):
                    anchors.append((ln,cr,db,bal))
                elif bal and re.search(r"(?i)SALDO\s+ANTERIOR",ln.text):
                    checkpoints_lines.append((ln,bal))

            for ln,bal in checkpoints_lines:
                dm=DATE_FULL_RE.search(ln.text)
                d=parse_date_token(dm.group(0),meta.period_start,meta.period_end,current_date) if dm else current_date
                if d:
                    current_date=d
                if keep_date is None or keep_date(d):
                    out.checkpoints.append(BalanceCheckpoint(page.page,d,bal[0],"SALDO ANTERIOR",ln.y0,ln.text))

            page_tx=0
            anchor_lines=[x[0] for x in anchors]
            anchor_centers=[(a.y0+a.y1)/2 for a in anchor_lines]
            for ai,(ln,credit_hit,debit_hit,balance_hit) in enumerate(anchors):
                dm=DATE_FULL_RE.search(ln.text)
                if dm:
                    d=parse_date_token(dm.group(0),meta.period_start,meta.period_end,current_date)
                    if d:
                        current_date=d
                record_date=current_date

                group=[ln]
                for q in body:
                    if q is ln or re.search(r"(?i)SALDO\s+ANTERIOR|^Total\b", q.text):
                        continue
                    if _amount_in_bounds(q,bounds.get("balance"),style):
                        continue
                    qcy=(q.y0+q.y1)/2
                    nearest=min(range(len(anchor_centers)), key=lambda j:abs(qcy-anchor_centers[j])) if anchor_centers else -1
                    if nearest == ai and abs(qcy-anchor_centers[ai]) <= 12.5:
                        group.append(q)
                group=sorted(group,key=lambda q:q.y0)

                desc_bounds=bounds["description"]
                desc_parts=[]
                for q in group:
                    ws=[w.text for w in q.words if desc_bounds[0] <= w.cx < desc_bounds[1]]
                    if ws:
                        desc_parts.append(" ".join(ws))
                description=compact_space(" ".join(desc_parts)) or "(descrição ausente)"

                doc_bounds=bounds["document"]
                doc_words=[w.text for q in group for w in q.words
                           if doc_bounds[0] <= w.cx < doc_bounds[1]
                           and re.fullmatch(r"[A-Za-z0-9./-]{1,30}",w.text)]
                document=doc_words[0] if doc_words else None

                debit=abs(debit_hit[0]) if debit_hit else None
                credit=abs(credit_hit[0]) if credit_hit else None
                if debit is not None and credit is None:
                    value=-debit
                elif credit is not None and debit is None:
                    value=credit
                else:
                    out.discarded.append(DiscardedCandidate(page.page," | ".join(q.text for q in group),
                                                            "Bradesco: crédito/débito ambíguo",ln.y0))
                    continue

                if keep_date is not None and not keep_date(record_date):
                    continue

                alerts=[]
                if record_date is None:
                    alerts.append("data não demonstrável na página fornecida")
                out.transactions.append(Transaction(
                    date=record_date, description=description, value=value, document=document,
                    debit=debit, credit=credit, balance=balance_hit[0], bank=meta.institution or "Bradesco",
                    page=page.page, strategy=f"profile:bradesco-columns:{section_name}",
                    raw_text=" | ".join(q.text for q in group), reconstructed_text=description, alerts=alerts,
                    evidence={"explicit_sign":True,"sign_source":"credit/debit-column",
                              "layout_source":"header/inherited-columns","layout_confidence":0.98,
                              "visual_structure":True,"source_page":source_map.get(page.page),
                              "bradesco_section":section_name},
                ))
                page_tx+=1
            return page_tx

        main_body=[ln for ln in lines if main_start <= ln.y0 <= main_end]
        main_count=consume_section(main_body,"periodo")

        latest_count=0
        latest_range=None
        if latest_header is not None and meta.period_end is not None:
            latest_start=(header_y+8 if header_y is not None and header_y >= latest_header.y0 else latest_header.y1+8)
            latest_end=(invest_header.y0-3 if invest_header is not None else page.height*.98)
            latest_totals=[ln for ln in footer_candidates if latest_start <= ln.y0 < latest_end]
            if latest_totals:
                latest_end=min(latest_end,min(ln.y0 for ln in latest_totals)-1)
            latest_body=[ln for ln in lines if latest_start <= ln.y0 <= latest_end]
            def _within_declared_period(d: date|None) -> bool:
                if d is None:
                    return False
                if meta.period_start is not None and d < meta.period_start:
                    return False
                return d <= meta.period_end
            latest_count=consume_section(latest_body,"ultimos-lancamentos",_within_declared_period)
            latest_range=[round(latest_start,1),round(latest_end,1)]

        out.diagnostics.append({"page":page.page,"profile_strategy":"bradesco-columns",
                                "records":main_count+latest_count,"records_main":main_count,
                                "records_latest_in_period":latest_count,
                                "header_y":round(header_y,1) if header_y is not None else None,
                                "late_aux_header":late_aux_header,
                                "body":[round(main_start,1),round(main_end,1)],"latest_body":latest_range,
                                "bounds":bounds,"source_page":source_map.get(page.page),
                                "source_contiguous":contiguous})
        prev_page=page

    out.quality=0.99 if len(out.transactions)>=3 else 0.0
    return out



def _clean_table_cell(v: str | None) -> str:
    return compact_space((v or "").replace("\n", " "))


def _parse_sicredi(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    """Sicredi's digital statement exposes a high-quality five-column table.

    The adapter is intentionally small: it selects only tables containing both Valor and
    Saldo, so the separate "Lançamentos Futuros" table is never mixed with booked movements.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    previous_date: date | None = None
    for page in pages:
        page_count = 0
        for table in page.explicit_tables:
            header_i = None
            mapping: dict[str, int] = {}
            for i, row in enumerate(table[:6]):
                cells = [_clean_table_cell(x).lower() for x in row]
                for j, c in enumerate(cells):
                    if c == "data": mapping["date"] = j
                    elif c.startswith("descri"): mapping["description"] = j
                    elif c.startswith("documento"): mapping["document"] = j
                    elif c.startswith("valor"): mapping["value"] = j
                    elif c.startswith("saldo"): mapping["balance"] = j
                if all(k in mapping for k in ("date", "description", "value", "balance")):
                    header_i = i
                    break
            if header_i is None:
                # Sicredi continuation pages keep the same five physical columns but omit
                # the header.  Accept that shape only when the first cell is a real date.
                first_row = [_clean_table_cell(x) for x in table[0]] if table else []
                if len(first_row) >= 5 and DATE_FULL_RE.search(first_row[0]):
                    mapping = {"date": 0, "description": 1, "document": 2, "value": 3, "balance": 4}
                    header_i = -1
                else:
                    continue
            raw_value_cells = []
            for row in table[header_i+1:]:
                if len(row) > mapping["value"]:
                    raw_value_cells.append(_clean_table_cell(row[mapping["value"]]))
            has_marked_negative = any(v.strip().startswith("-") or v.strip().endswith("-") for v in raw_value_cells)
            has_unsigned_positive = any(v and not v.strip().startswith("-") and not v.strip().endswith("-") for v in raw_value_cells)
            signed_column_convention = has_marked_negative and has_unsigned_positive

            for row_no, raw in enumerate(table[header_i+1:], header_i+2):
                row = [_clean_table_cell(x) for x in raw]
                need = max(mapping.values()) + 1
                if len(row) < need:
                    row += [""] * (need-len(row))
                d = parse_date_token(row[mapping["date"]], meta.period_start, meta.period_end, previous_date) if row[mapping["date"]] else None
                if d:
                    previous_date = d
                desc = row[mapping["description"]]
                doc = row[mapping.get("document", -1)] if "document" in mapping else ""
                raw_value = row[mapping["value"]]
                raw_balance = row[mapping["balance"]]
                try:
                    value, explicit, _ = parse_money(raw_value, style) if raw_value else (None, False, None)
                except ValueError:
                    value, explicit = None, False
                try:
                    balance = parse_money(raw_balance, style)[0] if raw_balance else None
                except ValueError:
                    balance = None
                raw_text = " | ".join(x for x in row if x)
                if desc.lower().startswith("saldo anterior"):
                    if balance is not None:
                        out.checkpoints.append(BalanceCheckpoint(page.page, d, balance, desc, float(row_no), raw_text))
                    continue
                if not d or not desc or value is None:
                    if raw_text:
                        out.discarded.append(DiscardedCandidate(page.page, raw_text, "Sicredi: linha incompleta na tabela principal", float(row_no)))
                    continue
                if signed_column_convention:
                    explicit = True
                out.transactions.append(Transaction(
                    date=d, description=desc, value=value, document=doc or None, balance=balance,
                    bank=meta.institution or "Sicredi", page=page.page, strategy="profile:sicredi-table",
                    raw_text=raw_text, reconstructed_text=desc,
                    evidence={"explicit_sign": explicit, "sign_source": "signed-value-column" if signed_column_convention else "value-token",
                              "layout_source": "explicit-table", "layout_confidence": 0.995,
                              "visual_structure": True, "source_page": source_map.get(page.page)},
                ))
                page_count += 1
        out.diagnostics.append({"page": page.page, "profile_strategy": "sicredi-table", "records": page_count})
    out.quality = 0.995 if len(out.transactions) >= 3 else 0.0
    return out


def _caixa_table_is_digital(table: list[list[str | None]]) -> bool:
    head = " ".join(_clean_table_cell(c).upper() for row in table[:4] for c in row)
    return ("DATA MOV" in head and "HIST" in head and "VALOR" in head) or any(
        _clean_table_cell(row[0]).lower() == "saldo" for row in table if row
    )


def _parse_caixa_digital(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    pending_tx: Transaction | None = None
    opening_checkpoint_pending = False
    for page in pages:
        page_count = 0
        for table in page.explicit_tables:
            if not table or not _caixa_table_is_digital(table):
                continue
            for row_no, raw in enumerate(table, 1):
                row = [_clean_table_cell(x) for x in raw]
                if not row:
                    continue
                while len(row) < 4:
                    row.append("")
                first, doc, desc, valtxt = row[0], row[1], row[2], row[3]
                upper_desc = desc.upper()
                # The running balance is printed on a separate row immediately after each movement,
                # including when that row is the first content on the next PDF page.
                if first.strip().lower() == "saldo":
                    try:
                        bal = parse_money(valtxt, style)[0]
                    except ValueError:
                        bal = None
                    if bal is not None:
                        if pending_tx is not None and pending_tx.balance is None:
                            pending_tx.balance = bal
                            pending_tx.evidence["balance_row"] = True
                            pending_tx = None
                        elif opening_checkpoint_pending:
                            out.checkpoints.append(BalanceCheckpoint(page.page, None, bal, "Saldo inicial", float(row_no), " | ".join(row)))
                            opening_checkpoint_pending = False
                    continue
                if "SALDO ANTERIOR" in upper_desc:
                    opening_checkpoint_pending = True
                    continue
                if not first or not re.search(r"\d{1,2}/\d{1,2}/\d{2,4}", first):
                    continue
                dm = DATE_FULL_RE.search(first)
                d = parse_date_token(dm.group(0), meta.period_start, meta.period_end) if dm else None
                if not d:
                    continue
                try:
                    value, explicit, indicator = parse_money(valtxt, style)
                except ValueError:
                    out.discarded.append(DiscardedCandidate(page.page, " | ".join(row), "Caixa: valor D/C inválido", float(row_no)))
                    continue
                if "SALDO DIA" in upper_desc:
                    out.checkpoints.append(BalanceCheckpoint(page.page, d, value, "SALDO DIA", float(row_no), " | ".join(row)))
                    pending_tx = None
                    continue
                tx = Transaction(
                    date=d, description=desc or "(descrição ausente)", value=value, document=doc or None,
                    bank=meta.institution or "Caixa", page=page.page, strategy="profile:caixa-digital",
                    raw_text=" | ".join(row), reconstructed_text=desc,
                    evidence={"explicit_sign": explicit or bool(indicator), "sign_source": "D/C-indicator",
                              "layout_source": "explicit-table+balance-row", "layout_confidence": 0.995,
                              "visual_structure": True, "source_page": source_map.get(page.page)},
                )
                out.transactions.append(tx)
                pending_tx = tx
                page_count += 1
        out.diagnostics.append({"page": page.page, "profile_strategy": "caixa-digital", "records": page_count})
    out.quality = 0.995 if len(out.transactions) >= 3 else 0.0
    return out


def _ocr_date_candidate(text: str, meta: StatementMetadata, previous: date | None = None) -> date | None:
    """Conservative repair for OCR-damaged dates in the leftmost column."""
    m = DATE_FULL_RE.search(text)
    if m:
        return parse_date_token(m.group(0), meta.period_start, meta.period_end, previous)
    norm = text.upper().replace("O", "0").replace("I", "1").replace("L", "1")
    digits = re.sub(r"\D", "", norm)
    candidates: list[str] = []
    if len(digits) == 8:
        candidates.append(digits)
    elif 8 < len(digits) <= 10:
        # One or two spurious OCR digits are common around slash glyphs. Try deletions, but
        # accept only a unique plausible calendar date (prefer the declared statement period).
        from itertools import combinations
        remove_n = len(digits) - 8
        for idxs in combinations(range(len(digits)), remove_n):
            candidates.append("".join(ch for i, ch in enumerate(digits) if i not in idxs))
    parsed: list[date] = []
    for c in candidates:
        tok = f"{c[:2]}/{c[2:4]}/{c[4:]}"
        d = parse_date_token(tok, meta.period_start, meta.period_end, previous)
        if d and 2000 <= d.year <= 2099 and d not in parsed:
            parsed.append(d)
    if meta.period_start and meta.period_end:
        within = [d for d in parsed if meta.period_start <= d <= meta.period_end]
        if len(within) == 1:
            return within[0]
    if previous:
        same_month = [d for d in parsed if (d.year, d.month) == (previous.year, previous.month)]
        if len(same_month) == 1:
            return same_month[0]
        older_or_equal = [d for d in same_month if d <= previous]
        if older_or_equal:
            return max(older_or_equal)
    return parsed[0] if len(parsed) == 1 else None


def _ocr_money_candidates(text: str, style: NumberStyle) -> list[Decimal]:
    """Return plausible monetary interpretations without silently choosing an OCR repair."""
    raw = text.strip().upper().replace("O", "0").replace("I", "1").replace("L", "1")
    raw = raw.replace("¢", "C")
    vals: list[Decimal] = []
    for token in re.findall(r"[-+]?\d[\d.,]*\s*[DC]?", raw):
        if len(re.findall(r"\d", token)) < 2:
            continue
        try:
            v = parse_money(token, style)[0]
            if v not in vals:
                vals.append(v)
        except ValueError:
            pass
        clean = re.sub(r"\D", "", token)
        indicator = "D" if token.rstrip().endswith("D") else ("C" if token.rstrip().endswith("C") else None)
        if clean and len(clean) >= 2 and not any(ch in token for ch in ",."):
            # Missing decimal separator is common in low-resolution scans.
            try:
                v = Decimal(clean) / Decimal("100")
                if indicator == "D": v = -v
                if v not in vals: vals.append(v)
            except Exception:
                pass
    return vals


def _parse_caixa_scan(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    """Best-effort adapter for image-only CAIXA statements.

    OCR uncertainty is never hidden: ambiguous dates/amounts are preserved with alerts and
    lower confidence.  The adapter intentionally recognises only unmistakable transaction
    labels rather than treating every OCR line containing digits as a movement.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    current_date: date | None = None
    last_known_date: date | None = None
    movement_rows: list[tuple[VisualLine, Transaction, list[Decimal]]] = []
    for page in pages:
        lines = visual_lines(page)
        page_count = 0
        for ln in lines:
            txt = compact_space(ln.text)
            up = txt.upper()
            if not txt:
                continue
            left_words = sorted([w for w in ln.words if w.x0 < page.width * 0.22], key=lambda w: w.x0)
            parsed_date = None
            for lw in left_words[:3]:
                parsed_date = _ocr_date_candidate(lw.text, meta, last_known_date)
                if parsed_date:
                    break
            left_text = " ".join(w.text for w in left_words[:3])
            if parsed_date is None:
                parsed_date = _ocr_date_candidate(left_text, meta, last_known_date)
            is_saldo_dia = "SALDO" in up and ("DIA" in up or "DIK" in up or "SMDODIA" in up or "BALDODIA" in up)
            if parsed_date:
                current_date = parsed_date
                last_known_date = parsed_date
            elif is_saldo_dia and re.search(r"\d", left_text):
                # A day-boundary row with an unreadable date must break inheritance.
                current_date = None
            if is_saldo_dia or "SALDO ANTERIOR" in up:
                continue

            compact = re.sub(r"[^A-Z]", "", up)
            kind = None
            if "TAR" in compact and any(k in compact for k in ("PIX", "PIK", "PKK", "PIC", "PIE", "PK", "PR", "TARPI")):
                kind = "TAR PIX"
            elif (
                ("CRED" in compact or "CRID" in compact or "CAID" in compact or "CRE" in compact)
                and any(k in compact for k in ("PIX", "PIC", "POC", "PDC", "PI", "PUC"))
                and ("CHAVE" in compact or "WAVE" in compact or "PUC" in compact or "PIX" in compact)
            ):
                kind = "CRED PIX CHAVE"
            elif ("PAG" in compact or "FAG" in compact) and "BOLETO" in compact:
                kind = "PAG BOLETO"
            elif "MENSALIDADE" in compact and "CESTA" in compact:
                kind = "MENSALIDADE CESTA SERVICO"
            elif "ENVIO" in compact and "PIX" in compact:
                kind = "ENVIO PIX"
            if not kind:
                continue

            val_text = " ".join(w.text for w in ln.words if page.width * 0.70 <= w.x0 < page.width * 0.81)
            bal_text = " ".join(w.text for w in ln.words if w.x0 >= page.width * 0.81)
            value_candidates = _ocr_money_candidates(val_text, style)
            balance_candidates = _ocr_money_candidates(bal_text, style)
            value = value_candidates[0] if len(value_candidates) == 1 else None
            balance = balance_candidates[0] if len(balance_candidates) == 1 else None
            # Semantic sign is profile evidence only; it never supplies a missing magnitude.
            sign = 1 if kind.startswith("CRED") else -1
            if value is not None:
                value = abs(value) if sign > 0 else -abs(value)
            desc_words = [w.text for w in ln.words if page.width*.25 <= w.x0 < page.width*.70]
            description = compact_space(" ".join(desc_words)) or kind
            alerts = ["OCR: PDF de baixa resolução"]
            if current_date is None:
                alerts.append("data não demonstrável pelo OCR")
            if value is None:
                alerts.append("valor monetário ambíguo no OCR")
            tx = Transaction(
                date=current_date, description=description, value=value, balance=balance,
                bank=meta.institution or "Caixa", page=page.page, strategy="profile:caixa-ocr",
                type_hint="credit" if sign > 0 else "debit", raw_text=txt, reconstructed_text=description,
                alerts=alerts,
                evidence={"explicit_sign": value is not None, "sign_source": "D/C/semantic-profile",
                          "layout_source": "ocr-relative-columns", "layout_confidence": 0.58,
                          "visual_structure": False, "source_page": source_map.get(page.page), "ocr": True},
            )
            out.transactions.append(tx)
            movement_rows.append((ln, tx, value_candidates))
            page_count += 1
        out.diagnostics.append({"page": page.page, "profile_strategy": "caixa-ocr", "records": page_count})
    out.quality = 0.96 if len(out.transactions) >= 3 else 0.0
    return out



def _bb_header_columns(page: PageStructure, lines: list[VisualLine]) -> tuple[dict[str, tuple[float, float]], float] | None:
    """Discover Banco do Brasil's five visible columns from the repeated header row.

    This legacy BB layout is visually tabular but pdfplumber usually detects only the
    decorative header rectangles, not the movement rows.  The header words themselves are
    stable structural evidence, so use their x positions and derive boundaries at midpoints.
    """
    for ln in lines:
        words = sorted(ln.words, key=lambda w: w.x0)
        found: dict[str, WordBox] = {}
        for w in words:
            key = w.text.lower().strip().rstrip(":")
            if key == "dia":
                found["date"] = w
            elif key == "lote":
                found["lot"] = w
            elif key.startswith("documento"):
                found["document"] = w
            elif key.startswith("hist"):
                found["description"] = w
            elif key == "valor":
                found["value"] = w
        if all(k in found for k in ("date", "lot", "document", "description", "value")):
            ordered = [found[k] for k in ("date", "lot", "document", "description", "value")]
            centers = [w.cx for w in ordered]
            cuts = [(a + b) / 2 for a, b in zip(centers, centers[1:])]
            # Long counterparty names can visually extend well past the centre between
            # Histórico and Valor.  Discover the actual right-aligned amount x-cluster
            # instead of cutting a description word in half.
            money_xs = [w.x0 for w in page.words if w.y0 >= ln.y1
                        and w.x0 > page.width * 0.72
                        and re.fullmatch(r"[+\-]?\d[\d.]*,\d{2}", w.text)]
            value_start = (median(money_xs) - 3.0) if money_xs else (found["value"].x0 - 22.0)
            value_start = max(cuts[2] + 20.0, min(value_start, found["value"].x0))
            return ({
                "date": (0.0, cuts[0]),
                "lot": (cuts[0], cuts[1]),
                "document": (cuts[1], cuts[2]),
                "description": (cuts[2], value_start),
                "value": (value_start, page.width + 1.0),
            }, ln.y1)
    return None


def _bb_column_text(words: list[WordBox], bounds: tuple[float, float]) -> str:
    selected = [w for w in words if bounds[0] <= w.cx < bounds[1]]
    selected.sort(key=lambda w: (w.cy, w.x0))
    return compact_space(" ".join(w.text for w in selected))



def _bb_is_web_layout(pages: list[PageStructure]) -> bool:
    """Detect BB Internet Banking's ``Dt. balancete ... Valor R$ Saldo`` layout."""
    for page in pages:
        for table in page.explicit_tables:
            if not table:
                continue
            head = " ".join(compact_space(str(c or "")) for c in table[0]).upper()
            if "DT. BALANCETE" in head and "HIST" in head and "VALOR R$" in head and "SALDO" in head:
                return True
        up = page.plain_text.upper()
        if "DT. BALANCETE" in up and "AG. ORIGEM" in up and "VALOR R$" in up and "SALDO" in up:
            return True
    return False


def _bb_web_clean_history(raw: str) -> tuple[str, str | None]:
    """Split BB's three-digit history code from the human-readable description."""
    text = compact_space(raw)
    m = re.match(r"^(\d{3})\s+(.+)$", text)
    if m:
        return compact_space(m.group(2)), m.group(1)
    return text, None


def _bb_web_parse_money(raw: str, style: NumberStyle) -> tuple[Decimal | None, bool, str | None]:
    text = compact_space(raw)
    if not text:
        return None, False, None
    if text.endswith("*"):
        magnitude = text[:-1].strip()
        try:
            value, _, _ = parse_money(magnitude, style)
            return abs(value), False, "*"
        except ValueError:
            return None, False, "*"
    try:
        return parse_money(text, style)
    except ValueError:
        return None, False, None



def _bb_web_header_geometry(page: PageStructure) -> tuple[dict[str, tuple[float, float]], float] | None:
    """Derive current BB web columns from the visual header, without fixed x coordinates."""
    for ln in visual_lines(page):
        words = sorted(ln.words, key=lambda w: w.x0)
        up = " ".join(w.text.upper() for w in words)
        if not all(token in up for token in ("BALANCETE", "MOVIMENTO", "ORIGEM", "LOTE", "HIST", "DOCUMENTO", "VALOR", "SALDO")):
            continue
        dts = [w for w in words if w.text.upper().rstrip(".") == "DT"]
        ags = [w for w in words if w.text.upper().rstrip(".") == "AG"]
        lot = next((w for w in words if w.text.upper() == "LOTE"), None)
        hist = next((w for w in words if w.text.upper().startswith("HIST")), None)
        doc = next((w for w in words if w.text.upper().startswith("DOCUMENTO")), None)
        val = next((w for w in words if w.text.upper() == "VALOR"), None)
        saldo = next((w for w in words if w.text.upper() == "SALDO"), None)
        if len(dts) < 2 or not ags or not all((lot, hist, doc, val, saldo)):
            continue

        date_cut = (dts[0].cx + dts[1].cx) / 2
        movement_cut = (dts[1].cx + ags[0].cx) / 2
        agency_cut = (ags[0].cx + lot.cx) / 2
        # The PDF may fuse Lote+history-code into one word (e.g. 13105109),
        # so keep that fused code in the lot_code region and begin description
        # immediately before the visible Histórico label.
        description_start = hist.x0 - 2.0
        document_start = doc.x0 - 6.0
        value_start = val.x0 - 4.0
        balance_start = saldo.x0 - 5.0
        return ({
            "date": (0.0, date_cut),
            "movement_date": (date_cut, movement_cut),
            "agency": (movement_cut, agency_cut),
            "lot_code": (agency_cut, description_start),
            "description": (description_start, document_start),
            "document": (document_start, value_start),
            "value": (value_start, balance_start),
            "balance": (balance_start, page.width + 1.0),
        }, ln.y1)
    return None


def _bb_web_geometry_rows(page: PageStructure, bounds: dict[str, tuple[float, float]],
                          body_top: float) -> list[list[str]]:
    """Coordinate fallback for current BB web layout when table detection is unavailable."""
    anchors = [
        w for w in page.words
        if bounds["date"][0] <= w.cx < bounds["date"][1]
        and DATE_FULL_RE.fullmatch(w.text)
        and w.y0 >= body_top - 2
    ]
    anchors.sort(key=lambda w: w.cy)
    out: list[list[str]] = []
    for i, anchor in enumerate(anchors):
        low = max(body_top, anchor.cy - max(5.0, (anchor.y1 - anchor.y0) * 0.7))
        high = (anchors[i + 1].cy - 1.0) if i + 1 < len(anchors) else min(page.height + 1.0, anchor.cy + 18.0)
        band = [w for w in page.words if low <= w.cy < high]

        lot_code = _bb_column_text(band, bounds["lot_code"])
        lot = lot_code
        history_code = ""
        fused = re.fullmatch(r"(\d{5})(\d{3})", lot_code.replace(" ", ""))
        if fused:
            lot, history_code = fused.groups()
        else:
            pieces = lot_code.split()
            if len(pieces) >= 2 and re.fullmatch(r"\d{3}", pieces[-1]):
                history_code = pieces[-1]
                lot = " ".join(pieces[:-1])

        description = _bb_column_text(band, bounds["description"])
        if history_code:
            description = compact_space(f"{history_code} {description}")

        out.append([
            anchor.text,
            _bb_column_text(band, bounds["movement_date"]),
            _bb_column_text(band, bounds["agency"]),
            lot,
            description,
            _bb_column_text(band, bounds["document"]),
            _bb_column_text(band, bounds["value"]),
            _bb_column_text(band, bounds["balance"]),
        ])
    return out


def _bb_web_table_rows(page: PageStructure) -> list[list[str]]:
    """Return rows from the BB movement table, preferring the explicit table grid.

    Some selected-page PDFs start on a continuation page, so later physical pages can
    contain the same eight-column table without repeating the header row.
    """
    candidates: list[list[list[str]]] = []
    for table in page.explicit_tables:
        normalized = [[compact_space(str(c or "")) for c in row] for row in table]
        if not normalized:
            continue
        max_cols = max((len(r) for r in normalized), default=0)
        if max_cols < 7:
            continue
        joined = " ".join(" ".join(r) for r in normalized[:3]).upper()
        dated_rows = sum(1 for r in normalized if r and DATE_FULL_RE.fullmatch(r[0] or ""))
        if ("DT. BALANCETE" in joined or dated_rows >= 2):
            candidates.append(normalized)
    if not candidates:
        return []
    table = max(candidates, key=lambda t: sum(1 for r in t if r and DATE_FULL_RE.fullmatch(r[0] or "")))
    if table and "DT. BALANCETE" in " ".join(table[0]).upper():
        table = table[1:]
    return table


def _parse_banco_do_brasil_web(pages: list[PageStructure], style: NumberStyle,
                               meta: StatementMetadata) -> ProfileStrategyResult:
    """Parse BB Internet Banking's eight-column current-account statement.

    Layout:
    ``Dt. balancete | Dt. movimento | Ag. origem | Lote | Histórico |
    Documento | Valor R$ | Saldo``.

    The PDF's explicit table grid is high-quality evidence. Continuation rows have no
    date/value and are appended to the previous movement description. D/C indicators
    determine the movement and balance signs. Rows marked ``*`` are blocked deposits and
    are kept as discarded informational candidates so they are never double-counted.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    previous_date: date | None = None
    pending_tx: Transaction | None = None
    pending_checkpoint: BalanceCheckpoint | None = None
    inherited_geometry: tuple[dict[str, tuple[float, float]], float] | None = None

    for page in pages:
        lines = visual_lines(page)
        page_geometry = _bb_web_header_geometry(page)
        if page_geometry:
            inherited_geometry = page_geometry

        rows = _bb_web_table_rows(page)
        row_source = "explicit-table-grid"
        if not rows and inherited_geometry is not None:
            bounds, header_bottom = inherited_geometry
            body_top = header_bottom if page_geometry else 0.0
            rows = _bb_web_geometry_rows(page, bounds, body_top)
            row_source = "header-derived-coordinates"

        if not rows:
            out.diagnostics.append({
                "page": page.page, "profile_strategy": "bb-web-table", "records": 0,
                "warning": "tabela/colunas Dt. balancete/Valor R$/Saldo não localizadas",
            })
            pending_tx = None
            pending_checkpoint = None
            continue

        page_count = 0
        checkpoint_count = 0
        blocked_count = 0
        continuation_count = 0

        for row_no, raw_row in enumerate(rows, 1):
            row = list(raw_row) + [""] * max(0, 8 - len(raw_row))
            balancete, movimento, agency_origin, lot, history_raw, document, value_raw, balance_raw = row[:8]
            history, history_code = _bb_web_clean_history(history_raw)
            raw_text = " | ".join(compact_space(x) for x in row[:8] if compact_space(x))

            # Continuation rows carry only Histórico; attach them to the most recent
            # transaction/checkpoint on the same physical page/table.
            if not compact_space(balancete):
                continuation = history
                if continuation:
                    if pending_tx is not None:
                        pending_tx.description = compact_space(f"{pending_tx.description} {continuation}")
                        pending_tx.reconstructed_text = pending_tx.description
                        pending_tx.raw_text = compact_space(f"{pending_tx.raw_text} | {continuation}")
                        pending_tx.evidence.setdefault("continuation_rows", []).append({
                            "page": page.page, "row": row_no, "text": continuation,
                        })
                        continuation_count += 1
                    elif pending_checkpoint is not None:
                        pending_checkpoint.raw_text = compact_space(f"{pending_checkpoint.raw_text} | {continuation}")
                continue

            record_date = parse_date_token(balancete, meta.period_start, meta.period_end, previous_date)
            if record_date:
                previous_date = record_date

            value, explicit_value, value_indicator = _bb_web_parse_money(value_raw, style)
            balance, explicit_balance, balance_indicator = _bb_web_parse_money(balance_raw, style)

            history_norm = history.lower()
            history_letters = re.sub(r"[^a-z]", "", history_norm)

            # Opening/final balances are validation evidence, not movements.
            if "saldo anterior" in history_norm:
                cp_balance = balance if balance is not None else value
                if cp_balance is not None:
                    cp = BalanceCheckpoint(page.page, record_date, cp_balance, "Saldo Anterior",
                                           float(row_no), raw_text)
                    out.checkpoints.append(cp)
                    pending_checkpoint = cp
                    checkpoint_count += 1
                else:
                    out.discarded.append(DiscardedCandidate(
                        page.page, raw_text, "Banco do Brasil web: saldo anterior sem valor legível",
                        float(row_no),
                    ))
                    pending_checkpoint = None
                pending_tx = None
                continue

            if history_letters == "saldo" or "saldo do dia" in history_norm:
                cp_balance = balance if balance is not None else value
                if cp_balance is not None:
                    cp = BalanceCheckpoint(page.page, record_date or previous_date, cp_balance,
                                           history or "Saldo", float(row_no), raw_text)
                    out.checkpoints.append(cp)
                    pending_checkpoint = cp
                    checkpoint_count += 1
                else:
                    out.discarded.append(DiscardedCandidate(
                        page.page, raw_text, "Banco do Brasil web: checkpoint de saldo sem valor legível",
                        float(row_no),
                    ))
                    pending_checkpoint = None
                pending_tx = None
                continue

            # ``*`` denotes a blocked deposit and does not alter the account balance yet.
            if value_indicator == "*" or "bloquead" in history_norm:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text,
                    "Banco do Brasil web: depósito bloqueado/informativo sem efeito no saldo contábil",
                    float(row_no),
                    evidence={
                        "date": record_date.isoformat() if record_date else None,
                        "magnitude": str(value) if value is not None else None,
                        "marker": "*",
                    },
                ))
                blocked_count += 1
                pending_tx = None
                pending_checkpoint = None
                continue

            if record_date is None:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil web: movimentação sem data segura", float(row_no)
                ))
                pending_tx = None
                pending_checkpoint = None
                continue
            if not history:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil web: movimentação sem histórico", float(row_no)
                ))
                pending_tx = None
                pending_checkpoint = None
                continue
            if value is None or not explicit_value or value_indicator not in {"D", "C"}:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil web: valor sem indicador D/C seguro", float(row_no)
                ))
                pending_tx = None
                pending_checkpoint = None
                continue

            tx = Transaction(
                date=record_date,
                description=history,
                value=value,
                document=document or None,
                debit=abs(value) if value < 0 else None,
                credit=value if value > 0 else None,
                balance=balance,
                bank=meta.institution or "Banco do Brasil",
                page=page.page,
                strategy="profile:bb-web-table",
                type_hint="debit" if value < 0 else "credit",
                raw_text=raw_text,
                reconstructed_text=history,
                evidence={
                    "explicit_sign": True,
                    "sign_source": "D/C-indicator",
                    "layout_source": row_source,
                    "layout_confidence": 0.998 if row_source == "explicit-table-grid" else 0.94,
                    "visual_structure": True,
                    "source_page": source_map.get(page.page),
                    "movement_date_text": movimento or None,
                    "agency_origin": agency_origin or None,
                    "lot": lot or None,
                    "history_code": history_code,
                    "balance_indicator": balance_indicator,
                },
            )
            out.transactions.append(tx)
            pending_tx = tx
            pending_checkpoint = None
            page_count += 1

        out.diagnostics.append({
            "page": page.page,
            "profile_strategy": "bb-web-table",
            "records": page_count,
            "checkpoints": checkpoint_count,
            "blocked_informational": blocked_count,
            "continuation_rows": continuation_count,
            "table_rows": len(rows),
            "row_source": row_source,
        })

    out.quality = 0.998 if len(out.transactions) >= 3 and len(out.checkpoints) >= 1 else 0.0
    return out


def _parse_banco_do_brasil(pages: list[PageStructure], style: NumberStyle,
                           meta: StatementMetadata) -> ProfileStrategyResult:
    if _bb_is_web_layout(pages):
        return _parse_banco_do_brasil_web(pages, style, meta)
    """Parse Banco do Brasil's legacy ``Dia | Lote | Documento | Histórico | Valor`` layout.

    Records are reconstructed geometrically around the left-hand date anchors.  This is
    important because BB vertically offsets cells inside the same logical row: e.g. the Pix
    title may be printed slightly above the date while its counterparty line/value is printed
    slightly below it.  ``00/00/0000`` rows are daily balance checkpoints, not dates.
    A trailing ``*`` denotes a blocked/pending deposit and is deliberately not exported as a
    booked movement because it does not affect the statement balance until the later release.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    previous_date: date | None = None
    previous_page: PageStructure | None = None
    pending_page_end_tx: Transaction | None = None

    for page in pages:
        lines = visual_lines(page)
        header = _bb_header_columns(page, lines)
        if not header:
            out.diagnostics.append({"page": page.page, "profile_strategy": "bb-date-bands", "records": 0,
                                    "warning": "cabeçalho Dia/Lote/Documento/Histórico/Valor não localizado"})
            continue
        bounds, header_bottom = header

        anchors = [w for w in page.words
                   if bounds["date"][0] <= w.cx < bounds["date"][1]
                   and (DATE_FULL_RE.fullmatch(w.text) or w.text == "00/00/0000")
                   and w.y0 >= header_bottom - 2]
        anchors.sort(key=lambda w: w.cy)

        # A BB logical row may be split exactly at a page boundary.  The first line on the
        # next page can therefore be a continuation of the previous Histórico (with no date,
        # lot, document or amount of its own).  Preserve it instead of losing the tail of the
        # counterparty/name.  Restrict ownership to a transaction whose date anchor was very
        # close to the previous page bottom and to text located exclusively in the Histórico
        # column before the first date anchor of this page.
        if (pending_page_end_tx is not None and previous_page is not None
                and _pages_are_contiguous(previous_page, page, source_map) and anchors):
            first_anchor_y = anchors[0].cy
            continuation_words = [w for w in page.words
                                  if header_bottom < w.cy < first_anchor_y - 1
                                  and bounds["description"][0] <= w.cx < bounds["description"][1]]
            continuation_words.sort(key=lambda w: (w.cy, w.x0))
            continuation = compact_space(" ".join(w.text for w in continuation_words))
            if continuation:
                pending_page_end_tx.description = compact_space(
                    f"{pending_page_end_tx.description} {continuation}"
                )
                pending_page_end_tx.reconstructed_text = pending_page_end_tx.description
                pending_page_end_tx.raw_text = compact_space(
                    f"{pending_page_end_tx.raw_text} {continuation}"
                )
                pending_page_end_tx.evidence["cross_page_continuation"] = {
                    "page": page.page,
                    "text": continuation,
                }

        pending_page_end_tx = None
        page_count = 0
        checkpoint_count = 0
        blocked_count = 0

        # BB draws full-width horizontal separators for each logical row.  They are more
        # reliable than text baselines because title/date/value cells are vertically offset.
        separators = sorted({round(e.y0, 2) for e in page.elements
                             if e.kind == "line" and e.x1 - e.x0 >= page.width * 0.70})

        for i, anchor in enumerate(anchors):
            below = [y for y in separators if y <= anchor.cy]
            above = [y for y in separators if y > anchor.cy]
            low = max(below) if below else (header_bottom - 1 if i == 0 else (anchors[i-1].cy + anchor.cy) / 2)
            high = min(above) if above else (page.height + 1.0 if i + 1 == len(anchors) else (anchor.cy + anchors[i+1].cy) / 2)
            record_words = [w for w in page.words if low <= w.cy < high]

            date_text = anchor.text
            lot = _bb_column_text(record_words, bounds["lot"])
            document = _bb_column_text(record_words, bounds["document"])
            description = _bb_column_text(record_words, bounds["description"])
            value_text = _bb_column_text(record_words, bounds["value"])
            raw_text = compact_space(" ".join(w.text for w in sorted(record_words, key=lambda z: (z.cy, z.x0))))

            record_date = None
            if date_text != "00/00/0000":
                record_date = parse_date_token(date_text, meta.period_start, meta.period_end, previous_date)
                if record_date:
                    previous_date = record_date

            desc_norm = compact_space(description).lower()
            desc_letters = re.sub(r"[^a-z]", "", desc_norm)

            # Amount cell is one visual cell but two PDF words (e.g. "650,00" and "(+)").
            value = None
            explicit = False
            if value_text:
                try:
                    value, explicit, _ = parse_money(value_text, style)
                except ValueError:
                    # The informational blocked-deposit marker is ``*`` rather than a sign.
                    if value_text.rstrip().endswith("*"):
                        try:
                            value, _, _ = parse_money(value_text.rstrip()[:-1].strip(), style)
                        except ValueError:
                            value = None

            checkpoint_date = record_date or previous_date
            if "saldo anterior" in desc_norm:
                if value is not None:
                    out.checkpoints.append(BalanceCheckpoint(
                        page.page, record_date, value, "Saldo Anterior", anchor.y0, raw_text
                    ))
                    checkpoint_count += 1
                else:
                    out.discarded.append(DiscardedCandidate(
                        page.page, raw_text, "Banco do Brasil: saldo anterior sem valor legível", anchor.y0
                    ))
                continue

            # BB uses both "Saldo do dia" and a spaced final "S A L D O".
            if "saldo do dia" in desc_norm or desc_letters == "saldo":
                if value is not None:
                    out.checkpoints.append(BalanceCheckpoint(
                        page.page, checkpoint_date, value, compact_space(description), anchor.y0, raw_text
                    ))
                    checkpoint_count += 1
                else:
                    out.discarded.append(DiscardedCandidate(
                        page.page, raw_text, "Banco do Brasil: checkpoint de saldo sem valor legível", anchor.y0
                    ))
                continue

            # Asterisk rows are explicitly described by BB as blocked/pending balances.  They
            # do not participate in the running account balance and later appear again as the
            # actual booked deposit.  Exporting them would double-count cash inflow.
            if value_text.rstrip().endswith("*") or "bloquead" in desc_norm:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text,
                    "Banco do Brasil: depósito bloqueado/informativo sem efeito no saldo contábil",
                    anchor.y0,
                    evidence={"date": record_date.isoformat() if record_date else None,
                              "magnitude": str(value) if value is not None else None,
                              "marker": "*"},
                ))
                blocked_count += 1
                continue

            if record_date is None:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil: movimentação sem data segura", anchor.y0
                ))
                continue
            if not description:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil: movimentação sem histórico", anchor.y0
                ))
                continue
            if value is None or not explicit:
                out.discarded.append(DiscardedCandidate(
                    page.page, raw_text, "Banco do Brasil: valor sem marcador (+)/(-) seguro", anchor.y0
                ))
                continue

            debit = abs(value) if value < 0 else None
            credit = value if value > 0 else None
            tx = Transaction(
                date=record_date,
                description=description,
                value=value,
                document=document or None,
                debit=debit,
                credit=credit,
                bank=meta.institution or "Banco do Brasil",
                page=page.page,
                strategy="profile:bb-date-bands",
                type_hint="debit" if value < 0 else "credit",
                raw_text=raw_text,
                reconstructed_text=description,
                evidence={
                    "explicit_sign": True,
                    "sign_source": "trailing-(+/-)",
                    "layout_source": "header-derived-date-bands",
                    "layout_confidence": 0.995,
                    "visual_structure": True,
                    "lot": lot or None,
                    "source_page": source_map.get(page.page),
                },
            )
            out.transactions.append(tx)
            # Only keep a pending cross-page owner when the movement starts very near the
            # physical bottom.  This sharply limits false joins on ordinary page changes.
            if i == len(anchors) - 1 and anchor.cy >= page.height * 0.90:
                pending_page_end_tx = tx
            page_count += 1

        previous_page = page
        out.diagnostics.append({
            "page": page.page,
            "profile_strategy": "bb-date-bands",
            "records": page_count,
            "checkpoints": checkpoint_count,
            "blocked_informational": blocked_count,
            "columns": {k: [round(v[0], 1), round(v[1], 1)] for k, v in bounds.items()},
        })

    # A BB statement with several explicit-sign rows plus balance checkpoints is very strong
    # structural evidence; validation still has the final say on financial consistency.
    out.quality = 0.995 if len(out.transactions) >= 3 and len(out.checkpoints) >= 2 else 0.0
    return out



def _words_text_in_x(words: list[WordBox], lo: float, hi: float,
                     *, anchor_y: float | None = None, drop_wrapped_singletons: bool = False) -> str:
    selected: list[WordBox] = []
    for w in words:
        if not (lo <= w.cx < hi):
            continue
        if (drop_wrapped_singletons and anchor_y is not None and w.cy > anchor_y + 3
                and len(w.text.strip()) == 1 and w.text.strip().isalpha()):
            # Some Unicred PDFs render a clipped one-character fragment on a second line
            # (e.g. an isolated "T" after an already complete LT).  Keeping those fragments
            # creates false text without adding reliable information.
            continue
        selected.append(w)
    return compact_space(" ".join(w.text for w in sorted(selected, key=lambda z: (z.cy, z.x0))))


def _money_from_cell(words: list[WordBox], lo: float, hi: float, style: NumberStyle) -> Decimal | None:
    candidates: list[tuple[float, Decimal]] = []
    for w in words:
        if not (lo <= w.cx < hi):
            continue
        if not re.search(r"\d[\d.,]*[.,]\d{1,2}$", w.text.strip()):
            continue
        try:
            v, _, _ = parse_money(w.text, style)
        except ValueError:
            continue
        candidates.append((w.x0, abs(v)))
    return candidates[-1][1] if candidates else None


def _unicred_header_geometry(page: PageStructure, lines: list[VisualLine]) -> tuple[dict[str, tuple[float, float]], float] | None:
    header = next((ln for ln in lines if "Nr.Docum" in ln.text and "Histórico" in ln.text
                   and "Débito" in ln.text and "Crédito" in ln.text and "Saldo" in ln.text), None)
    if not header:
        return None
    row_words = [w for w in page.words if abs(w.cy - (header.y0 + header.y1) / 2) <= 4]
    labels: dict[str, WordBox] = {}
    for key, pattern in {
        "document": r"(?i)^Nr\.Docum\.?,?$",
        "description": r"(?i)^Hist[oó]rico$",
        "debit": r"(?i)^D[eé]bito$",
        "credit": r"(?i)^Cr[eé]dito$",
        "balance": r"(?i)^Saldo$",
    }.items():
        hit = next((w for w in row_words if re.match(pattern, w.text.strip())), None)
        if hit:
            labels[key] = hit
    if len(labels) < 5:
        return None
    # Column boundaries are learned from the header centers.  The document/history boundary
    # is placed in the whitespace gap; money boundaries are center midpoints between labels.
    doc_hist = (labels["document"].x1 + labels["description"].x0) / 2
    # Histórico is a wide text column extending almost to the Débito column.  Using the
    # midpoint of the two header labels would cut long counterparties near x=290 even
    # though the actual debit cells begin around x=390.
    hist_debit = labels["debit"].x0 - 7.0
    debit_credit = (labels["debit"].cx + labels["credit"].cx) / 2
    credit_balance = (labels["credit"].cx + labels["balance"].cx) / 2
    bounds = {
        "document": (65.0, doc_hist),
        "description": (doc_hist, hist_debit),
        "debit": (hist_debit, debit_credit),
        "credit": (debit_credit, credit_balance),
        "balance": (credit_balance, page.width + 1),
    }
    return bounds, header.y1


def _unicred_checkpoint_from_band(page: PageStructure, words: list[WordBox], bounds: dict[str, tuple[float, float]],
                                  style: NumberStyle, label: str, y: float) -> BalanceCheckpoint | None:
    bal = _money_from_cell(words, *bounds["balance"], style)
    if bal is None:
        return None
    raw = compact_space(" ".join(w.text for w in sorted(words, key=lambda z: (z.cy, z.x0))))
    return BalanceCheckpoint(page.page, None, bal, label, y, raw)


def _parse_unicred(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    """Parse Unicred's legacy fixed-column statement using header-derived geometry.

    The statement often prints a balance only every few movements and uses "A/De Transporte"
    at page boundaries.  We therefore validate each visible balance against the cumulative
    movements since the previous visible balance, rather than assuming one balance per row.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)

    for page in pages:
        lines = visual_lines(page)
        geom = _unicred_header_geometry(page, lines)
        if not geom:
            out.diagnostics.append({"page": page.page, "profile_strategy": "unicred-columns", "records": 0,
                                    "warning": "cabeçalho de colunas não localizado"})
            continue
        bounds, header_bottom = geom

        footer_candidates = [ln.y0 for ln in lines if ln.y0 > header_bottom and (
            ln.text.lower().startswith("a transportar") or
            "posição em" in ln.text.lower() or
            "extrato para simples conferência" in ln.text.lower()
        )]
        body_end = min(footer_candidates) - 2 if footer_candidates else page.height * 0.94
        anchors = [w for w in page.words if DATE_FULL_RE.fullmatch(w.text.strip())
                   and w.x0 < 75 and header_bottom < w.cy < body_end]
        anchors.sort(key=lambda w: w.cy)
        if not anchors:
            continue

        # Opening/carried balance before the first dated movement.
        first_y = anchors[0].y0
        pre_words = [w for w in page.words if header_bottom <= w.cy < first_y - 1]
        pre_text = compact_space(" ".join(w.text for w in sorted(pre_words, key=lambda z: (z.cy, z.x0))))
        segment_balance: Decimal | None = None
        if "Saldo Anterior".lower() in pre_text.lower():
            cp = _unicred_checkpoint_from_band(page, pre_words, bounds, style, "Saldo Anterior", header_bottom)
            if cp:
                out.checkpoints.append(cp); segment_balance = cp.balance
        elif "De Transporte".lower() in pre_text.lower():
            cp = _unicred_checkpoint_from_band(page, pre_words, bounds, style, "De Transporte", header_bottom)
            if cp:
                out.checkpoints.append(cp); segment_balance = cp.balance

        page_count = 0
        segment_sum = Decimal("0")
        segment_checks = segment_closed = segment_failed = 0
        previous_date: date | None = None
        page_transactions: list[Transaction] = []

        for i, anchor in enumerate(anchors):
            low = anchor.y0 - 3.0
            high = (anchors[i + 1].y0 - 3.0) if i + 1 < len(anchors) else body_end
            record_words = [w for w in page.words if low <= w.cy < high]
            raw_text = compact_space(" ".join(w.text for w in sorted(record_words, key=lambda z: (z.cy, z.x0))))
            d = parse_date_token(anchor.text, meta.period_start, meta.period_end, previous_date)
            if d:
                previous_date = d

            doc_text = _words_text_in_x(record_words, *bounds["document"], anchor_y=anchor.cy,
                                        drop_wrapped_singletons=True)
            hist = _words_text_in_x(record_words, *bounds["description"], anchor_y=anchor.cy,
                                    drop_wrapped_singletons=True)
            debit = _money_from_cell(record_words, *bounds["debit"], style)
            credit = _money_from_cell(record_words, *bounds["credit"], style)
            balance = _money_from_cell(record_words, *bounds["balance"], style)

            if debit is not None and credit is not None:
                out.discarded.append(DiscardedCandidate(page.page, raw_text,
                    "Unicred: débito e crédito simultâneos no mesmo registro", anchor.y0))
                continue
            if debit is None and credit is None:
                out.discarded.append(DiscardedCandidate(page.page, raw_text,
                    "Unicred: registro datado sem valor nas colunas débito/crédito", anchor.y0))
                continue
            if not hist:
                out.discarded.append(DiscardedCandidate(page.page, raw_text,
                    "Unicred: registro monetário sem histórico", anchor.y0))
                continue

            value = credit if credit is not None else -debit
            # Textual codes such as CRED PIX/DEB PIX live in Nr.Docum. but carry semantic
            # information that would otherwise disappear from the simple 3-column export.
            if doc_text and re.search(r"[A-Za-zÁÉÍÓÚÃÕÇáéíóúãõç]", doc_text):
                description = compact_space(f"{doc_text} {hist}")
                document = None
            else:
                description = hist
                document = doc_text or None

            tx = Transaction(
                date=d, description=description, value=value, document=document,
                debit=debit, credit=credit, balance=balance,
                bank=meta.institution or "Unicred", page=page.page,
                strategy="profile:unicred-columns", type_hint="credit" if credit is not None else "debit",
                raw_text=raw_text, reconstructed_text=description,
                evidence={
                    "explicit_sign": True,
                    "sign_source": "credit/debit-column",
                    "layout_source": "header-derived-columns",
                    "layout_confidence": 0.995,
                    "visual_structure": True,
                    "source_page": source_map.get(page.page),
                },
            )
            out.transactions.append(tx); page_transactions.append(tx); page_count += 1
            segment_sum += value

            if balance is not None and segment_balance is not None:
                segment_checks += 1
                expected = segment_balance + segment_sum
                if abs(expected - balance) <= Decimal("0.01"):
                    segment_closed += 1
                    tx.evidence["balance_closes"] = True
                else:
                    segment_failed += 1
                    tx.evidence["balance_closes"] = False
                    tx.alerts.append(f"saldo Unicred não fecha: esperado {expected}, PDF {balance}")
                segment_balance = balance
                segment_sum = Decimal("0")
            elif balance is not None:
                segment_balance = balance
                segment_sum = Decimal("0")

        # "A Transportar" is a page-end balance checkpoint, not a movement.
        transport_line = next((ln for ln in lines if ln.y0 > header_bottom and ln.text.lower().startswith("a transportar")), None)
        if transport_line:
            transport_words = [w for w in page.words if abs(w.cy - (transport_line.y0 + transport_line.y1)/2) <= 5]
            cp = _unicred_checkpoint_from_band(page, transport_words, bounds, style, "A Transportar", transport_line.y0)
            if cp:
                out.checkpoints.append(cp)
                if segment_balance is not None:
                    segment_checks += 1
                    expected = segment_balance + segment_sum
                    if abs(expected - cp.balance) <= Decimal("0.01"):
                        segment_closed += 1
                        if page_transactions:
                            page_transactions[-1].evidence["page_transport_closes"] = True
                    else:
                        segment_failed += 1
                        if page_transactions:
                            page_transactions[-1].alerts.append(
                                f"saldo A Transportar não fecha: esperado {expected}, PDF {cp.balance}"
                            )
                segment_balance = cp.balance
                segment_sum = Decimal("0")

        out.diagnostics.append({
            "page": page.page, "profile_strategy": "unicred-columns", "records": page_count,
            "source_page": source_map.get(page.page),
            "columns": {k: [round(v[0], 1), round(v[1], 1)] for k, v in bounds.items()},
            "segment_balance_checks": segment_checks,
            "segment_balance_closed": segment_closed,
            "segment_balance_failed": segment_failed,
        })

    # A profile-level failure is surfaced in the transactions; it must not force a generic
    # fallback that could silently reinterpret the same columns differently.
    out.quality = 0.995 if len(out.transactions) >= 3 else 0.0
    return out


def _cora_amount_from_line(line: VisualLine, style: NumberStyle, page_width: float) -> tuple[Decimal, str] | None:
    numeric = [w for w in line.words if w.x0 > page_width * 0.78
               and re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}", w.text.strip())]
    if not numeric:
        return None
    amount_word = max(numeric, key=lambda w: w.x0)
    signs = [w for w in line.words if w.text.strip() in {"+", "-"} and w.x0 < amount_word.x0
             and w.x0 > page_width * 0.72]
    sign = max(signs, key=lambda w: w.x0).text.strip() if signs else ""
    raw = compact_space(f"{sign} R$ {amount_word.text}")
    try:
        value, explicit, _ = parse_money(raw, style)
    except ValueError:
        return None
    # Transaction rows must have a visible +/-. Checkpoint rows intentionally do not.
    return value, raw


def _cora_summary_amount(lines: list[VisualLine], label: str, style: NumberStyle, page_width: float) -> Decimal | None:
    ln = next((q for q in lines if label.lower() in q.text.lower()), None)
    if not ln:
        return None
    numeric = [w for w in ln.words if w.x0 > page_width * .65 and re.search(r"\d", w.text)]
    if not numeric:
        return None
    token = numeric[-1].text
    sign = "-" if "saídas" in label.lower() or "saidas" in label.lower() else "+"
    if "saldo" in label.lower():
        sign = "+"
    try:
        return parse_money(f"{sign} R$ {token}", style)[0]
    except ValueError:
        return None


def _parse_cora(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    current_date: date | None = None
    previous_page: PageStructure | None = None

    opening_balance: Decimal | None = None
    summary_entries: Decimal | None = None
    summary_exits: Decimal | None = None
    summary_final: Decimal | None = None

    # Active displayed day for descending statements.  A new (older) checkpoint validates
    # the movements accumulated under the previous (newer) date section.
    active_checkpoint: BalanceCheckpoint | None = None
    active_transactions: list[Transaction] = []
    active_sum = Decimal("0")
    day_checks = day_closed = day_failed = 0

    def close_active_day(older_balance: Decimal | None) -> None:
        nonlocal active_checkpoint, active_transactions, active_sum, day_checks, day_closed, day_failed
        if active_checkpoint is None or older_balance is None:
            return
        day_checks += 1
        expected = older_balance + active_sum
        if abs(expected - active_checkpoint.balance) <= Decimal("0.01"):
            day_closed += 1
            for tx in active_transactions:
                tx.evidence["day_balance_closes"] = True
        else:
            day_failed += 1
            for tx in active_transactions:
                tx.evidence["day_balance_closes"] = False
                tx.alerts.append(
                    f"saldo diário Cora não fecha: esperado {expected}, PDF {active_checkpoint.balance}"
                )

    for page in pages:
        contiguous = _pages_are_contiguous(previous_page, page, source_map) if previous_page else True
        if previous_page is not None and not contiguous:
            current_date = None
            active_checkpoint = None
            active_transactions = []
            active_sum = Decimal("0")

        lines = visual_lines(page)
        if not lines:
            previous_page = page
            continue

        if page.page == pages[0].page:
            opening_balance = _cora_summary_amount(lines, "Saldo inicial disponível", style, page.width)
            summary_entries = _cora_summary_amount(lines, "Total de entradas", style, page.width)
            summary_exits = _cora_summary_amount(lines, "Total de saídas", style, page.width)
            summary_final = _cora_summary_amount(lines, "Saldo final disponível", style, page.width)

        trans_heading = next((ln for ln in lines if ln.text.strip().lower() == "transações"), None)
        body_start = trans_heading.y1 + 8 if trans_heading else page.height * 0.13
        footer = next((ln for ln in lines if ln.y0 > body_start and ln.text.startswith("Cora SCFI - CNPJ")), None)
        body_end = footer.y0 - 5 if footer else page.height * .94
        body = [ln for ln in lines if body_start <= ln.y0 < body_end]
        page_count = 0

        for ln in body:
            lower = ln.text.lower()
            dm = DATE_FULL_RE.search(ln.text)
            if dm and "saldo do dia" in lower:
                d = parse_date_token(dm.group(0), meta.period_start, meta.period_end, current_date)
                numeric = [w for w in ln.words if w.x0 > page.width * .75
                           and re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}", w.text.strip())]
                bal = None
                if numeric:
                    try:
                        bal = parse_money(numeric[-1].text, style)[0]
                    except ValueError:
                        bal = None
                if d and bal is not None:
                    # Because display order is descending, this newly encountered checkpoint
                    # is the older balance used to validate the day section just completed.
                    close_active_day(bal)
                    current_date = d
                    cp = BalanceCheckpoint(page.page, d, bal, "Saldo do dia", ln.y0, ln.text)
                    out.checkpoints.append(cp)
                    active_checkpoint = cp
                    active_transactions = []
                    active_sum = Decimal("0")
                continue

            parsed = _cora_amount_from_line(ln, style, page.width)
            if not parsed:
                continue
            value, raw_amount = parsed
            # A Cora movement always prints an explicit + or -.  A line without it is a
            # summary/checkpoint and must not be turned into a transaction.
            if not any(w.text.strip() in {"+", "-"} for w in ln.words):
                continue
            if current_date is None:
                out.discarded.append(DiscardedCandidate(
                    page.page, ln.text, "Cora: movimentação sem data demonstrável (possível página selecionada)", ln.y0
                ))
                continue

            amount_start = min(w.x0 for w in ln.words if w.text.strip() in {"+", "-"}
                               and w.x0 > page.width * .72)
            left_words = [w for w in ln.words if 45 <= w.x0 < amount_start - 8]
            description = compact_space(" ".join(w.text for w in sorted(left_words, key=lambda z: z.x0)))
            if not description:
                out.discarded.append(DiscardedCandidate(page.page, ln.text, "Cora: valor sem descrição", ln.y0))
                continue

            # CPF/CNPJ is structurally the last left-side column. Preserve it in the simple
            # description and also expose it as Documento when the text is complete.
            doc_match = re.search(r"(?:\d{2,3}\.)?\d{3}\.\d{3}[/-]\d{2,4}(?:-\d{2})?|\d{3}\.\d{3}\.\d{3}-\d{2}", description)
            document = doc_match.group(0) if doc_match else None
            tx = Transaction(
                date=current_date, description=description, value=value, document=document,
                debit=abs(value) if value < 0 else None,
                credit=value if value > 0 else None,
                bank=meta.institution or "Cora", page=page.page,
                strategy="profile:cora-day-sections", type_hint="debit" if value < 0 else "credit",
                raw_text=ln.text, reconstructed_text=description,
                evidence={
                    "explicit_sign": True, "sign_source": "visible +/- before R$",
                    "layout_source": "day-section/amount-alignment", "layout_confidence": 0.995,
                    "visual_structure": True, "source_page": source_map.get(page.page),
                    "amount_token": raw_amount,
                },
            )
            out.transactions.append(tx); active_transactions.append(tx); active_sum += value; page_count += 1

        out.diagnostics.append({
            "page": page.page, "profile_strategy": "cora-day-sections", "records": page_count,
            "source_page": source_map.get(page.page), "source_contiguous": contiguous,
            "body": [round(body_start, 1), round(body_end, 1)],
        })
        previous_page = page

    # The oldest visible day closes against the statement's explicit opening available balance.
    close_active_day(opening_balance)

    tx_credits = sum((t.value for t in out.transactions if t.value is not None and t.value > 0), Decimal("0"))
    tx_debits = sum((t.value for t in out.transactions if t.value is not None and t.value < 0), Decimal("0"))
    summary_ok = True
    if summary_entries is not None and tx_credits != summary_entries:
        summary_ok = False
        out.diagnostics.append({"profile_strategy": "cora-summary", "warning": "total de entradas divergente",
                                "parsed": str(tx_credits), "pdf": str(summary_entries)})
    if summary_exits is not None and tx_debits != summary_exits:
        summary_ok = False
        out.diagnostics.append({"profile_strategy": "cora-summary", "warning": "total de saídas divergente",
                                "parsed": str(tx_debits), "pdf": str(summary_exits)})
    if opening_balance is not None and summary_final is not None:
        expected_final = opening_balance + tx_credits + tx_debits
        if abs(expected_final - summary_final) > Decimal("0.01"):
            summary_ok = False
            out.diagnostics.append({"profile_strategy": "cora-summary", "warning": "saldo final divergente",
                                    "expected": str(expected_final), "pdf": str(summary_final)})

    out.diagnostics.append({
        "profile_strategy": "cora-validation", "day_checks": day_checks,
        "day_closed": day_closed, "day_failed": day_failed,
        "opening_balance": str(opening_balance) if opening_balance is not None else None,
        "summary_entries": str(summary_entries) if summary_entries is not None else None,
        "summary_exits": str(summary_exits) if summary_exits is not None else None,
        "summary_final": str(summary_final) if summary_final is not None else None,
        "summary_matches_transactions": summary_ok,
    })
    out.quality = 0.995 if len(out.transactions) >= 3 else 0.0
    return out




def _c6_header_geometry(page: PageStructure) -> tuple[dict[str, tuple[float, float]], float] | None:
    """Derive C6 columns from its two-line header instead of fixed page coordinates."""
    header_words = [w for w in page.words if w.y0 < page.height * .30]
    data_words = sorted([w for w in header_words if w.text.strip().lower() == "data"], key=lambda w: w.x0)
    type_words = [w for w in header_words if w.text.strip().lower() == "tipo"]
    desc_words = [w for w in header_words if w.text.strip().lower().startswith("descri")]
    value_words = [w for w in header_words if w.text.strip().lower() == "valor"]
    if len(data_words) < 2 or not type_words or not desc_words or not value_words:
        return None
    d1, d2 = data_words[0], data_words[1]
    typ = min(type_words, key=lambda w: abs(w.cy - d1.cy))
    desc = min(desc_words, key=lambda w: abs(w.cy - typ.cy))
    val = min(value_words, key=lambda w: abs(w.cy - typ.cy))
    # Require the expected left-to-right order so metadata uses of "Data" are not mistaken.
    if not (d1.x0 < d2.x0 < typ.x0 < desc.x0 < val.x0):
        return None
    cut12 = (d1.cx + d2.cx) / 2
    cut23 = (d2.cx + typ.cx) / 2
    cut34 = (typ.cx + desc.cx) / 2
    # Negative values print ``-R$`` slightly left of the visible Valor label.
    value_start = val.x0 - max(16.0, page.width * .032)
    header_tokens = {"data", "lançamento", "contábil", "tipo", "descrição", "descricao", "valor"}
    actual_header = [w for w in header_words if w.text.strip().lower() in header_tokens
                     and min(d1.y0, typ.y0) - 6 <= w.y0 <= max(d1.y1, typ.y1) + 8]
    header_bottom = max(w.y1 for w in actual_header)
    return ({
        "launch_date": (0.0, cut12),
        "accounting_date": (cut12, cut23),
        "type": (cut23, cut34),
        "description": (cut34, value_start),
        "value": (value_start, page.width + 1.0),
    }, header_bottom)


def _c6_summary_amount(lines: list[VisualLine], label: str, style: NumberStyle) -> Decimal | None:
    for ln in lines:
        if label.lower() not in ln.text.lower():
            continue
        tail = ln.text.lower().split(label.lower(), 1)[1]
        m = re.search(r"R\$\s*-?\d[\d.]*,\d{2}", tail, re.I)
        if m:
            try:
                return parse_money(m.group(0), style)[0]
            except ValueError:
                pass
    return None


def _parse_c6(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    """Parse C6 rows, including descriptions that wrap above/below the dated anchor."""
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    inherited_geometry = None
    summary_entries = summary_exits = None

    for page in pages:
        lines = visual_lines(page)
        geom = _c6_header_geometry(page)
        if geom:
            inherited_geometry = geom
        if not inherited_geometry:
            out.diagnostics.append({"page": page.page, "profile_strategy": "c6-row-bands", "records": 0,
                                    "warning": "cabeçalho C6 não localizado"})
            continue
        bounds, _ = inherited_geometry
        body_top = geom[1] + 3 if geom else 0.0
        footer = next((ln for ln in lines if ln.y0 > body_top and ln.text.lower().startswith("informações sujeitas")), None)
        body_end = footer.y0 - 3 if footer else page.height * .96
        body = [ln for ln in lines if body_top <= ln.y0 < body_end]
        page_count = checkpoint_count = 0

        if page.page == pages[0].page:
            summary_entries = _c6_summary_amount(lines, "Entradas:", style)
            summary_exits = _c6_summary_amount(lines, "Saídas:", style)

        structural = []
        for ln in body:
            if re.match(r"^Saldo do dia\s+(\d{2}/\d{2}/\d{2,4})\s+R\$\s+([\d.]+,\d{2})$", ln.text, re.I):
                structural.append(("checkpoint", ln))
                continue
            dates = [w for w in ln.words if re.fullmatch(r"\d{1,2}/\d{1,2}", w.text.strip())]
            vals = [w for w in ln.words if bounds["value"][0] <= w.cx < bounds["value"][1]]
            if len(dates) < 2 or not vals:
                continue
            raw = compact_space(" ".join(w.text for w in sorted(vals, key=lambda z:z.x0)))
            try:
                parse_money(raw, style)
            except ValueError:
                continue
            structural.append(("transaction", ln))
        structural.sort(key=lambda x: (x[1].y0+x[1].y1)/2)

        for i, (kind, ln) in enumerate(structural):
            if kind == "checkpoint":
                cp = re.match(r"^Saldo do dia\s+(\d{2}/\d{2}/\d{2,4})\s+R\$\s+([\d.]+,\d{2})$", ln.text, re.I)
                if cp:
                    d = parse_date_token(cp.group(1), meta.period_start, meta.period_end)
                    try: bal = parse_money(cp.group(2), style)[0]
                    except ValueError: bal = None
                    if d and bal is not None:
                        out.checkpoints.append(BalanceCheckpoint(page.page, d, bal, "Saldo do dia", ln.y0, ln.text))
                        checkpoint_count += 1
                continue

            prev_y = ((structural[i-1][1].y0+structural[i-1][1].y1)/2) if i > 0 else body_top
            next_y = ((structural[i+1][1].y0+structural[i+1][1].y1)/2) if i+1 < len(structural) else body_end
            ln_cy = (ln.y0+ln.y1)/2
            low = (prev_y + ln_cy)/2 if i > 0 else body_top
            high = (ln_cy + next_y)/2 if i+1 < len(structural) else body_end
            band_lines = [q for q in body if low <= (q.y0+q.y1)/2 < high]
            band_words = [w for q in band_lines for w in q.words]

            dates = sorted([w for w in ln.words if re.fullmatch(r"\d{1,2}/\d{1,2}", w.text.strip())], key=lambda w:w.x0)
            if len(dates) < 2:
                continue
            launch_date = parse_date_token(dates[0].text, meta.period_start, meta.period_end)
            accounting_date = parse_date_token(dates[1].text, meta.period_start, meta.period_end, launch_date)
            value_words = [w for w in ln.words if bounds["value"][0] <= w.cx < bounds["value"][1]]
            amount_raw = compact_space(" ".join(w.text for w in sorted(value_words, key=lambda z:z.x0)))
            try: value, _, _ = parse_money(amount_raw, style)
            except ValueError: continue

            type_text = _bb_column_text(ln.words, bounds["type"])
            desc_words = [w for w in band_words if bounds["description"][0] <= w.cx < bounds["description"][1]]
            description = compact_space(" ".join(w.text for w in sorted(desc_words, key=lambda z:(z.cy,z.x0))))
            if not launch_date or not description:
                out.discarded.append(DiscardedCandidate(page.page, " | ".join(q.text for q in band_lines),
                    "C6: registro monetário sem data/descrição após reconstrução por banda", ln.y0))
                continue

            tl = type_text.lower()
            if any(k in tl for k in ("saída", "saida", "outros gastos", "pagamento")):
                value = -abs(value); type_hint = "debit"
            elif "entrada" in tl:
                value = abs(value); type_hint = "credit"
            else:
                type_hint = "debit" if value < 0 else "credit"

            out.transactions.append(Transaction(
                date=launch_date, description=description, value=value,
                debit=abs(value) if value < 0 else None, credit=value if value > 0 else None,
                bank=meta.institution or "C6 Bank", page=page.page, strategy="profile:c6-row-bands",
                type_hint=type_hint, raw_text=" | ".join(q.text for q in band_lines), reconstructed_text=description,
                evidence={"explicit_sign": True, "sign_source": "C6 Tipo/Valor columns",
                          "layout_source": "header-derived-row-bands", "layout_confidence": 0.997,
                          "visual_structure": True, "source_page": source_map.get(page.page),
                          "accounting_date": accounting_date.isoformat() if accounting_date else None,
                          "type_text": type_text, "amount_token": amount_raw,
                          "row_band": [round(low,2), round(high,2)]}
            ))
            page_count += 1

        out.diagnostics.append({"page": page.page, "profile_strategy": "c6-row-bands",
                                "records": page_count, "checkpoints": checkpoint_count,
                                "source_page": source_map.get(page.page), "body": [round(body_top,1), round(body_end,1)]})

    c6_segment_checked = c6_segment_closed = c6_segment_failed = 0
    dated_cps = sorted([c for c in out.checkpoints if c.date], key=lambda c:c.date)
    for prev, cur in zip(dated_cps, dated_cps[1:]):
        vals = [t.value for t in out.transactions if t.date and t.value is not None and prev.date < t.date <= cur.date]
        if not vals: continue
        c6_segment_checked += 1
        expected = prev.balance + sum(vals, Decimal("0"))
        if abs(expected-cur.balance) <= Decimal("0.01"): c6_segment_closed += 1
        else: c6_segment_failed += 1

    credits = sum((t.value for t in out.transactions if t.value and t.value > 0), Decimal("0"))
    debits = sum((t.value for t in out.transactions if t.value and t.value < 0), Decimal("0"))
    summary_ok = True
    if summary_entries is not None and credits != summary_entries: summary_ok = False
    if summary_exits is not None and debits != -abs(summary_exits): summary_ok = False
    out.diagnostics.append({"profile_strategy": "c6-validation", "summary_entries": str(summary_entries) if summary_entries is not None else None,
                            "summary_exits": str(summary_exits) if summary_exits is not None else None,
                            "parsed_credits": str(credits), "parsed_debits": str(debits),
                            "summary_matches_transactions": summary_ok,
                            "checkpoint_segments_checked": c6_segment_checked,
                            "checkpoint_segments_closed": c6_segment_closed,
                            "checkpoint_segments_failed": c6_segment_failed})
    out.quality = 0.997 if len(out.transactions) >= 3 and summary_ok and c6_segment_failed == 0 else (0.96 if len(out.transactions) >= 3 else 0.0)
    return out


def _mercado_pago_header_geometry(page: PageStructure) -> tuple[dict[str, tuple[float, float]], float] | None:
    """Discover Mercado Pago's Data/Descrição/ID/Valor/Saldo columns from the printed header."""
    lines = visual_lines(page)
    for ln in lines:
        up = ln.text.upper()
        if not all(k in up for k in ("DATA", "DESCRI", "ID", "OPERA", "VALOR", "SALDO")):
            continue
        words = ln.words
        desc_words = [w for w in words if w.text.upper().startswith("DESCRI")]
        id_words = [w for w in words if w.text.upper() == "ID"]
        val_words = [w for w in words if w.text.upper() == "VALOR"]
        saldo_words = [w for w in words if w.text.upper() == "SALDO"]
        if not all((desc_words, id_words, val_words, saldo_words)):
            continue
        desc_x = median([w.x0 for w in desc_words])
        id_x = median([w.x0 for w in id_words])
        val_c = median([w.cx for w in val_words])
        saldo_c = median([w.cx for w in saldo_words])
        if not (desc_x < id_x < val_c < saldo_c):
            continue
        cut_desc_id = id_x - max(3.0, page.width * .008)
        cut_id_value = (id_x + val_c) / 2
        cut_value_balance = (val_c + saldo_c) / 2
        return ({
            "date": (0.0, desc_x - max(3.0, page.width * .008)),
            "description": (desc_x - max(3.0, page.width * .008), cut_desc_id),
            "document": (cut_desc_id, cut_id_value),
            "value": (cut_id_value, cut_value_balance),
            "balance": (cut_value_balance, page.width + 1.0),
        }, ln.y1)
    return None


def _mercado_pago_continuation_geometry(page: PageStructure) -> tuple[dict[str, tuple[float, float]], float] | None:
    """Infer Mercado Pago columns on an interior page without the repeated column header.

    Selected-page PDFs may contain only page 2/17, 7/35, etc.  On those pages Mercado
    Pago normally omits the ``Data | Descrição | ID da operação | Valor | Saldo`` header.
    Infer the same geometry from at least three repeated row signatures instead of using
    absolute page coordinates.
    """
    lines = visual_lines(page)
    rows: list[tuple[VisualLine, WordBox, WordBox, WordBox, WordBox]] = []
    for ln in lines:
        date_words = [w for w in ln.words if DATE_FULL_RE.fullmatch(w.text.strip())]
        if not date_words:
            continue
        dword = min(date_words, key=lambda w: w.x0)
        ids = [w for w in ln.words
               if w.x0 > dword.x1 and re.fullmatch(r"\d{8,20}", w.text.replace(".", ""))]
        if not ids:
            continue
        idword = min(ids, key=lambda w: w.x0)
        rs = sorted([w for w in ln.words if w.text.upper() == "R$" and w.x0 > idword.x1], key=lambda w: w.x0)
        if len(rs) < 2:
            continue
        rows.append((ln, dword, idword, rs[0], rs[1]))

    if len(rows) < 3:
        return None

    desc_starts: list[float] = []
    for ln, dword, idword, _, _ in rows:
        candidates = [w.x0 for w in ln.words if w.x0 > dword.x1 + 2 and w.x1 < idword.x0 - 2]
        if candidates:
            desc_starts.append(min(candidates))
    if len(desc_starts) < 3:
        return None

    date_right = median([r[1].x1 for r in rows])
    desc_left = median(desc_starts)
    id_left = median([r[2].x0 for r in rows])
    id_right = median([r[2].x1 for r in rows])
    value_left = median([r[3].x0 for r in rows])
    balance_left = median([r[4].x0 for r in rows])

    cut_date_desc = (date_right + desc_left) / 2
    cut_desc_id = id_left - max(4.0, page.width * .012)
    cut_id_value = (id_right + value_left) / 2
    cut_value_balance = (value_left + balance_left) / 2
    if not (cut_date_desc < cut_desc_id < cut_id_value < cut_value_balance):
        return None

    body_top = max(0.0, min(r[0].y0 for r in rows) - max(8.0, page.height * .015))
    return ({
        "date": (0.0, cut_date_desc),
        "description": (cut_date_desc, cut_desc_id),
        "document": (cut_desc_id, cut_id_value),
        "value": (cut_id_value, cut_value_balance),
        "balance": (cut_value_balance, page.width + 1.0),
    }, body_top)


def _mercado_pago_summary(lines: list[VisualLine], label: str, style: NumberStyle) -> Decimal | None:
    for ln in lines:
        if label.lower() not in ln.text.lower():
            continue
        # Restrict to the part after the label because page 1 prints opening/final on one row.
        tail = ln.text.lower().split(label.lower(), 1)[1]
        m = re.search(r"R\$\s*-?\d[\d.]*,\d{2}", tail, re.I)
        if m:
            try:
                return parse_money(m.group(0), style)[0]
            except ValueError:
                pass
    return None


def _parse_mercado_pago(pages: list[PageStructure], style: NumberStyle,
                        meta: StatementMetadata) -> ProfileStrategyResult:
    """Parse Mercado Pago's Data/Descrição/ID/Valor/Saldo statement.

    Description fragments may appear above and below the line carrying date/value. Midpoint bands
    around date anchors keep all multiline fragments with the correct transaction. Selected-page
    PDFs are explicitly supported through printed x/y pagination.
    """
    out = ProfileStrategyResult()
    source_map = _source_page_map(meta, pages)
    inherited_geometry: tuple[dict[str, tuple[float, float]], float] | None = None
    summary_open = summary_entries = summary_exits = summary_final = None

    for page in pages:
        lines = visual_lines(page)
        geom = _mercado_pago_header_geometry(page)
        continuation_geom = None
        if geom:
            inherited_geometry = geom
        elif not inherited_geometry:
            continuation_geom = _mercado_pago_continuation_geometry(page)
            if continuation_geom:
                inherited_geometry = continuation_geom
        if not inherited_geometry:
            out.diagnostics.append({"page": page.page, "profile_strategy": "mercado-pago-columns", "records": 0,
                                    "warning": "cabeçalho/estrutura Mercado Pago não localizados"})
            continue
        bounds, inherited_header_bottom = inherited_geometry
        header_bottom = geom[1] if geom else inherited_header_bottom
        body_top = header_bottom if continuation_geom else header_bottom + 4
        footer = next((ln for ln in lines if ln.y0 > body_top and (
            ln.text.lower().startswith("data de geração") or
            ln.text.lower().startswith("você tem alguma dúvida") or
            ln.text.lower().startswith("mercado pago instituição")
        )), None)
        body_end = footer.y0 - 4 if footer else page.height * .95

        if page.page == pages[0].page:
            summary_open = _mercado_pago_summary(lines, "Saldo inicial:", style)
            summary_entries = _mercado_pago_summary(lines, "Entradas:", style)
            summary_exits = _mercado_pago_summary(lines, "Saidas:", style)
            summary_final = _mercado_pago_summary(lines, "Saldo final:", style)

        date_anchors = [w for w in page.words
                        if bounds["date"][0] <= w.cx < bounds["date"][1]
                        and DATE_FULL_RE.fullmatch(w.text.strip())
                        and body_top <= w.cy < body_end]
        date_anchors.sort(key=lambda w: w.cy)
        page_count = 0
        for i, anchor in enumerate(date_anchors):
            prev_mid = ((date_anchors[i-1].cy + anchor.cy) / 2) if i else body_top
            next_mid = ((anchor.cy + date_anchors[i+1].cy) / 2) if i + 1 < len(date_anchors) else body_end
            band_words = [w for w in page.words if prev_mid <= w.cy < next_mid]
            description = _bb_column_text(band_words, bounds["description"])
            document = _bb_column_text(band_words, bounds["document"])
            amount_raw = _bb_column_text(band_words, bounds["value"])
            balance_raw = _bb_column_text(band_words, bounds["balance"])
            d = parse_date_token(anchor.text, meta.period_start, meta.period_end)
            try:
                value, _, _ = parse_money(amount_raw, style)
                balance, _, _ = parse_money(balance_raw, style)
            except ValueError:
                out.discarded.append(DiscardedCandidate(
                    page.page, compact_space(" ".join(w.text for w in band_words)),
                    "Mercado Pago: valor/saldo não reconstruído com segurança", prev_mid,
                    {"amount": amount_raw, "balance": balance_raw},
                ))
                continue
            if not d or not description or not re.fullmatch(r"\d{8,20}", document.replace(" ", "")):
                out.discarded.append(DiscardedCandidate(
                    page.page, compact_space(" ".join(w.text for w in band_words)),
                    "Mercado Pago: registro sem data/descrição/ID demonstráveis", prev_mid,
                ))
                continue
            document = document.replace(" ", "")
            tx = Transaction(
                date=d, description=description, value=value, document=document,
                debit=abs(value) if value < 0 else None,
                credit=value if value > 0 else None, balance=balance,
                bank=meta.institution or "Mercado Pago", page=page.page,
                strategy="profile:mercado-pago-columns",
                type_hint="debit" if value < 0 else "credit",
                raw_text=compact_space(" ".join(w.text for w in sorted(band_words, key=lambda z: (z.y0, z.x0)))),
                reconstructed_text=description,
                evidence={
                    # Mercado Pago marks every debit with '-' while credits are unsigned.
                    "explicit_sign": True, "sign_source": "Mercado Pago signed-value convention",
                    "layout_source": "header-derived-record-bands", "layout_confidence": 0.995,
                    "visual_structure": True, "source_page": source_map.get(page.page),
                    "amount_token": amount_raw, "balance_token": balance_raw,
                },
            )
            out.transactions.append(tx); page_count += 1

        out.diagnostics.append({
            "page": page.page, "profile_strategy": "mercado-pago-columns", "records": page_count,
            "source_page": source_map.get(page.page), "body": [round(body_top, 1), round(body_end, 1)],
            "geometry_source": "printed-header" if geom else ("continuation-rows" if continuation_geom else "inherited"),
        })

    credits = sum((t.value for t in out.transactions if t.value and t.value > 0), Decimal("0"))
    debits = sum((t.value for t in out.transactions if t.value and t.value < 0), Decimal("0"))
    full_document = not meta.missing_source_pages and (
        meta.source_total_pages is None or len(meta.source_page_numbers) == meta.source_total_pages
    )
    summary_ok = None
    if full_document:
        summary_ok = True
        if summary_entries is not None and credits != summary_entries:
            summary_ok = False
        if summary_exits is not None and debits != summary_exits:
            summary_ok = False
        if summary_open is not None and summary_final is not None:
            if abs(summary_open + credits + debits - summary_final) > Decimal("0.01"):
                summary_ok = False
    out.diagnostics.append({
        "profile_strategy": "mercado-pago-validation",
        "selected_pages": meta.source_page_numbers,
        "missing_pages": meta.missing_source_pages,
        "summary_validation_skipped_for_selected_pages": not full_document,
        "summary_entries": str(summary_entries) if summary_entries is not None else None,
        "summary_exits": str(summary_exits) if summary_exits is not None else None,
        "visible_credits": str(credits), "visible_debits": str(debits),
        "summary_matches_transactions": summary_ok,
    })
    out.quality = 0.997 if len(out.transactions) >= 3 else 0.0
    return out


def _parse_caixa(pages: list[PageStructure], style: NumberStyle, meta: StatementMetadata) -> ProfileStrategyResult:
    if any(any(_caixa_table_is_digital(t) for t in p.explicit_tables) for p in pages):
        return _parse_caixa_digital(pages, style, meta)
    return _parse_caixa_scan(pages, style, meta)

_PROFILE_STRATEGIES={
    "Mercado Pago": _parse_mercado_pago,
    "C6 Bank": _parse_c6,
    "Banco do Brasil": _parse_banco_do_brasil,
    "Unicred": _parse_unicred,
    "Cora": _parse_cora,
    "Nubank": _parse_nubank,
    "Bradesco": _parse_bradesco,
    "Sicredi": _parse_sicredi,
    "Caixa": _parse_caixa,
}


def parse_profile_document(profile_name: str, pages: list[PageStructure], style: NumberStyle,
                           meta: StatementMetadata) -> ProfileStrategyResult:
    fn=_PROFILE_STRATEGIES.get(profile_name)
    if not fn:
        return ProfileStrategyResult()
    return fn(pages,style,meta)

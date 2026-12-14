from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import math
import re
from statistics import median

from .models import ColumnLayout, MoneyHit, PageStructure, TextBlock, WordBox
from .normalize import DATE_FULL_RE, DATE_SHORT_RE, NumberStyle, parse_money

HEADER_ALIASES = {
    "date": {"DATA", "DATE"},
    "type": {"TIPO", "TYPE"},
    "description": {"DESCRIÇÃO", "DESCRICAO", "HISTÓRICO", "HISTORICO", "DESCRIPTION", "LANÇAMENTO", "LANCAMENTO"},
    "document": {"DOCUMENTO", "DOC", "DOC.", "DCTO", "DCTO.", "DOCUMENT"},
    "debit": {"DÉBITO", "DEBITO", "DEBIT", "DÉBITO(R$)", "DEBITO(R$)"},
    "credit": {"CRÉDITO", "CREDITO", "CREDIT", "CRÉDITO(R$)", "CREDITO(R$)"},
    "value": {"VALOR", "VALOR(R$)", "VALUE", "MONTANTE"},
    "balance": {"SALDO", "SALDO(R$)", "BALANCE"},
    "counterparty": {"CONTRAPARTE", "FAVORECIDO", "BENEFICIÁRIO", "BENEFICIARIO"},
}

MONEY_NUMBER_RE = re.compile(r"^[+\-]?(?:\d{1,3}(?:[.,]\d{3})*|\d+)(?:[.,]\d{1,2})[\-]?$", re.I)


def canonical_header(text: str) -> str | None:
    t = re.sub(r"\s+", "", text.upper())
    for key, vals in HEADER_ALIASES.items():
        if t in {re.sub(r"\s+", "", x.upper()) for x in vals}:
            return key
    return None


def find_money_hits(block: TextBlock, style: NumberStyle) -> list[MoneyHit]:
    by_line: dict[int, list[WordBox]] = defaultdict(list)
    for w in block.words:
        by_line[w.line_no].append(w)
    hits: list[MoneyHit] = []
    for line_no, words in by_line.items():
        ws = sorted(words, key=lambda z: z.x0)
        i = 0
        while i < len(ws):
            hit: MoneyHit | None = None
            # Prefer the longest token sequence that forms one amount.
            for n in range(min(4, len(ws) - i), 0, -1):
                seq = ws[i:i+n]
                # Reject sequences with large gaps: these are distinct columns.
                if any(seq[j+1].x0 - seq[j].x1 > 12 for j in range(len(seq)-1)):
                    continue
                text = " ".join(w.text for w in seq)
                compact = "".join(w.text for w in seq)
                if not any(ch.isdigit() for ch in compact):
                    continue
                if not (MONEY_NUMBER_RE.match(compact.replace("R$", "").replace("BRL", "").replace("US$", "").strip())
                        or re.search(r"(?i)(?:R\$|BRL|US\$|USD|EUR|[DC]$|^\(|\)$)", compact)):
                    continue
                try:
                    value, explicit, indicator = parse_money(compact, style)
                except ValueError:
                    continue
                # Avoid interpreting bare six-digit documents as money.
                if n == 1 and re.fullmatch(r"\d{4,}", compact):
                    continue
                hit = MoneyHit(text, value, seq[0].x0, seq[-1].x1,
                               min(w.y0 for w in seq), max(w.y1 for w in seq), explicit, indicator)
                break
            if hit:
                hits.append(hit)
                # Consume words covered by x-range.
                consumed = 0
                for w in ws[i:]:
                    if w.x1 <= hit.x1 + 0.2:
                        consumed += 1
                    else:
                        break
                i += max(1, consumed)
            else:
                i += 1
    # De-duplicate nested/overlapping matches.
    final: list[MoneyHit] = []
    for h in sorted(hits, key=lambda z: (z.y0, z.x0, -(z.x1-z.x0))):
        if any(abs(h.y0 - q.y0) < 2 and h.x0 >= q.x0 - 1 and h.x1 <= q.x1 + 1 for q in final):
            continue
        final.append(h)
    return final


def _cluster_1d(values: list[float], tol: float = 14.0) -> list[list[float]]:
    if not values:
        return []
    vals = sorted(values)
    clusters: list[list[float]] = [[vals[0]]]
    for v in vals[1:]:
        if v - median(clusters[-1]) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return clusters


def detect_header_columns(page: PageStructure) -> tuple[dict[str, float], float | None]:
    """Detect semantic column headers from visual rows, including multi-token labels.

    Some generators split ``Crédito (R$)`` or ``Saldo (R$)`` into separate words and may
    assign each cell a different internal PDF line. We therefore inspect text blocks,
    internal lines and geometric visual-row clusters. Coordinates always come from the
    actual PDF; aliases are semantic labels only.
    """
    groups: list[list[WordBox]] = [b.words for b in page.blocks]
    by_line: dict[tuple[int, int], list[WordBox]] = defaultdict(list)
    for w in page.words:
        by_line[(w.block_no, w.line_no)].append(w)
    groups.extend(by_line.values())

    # Geometric rows recover headers whose cells live in separate PDF blocks/lines.
    geom: list[list[WordBox]] = []
    for w in sorted(page.words, key=lambda z: (z.cy, z.x0)):
        if not geom:
            geom.append([w]); continue
        ref = median([q.cy for q in geom[-1]])
        tol = max(2.0, min(4.0, median([max(1.0, q.y1-q.y0) for q in geom[-1]]) * 0.35))
        if abs(w.cy-ref) <= tol:
            geom[-1].append(w)
        else:
            geom.append([w])
    groups.extend(geom)

    best: tuple[float, dict[str, float], float] | None = None
    for ws0 in groups:
        ws = sorted(ws0, key=lambda z: z.x0)
        found: dict[str, float] = {}
        # Longest phrase first so "Crédito (R$)" wins over bare "Crédito".
        used: set[int] = set()
        for n in (3, 2, 1):
            for i in range(0, len(ws)-n+1):
                if any(j in used for j in range(i, i+n)):
                    continue
                phrase = " ".join(w.text for w in ws[i:i+n])
                c = canonical_header(phrase)
                if c and c not in found:
                    found[c] = ws[i].x0
                    used.update(range(i, i+n))
        if len(found) >= 2 and ("date" in found or "description" in found) and any(k in found for k in ("value","debit","credit","balance")):
            y = min(w.y0 for w in ws)
            # Prefer more semantic columns, then geometrically coherent groups.
            score = len(found) + (0.25 if "description" in found else 0) + (0.25 if "date" in found else 0)
            if best is None or score > best[0]:
                best = (score, found, y)
    if best:
        return best[1], best[2]
    return {}, None

def _boundaries_from_centers(centers: dict[str, float], width: float) -> dict[str, tuple[float, float]]:
    ordered = sorted(centers.items(), key=lambda kv: kv[1])
    out: dict[str, tuple[float, float]] = {}
    for i, (name, x) in enumerate(ordered):
        left = 0.0 if i == 0 else (ordered[i-1][1] + x) / 2
        right = width if i == len(ordered)-1 else (x + ordered[i+1][1]) / 2
        out[name] = (left, right)
    return out


def infer_layout(page: PageStructure, style: NumberStyle, inherited: ColumnLayout | None = None) -> ColumnLayout:
    header, header_y = detect_header_columns(page)
    if header:
        # A secondary balance/summary table can appear below the real movement table.
        # If transactions are already visible above a late header and a layout was learned
        # from the previous page, keep that movement layout instead of switching semantics.
        if inherited and header_y is not None and header_y > page.height * 0.35:
            above = 0
            for b in page.blocks:
                if b.y0 >= header_y:
                    continue
                has_date = any(DATE_FULL_RE.fullmatch(w.text) or DATE_SHORT_RE.fullmatch(w.text) for w in b.words)
                if has_date and find_money_hits(b, style):
                    above += 1
            if above >= 3:
                return ColumnLayout(page.page, dict(inherited.columns), "inherited-before-secondary-header",
                                    max(0.82, inherited.confidence - 0.04),
                                    [f"cabeçalho secundário ignorado em y={header_y:.1f}; {above} registros acima"])
        cols = _boundaries_from_centers(header, page.width)
        return ColumnLayout(page.page, cols, "header", 0.95, [f"cabeçalho detectado em y={header_y:.1f}"])

    date_xs: list[float] = []
    money_rights: list[float] = []
    money_lefts: list[float] = []
    numeric_xs: list[float] = []
    candidate_blocks = 0
    for b in page.blocks:
        has_date = False
        for w in b.words:
            if DATE_FULL_RE.fullmatch(w.text) or DATE_SHORT_RE.fullmatch(w.text):
                date_xs.append(w.x0)
                has_date = True
        hits = find_money_hits(b, style)
        if hits:
            candidate_blocks += 1
            for h in hits:
                money_rights.append(h.x1)
                money_lefts.append(h.x0)
        if has_date and hits:
            for w in b.words:
                if re.fullmatch(r"\d{4,12}", w.text):
                    if not any(w.x0 >= h.x0 - 2 and w.x1 <= h.x1 + 2 for h in hits):
                        numeric_xs.append(w.x0)

    if inherited and len(date_xs) < 2 and candidate_blocks < 3:
        return ColumnLayout(page.page, dict(inherited.columns), "inherited", max(0.7, inherited.confidence - 0.08), ["layout herdado da página anterior"])

    centers: dict[str, float] = {}
    notes: list[str] = []
    if date_xs:
        date_clusters = _cluster_1d(date_xs, 10)
        best = max(date_clusters, key=len)
        centers["date"] = median(best)
        notes.append(f"coluna data por cluster n={len(best)}")

    mclusters = [c for c in _cluster_1d(money_rights, 13) if len(c) >= 1]
    # Retain materially supported clusters, plus a secondary balance cluster if it appears in saldo rows.
    supported = [c for c in mclusters if len(c) >= max(2, int(candidate_blocks * 0.08))]
    if not supported and mclusters:
        supported = [max(mclusters, key=len)]
    supported = sorted(supported, key=lambda c: median(c))
    if supported:
        if len(supported) >= 2 and median(supported[-1]) - median(supported[-2]) > 25:
            centers["value"] = median(supported[-2]) - 12  # center-ish from right edge
            centers["balance"] = median(supported[-1]) - 12
            notes.append("duas colunas monetárias inferidas por alinhamento à direita")
        else:
            centers["value"] = median(supported[-1]) - 12
            notes.append("coluna monetária inferida por alinhamento à direita")

    # Document-like fixed numeric column between description and money.
    if numeric_xs and "value" in centers:
        nclusters = _cluster_1d(numeric_xs, 10)
        strong = [c for c in nclusters if len(c) >= max(3, int(candidate_blocks * 0.35))]
        if strong:
            c = max(strong, key=len)
            x = median(c)
            if x < centers["value"] - 20:
                centers["document"] = x
                notes.append(f"documento inferido por cluster numérico n={len(c)}")

    if "date" in centers and "value" in centers:
        centers["description"] = centers["date"] + max(55, (centers.get("document", centers["value"]) - centers["date"]) * 0.18)
    if inherited:
        # Fill missing semantic columns from a nearby page, but keep discovered positions.
        inherited_centers: dict[str, float] = {k: (v[0] + v[1]) / 2 for k, v in inherited.columns.items()}
        for k, v in inherited_centers.items():
            centers.setdefault(k, v)
    if not centers:
        return ColumnLayout(page.page, {}, "none", 0.1, ["nenhuma coluna confiável detectada"])
    return ColumnLayout(page.page, _boundaries_from_centers(centers, page.width), "clusters", 0.75 if len(centers) >= 3 else 0.6, notes)


def column_for_x(layout: ColumnLayout, x: float) -> str | None:
    for name, (a, b) in layout.columns.items():
        if a <= x < b:
            return name
    return None

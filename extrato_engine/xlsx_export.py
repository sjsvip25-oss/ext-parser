from __future__ import annotations
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

NUMBER_FORMAT = '#,##0.00;[Red]-#,##0.00;-'


def export_xlsx(result, output: str, detailed: bool=False, *, allow_review: bool=False) -> str:
    if not result.transactions:
        raise ValueError("Exportação bloqueada: nenhuma movimentação foi extraída.")
    v = result.validation
    reasons = []
    if any(t.value is not None and not t.value.is_finite() for t in result.transactions):
        raise ValueError("Exportação bloqueada: valor monetário não finito.")
    if any(t.date is None or t.value is None or not t.description for t in result.transactions):
        reasons.append("movimentações incompletas")
    if v.balance_pairs_checked != v.balance_pairs_closed or v.daily_checkpoints_checked != v.daily_checkpoints_closed:
        reasons.append("divergência de saldos")
    if result.metadata.missing_source_pages or any(p.source_mode == "unreadable" for p in result.pages):
        reasons.append("páginas ausentes ou ilegíveis")
    if result.profile_name == "sisprime" and (result.discarded or result.metadata.warnings):
        reasons.append("extração Sisprime exige revisão")
    if result.document_confidence < 0.60:
        reasons.append("confiança baixa")
    if reasons and not allow_review:
        raise ValueError("Exportação bloqueada: " + "; ".join(reasons) + ". Revise os dados antes de exportar.")
    if reasons:
        detailed = True  # An explicit override always carries the audit sheet.
    wb=Workbook()
    ws=wb.active
    ws.title="Movimentações"
    # Preserve the agreed standard layout exactly.
    headers=["Data","Débito","Crédito","Valor","N","Descrição"]
    ws.append(headers)
    for c in ws[1]: c.font=Font(bold=True)
    for t in result.transactions:
        ws.append([t.date,None,None,float(t.value) if t.value is not None else None,None,(t.description or "").upper()])
    ws.freeze_panes="A2"
    ws.auto_filter.ref=f"A1:F{max(1,ws.max_row)}"
    widths={"A":11,"B":10,"C":10,"D":12,"E":6,"F":60}
    for col,w in widths.items(): ws.column_dimensions[col].width=w
    for row in range(2,ws.max_row+1):
        ws.cell(row,1).number_format="dd/mm/yyyy"
        ws.cell(row,4).number_format=NUMBER_FORMAT
    if detailed:
        vd=wb.create_sheet("Validação")
        v=result.validation; m=result.metadata
        rows=[
            ("Campo","Resultado"),("Arquivo",Path(result.source).name),("Instituição",m.institution),
            ("Titular",m.holder),("Agência",m.agency),("Conta",m.account),
            ("Movimentações",len(result.transactions)),("Créditos",float(v.total_credits)),
            ("Débitos",float(v.total_debits)),("Resultado líquido",float(v.net)),
            ("Encadeamentos de saldo",f"{v.balance_pairs_closed}/{v.balance_pairs_checked}"),
            ("Checkpoints diários",f"{v.daily_checkpoints_closed}/{v.daily_checkpoints_checked}"),
            ("Confiança do documento",f"{result.document_confidence_label} ({result.document_confidence:.3f})"),
            ("Alertas"," | ".join(m.warnings+v.warnings+reasons) or "nenhum"),
        ]
        for r in rows: vd.append(r)
        for c in vd[1]: c.font=Font(bold=True)
        vd.column_dimensions['A'].width=32; vd.column_dimensions['B'].width=90
        for r in range(8,11): vd.cell(r,2).number_format=NUMBER_FORMAT
    # PDF content is data, never an executable spreadsheet formula.
    for sheet in wb:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"
    Path(output).parent.mkdir(parents=True,exist_ok=True)
    wb.save(output)
    return output

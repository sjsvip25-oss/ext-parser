from __future__ import annotations
import argparse
from pathlib import Path
from extrato_engine import StatementParser, export_xlsx


def main():
    ap=argparse.ArgumentParser(description="Parser conservador e extensível de extratos bancários")
    ap.add_argument("pdf")
    ap.add_argument("--output","-o")
    ap.add_argument("--detalhado",action="store_true")
    ap.add_argument("--debug",action="store_true")
    ap.add_argument("--permitir-revisao", action="store_true", help="Exporta resultados não vazios com alertas, incluindo aba de validação")
    args=ap.parse_args()
    src=Path(args.pdf)
    out=Path(args.output) if args.output else src.with_suffix(".xlsx")
    result=StatementParser(debug=args.debug).parse(str(src))
    try:
        export_xlsx(result,str(out),detailed=args.detalhado,allow_review=args.permitir_revisao)
    except ValueError as exc:
        ap.exit(2, f"{exc}\n")
    v=result.validation
    print(f"{len(result.transactions)} movimentações | créditos={v.total_credits} | débitos={v.total_debits} | líquido={v.net}")
    print(f"Confiança: {result.document_confidence_label}")
    if result.metadata.warnings+v.warnings:
        print("Alertas:")
        for w in result.metadata.warnings+v.warnings: print(" -",w)
    print(out)

if __name__=="__main__": main()

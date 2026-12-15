"""Synthetic fixtures only: no customer PDFs or real identifiers in the repository."""
from datetime import date
from decimal import Decimal
import fitz
import pytest
from openpyxl import load_workbook
from extrato_engine import StatementParser, export_xlsx
from extrato_engine.profiles import detect_profile
from completeness import evaluate_completeness


def make_pdf(path, *, bad_balance=False, bad_closing=False, ambiguous=False, missing_header=False, same_day=False):
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        def put(x, y, text):
            page.insert_text((x, y), text, fontsize=8)
        def right(x, y, text):
            put(x-fitz.get_text_length(text, fontsize=8), y, text)
        put(20, 30, 'Sisprime')
        put(20, 45, 'Extrato de Conta')
        put(20, 60, 'Nome: EMPRESA FICTICIA LTDA')
        put(20, 75, 'Agência: 00001')
        put(20, 90, 'Conta: 999999')
        put(20, 105, 'Período do extrato: 01/07/2026 até 03/07/2026')
        put(360, 120, 'Saldo Anterior: R$ 100,00')
        if not missing_header:
            for x, h in [(30,'Data'), (70,'Documento'), (140,'Histórico'),(232,'Descrição')]:
                put(x, 140, h)
            for x, h in [(410,'Débito'),(490,'Crédito'),(575,'Saldo')]:
                right(x, 140, h)
        rows=[('01/07/2026','DOC1','Créd Cbr Sisprime','EMPRESA TESTE',None,'20,00','120,00'),
              ('01/07/2026' if same_day else '02/07/2026','DOC1','Tar Cbr Sisprime','','3,00','1,00' if ambiguous else None,'118,00' if bad_balance else '117,00'),
              ('01/07/2026' if same_day else '02/07/2026','DOC2','Crédito Pix','CLIENTE TESTE',None,'5,00','122,00')]
        for i,(dt, ref, hist, detail, debit, credit, balance) in enumerate(rows):
            y=160+i*20
            # Deliberately write saldo before amount, as in the source PDF.
            put(24,y,dt); put(70,y,ref); put(140,y,hist)
            right(575,y,'R$ '+balance)
            if debit: right(410,y,'R$ '+debit)
            if credit: right(490,y,'R$ '+credit)
            if detail: put(232,y,detail)
        put(20,240,'Posição em 03/07/2026')
        put(20,255,'Saldo: R$ '+('999,00' if bad_closing else '122,00'))
        put(20,270,'Saldo Disponível: R$ 122,00')
        doc.save(path)
    return path


def report(r):
    return evaluate_completeness(expected_page_count=1, pages=r.pages, transactions=r.transactions,
        checkpoints=r.checkpoints, validation=r.validation, warnings=r.metadata.warnings+r.validation.warnings,
        issues=[{'severity': d.get('severity','warning')} for d in r.discarded],
        period_start=r.metadata.period_start, period_end=r.metadata.period_end)


def test_sisprime_pdf_and_export(tmp_path):
    r=StatementParser().parse(str(make_pdf(tmp_path/'renamed.pdf')))
    assert r.profile_name=='sisprime' and r.metadata.holder=='EMPRESA FICTICIA LTDA'
    assert r.metadata.agency=='00001' and r.metadata.account=='999999'
    assert [t.value for t in r.transactions]==list(map(Decimal,['20.00','-3.00','5.00']))
    assert [t.document for t in r.transactions]==['DOC1','DOC1','DOC2']
    assert r.transactions[0].description=='CRÉD CBR SISPRIME EMPRESA TESTE'
    assert [c.balance for c in r.checkpoints]==list(map(Decimal,['100','122']))
    assert r.validation.net==Decimal('22.00') and r.validation.balance_pairs_closed==2
    assert r.discarded==[] and r.metadata.warnings==[]
    assert report(r).status=='reconciled'
    output=export_xlsx(r,str(tmp_path/'ok.xlsx'),detailed=True)
    wb=load_workbook(output)
    assert list(wb.active.values)[0]==('Data','Débito','Crédito','Valor','N','Descrição')
    assert [row[3] for row in list(wb.active.values)[1:]]==[20,-3,5]
    wb.close()


@pytest.mark.parametrize('options',[{'bad_balance':True},{'bad_closing':True},{'ambiguous':True}])
def test_sisprime_divergence_never_silent(tmp_path, options):
    r=StatementParser().parse(str(make_pdf(tmp_path/'sisprime.pdf',**options)))
    assert r.discarded and report(r).status=='incomplete'
    assert r.document_confidence_label=='Baixa'
    target=tmp_path/'blocked.xlsx'
    with pytest.raises(ValueError,match='Exportação bloqueada'):
        export_xlsx(r,str(target))
    assert not target.exists()
    export_xlsx(r,str(target),allow_review=True)
    wb=load_workbook(target)
    assert 'Validação' in wb.sheetnames
    assert 'revisão' in wb['Validação']['B14'].value
    wb.close()


def test_sisprime_missing_header_no_guess_and_no_empty_export(tmp_path):
    r=StatementParser().parse(str(make_pdf(tmp_path/'sisprime.pdf',missing_header=True)))
    assert not r.transactions and r.discarded and not r.used_generic_fallback
    for override in (False,True):
        with pytest.raises(ValueError,match='nenhuma movimentação'):
            export_xlsx(r,str(tmp_path/'empty.xlsx'),allow_review=override)


def test_sisprime_all_transactions_on_same_day(tmp_path):
    r=StatementParser().parse(str(make_pdf(tmp_path/'sisprime.pdf',same_day=True)))
    assert r.validation.balance_pairs_closed==2 and report(r).status=='reconciled'


def test_other_bank_not_misidentified_by_pix_counterparty():
    assert detect_profile('renamed.pdf','BANCO DO BRASIL\nPIX SISPRIME')=='bb'
    assert detect_profile('sicoob.pdf','SISPRIME')=='sicoob'


def test_export_does_not_create_formulas(tmp_path):
    r=StatementParser().parse(str(make_pdf(tmp_path/'sisprime.pdf')))
    r.transactions[0].description='=1+1'
    r.metadata.holder='=1+2'
    wb=load_workbook(export_xlsx(r,str(tmp_path/'literal.xlsx'),detailed=True))
    assert wb.active['F2'].data_type=='s' and wb.active['F2'].value=='=1+1'
    assert wb['Validação']['B4'].data_type=='s'
    wb.close()

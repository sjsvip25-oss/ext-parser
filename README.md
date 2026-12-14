# Extrato Parser Engine — versão consolidada

Motor em Python para extração **conservadora, auditável e extensível** de movimentações financeiras de PDFs de extratos bancários.

A prioridade é **correção > confiabilidade > generalização > manutenibilidade > velocidade**. Quando sinal, data ou associação não puderem ser demonstrados com segurança, o campo é mantido ambíguo/revisável em vez de ser inventado.

## Correção desta revisão

Esta versão consolida novamente, em uma única árvore, os perfis que haviam se fragmentado entre revisões. Em especial foram restaurados e validados:

- Stone / Ton
- PagBank / PagSeguro
- Sicredi
- Santander (dois layouts)
- Sicoob (dois layouts)
- Bradesco
- Banco do Brasil (dois layouts)
- C6 Bank
- Mercado Pago
- Caixa digital
- Itaú
- Cresol
- Nubank
- Cora
- Unicred

O nome do banco no **nome do arquivo tem prioridade** para seleção do perfil. A identificação pelo conteúdo continua como fallback, seguida pelo parser genérico conservador.

## Uso

```bash
python extrato_parser.py "extrato sicredi.pdf"
python extrato_parser.py "extrato stone.pdf" --output saida.xlsx
python extrato_parser.py "pagbank julho.pdf" --detalhado --debug
```

## Excel

A exportação usa **openpyxl** e mantém o padrão definido no projeto:

`Data | Débito | Crédito | Valor | N | Descrição`

- coluna **Valor** contém o valor assinado;
- **Descrição** sempre em letras maiúsculas;
- formato: `#,##0.00;[Red]-#,##0.00;-`;
- datas e valores são células numéricas/reais;
- autofiltro e cabeçalho congelado.

## Arquitetura

1. leitura física do PDF com PyMuPDF;
2. identificação do perfil (nome do arquivo → conteúdo → genérico);
3. estratégia estrutural específica quando há evidência suficiente;
4. fallback genérico conservador;
5. normalização central de datas/`Decimal`;
6. validação por saldos/checkpoints;
7. exportação por `openpyxl`.

Perfis são incrementais: um perfil conhecido melhora a precisão, mas um banco desconhecido não impede a tentativa pelo motor genérico.

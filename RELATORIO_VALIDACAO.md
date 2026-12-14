# Relatório de validação — revisão consolidada

A regressão investigada foi causada pela fragmentação do registro de estratégias entre entregas. Stone/Ton, PagBank/PagSeguro e Sicredi voltaram a estar registrados na mesma versão do motor, junto com os demais perfis validados.

## Casos principais corrigidos

| Perfil | Movimentações | Créditos | Débitos | Validação de saldo |
|---|---:|---:|---:|---:|
| Stone/Ton | 20 | R$ 2.478,46 | -R$ 2.256,35 | 18/18 |
| PagBank/PagSeguro | 76 | R$ 5.474,49 | -R$ 34.878,06 | 3/3 checkpoints diários auditáveis |
| Sicredi | 175 | R$ 137.307,87 | -R$ 131.772,18 | 174/174 |

O Stone fornecido tem a página original 2/4 ausente; o validador não força um encadeamento através dessa lacuna. O PagSeguro fornecido contém uma grande lacuna temporal entre checkpoints visíveis; esse intervalo também não é contado como auditável.

## Regressões adicionais verificadas

Foram executados casos reais de Santander, Sicoob, Bradesco, Banco do Brasil, C6, Caixa, Itaú, Cresol, Nubank, Cora e Unicred na mesma árvore de código.

# Ext-Parser — Fase 3.1 (revisão de integridade)

Base: ZIP da branch `phase-3/ai-recovery-from-phase-2`, commit de origem
`c34ff730c42d9b2486639d7d8580d7c116e2ebbc`. Este pacote é uma revisão local,
não um commit publicado no GitHub. Não requer nova migração do SQLite.

## Alterações

- Perfil Sisprime, incluindo identificação por nome do arquivo ou evidência de conteúdo
  e titular no cabeçalho. Estratégia específica para PDF digital com sete colunas:
  agrupa palavras por linha visual e associa valores às bordas das colunas impressas.
  Não usa descrição da operação para adivinhar débito ou crédito. Preserva ordem,
  documento, descrição, contraparte, valor e saldo; não elimina registros legítimos
  por igualdade de documento ou valor. Não contabiliza saldo inicial/final como lançamento.
- Conciliação decimal do saldo anterior, cada movimentação e saldo final; divergências
  financeiras são registradas como erros de extração. Ausência de evidência, OCR sem
  coordenadas e layouts incompatíveis exigem revisão; sem fallback genérico para Sisprime.
- Exportação XLSX do parser: resultados vazios e valores não finitos sempre bloqueados.
  Bloqueia também por padrão movimentações incompletas, divergências de saldo,
  páginas ausentes/ilegíveis, confiança baixa e alertas da estratégia Sisprime.
  Exportação excepcional de resultado não vazio via `--permitir-revisao` exige ação
  explícita e inclui aba Validação; não significa aprovação contábil. Conteúdo textual
  de origem é gravado como texto, inclusive quando começa com `=`.
  Preservado o layout Data, Débito, Crédito, Valor, N, Descrição.
- Recuperação por IA: preservadas evidência literal, confirmação explícita e verificação
  de moeda. Corrigido fixture do teste de duplicidade para incluir evidência BRL; teste
  separado confirma rejeição de moeda sem evidência. Acrescentada ocultação de CPF/CNPJ
  sem pontuação quando rotulados, nome de titular rotulado, e-mail e contato/chave Pix
  rotulados. A redação é parcial: contrapartes e outros dados podem permanecer;
  revisar integralmente a prévia antes de autorizar envio.

## Validação local

Ambiente: Python 3.13.5; testes executados separadamente conforme CI.

| Suite | Resultado |
| --- | --- |
| `python -m pytest -q tests` | 72 aprovados |
| `python -m pytest -q Escritura_Inteligente/tests` | 12 aprovados |
| Total | 84 aprovados, 0 falhas |
| Sintaxe JS `app.js` e `ai-recovery.js` | OK (Node.js 22) |

PDF real Sisprime (não incluído neste pacote): 14/14 lançamentos; créditos
R$ 43.477,95; débitos R$ 14.786,20; líquido e saldo final R$ 28.691,75;
saldo inicial R$ 0,00; 13/13 transições de saldo; sem blocos descartados.
XLSX gerado e reaberto com conferência de cada data, valor e histórico.
Integração de armazenamento, identificação de PDF renomeado, motor de documentos e
persistência em SQLite temporário: 14 lançamentos, 2 checkpoints, status `reconciled`.
Os 10 novos casos automatizados usam dados sintéticos e não incluem o PDF do cliente.

## Uso e implantação

1. Faça backup dos dados existentes antes de atualizar. Extraia este ZIP em uma nova
   pasta, sem sobrescrever a versão utilizada pelo escritório. Consulte também
   `docs/PHASE_2_LOCAL_RUNBOOK.md` e `docs/PHASE_3_AI_RECOVERY_RUNBOOK.md`.
2. Instale dependências em ambiente virtual (`python -m pip install -r requirements.txt
   -r Escritura_Inteligente/requirements-dev.txt`) e repita as duas suítes acima.
3. Para converter um PDF local: `python extrato_parser.py "extrato.pdf" -o "extrato.xlsx" --detalhado`.
4. Para uso web local, siga `python run_phase2.py` e o runbook de configuração.

## Limitações

Não foram chamadas APIs reais de OpenAI ou Gemini e nenhum documento de cliente foi
transmitido para esses provedores. Os adaptadores foram testados por simulação.
Não foi homologada a interface gráfica completa em navegador/Windows, nem todos os
layouts de todos os bancos. Transpocred e Ambar Bank não ganharam estratégias sem
amostras reais. O perfil Sisprime valida o layout digital fornecido, não garante
variações de layout ou PDFs escaneados. Não há garantia de ausência total de bugs.
Valide em ambiente de homologação antes da substituição da versão em produção.

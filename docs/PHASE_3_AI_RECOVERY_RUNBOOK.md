# Fase 3 — configuração e operação da recuperação por IA

## Estado da implementação

A recuperação é acionada manualmente na página **Extratos PDF**. O parser determinístico da Fase 2 continua sendo executado primeiro. A prévia é local e não realiza chamadas externas. O provedor só é chamado após a confirmação explícita da prévia.

O envio usa somente o texto extraído das páginas selecionadas — não envia o PDF original. O sistema tenta ocultar CPF, CNPJ e identificadores bancários rotulados antes do envio. Essa redação é uma proteção auxiliar, não uma garantia de anonimização: o usuário deve revisar o escopo exibido e considerar que o texto do extrato pode conter outros dados pessoais ou financeiros.

## Configuração de credenciais

As credenciais ficam exclusivamente no ambiente do servidor. Nunca coloque chaves em arquivos JavaScript, HTML, no banco de dados, no repositório ou em solicitações do navegador.

### Windows PowerShell

Defina as chaves na mesma janela antes de iniciar o servidor:

```powershell
$env:OPENAI_API_KEY = "sua-chave-openai"
$env:GEMINI_API_KEY = "sua-chave-gemini"
python run_phase2.py
```

Para habilitar somente um provedor, configure apenas a respectiva chave. O outro ficará indisponível e não será usado como fallback.

### Linux / macOS

```bash
export OPENAI_API_KEY="sua-chave-openai"
export GEMINI_API_KEY="sua-chave-gemini"
python run.py
```

### Modelos opcionais

Os padrões são `gpt-4.1-mini` para OpenAI e `gemini-3.8-flash` para Gemini. Podem ser substituídos por configuração de ambiente:

- `OPENAI_MODEL`
- `GEMINI_MODEL`

Use somente identificadores de modelos habilitados para sua conta e compatíveis com saída JSON estruturada. A aplicação não faz fallback automático para outro modelo ou provedor.

### Limites operacionais

- Até 12 páginas por solicitação (configurável por `ESCRITURA_AI_MAX_PAGES`).
- Até 18.000 caracteres por página (`ESCRITURA_AI_MAX_PAGE_CHARS`).
- Até 180 KiB de payload (`ESCRITURA_AI_MAX_PAYLOAD_BYTES`).
- Até 2 MiB de resposta (`ESCRITURA_AI_MAX_RESPONSE_BYTES`).
- Timeout padrão de 90 segundos (`ESCRITURA_AI_TIMEOUT_SECONDS`).
- Até 16.384 tokens de saída por chamada, como teto do provedor.
- Prévia expira em 10 minutos (`ESCRITURA_AI_PREVIEW_TTL_SECONDS`).

Aumentar limites pode elevar custos e exposição de dados. Faça isso somente após avaliação.

## Fluxo operacional

1. Abra **Extratos PDF e IA** no painel.
2. Selecione empresa e conta bancária; envie um PDF.
3. O sistema armazena o original e executa a extração normal da Fase 2.
4. Selecione somente as páginas com problemas ou dúvidas.
5. Escolha explicitamente OpenAI ou Gemini e clique em **Preparar prévia para IA**.
6. Confira páginas, provedor/modelo, tamanho, categorias, redações indicadas e o texto exato (já redigido) que será enviado. Se mudar o provedor ou as páginas, gere uma nova prévia.
7. Marque a confirmação e clique em **Confirmar e enviar à IA**. Sem essa ação, nenhuma chamada externa ocorre.
8. A proposta só pode ser aceita para revisão se passar pelas validações locais de schema, página, valor, evidência literal e duplicidade com a extração determinística.
9. Ao aceitar, o sistema cria um novo processamento `ai_recovery`. As movimentações ficam marcadas como candidatas e exigem revisão humana. Nenhuma conta contábil é classificada ou aprovada pela IA.

## Dados persistidos

- A prévia guarda páginas selecionadas, referência da extração de origem, hash do payload, manifesto, provedor/modelo e expiração. O texto bruto da prévia não é duplicado no banco.
- A solicitação guarda ator, confirmação, provedor/modelo, hash, estado, metadados de uso quando retornados, resultado estruturado validado, relatório de validação e código seguro de erro.
- O texto de resposta bruto do provedor e as chaves de API não são armazenados.
- Ao aceitar para revisão, candidatos e checkpoints passam a integrar um processamento separado e rastreável no mecanismo de documentos.
- O resultado estruturado contém dados financeiros e permanece no banco local. A política automática de retenção/eliminação ainda precisa ser definida antes de produção.

## Segurança e limitações

- O navegador nunca recebe chaves de provedor.
- Prévia e confirmação passam pela autenticação e pelo token CSRF já usado pela aplicação.
- A autorização verifica documento, lote, empresa e conta bancária do usuário.
- O hash da prévia, o prazo, o provedor e o conteúdo são revalidados antes do envio.
- Uma prévia só pode ser enviada uma vez. A chave de idempotência impede repetição acidental; uma nova tentativa exige nova prévia e nova confirmação. Solicitações que permanecerem em andamento por mais de cinco minutos passam a `provider_outcome_unknown` quando o status é consultado; antes de tentar novamente, confira o painel de uso do provedor para evitar cobrança duplicada.
- Falhas de provedor não acionam outro provedor automaticamente.
- Saídas que não correspondam exatamente ao schema ou não tenham evidência literal são rejeitadas.
- Valores são comparados com valores monetários encontrados no trecho de evidência; a igualdade literal não prova que a interpretação contábil está correta.
- Uma movimentação idêntica à extração determinística é bloqueada para evitar duplicidade.
- O recurso não cria perfis de layout, não executa código gerado e não classifica contas contábeis.
- As chamadas externas podem gerar custos cobrados diretamente pelo provedor. Não há estimativa confiável de custo garantida pela aplicação.

## Testes

Os testes automatizados da Fase 3 cobrem migração v3, prévia sem chamada de rede, redação auxiliar de identificadores, confirmação explícita, validação de evidência, página permitida, duplicidade e colisão com a extração determinística. Testes com credenciais reais são manuais e não devem ser executados no CI.

Antes de usar com documentos reais, configure as credenciais no ambiente local, confirme que as contas dos provedores têm acesso aos modelos selecionados e faça um teste com extrato não sensível. Revise cada resultado contra o PDF original.

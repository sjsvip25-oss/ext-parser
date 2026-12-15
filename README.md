# Fase 6 — Exportação contábil Domínio + XLSX

Consulte [notas da Fase 6](docs/RELEASE_6.md). Instruções de atualização: `LEIA-ME_FASE_6.txt`.

> **Fase 5.0 — redesign premium (homologação):** painel operacional, navegação integrada, importação em lote, revisão agrupada, partidas divididas e prévia autenticada do PDF. Consulte [instalação, novidades e limitações](docs/RELEASE_5.md). Inicie o aplicativo unificado pela raiz com `INICIAR_WINDOWS.bat` ou `python run_phase2.py`. A homologação visual no navegador permanece pendente.

> **Fase 4.0 — inteligência contábil (homologação):** plano PDC versionado, classificação de PDFs conciliados, memória isolada e aprovação auditável. Consulte [guia de instalação e validação](docs/RELEASE_4.md). Inicie a aplicação unificada na **raiz** com `python run_phase2.py` ou `INICIAR_WINDOWS.bat`; Python 3.11/3.12. O restante deste README inclui documentação histórica da aplicação Excel legada.

> **Fase 3.1 — revisão de integridade:** suporte ao layout digital Sisprime, proteção da exportação e melhorias de privacidade. Veja [notas de versão e testes](docs/RELEASE_3_1.md).

# Escritura — escrituração contábil inteligente (v1.4)

Aplicação web local funcional, em português, para aprender regras a partir de extratos classificados e sugerir lançamentos em outros arquivos `.xlsx`. Não substitui o Excel. O projeto é uma primeira versão operacional para avaliação em ambiente controlado, não um serviço SaaS homologado.

## Iniciar no Windows

1. Instale Python 3.10 ou superior (recomendado 3.11/3.12), marcando a opção de adicioná-lo ao PATH.
2. Extraia o ZIP para uma pasta de sua preferência.
3. Execute `INICIAR_WINDOWS.bat`. Ele cria um ambiente virtual, instala as dependências e inicia o servidor local. A instalação inicial precisa de internet.
4. Abra http://127.0.0.1:8765 no navegador. O administrador inicial é `contador`; a senha aleatória é criada em `dados/senha-local.txt`. Abra o arquivo de senha e informe-a na nova página de login. Mantenha a janela do servidor aberta durante o uso.

Alternativamente, no terminal, dentro da pasta do projeto:

```text
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python run_phase2.py
```

No Linux/macOS, substitua a ativação por `source .venv/bin/activate` (e use `python3` para criar o ambiente se necessário).

## Novidade da v1.4 — retomar e remover escriturações

No histórico **Últimas escriturações**, os itens com situação **Em revisão** agora exibem o botão **Continuar revisão**. Ele recupera do banco de dados as movimentações, sugestões, contas de Débito/Crédito e demais dados salvos, abrindo novamente a tela de revisão sem reprocessar o extrato.

O histórico também oferece o botão **Remover**. A remoção exige confirmação e exclui permanentemente o arquivo importado e os registros de auditoria vinculados àquela escrituração. A operação não remove as regras contábeis aprendidas/aprovadas, nem outras escriturações. Faça backup regular da pasta `dados`.

## Novidade da v1.3 — pré-preenchimento da conta bancária

Na opção **Escriturar extrato**, a tela **Revisar lançamentos** agora preenche automaticamente a conta bancária contábil no lado correspondente ao sinal do movimento, mesmo quando a classificação fica **Pendente** ou não existe regra para a contrapartida: valores positivos recebem a conta bancária no **Débito**; valores negativos recebem a conta bancária no **Crédito**. O status da linha não é promovido por causa desse preenchimento.

Esse preenchimento é apenas um valor inicial na revisão. Para aprovar a linha, ainda é necessário informar a conta de contrapartida e selecionar uma decisão. Nada é gravado no Excel sem aprovação. Linhas com fórmulas ou classificações parcialmente preenchidas continuam protegidas, e a conta bancária não é sobrescrita nelas.

## Novidade da v1.2 — Sone e contas individuais

O rodapé do painel e da página de login contém a assinatura **Sone**, no canto direito. A identidade visual e os fluxos anteriores continuam disponíveis.

1. Entre com a conta administrativa `contador` e a senha antiga (ou a senha inicial de `dados/senha-local.txt` em instalação nova).
2. No menu lateral, abra **Usuários**, clique em **+ Criar usuário**, informe um login único e uma senha de pelo menos 12 caracteres. Os logins são tratados sem distinção de maiúsculas e minúsculas.
3. Entregue as credenciais de maneira segura à pessoa. Ela deve entrar no mesmo servidor e alterar sua senha no menu superior. Cada conta começa sem empresas cadastradas.
4. **Sair** encerra a sessão. **Alterar senha** invalida todas as sessões daquela conta. O administrador pode redefinir senhas de usuários comuns e desativar ou reativar suas contas sem excluir seus dados.

A conta administrativa pode gerenciar usuários, mas não possui acesso direto aos dados contábeis de outros usuários. Cada empresa fica vinculada a quem a cadastrou, incluindo contas bancárias, regras, auditoria, importações e downloads. Não há compartilhamento nem transferência de empresas nesta versão. Os registros de auditoria contabilizam o login responsável por cada ação. O administrador que redefine a senha de outra conta tem, naturalmente, a capacidade de entrar nessa conta; mantenha a administração sob responsabilidade de pessoa autorizada.

A autenticação usa senhas com hash PBKDF2-HMAC-SHA256 (600.000 iterações e sal individual), tokens de sessão aleatórios armazenados apenas como hashes no banco, cookies HttpOnly e SameSite=Strict, validade de 12 horas e limitação de tentativas de login. A autorização ocorre no servidor e não depende de esconder botões na interface. A senha inicial em `senha-local.txt` é mantida apenas para compatibilidade; após alterar a senha do administrador, apague esse arquivo antigo com segurança. Ele não é atualizado e não permite recuperação da senha atual.

## Fluxo de utilização

1. Cadastre uma empresa (razão social, fantasia, CNPJ e identificação interna) e sua conta bancária contábil, por exemplo código 8.
2. Escolha **Aprender regras** e importe um extrato que já contém as contas. Confirme a aba, a linha do cabeçalho e as cinco colunas, mesmo quando identificadas automaticamente.
3. Revise as linhas candidatas. Selecione individualmente ou em conjunto as regras que deseja aprender e confirme. Nenhuma nova regra entra automaticamente na base.
4. Escolha **Escriturar extrato** e importe o próximo arquivo. Confirme a estrutura. Revise as sugestões fortes, as intermediárias e os conflitos. Operações desconhecidas permanecem pendentes, mas a conta bancária é pré-preenchida no lado correto: Débito para valores positivos e Crédito para valores negativos.
5. Complete a conta de contrapartida nas linhas pendentes antes de aprová-las. Para uma saída, o crédito deve ser a conta bancária; para uma entrada, o débito. O servidor valida a regra antes de gravar.
6. Aprove os lançamentos desejados. Para criar novas regras, escolha explicitamente **Aprovar + aprender**. Baixe o arquivo com o sufixo `_ESCRITURADO.xlsx` ou o original.
7. Consulte o gerenciador de regras, o histórico e a auditoria no menu lateral. Empresas são arquivadas e regras excluídas logicamente para preservar rastreabilidade.

## Novidade da v1.1 — criar, exportar e importar regras

No menu **Regras contábeis**, selecione a empresa e a conta bancária. Clique em **+ Criar regra**. Informe uma palavra ou expressão, escolha o sinal do valor e a contrapartida. Exemplo: descrição contém `COPEL`, valor negativo, débito `354`, crédito `8` (conta bancária selecionada). A conta bancária é inserida no lado correto automaticamente. Confirme para ativar a regra. Regras manuais podem ser editadas, desativadas, reativadas e excluídas logicamente.

O reconhecimento manual considera palavras inteiras e expressões consecutivas, sem distinção de acentos, caixa e pontuação. Assim, `COPEL` corresponde a `PAGAMENTO CÓPEL 123`, mas não a `SCOPELAR`. O sinal deve coincidir. Não há expressão regular, código executável nem interpretação livre de linguagem natural. Uma regra manual prevalece sobre similaridade aproximada; se duas regras manuais ou uma correspondência exata aprendida e uma manual divergirem, o lançamento fica em conflito, sem sugestão de contas. O indicador 100% indica correspondência do critério, não certeza contábil. A aprovação dos lançamentos permanece obrigatória.

### Exportar e importar texto

**Exportar todas as regras (.txt)** baixa a base da empresa e conta selecionadas, incluindo as ativas, inativas e excluídas, sem nome da empresa, CNPJ, valores de movimentações ou datas de auditoria. Os próprios históricos podem conter informações confidenciais; revise-os antes de compartilhar com uma IA externa. O formato UTF-8 tem uma regra por linha, delimitada por `|`, e um cabeçalho obrigatório:

```text
TIPO|TEXTO|SINAL|DEBITO|CREDITO|STATUS
CONTEM|COPEL|NEGATIVO|354|8|ATIVA
SIMILAR|PIX RECEBIDO CLIENTE|POSITIVO|8|120|ATIVA
```

`CONTEM` = regra manual por palavra/expressão; `SIMILAR` = aprendizado por similaridade. `SINAL`: `NEGATIVO` ou `POSITIVO`. `STATUS`: `ATIVA`, `INATIVA` ou `EXCLUIDA`. Use aspas duplas para textos que contenham `|`; aspas internas devem ser duplicadas. Linhas de comentários iniciadas por `#` e linhas vazias são ignoradas. Quebras de linha dentro de históricos aprendidos são convertidas em espaços na exportação. O arquivo não é um backup completo do banco de dados.

Envie o texto a uma IA, peça para consolidar apenas critérios com as mesmas contas e o mesmo sinal, e solicite a resposta no mesmo formato, sem Markdown. No aplicativo, clique em **Importar regras (.txt)**, cole a resposta ou selecione o arquivo. Clique em **Conferir regras**: serão exibidas as novas regras, duplicadas, inválidas e conflitos de critérios idênticos. Selecione as novas regras desejadas e confirme. Regras sobrepostas com textos diferentes poderão produzir conflitos durante a escrituração. Limites: 4 MB e 10.000 regras por importação. As regras importadas mantêm seu status; regras inativas/excluídas não participam da classificação. A importação é aditiva e nunca sobrescreve ou exclui automaticamente regras antigas. Após testar as regras simplificadas, desative manualmente as regras antigas que forem redundantes. Importação e exportação ficam restritas à empresa e à conta selecionadas.

### Atualizar a versão anterior

Encerre o aplicativo e faça backup da pasta `dados`. Extraia a versão 1.2 em uma pasta nova. Copie a pasta `dados` antiga inteira para a nova pasta do aplicativo antes de iniciar (se usou `ESCRITURA_DATA`, mantenha a mesma configuração). O banco SQLite migra automaticamente o tipo de regra, se necessário, e atribui todas as empresas anteriores (inclusive arquivadas) ao administrador inicial. As regras, contas, extratos, arquivos exportados e histórico permanecem vinculados às empresas originais. A senha anterior é preservada no primeiro início da versão 1.2. Não sobrescreva a pasta `dados` com outra base. Execute `INICIAR_WINDOWS.bat` normalmente.

## Organização e escolhas técnicas

- FastAPI + Python; HTML/CSS/JavaScript responsivo sem dependências de front-end, em vez de React/Tailwind. SQLite local em vez de PostgreSQL, para permitir a instalação simples em uma única máquina.
- `engine.py`: leitura de Open XML, normalização, RapidFuzz, classificação por empresa, conta e sinal; exportação seletiva.
- `app.py`: rotas, autenticação por sessão individual, banco, aprovações transacionais e trilha de auditoria.
- `auth_store.py`: cadastro de usuários, hash de senha, sessões e migração da propriedade das empresas.
- `static/`: interface web, incluindo página de login.
- `tests/`: testes automatizados de integração e integridade. Os dados de testes são sintéticos e não são inseridos na base do usuário.
- `dados/`: criada ao iniciar. Banco, originais, arquivos finais e registros ficam nessa pasta; não são enviados para serviços externos pelo aplicativo.

## Preservação do Excel e critérios de segurança

O exportador não recria a planilha usando uma biblioteca de planilhas. Ele lê o pacote ZIP/Open XML do arquivo original e modifica apenas as células vazias de débito e crédito explicitamente aprovadas. Os demais componentes do pacote são preservados byte a byte. Na aba alterada, a estrutura XML é comparada após reverter as células modificadas. O hash do original é verificado. Fórmulas, células mescladas, valores existentes e outros tipos de destino incompatíveis são bloqueados. O arquivo original é armazenado separadamente.

A implementação suporta arquivos `.xlsx` convencionais, não `.xls`, `.xlsm`, arquivos assinados, criptografados ou protegidos. Limites: 25 MB de upload, 150 MB descompactados e 20 mil movimentações. Não executa fórmulas, macros, conexões externas ou links. O Excel poderá precisar recalcular fórmulas que dependam das contas preenchidas. A validação não substitui homologação de todos os recursos avançados e modelos bancários usados na prática. Não se deve considerar a preservação universal comprovada.

Cabeçalhos são identificados por aliases, com ajuste manual. Linhas de saldo/total, datas ausentes, valores zero/inválidos e dados insuficientes são ignorados e contabilizados na revisão. Datas numéricas podem aparecer como números de série na interface, mas não são alteradas no arquivo. Células de classificação já preenchidas, inclusive linhas parcialmente preenchidas, ficam protegidas nesta versão. Para revisões interrompidas, reimporte o original pelo painel.

Similaridade: normalização de acentos, pontuação, espaços, meses e referências de data; números remanescentes diferentes reduzem a pontuação para evitar confundir identificadores. Correspondências a partir de 94 são fortes, de 80 a 93 intermediárias, abaixo de 80 pendentes. Regras concorrentes a até 5 pontos com contas diferentes geram conflito. Esses valores são heurísticos, não probabilidades de acerto. Regras com o mesmo texto normalizado e sinal não podem ter contas diferentes simultaneamente; o usuário pode atualizar explicitamente a regra anterior ou não aprender a nova. Variações com normalização distinta podem ter regras próprias. Não há IA generativa ou treinamento de modelo estatístico.

## Testes

Instale dependências extras e execute:

```text
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Os onze testes automatizados incluem os seis testes anteriores de escrituração, aprendizado, regras manuais, importação/exportação e preservação do Excel, mais testes de isolamento entre usuários e administrador em todas as rotas contábeis, ciclo de vida de contas/sessões, migração do esquema da v1.1 e página de login/rodapé. Os testes utilizam dados sintéticos. A sintaxe dos dois scripts JavaScript foi validada com Node.js.

## Segurança, backup e próximos passos

A instalação padrão permanece em `127.0.0.1` (somente o computador servidor). Para várias pessoas em computadores diferentes, elas precisam acessar a **mesma instância**, não instalações separadas. Antes de disponibilizar na rede, configure um proxy reverso com HTTPS e acesso restrito; mantenha o servidor de aplicação local e defina `ESCRITURA_SECURE_COOKIE=1` quando o acesso externo for exclusivamente HTTPS. Não exponha diretamente a porta 8765 na internet. A configuração de infraestrutura e a homologação de produção não estão incluídas. Em instalação nova, `ESCRITURA_USER` e `ESCRITURA_PASSWORD` permitem personalizar a credencial administrativa inicial; após a primeira criação do banco de usuários, essas variáveis não substituem as senhas existentes.

Não há criptografia própria do banco; proteja a pasta e o computador, use criptografia do disco e restrinja o acesso de sistema operacional a terceiros. A trilha de auditoria não é imutável contra um administrador do computador. O isolamento por login não protege contra pessoas com acesso direto ao banco de dados ou ao servidor.

Para backup manual, encerre o servidor e copie toda a pasta `dados` para armazenamento seguro. Para restaurar, encerre o servidor e recoloque a cópia. Arquivamento lógico mantém originais e histórico; não é eliminação irreversível nem política automática de retenção. Não há backup automatizado nesta versão.

Antes de produção: testar extratos reais representativos, homologar arquivos avançados, avaliar PostgreSQL e concorrência para uma equipe maior, configurar TLS, gestão de segredos, política de retenção e descarte, backups automáticos testados, revisão de segurança e desempenho. O aplicativo não foi instalado no computador do usuário nem publicado na internet.

A sintaxe JavaScript foi verificada com Node.js. A tentativa de teste interativo com Chromium foi bloqueada pela política de navegação do ambiente de desenvolvimento (`ERR_BLOCKED_BY_ADMINISTRATOR`); por isso, a navegação visual completa ainda requer validação no computador de instalação. Os testes de integração HTTP foram executados com sucesso via TestClient.

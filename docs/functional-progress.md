# Progresso funcional do Kairos

## Triagem de fronteiras em 31/10/2026

O PR #125 está integrado em `08b213f`, com CI da main, Sonar, deploy,
readiness e smoke aprovados. O checkout do Komodo foi conferido; os módulos
Python instalados coincidiram com a revisão. As seções anteriores abaixo
preservam seus estados históricos.

A continuidade autorizada é a triagem de arquivos/configuração/credenciais,
em `fix/triagem-fronteiras-arquivos`. Foram reproduzidos defaults indevidos
para configuração existente não regular e exposição de conteúdo em
diagnósticos do loader. A correção e os limites dos três fluxos estão no
[relatório](superpowers/reports/2026-10-31-fronteiras-arquivos.md).
Revisão independente sem achados e CI local integral aprovados: 4.272 testes
Python e 6.571 subtestes, 33 testes na imagem e 26 testes Docker offline.
O smoke específico do loader instalado também passou. A integração deste
lote deve ser conferida no PR da branch; o relatório delimita as evidências.
A curadoria permanece sem escopo escolhido.

## Retomada em 31/10/2026

O PR #124 foi integrado em `aa1200e`, com CI, Sonar e deploy confirmados no
[fechamento do PR](https://github.com/Patricia7sp/kairos/pull/124). A frente
pendente é o ajuste de escopo do Sonar local, preservado em
`fix/sonar-escopo-local` e alinhado a essa main.

A revisão independente encontrou um caso em que `GIT_DIR` externo junto de
`GIT_WORK_TREE` apontando à raiz local atribuía a análise ao SHA errado. O
caso foi reproduzido antes da correção. A análise agora recusa overrides de
árvore/metadados/índice; worktrees vinculadas descobertas normalmente continuam
válidas. A validação integral da árvore final está em andamento, sem exportação
Sonar local. O recorte segue para PR em rascunho; merge/deploy não fazem parte
desta etapa.

## Frente atual em 29/10/2026

A continuidade retoma o ajuste do Sonar local em `fix/sonar-escopo-local`.
`scripts/ci.sh` gera cobertura, mas só exporta uma análise quando recebe
`--sonar-pr N` ou `--sonar-main`, com scanner e token disponíveis. A seleção
vincula destino e revisão a um checkout limpo; HEAD destacado, metadados de
outro checkout e branch incompatível recusam a análise. Arquivos novos são
verificados mesmo quando a configuração do Git os oculta no status habitual.
O token continua no ambiente e o workflow remoto mantém seu comportamento.

O ajuste segue para validação integral e PR em rascunho, sem exportação Sonar
local nem merge/deploy nesta etapa. A revisão independente não encontrou
achados; as regressões focadas passaram com 32 testes e 7 subtestes.
Segurança e confiabilidade do backlog Sonar continuam antes da curadoria
de skills; os checkpoints históricos abaixo preservam seus escopos e datas.

## Frente atual em 28/10/2026

`/learn` no Chat da CLI foi integrado pelo
[PR #121](https://github.com/Patricia7sp/kairos/pull/121), em
`f474368b2b34bd630388fb1d29d550dad9b0dfd4`, e implantado pelo
[CI pós-merge](https://github.com/Patricia7sp/kairos/actions/runs/40573120438).
O modelo propõe uma skill, o usuário revisa o conteúdo integral e confirma
`criar NOME`; o serviço publica com origem `user`, ledger e rollback existentes.
Uma criação por turno, prompt transitório e ferramenta exclusiva preservam
os limites do [desenho](superpowers/specs/2026-10-26-learn-cli-design.md).
Propostas revogadas retornam erro público; falhas com estado incerto preservam
o diagnóstico e o ID candidato, sem inventar ausência de criação.

A suíte local completa passou com 4.208 testes e 6.551 subtestes; a main
teve 4.205 testes e 6.551 subtestes aprovados. Imagem, sessões Docker,
frontends, lint, lockfile, recall e deploy passaram. A árvore integrada é
idêntica ao HEAD revisado. Em 28/10, os 337 módulos Python rastreados de
produção coincidiram por SHA-256 na aplicação e no broker; ambos estavam
healthy. O smoke direto respondeu `status: ok`. Evidências e limites no
[fechamento de /learn](superpowers/reports/2026-10-28-fechamento-learn-cli.md).

O fechamento documental anterior foi integrado pelo PR #118 (`83e8c92`).
O PR #120 (`f106ba8`) validou os padrões reais dos limites de execução.
O índice automático do PR #119 permanece integrado, inclusive no interativo,
com snapshot positivo fixo e leitura sob demanda por `skill_view`.

A continuidade escolhida em 28/10 é segurança e confiabilidade do Sonar,
seguida por curadoria de skills. O inventário da análise `f474368` contém
1.060 apontamentos abertos: 987 de manutenção, 45 classificados como
vulnerabilidades e 28 como bugs. Os 73 alertas de segurança/confiabilidade
exigem confronto com as guardas e reprodução; a classificação do scanner
não comprova um defeito. O Quality Gate aprovado da main e os zero
apontamentos do PR são resultados de escopos diferentes desse backlog global.

O MVP de `/learn` cobre conversa ativa e pedido. Diretórios/URLs, edição por
modelo, telemetria, curadoria, workflows duráveis e hub continuam pendentes.
Aceites com provedores reais e política organizacional em produção ficam
separados dos testes controlados. Ollama permanece adiado.

## Checkpoint integrado anterior — 25/10/2026

O reuso do ledger foi integrado e implantado em `8902010`. Os checkpoints abaixo
preservam suas datas e evidências; o estado atual está consolidado na seção inicial.

## Continuidade em 25/10/2026

| Entrega | Integração confirmada |
|---|---|
| Hooks de stream de plugins | PR #89, `6f99912` |
| CLI com ferramentas/MCP e autenticação compartilhada | PR #90, `841f1a5` |
| Workspace restrito e autorização explícita de scripts | PRs #92/#93, `51ef540`/`52e0de0` |
| Consumo explícito, categorias e catálogo de skills | PRs #94–#96, até `0463a5c` |
| Autoria manual, histórico e rollback | PR #97, `0cefc78` |
| Administração MCP e remoção segura | PRs #98/#99, `7de35ca`/`c77c92c` |
| A1: identificação sem escrita | PR #102, `33b6e77`; registro no #103 |
| A2: adoção/revogação com linhagem | PR #104, `d730822` |
| Backup SQLite e diagnóstico | PRs #105/#107, `7ba1e6c`/`185440e` |
| Sonar consultivo com cobertura de subprocessos | PR #106, `96fb3c9` |
| B1: continuidade de proteção organizacional | PR #108, `f9f9a6d` |
| Promoção preserva instalação e quarentena; migração explícita v10 documentada | PR #111, `74fba82`; fecha #110 |
| B2: publicação coordenada, recuperação, manifesto e backup v11 | PR #114, `da7c58c` |
| Backup com API síncrona e correção S7493 | PR #115, `b7346ad` |
| Reuso transacional de registros do ledger, mantendo as validações | PR #117, `8902010` |
| Índice automático de skills na CLI e no interativo | PR #119, `224532e` |

A B2 foi integrada e implantada pelo [PR #114](https://github.com/Patricia7sp/kairos/pull/114).
Sync e promoção usam o coordenador com lock, journal e recuperação por ID;
confirmações de manifesto e limpeza são independentes. O schema v11 está em
produção. Histórico, inventários e restore não concedem autoria ou autoridade.
A implantação preservou os arquivos protegidos e o histórico, com backup e
ensaio de restauração/migração verificados.

O [PR #115](https://github.com/Patricia7sp/kairos/pull/115) tornou o backup
síncrono e resolveu S7493. O [CI da main 308](https://github.com/Patricia7sp/kairos/actions/runs/40046906636)
concluiu onze jobs aprovados, incluindo deploy: 4.061 testes e 6.502 subtestes
unitários; 32 testes e 26 subtestes na imagem. A análise Sonar do merge
confirmou Quality Gate OK e confiabilidade nova A. Aplicação e broker healthy,
fontes instaladas conferidas, backup sintético pelo CLI e smoke aprovados;
banco íntegro no schema 11. Evidências e limites no
[fechamento B2/backup](superpowers/reports/2026-10-24-fechamento-b2-backup.md).

A [#109](https://github.com/Patricia7sp/kairos/issues/109) foi atendida no
recorte aprovado pelo [PR #117](https://github.com/Patricia7sp/kairos/pull/117).
A baseline v9/v10/v11 e as rodadas reprovadas permanecem preservadas. A rodada
controlada do candidato corrigido passou: ganho mediano de 11,5077%, melhora
nos três pares de 120, reconstruções 903 → 775 e 20 validações intactas.
O memo só vive nos callbacks transacionais próprios de `prepare`/`finish`;
nenhuma revalidação de política ou identidade foi retirada.

O [CI da main #313](https://github.com/Patricia7sp/kairos/actions/runs/40153981766)
concluiu verde, incluindo deploy no Komodo. Aplicação e broker recriados e
healthy; checkout e fontes implantadas conferidos; smoke direto aprovado.
O Sonar confirmou Quality Gate OK para `8902010`, com 95,8% de cobertura nova
no período da main. Provas e limites no
[fechamento do ledger](superpowers/reports/2026-10-25-fechamento-ledger.md).

O índice automático foi entregue posteriormente pelo PR #119, conforme o
fechamento atual acima. `/learn`, curadoria e workflows duráveis continuam
pendentes; a recomendação de continuidade não aprova novos comportamentos.
Ollama permanece adiado.
Instalar política em produção e isolar adulteração pelo mesmo UID não fazem
parte destas entregas.

## Mandato e critérios

Continuar autonomamente, com prioridade para Chat, Sessões, Modelos e Provedores.
Validar implementação, integração e comportamento externo separadamente. Preservar
credenciais, conversas, escolhas de modelo e identidade própria do Kairos. Ollama
operacional continua adiado conforme decisões anteriores.

## Implementações deste ciclo

- [x] OpenRouter: teste de conexão autentica em `/api/v1/key` antes do catálogo público.
- [x] Chat: parâmetros canônicos imutáveis são convertidos em JSON no limite HTTP de
  seis adaptadores; objetos aninhados deixaram de derrubar a transmissão.
- [x] OpenAI Responses: `max_tokens` canônico é traduzido para `max_output_tokens`.
- [x] Falha de privacidade OpenRouter: erro `policy` com mensagem fixa em português;
  leitura limitada a 16 KiB, sem repassar conteúdo ou segredos do upstream.
- [x] Credenciais: remoção de chave principal no cofre e metadados, preservando as
  demais entradas; credenciais externas são somente leitura. Remoção e gravação
  compartilham lock e rollback. Metadados inválidos são rejeitados antes da troca.
- [x] Sessões: respostas atrasadas não substituem a seleção atual; listeners são
  descartados; transcrições completas são escapadas e exportáveis. Histórico
  preserva nomes de ferramentas e mensagens compactadas. Tags nulas não causam
  aplicação parcial de outras alterações. Sessões de runtime abrem o runtime.
- [x] Ferramentas: tela consulta inventário real, com busca, filtros, requisitos e schemas.
- [x] Busca web: resultados têm título, URL e resumo; conteúdo inesperado, desafio de
  acesso e respostas excessivas são falhas explícitas, não sucesso fictício.
- [x] Ajustes: temperatura e limite de tokens persistidos atomicamente, com remoção
  explícita de preferência, validação e uso nos turnos seguintes.
- [x] Status, capacidades, perfis de roteamento e uso vêm de configuração, catálogo,
  runtime observado e contabilidade persistida. Não se inventam modelo, capacidades,
  gateway ativo, totais de custo desconhecidos nem série diária inexistente.
- [x] CLI `model`: show/list/refresh/set/test usam o gateway e a configuração canônica;
  configuração preservada em seleção inválida; atualização servida do cache sinaliza
  falha, teste de conexão não promete geração.

## Validação e evidências

- CI local anterior à adição da CLI model: **1.842 testes Python + 5.571 subtestes**,
  **134 Web**, **17 TUI**, **18 desktop**; typescript, Ruff, shellcheck e lock passaram.
  Codex **0.153.4** necessário nos testes de compatibilidade. O 0.154.0 instalado no
  PATH do usuário causa duas reprovações esperadas; não alteramos essa instalação.
- Navegador Chromium em 390/900/1400 px, aplicação FastAPI real e upstream controlado:
  ajustes chegam ao payload HTTP; Chat, custo/histórico após reload, exportação de
  transcrição longa, arquivar/desarquivar, tags e navegação para Chat funcionam.
  Ferramentas e todas as rotas principais carregam; sem erro JS ou overflow.
- Revisão independente: duas falhas corrigidas (troca parcial da chave e limite de
  tokens OpenAI). Segunda revisão sem bloqueadores; 37 testes direcionados passaram.
- Primeira imagem Docker construída. Revalidação final/entrega registradas abaixo.
- Relatórios locais: `/tmp/kairos-functional-{ci,browser,build}.log`,
  `/tmp/kairos-functional-browser.json`. São artefatos temporários, não a única fonte
  de continuidade; este arquivo registra os resultados relevantes.

## Privacidade OpenRouter: diagnóstico corrigido e decisão vigente

O Kairos envia `data_collection: "deny"` por padrão. A usuária confirmou que quer
manter essa proteção contra provedores que possam usar conversas para treinamento.
Autenticação e catálogo do modelo `nvidia/nemotron-3-ultra-550b-a55b:free` funcionam,
mas o endpoint testado retorna 404 quando essa restrição está presente.

A comparação direta registrada abaixo confirmou geração HTTP 200 ao omitir somente
a restrição; portanto, atribuir o problema genericamente à conta estava incorreto.
O teste não autoriza relaxar a proteção. O fluxo protegido desse modelo continua
sem geração bem-sucedida validada. Não alterar conta, padrão ou modelo silenciosamente.
Essa incompatibilidade não bloqueia o trabalho nas funcionalidades independentes.

## Inventário restante, sem herdar conclusões do README antigo

- Chat: busca web opcional e ciclo real de ferramentas implementados no novo lote,
  validado conforme aceite abaixo. Arquivos/terminal continuam no Agent Runtime isolado. Outras
  ferramentas não estão habilitadas pelo Chat.
- Cron operacional foi implementado no lote seguinte, descrito abaixo. Notepad
  por job foi implementado no lote descrito ao final deste documento. Blueprints
  e entrega externa seguem pendentes. Monitores de fonte foram
  implementados no lote descrito ao final deste documento. Limites finitos recorrentes
  estão publicados via PR #28.
- `/api/logs` real e aposentadoria explícita de `/api/env` implementados no lote
  de registros abaixo, já publicado via PR #27. `/api/cron/jobs` usa armazenamento real.
- A CLI declara **50 comandos** e tem handler para todos (teste de superfície).
  O recorte "CLI honesta" (2026-09-20, descrito adiante) converteu os que
  alegavam sucesso sem efeito em **recusa barulhenta (69)**; `uninstall` ficou
  fail-closed (`--yes`; recusa em container). Nenhum comando mantém estado
  fabricado.
- Registry canônico possui oito provedores: anthropic, custom, deepseek, gemini, groq,
  ollama, openai e openrouter. Não confundir isso com os 36 previstos originalmente.
- Gateway tem protocolo de adaptadores/entrega, mas não integra as 23 plataformas
  previstas originalmente. Credenciais externas e testes reais serão necessários.
- TUI/desktop, MCP, plugins, perfis isolados e gerenciamento de skills precisam de
  aceite operacional específico; suas suítes unitárias não certificam uso completo.

## Próxima sequência

1. Retomar um recorte explícito das pendências de CLI ou cron descritas no checkpoint.
2. Implementar e validar o fluxo real, incluindo persistência e recuperação de falha.
3. Registrar entrega e aceites separados dos bloqueios externos, mantendo a proteção
   de privacidade e a preservação de dados.

## Verificação final do lote — PR #24

- Commit funcional: `76bb36b`. CI local final: **1.846 testes Python e 5.573
  subtestes**, **134 Web**, **17 TUI**, **18 desktop**; todos os checks de
  `scripts/ci.sh --fast` passaram. Imagem Docker: **22 testes de integração
  passaram**, incluindo o ciclo de vida s6 com imagem auxiliar, sem skips.
- Aceite externo com aplicação candidata, HTTP e WebSocket reais em armazenamento
  descartável: autenticação e catálogo passaram; a recusa de privacidade chegou
  como `turn_error`/`policy`, sem queda de socket. API de histórico retornou 200;
  seleção preservada e mensagens persistidas. Isso valida o caminho de erro,
  **não** geração bem-sucedida.
- A primeira CI remota aprovou oito jobs e reprovou o teste de prazo de cancelamento:
  o limite de 280 ms incluía persistência SQLite posterior ao prazo de RPC de 200 ms.
  Reproduzido introduzindo 120 ms de latência na gravação. O teste agora observa os
  orçamentos reais das duas esperas, mantém persistência real lenta e usa somente
  um limite de proteção contra travamento. Mutação reiniciando o prazo foi detectada;
  os 29 testes do serviço de runtime passaram. Nenhuma mudança no código de runtime.
- PR: https://github.com/Patricia7sp/kairos/pull/24. Não registrar merge ou deploy
  como concluídos até conferir os respectivos resultados.

## Entrega confirmada — 2026-09-12

- PR #24 integrada em `74c3f31`, após os **nove jobs da CI remota passarem**.
- Implantada a imagem `kairos:functional-validation` da revisão `dc4554c`;
  comparação dos arquivos de aplicação alterados conferiu o conteúdo publicado.
- Backup privado `20260912T143602Z` restaurado em volume descartável: **4.258
  arquivos comparados**, SQLite íntegro, **18 sessões, 56 mensagens, 16 turnos
  runtime, 10 checkpoints e 2 baselines**. Digests e marcadores restaurados.
- Aplicação e broker saudáveis após manutenção; imagens do broker/worker preservadas.
  Reinicialização para backup precedeu a implantação exclusiva da aplicação.
- Aceite publicado em Chromium, 390/900/1400 px: ajustes, ferramentas, sessões,
  modelos, provedores, visão geral e compositor carregam; filtro de ferramentas
  funciona; sem erro JS ou overflow. Seis APIs autenticadas retornaram 200.
- Comparação pós-implantação: configuração, metadados de autenticação, token Web e
  login dedicado do runtime inalterados; contagens de sessões/mensagens/turnos iguais
  ao backup. Aceite no navegador foi somente leitura, sem alterar preferências.
- Evidências: `/tmp/kairos-functional-{deployment,production-browser,preservation}.json`;
  registro de implantação também no diretório privado do backup.
- O bloqueio OpenRouter descrito acima permanece; não houve nova geração bem-sucedida.

## Continuidade — cron operacional

Iniciado o próximo lote em `feat/operational-cron`, a partir da main integrada.
Objetivo: substituir listagem e tick fixos por armazenamento durável, execução real,
administração e histórico. Sem criar jobs na instalação da usuária durante testes.


## Cron operacional — implementação e validação local

- Jobs JSON validados antes de leitura/escrita, criação once/interval/cron,
  pausa/retomada/exclusão e histórico persistido. Migração v3 adiciona `executions`
  ao banco canônico, com restrição de estados e trigger de imutabilidade terminal.
- Claim com ocorrência única no ledger antes de avançar JSON e executar o turno.
  Lock por volume mantido durante todo o tick; backlog colapsado e `once` esgotado
  não repetido. Interrupção sem conclusão observada é `unknown`, nunca sucesso.
- Integração com serviço canônico de interação, ticker Web de 60 segundos, limite
  de 300 segundos por turno; desligamento fecha stream e serviço mesmo se o journal
  falhar. CLI e API autenticada usam o mesmo armazenamento. Nova tela nativa.
- Revisão independente encontrou e permitiu corrigir cancelamento engolido,
  agenda inválida aceita, orçamento esgotado ignorado e campo repeat incompleto.
  Regressões incluem kill de processo real, concorrência, crash entre JSON/SQLite,
  timeout, cleanup com erro de persistência e histórico terminal imutável.
- Primeiro aceite em Chromium: ticker real disparou um turno com upstream controlado,
  resposta salva e recuperada após reload, exclusão preservou histórico. Inspeção
  visual encontrou controles ocultos exibidos por CSS; corrigidos para o aceite final.
- A primeira CI local apontou apenas duas expectativas desatualizadas da árvore CLI,
  ajustadas para os três novos subcomandos. As 57 regressões e 165 subtestes passaram.
  Verificação completa final e entrega serão registradas após confirmação.
- Manual e limites: [Agendamentos](agendamentos.md). Nenhum job foi criado na
  instalação de produção da usuária durante os testes.

## Verificação final do lote de cron

- CI local completa: **1.876 testes Python + 5.575 subtestes**, **136 Web**,
  **17 TUI**, **18 desktop**, tipos, Ruff, shellcheck e lock passaram. Codex 0.153.4.
- **22 testes de integração da imagem passaram**, sem skips.
- Aceite final em Chromium: ticker real de um minuto executou exatamente um request
  ao upstream controlado, com modelo correto e transcript persistido após reload;
  exclusão preservou o histórico. 390/900/1400 px, campos inativos ocultos, sem erros
  JS e sem overflow; capturas inspecionadas após terminar a transição de layout.
- Revisão independente final: sem bloqueador no escopo documentado.
- Evidências locais: `/tmp/kairos-cron-{final-ci,image-tests,browser-final}.log` e
  `/tmp/kairos-cron-browser.json`. Entrega remota ainda depende de seus checks.

## Entrega confirmada do cron — 2026-09-12, 15:03 UTC

- PR #25 integrada em `1b5e317`, após **nove checks remotos aprovados**:
  https://github.com/Patricia7sp/kairos/pull/25. Revisão de implementação `d5bf5c2`.
- Imagem publicada `sha256:2a06c5e4ec3e9b21365ab7d39f6ebffa2f512ce4399fc0d7419336c1df49e0e3`.
  Conteúdo dos arquivos alterados conferido contra o código integrado.
- Migração v2→v3 ensaiada sobre cópia do backup real: nove tabelas canônicas com
  conteúdo idêntico, SQLite íntegro, migração idempotente e zero execuções criadas.
- Backup final `20260912T150222Z` restaurado em volume descartável: **4.260 arquivos**
  comparados, 18 sessões, 56 mensagens, 16 turnos runtime, 10 checkpoints e 2 baselines.
  Todos os digests e marcadores de continuidade conferidos.
- Aplicação e broker saudáveis; imagem e processo do worker preservados. O verificador
  de implantação falhou ao comparar a lista de mounts sem normalizar a ordem.
  Destinos, fontes, permissões e porta foram conferidos independentemente contra a
  configuração inalterada; verificador corrigido para comparar por destino.
- Aceite publicado em Chromium, 390/900/1400 px: agendamentos, ajustes, ferramentas,
  sessões, modelos, provedores, visão geral e compositor sem erro JS ou overflow.
  Nove APIs retornaram 200, incluindo runtime `ready`, scheduler ativo sem erro e
  lista de jobs vazia. Nenhuma criação/alteração de job em produção durante o aceite.
- Comparação após implantação: cinco arquivos protegidos, incluindo cofre criptografado,
  configuração, metadados de auth, token Web e login do runtime, permaneceram idênticos;
  18 sessões, 56 mensagens e 16 turnos preservados. SQLite íntegro.
- Auditoria local: `/tmp/kairos-cron-{deployment,production-browser,preservation}.json`;
  registro de implantação também salvo junto do backup privado.

## Ponto de retomada

Código integrado e publicado até `1b5e317`; PRs #24 e #25 entregues. Este registro
final foi acrescentado no arquivo local de progresso após o aceite publicado.

O escopo funcional integral permanece aberto. Próximos trabalhos independentes:
laço de ferramentas no Chat com as permissões adequadas, blueprints do cron,
comandos CLI ainda ausentes, APIs de ambiente/logs, aceite operacional de
MCP/plugins/skills/TUI/desktop e conectores externos. Não reutilizar os checkmarks
históricos do README como prova de funcionamento completo.

O diagnóstico de privacidade desse aceite foi corrigido pela comparação abaixo.
A decisão vigente da usuária já foi recebida: preservar `data_collection: deny`.
Não há confirmação pendente para continuar as tarefas independentes.

## Correção do diagnóstico OpenRouter — comparação direta em 2026-09-12

A atribuição anterior do bloqueio à política da conta estava incorreta/incompleta.
Uma comparação direta, com a mesma chave e `nvidia/nemotron-3-ultra-550b-a55b:free`,
confirmou:

- Com `provider.data_collection="deny"` (padrão injetado pelo Kairos): HTTP 404,
  mensagem `No endpoints found matching your data policy (Free model training)`.
- Omitindo somente `data_collection`, preservando `require_parameters=true` e
  `allow_fallbacks=true`, e respeitando os padrões da conta: **HTTP 200, com resposta**.

Portanto, a conta aceita esse modelo; a restrição adicional da requisição do Kairos
é a causa reproduzida. Não recomendar mudança na privacidade da conta nem tratar
uma resposta da usuária sobre essa mudança como pré-requisito para corrigir a
integração. O código atual impõe `deny` em `OpenRouterRoutingPolicy` quando a opção
não foi definida. A proposta inicial de omitir a preferência por padrão foi substituída pela
instrução posterior da usuária: manter `deny`.

Teste com prompt sintético mínimo, volume original e passphrase montados somente
para leitura, cofre copiado para diretório temporário privado. Nenhuma alteração de
conta, configuração persistida ou histórico da usuária. Evidência:
`/tmp/kairos-policy-comparison.json`. A geração direta foi bem-sucedida; o fluxo
padrão do Kairos continua aplicando a restrição por decisão explícita da usuária.


## Decisão vigente da usuária — proteção de privacidade preservada

A usuária confirmou que considera importante a restrição contra uso das conversas
para treinamento. **Manter `data_collection: "deny"` como padrão do Kairos.**
Essa decisão substitui a proposta anterior de omitir a preferência por padrão.
Recusas explícitas também permanecem obrigatórias. Não relaxar a política nem
fazer fallback para outro modelo silenciosamente para obter uma resposta.

O diagnóstico fica separado da decisão: a conta aceita a geração sem essa
restrição, mas esse teste não autoriza removê-la do Kairos. A incompatibilidade do
endpoint do modelo gratuito com a preferência protegida deve ser explicada na UI.
A continuação segue nas tarefas independentes, com testes externos limitados a
requisições que respeitem a política vigente.

Novo lote: busca web opcional no Chat, ciclo de ferramenta real com histórico e
contabilidade de todas as chamadas, e indicação clara da política OpenRouter.


## Novo lote — Chat com busca web e proteção preservada

Implementação em `feat/chat-search-privacy`, validada localmente. Integração e
publicação registradas no próximo checkpoint. Plano: `2026-09-12-chat-web-search.md`.

- Busca desligada por padrão; Web lembra a escolha por conversa nesta aba/navegador.
  CLI `chat`/`run` aceita `--web-search`. Campo separado de parâmetros do provedor.
- Somente `web_search` é anunciada/executada, com schema estrito, consulta até 2.000
  caracteres, 1–5 fontes, argumentos até 16 KiB, saída JSON até 32 KiB e timeout 15 s.
  Consulta vai ao DuckDuckGo; resultados externos são tratados como não confiáveis.
- Ciclo persiste respostas do modelo/resultados e reutiliza modelo, credencial e
  parâmetros congelados. Até quatro rodadas de execução/oito chamadas, depois pode
  haver resposta final sem ferramentas. Erro explícito para recurso desligado/limite.
  Desde 2026-12-26, pedir mais de 5 fontes é ajustado a 5, e chamadas além da oitava são
  recusadas uma a uma, sem encerrar o turno: o modelo responde com o que já obteve.
- Consumo por rodada registrado sem duplicação, incluindo chamada interrompida;
  total acumulado separado do custo de cada resposta. Cancelamento durante gravação
  conclui transcript+contabilidade. Interrupção da busca/crash deixa resultado seguro
  no histórico e não repete o efeito ao reabrir.
- Identificadores locais repetidos em novas rodadas são legítimos em Gemini/Ollama;
  não são confundidos com evento duplicado dentro da mesma resposta do provedor.
- Web mostra fontes, resultados e erros escapados; contexto conserva custo acumulado
  após reload e sinaliza resposta interrompida. Privacidade explica treinamento e
  indisponibilidade de endpoints sem atribuir indevidamente a falha à conta.
- Aceite Chromium com app/WS/SQLite/adaptador reais e HTTP externo controlado passou:
  busca ligada/desligada/erro/política, seis chamadas preservando modelo e `deny`,
  histórico, custo acumulado, preferências, 390/900/1400 px, sem erro JS ou overflow.
  Relatório `/tmp/kairos-chat-search-browser.json`; repetido com código congelado.
  Uma conversa produziu 42 tokens/duas chamadas e custo acumulado US$ 0,000108,
  preservado após reload. Nenhuma chamada ao modelo real nesse aceite controlado.
- Busca externa real, isolada do histórico da usuária: consulta sintética retornou
  três fontes, incluindo docs.python.org. `/tmp/kairos-chat-search-live-search.json`.
- CI intermediária: 1.929 Python + 5.575 subtestes, 142 Web, 17 TUI, 18 desktop,
  lint/typecheck/shell/lock passaram. Depois foram acrescentadas correções e testes
  de cancelamento/persistência; nova verificação integral pendente de código final.
- Revisão independente encontrou e guiou correções de contabilidade interrompida,
  janela de cancelamento durante gravação e IDs locais reutilizados. Preservação de
  `thoughtSignature` do Gemini em chamadas de função foi implementada e validada.

Próximo lote identificado: diário operacional real e limitado para serviços, CLI
`logs`, API e UI nativa. `/api/env` é rota legada sem consumidor atual; não recriar
editor de segredos. Auditoria local: `/tmp/kairos-next-env-logs-audit.md`.


### Aceite final do lote de busca — 2026-09-12

- Código congelado: **1.939 testes Python + 5.575 subtestes**, **145 Web**, **17 TUI**,
  **18 desktop**. Ruff, formatação, typescript, shellcheck, recall e lock passaram.
  Log `/tmp/kairos-chat-search-ci-frozen.log`, Codex de teste fixado em 0.153.4.
- Imagem construída e testes Docker completos: **22 testes + 23 subtestes**,
  incluindo stub s6 derivado da imagem atual. Não houve skips nessa execução Docker.
- Revisão final independente sem bloqueadores após corrigir também perda de lease:
  executor que perdeu ownership não grava marcador nem repara histórico; o sucessor
  recupera chamadas pendentes ao assumir. Contabilidade da chamada anterior permanece.
- Gemini mantém assinatura opaca por functionCall e nomes por rodada com IDs locais
  repetidos. HTTP controlado cobre rodadas paralelas/sequenciais e SQLite reaberto;
  serializer público e repr não expõem a assinatura. Ollama foi validado no limite
  HTTP controlado; aceite operacional de um servidor Ollama continua adiado.
- Assinaturas Gemini de partes de texto/imagem estão fora desse contrato. Chamadas
  pagas/live Gemini não foram realizadas; não confundir teste de wire com aceite externo.
- Navegador final passou com o código congelado; fixture encerrada e porta 9137 livre.
- Artefatos: `/tmp/kairos-chat-search-{ci-frozen,build-frozen,container-final,browser-final}.log`,
  `/tmp/kairos-chat-search-final-review.md` e JSON do navegador/busca externa.


### Publicação do lote de busca — PR #26

- PR #26 integrado: `10d248294a3cd1c778c21efcb04ce80f6a79e008`; código revisado
  `66e6789c8a790f09d510711319a70237533d1679`. Nove checks remotos passaram.
- Imagem publicada: `sha256:4e664bf5963a04c4e220fbd62f07a33d99b87d6a8327187913085f96818e617b`.
  Aplicação e broker saudáveis; imagem/contêiner do keeper preservados.
- Backup privado restaurado/conferido antes do deploy: `20260912T155959Z`, 4.261
  arquivos, integridade SQLite e digests de checkpoints/baselines validados.
- Aceite publicado em Chromium: nove APIs 200, runtime ready, scheduler ativo,
  compositor pronto, busca desligada por padrão e explicação de treinamento visível;
  390/900/1400 px sem erro JS ou overflow. Nenhuma geração nem mutação de dados nesse
  aceite de produção.
- Cinco arquivos protegidos permaneceram idênticos; 18 sessões, 56 mensagens,
  16 turnos de runtime, 10 checkpoints e duas baselines preservados.
- Relatórios `/tmp/kairos-chat-search-{deployment,preservation,production-browser}.json`;
  evidência da implantação também salva no diretório privado do backup.
- Notas locais anteriores, já incorporadas ao PR, foram preservadas adicionalmente
  no stash `Kairos prior delivery notes preserved before PR26; incorporated in 66e6789`.

## Continuação em curso — eventos operacionais

Worktree `.worktrees/service-events`, branch `feat/service-events`, base `10d2482`.
Plano `docs/superpowers/plans/2026-09-12-service-events.md`. Módulo de diário passou
65 testes e revisão independente; Web/API/CLI e produtores de Chat/busca/cron
estão implementados. Aceite inicial em Chromium passou, incluindo ticker cron real,
igualdade API/CLI, filtros, refresh/reload e três larguras sem erros JS/overflow.
Revisão de integração exigiu distinguir chamada de turno, falha de cancelamento e
retirar escrita síncrona do event loop. Correções e validação final em curso;
publicação deste lote ainda pendente. Manual: [Registros](registros.md).
O escopo funcional integral permanece aberto; a proteção `data_collection: deny`
permanece vigente.


### Verificação do lote de registros operacionais

- Diário durável e limitado, catálogo fixo sem conteúdo sensível, rotação e leitura
  segura compartilhada por API autenticada, CLI `logs` e tela Registros. `/api/env`
  foi aposentado com HTTP 410 e indicação do fluxo existente de provedores.
- Eventos reais de lifecycle Web, chamadas ao modelo, buscas e término de cron.
  Chat registra cada chamada, não sucesso do turno completo. Falha interna, erro
  de provedor e cancelamento têm classificação distinta.
- Escrita em thread não bloqueia o event loop; cancelamento aguarda o fim da
  escrita reservada. Cancelar após estado terminal do cron não gera unknown falso.
  Revisão final independente sem bloqueadores.
- CI local final: **2.027 testes Python + 5.579 subtestes**, **156 Web**, **17 TUI**,
  **18 desktop**; lint, formatação, tipos, shellcheck, recall e lock passaram.
  Codex dos testes permanece fixado em 0.153.4.
- Artefatos: `/tmp/kairos-service-events-ci.log`,
  `/tmp/kairos-service-events-integration-review.md`. Imagem construída; aceite
  final de navegador/Docker e publicação serão registrados após confirmação.
- Diário best effort, duas partes de 512 KiB, sem recuperação automática de
  corrupção nem garantia de auditoria completa. Falha de I/O pode perder eventos;
  o journal não substitui os ledgers de conversas/uso/execuções.

Próxima pendência iniciada em worktree isolado: limites finitos de ocorrências
recorrentes, plano `docs/superpowers/plans/2026-09-12-cron-limits.md` na branch
`feat/cron-limits`. Implementação ainda em curso, não incluída neste lote.


Correção de empacotamento encontrada pelo teste Docker: o novo pacote era
descoberto pelo setuptools local, mas faltava na lista COPY do Dockerfile.
COPY acrescentado e regressão de importação da Web + escrita/leitura do diário
na imagem real adicionada; RED confirmou ModuleNotFoundError na imagem anterior.
Aceite final do navegador já passou com ticker real de 57,89 s, filtros/reload,
API/CLI iguais, erro/recuperação seguros e três larguras sem overflow/erros JS.
Rebuild e repetição dos testes da imagem em andamento.


Imagem corrigida validada: 22 testes existentes e 24 subtestes passaram; o teste
novo de importação também passou após usar a API pública OpenAPI para consultar
rotas (a versão atual do FastAPI usa routers lazy sem atributo path). Total:
**23 testes da imagem aprovados**, sem skips. A alteração final foi apenas no
teste; não exigiu reconstrução do código da aplicação.


### Publicação dos registros — PR #27

- PR #27 integrada em `5889fbe7e79072fb4c98fec3b596b17b9dd3b4f5`; nove checks
  remotos passaram. Código final `294fcb4c109d3f2b2b06b41ac51c8c7b52c363b2`.
- Imagem `sha256:95f6d5e7edfff0a676419d3e7a332893ab4a12208896082118d0aff532aa2e25`
  publicada; aplicação e broker saudáveis, keeper preservado.
- Backup `20260912T162609Z` restaurado/conferido: 4.261 arquivos, SQLite íntegro,
  todos os digests de checkpoints/baselines válidos.
- Aceite publicado: Registros e oito outras rotas, dez APIs 200 e env 410, três
  larguras sem erro JS/overflow. CLI no contêiner leu o evento web.started real.
  Nenhuma geração ou mutação de dados de produção durante o aceite.
- Cinco arquivos protegidos inalterados; 18 sessões, 56 mensagens, 16 turnos de
  runtime, 10 checkpoints e duas baselines preservados.
- Artefatos `/tmp/kairos-service-events-{deployment,preservation,production-browser}.json`;
  implantação também registrada no diretório privado do backup.

## Continuação — limites de ocorrências recorrentes

Branch `feat/cron-limits`, worktree `.worktrees/cron-limits`, incorpora o código de
registros. Limites implementados em armazenamento, CLI/API e tela Agendamentos;
reserva durável consome orçamento mesmo com falha/unknown. Crash entre SQLite/JSON,
duplicata e pausa/retomada não permitem ultrapassar o limite.

- 53 novos casos backend e 11 API/CLI; revisão independente sem bloqueadores.
- CI completa: **2.091 Python + 5.579 subtestes**, **166 Web**, **17 TUI**,
  **18 desktop**; lint, formato, tipos, shell, recall e lock passaram.
- Imagem construída e **23 testes Docker + 24 subtestes** passaram, sem skips.
- Aceite final do navegador com ticker real em andamento; publicação pendente.
- Não há edição de limite existente. Leitura pode mostrar o JSON anterior após
  crash até a próxima reserva/pausa reconciliar o ledger; novo efeito sempre
  verifica o consumo antes de executar. Não é limite financeiro.


### Aceite final dos limites recorrentes

- Chromium com aplicação, scheduler, SQLite e upstream HTTP controlado reais:
  UI criou intervalo de um minuto e limite dois; duas execuções concluíram e o
  tick seguinte não gerou uma terceira chamada.
- Histórico e reload preservaram 2/2, next_run_at nulo e estado esgotado.
  Pausa/retomada não renovou o limite; padrão ilimitado e once com campo oculto
  verificados. 390/900/1400 px sem overflow ou erros JS; capturas inspecionadas.
- Artefatos `/tmp/kairos-cron-limits-{browser.json,ci.log,container.log,review.md}`.
  Servidor descartável encerrado; nenhum job criado na instalação da usuária.
- Código de aplicação permanece o verificado após rebase sobre a main PR #27.
  Entrega remota e implantação ainda serão registradas após seus checks.


### Publicação dos limites recorrentes — PR #28

- PR #28 integrada em `880936df160b1a976203030be7ef5d0d1ec48234`; nove checks
  remotos passaram. Código final `0daf9ea56e56a75aba2a8bf213a66190526a81d3`.
- Imagem `sha256:daf12829c962e13ae5f0fca1fdf8338830f6d032a866488b6c18ac7595fe6382`
  publicada; aplicação/broker saudáveis e keeper preservado.
- Backup `20260912T163604Z`: 4.268 arquivos restaurados/conferidos, SQLite íntegro
  e digests de checkpoints/baselines válidos.
- Aceite publicado em Chromium: limite vazio disponível só em recorrentes,
  campo oculto em once, dez APIs 200/env410, três larguras sem erros JS/overflow.
  Nenhum envio de formulário nem job de teste na instalação da usuária.
- Cinco arquivos protegidos idênticos; 18 sessões, 56 mensagens, 16 turnos,
  10 checkpoints e duas baselines preservados.
- Artefatos `/tmp/kairos-cron-limits-{deployment,preservation,production-browser}.json`.

## Continuação — métricas reais na CLI insights

Branch `feat/usage-insights`, worktree `.worktrees/usage-insights`, base PR #28.
`kairos insights [--json]` implementado com leitor compartilhado pela API de uso.
Preserva totais acumulados, custos conhecidos/estimados/desconhecidos e ausência
de janela/série temporal. Leitura não executa modelo nem abre cofre.

Revisão identificou duas correções necessárias no caminho herdado:

- URI SQLite escapada para impedir que `?mode=rwc` em um nome de diretório
  altere a abertura e crie banco fora do home. Testes de ?, #, %, Unicode e
  caminhos relativos passam.
- Valores numéricos inválidos ou soma não finita retornam indisponível com JSON
  válido, sem declarar custo completo ou emitir Infinity.

A conexão é de leitura dos dados, mas SQLite pode criar auxiliares WAL/SHM.
Esse limite está documentado e transações confirmadas no WAL ativo são lidas.
Não usar immutable, que esconderia dados ainda não consolidados no arquivo DB.
Validação final/aceite externo controlado e entrega ainda em curso.
Manual: [Métricas](metricas.md).


### Verificação final de insights

- CI local final: **2.164 testes Python + 5.581 subtestes**, **166 Web**, **17 TUI**,
  **18 desktop**; lint/formato/tipos/shell/recall/lock passaram.
- Revisão final sem bloqueadores após URI escapada, teste de WAL ativo e rejeição
  de dados numéricos inválidos. Custos desconhecidos seguem None; subtotais
  conhecidos não se tornam custo completo.
- Aceite real em armazenamento descartável: WebSocket/HTTP/adaptadores/SQLite,
  um turno com busca e duas chamadas, 42 tokens e US$ 0,000108 estimado. CLI em
  processo novo e API idênticas após reabrir o banco. `days=7` declara janela não
  suportada e preserva total acumulado. Sem dados privados no relatório.
- Arquivos de dados/config/cofre preservados; auxiliares SQLite explicitamente
  permitidos pelo contrato. Servidor do aceite encerrado; porta 9140 livre.
- Imagem construída e smoke da CLI real passou: banco descartável, uma chamada,
  nove tokens, custo desconhecido preservado. Docker completo ainda em finalização.
- Artefatos `/tmp/kairos-usage-insights-{ci-final.log,acceptance.json,review.md,image-cli.json}`.
  Publicação ainda pendente dos checks remotos e conferência da instalação.


### Publicação de insights — PR #29

- PR #29 integrada em `901e1bd39f26928c2061bef6f16e854da14ca6f3`; os nove checks
  remotos passaram. Código final `93de4481191daa0385e26f4ec38a6843394bd5eb`.
- Imagem `sha256:e68a6d4e6bcd78f92b08cab00720ed5c253fea0eafab50be4b59021fa95a5a02`
  publicada e saudável. Broker e keeper preservados. **23 testes Docker +24
  subtestes** passaram sem skips, além do smoke da CLI na imagem real.
- Backup `20260912T164836Z`: 4.268 arquivos restaurados e conferidos; SQLite
  íntegro, checkpoints e baselines com todos os digests válidos.
- Aceite publicado passou: API e CLI idênticas; sete chamadas e 901 tokens já
  existentes na contabilidade, custo desconhecido preservado. `days=7` mantém
  all_time e informa janela indisponível. Anônimo recebe 401; sem erros JS.
- Nenhuma geração ou mutação de conteúdo no aceite publicado. Cinco arquivos
  protegidos inalterados; 18 sessões, 56 mensagens, 16 turnos de runtime,
  10 checkpoints e duas baselines preservados.
- Ambiente Python do checkout principal atualizado para descobrir o novo pacote
  observability; imports de registros e métricas conferidos.
- Evidências `/tmp/kairos-usage-insights-{deployment,preservation,production}.json`,
  `/tmp/kairos-usage-insights-{ci-final,container}.log`; implantação também salva
  no diretório privado do backup.

## Checkpoint de continuidade após PR #29

Os lotes de modelos/configurações/sessões, cron operacional, busca no Chat,
registros, limites recorrentes e insights estão integrados e publicados conforme
os aceites acima. Os servidores descartáveis dos testes foram encerrados.

O escopo integral permanece aberto. Não converter testes de adaptador com HTTP
controlado em promessa de geração externa. O modelo gratuito OpenRouter testado
continua sem geração bem-sucedida validada com `data_collection: deny`, conforme
a decisão de privacidade; isso não significa bloqueio genérico da conta.

Pendências que exigem implementação ou aceite próprio:

- 26 comandos CLI ainda sem handler, listados no inventário. Subcomandos e paridade
  completa de grupos existentes também precisam de conferência.
- Notepad por job implementado (bloco persistente injetado no prompt); blueprints,
  schedulers externos e entrega a canais permanecem pendentes.
- Provedores além dos oito canônicos e as integrações de plataforma previstas;
  credenciais e contratos específicos serão necessários para seus aceites reais.
- TUI/desktop, MCP, plugins, perfis isolados e skills ainda precisam de aceite
  operacional específico. Ollama operacional permanece adiado pela decisão anterior.

Próximo recorte recomendado pela auditoria: definir o diagnóstico local de CLI a
partir das fontes reais existentes, sem herdar upload automático do debug legado.
`verify` depende de um executor de receitas ainda ausente; `memory` também não tem
um executor nativo equivalente pronto para simplesmente ligar ao comando.
Auditoria `/tmp/kairos-next-cli-audit.md`. Não marcar esses comandos como prontos
apenas por adicionar um handler ou uma interface.

As notas locais de entrega anteriores foram incorporadas aos PRs seguintes e
preservadas adicionalmente em stashes identificados. Não reaplicar esses stashes
sem comparar o conteúdo: já está documentado aqui.

## Continuação — diagnóstico local de Chat, Modelos e Provedores

Branch `feat/local-diagnostics`, base PR #30 (`b47018d`). `kairos debug [--json]`
agora observa configuração e catálogo canônicos, schema/tabelas do Chat, diário
operacional e RPC `runtime.status` no socket existente. Não abre cofre, não chama
provedores, não atualiza catálogo, não migra dados nem inicia runtime.

Autenticação e geração permanecem `not_tested`, integridade completa do banco
também. `complete` significa apenas fontes locais observadas; falta de runtime
ou diário pode não impedir Chat. Política OpenRouter é identificada como padrão
da aplicação, mantendo `data_collection: deny`, sem alegar inspecionar conta ou
conversas. Saída não contém IDs de modelo, paths, URLs, segredos ou erros brutos.

- Chat: streaming, persistência, cancelamento, contabilidade e busca opcional
  exercitados com integração real e provedores HTTP controlados. A geração externa
  bem-sucedida do modelo gratuito selecionado com `deny` continua não validada.
- Modelos: catálogo, seleção, atualização, capacidades, parâmetros e CLI
  implementados; presença/autenticação não equivalem a geração.
- Provedores: oito adaptadores canônicos e gestão de credenciais/configuração/
  conexão implementados; faltam aceites externos específicos e provedores além
  desses oito. Ollama operacional permanece adiado.

26 testes focados passaram: SQLite/configuração/diário/cache reais, servidor Unix
real, timeout, cancelamento e fechamento de conexão, modelo não selecionável,
ausência de home sem criação, preservação de dados e CLI em processo novo.
Revisão independente encontrou quatro falhas corrigidas com regressões:
capacidade inválida do cache não é emitida, preço inválido e JSON do runtime
excessivamente aninhado não interrompem as demais observações, e a seleção global
compartilha a interpretação canônica do Chat. Segunda revisão sem bloqueadores.
Manual: [Diagnóstico local](diagnostico.md). Restam 24 comandos sem handler; o
escopo funcional integral e as demais pendências do checkpoint continuam abertos.

### Retomada e aceite de diagnóstico — 2026-09-13

- CI local final: **2.190 testes Python + 5.583 subtestes**, 13 skips opcionais,
  **166 Web**, **17 TUI**, **18 desktop**; Ruff, formato, tipos, shellcheck, recall
  e lock passaram. Codex dos testes fixado em 0.153.4, sem alterar a instalação
  do usuário. Imagem construída e **23 testes Docker + 24 subtestes** passaram,
  sem skips, com stub s6 derivado da imagem deste lote.
- CLI em dois processos novos, saída textual e JSON, com configuração/SQLite/
  diário e servidor Unix reais em home descartável: complete, saída 0, somente
  duas chamadas runtime.status, dados preservados. Ausência de runtime na CLI
  empacotada retorna incomplete/1 como previsto, com rede do contêiner desativada.
- Consulta à instalação atual pela nova imagem, com volume montado somente para
  leitura, usuário 10000 e rede desativada: configuração/provedor reconhecidos,
  banco schema 3/WAL disponível, registros e runtime prontos. O modelo configurado
  está ausente do catálogo local, portanto o resultado é incomplete. Não houve
  atualização de catálogo, inspeção de credenciais, geração nem troca de modelo.
- Esse aceite usa a imagem de validação; a aplicação em serviço continua na imagem
  publicada no PR #29. Não confundir a consulta com implantação deste lote.
- Relatórios temporários: `/tmp/kairos-local-diagnostics-acceptance.json`,
  `/tmp/kairos-local-diagnostics-production-readonly.json`,
  `/tmp/kairos-local-diagnostics-ci-final.log` e
  `/tmp/kairos-local-diagnostics-container.log`. Os resultados relevantes
  estão registrados aqui para sobreviver à limpeza de `/tmp`.
- Integração e implantação deste lote concluídas conforme o registro abaixo.
  `verify` e `memory` ainda não têm os executores descritos no checkpoint anterior;
  não marcá-los como implementados.

### Publicação do diagnóstico local — PR #31

- Usuária autorizou o merge e as próximas implantações. PR #31 integrada em
  `a896c6fc05cc3b84959c1474a563382b3aa01399`; código revisado
  `abf86305ae3274bf9a69c69b1116073eea8181df`. Os nove checks remotos passaram.
- Imagem `sha256:3780394c72b4ee4a9ef3f89aa8fbbfbd1963df89b1335cfd3572dd57797d3a78`
  publicada na aplicação. Aplicação e broker saudáveis; container/imagem do broker
  e keeper preservados. Porta Tailscale, mounts e ambiente da stack preservados.
- Backup privado `20260913T041107Z`: **4.270 arquivos** restaurados em volume
  descartável e conferidos por conteúdo, proprietário e permissões; dois bancos
  íntegros, **10 checkpoints e duas baselines** com archives/digests validados.
  O backup completo inclui o perfil dedicado e as credenciais, sem publicação.
- **21 sessões, 64 mensagens, oito registros de uso, 16 turnos e 3.476 eventos
  de runtime** preservados, assim como tags e execuções cron. Cinco arquivos
  protegidos permaneceram idênticos. A reinicialização do broker renovou somente
  `runtime_sessions.updated_at` de uma sessão; todos os demais campos foram
  comparados e permaneceram iguais.
- Conferência operacional corrigida para permitir auxiliares WAL/SHM na leitura
  SQLite após parar os escritores e comparar mounts por destino, sem depender
  da ordem devolvida pelo Docker. Uma reversão preventiva para a imagem anterior
  foi concluída saudável antes da repetição bem-sucedida; nenhum backup foi
  restaurado sobre o volume ativo.
- CLI `debug --json` publicada: configuração/provedor/banco disponíveis, registros
  e runtime prontos. Resultado `incomplete` porque o modelo configurado está
  ausente do catálogo local. Nenhuma atualização de catálogo, troca de modelo
  ou geração foi feita para alterar esse resultado; proteção `deny` preservada.
- Aceite publicado em Chromium: **dez APIs HTTP 200**, autenticação por cookie
  httpOnly, anônimo recebe 401 e `/api/env` permanece 410. API de uso e CLI
  insights idênticas. Dez rotas em **390/900/1400 px**, sem erros JavaScript
  nem overflow. Nova conferência após o navegador confirmou os dados protegidos
  idênticos. Volume descartável de restauração removido após o aceite; backup
  privado preservado.
- Evidências duráveis em
  `~/.local/share/kairos-production-backups/20260913T041107Z/`: `deployment.json`,
  `published-acceptance.json`, estados conferidos, inventário e backup completo. Não copiar esses
  arquivos privados para PRs. Este documento registra as evidências não sensíveis.

## Monitores de fonte no cron — implementação e validação local

Branch `feat/source-monitors`, base PR #31 integrada. Objetivo: o agente só roda
quando a fonte muda. Execução real de comandos no host, sem shell e com ambiente
mínimo; decisão por hash da saída; ticks suprimidos sem reserva de ocorrência nem
linha no ledger.

- Monitor de tipo `script` persistido em `cron/jobs.json` (`{type, script}`);
  estado de comparação em `monitor_state` (`last_output_hash`, `last_changed_at`,
  `last_checked_at`). `once` com monitor, tipo desconhecido ou campos extras são
  recusados. `croniter` já instalado; nenhuma migração de banco — o ledger `executions`
  não recebe linha para tick suprimido nem para erro de fonte.
- Primeira verificação ou mudança → turno normal do agente, com o novo hash gravado
  atomicamente no mesmo JSON do claim (uma reescrita; crash não duplica o turno).
  Saída igual → `cron.no_change` registrado, cadência avança, nenhuma ocorrência
  consumida. Fonte falhou (timeout, código não nulo, executável ausente) →
  `cron.monitor_error`, nunca "mudança"; o hash anterior fica intocado.
- Execução da fonte: `shlex.split` + `shell=False` (pipe/`&&` são literais),
  `start_new_session=True` com kill do grupo de processos no timeout; prazos/tamanhos
  limitados (30 s padrão, 64 KiB padrão; máximos 120 s/256 KiB); ambiente somente
  `HOME`=KAIROS_HOME, `PATH`, `LANG`, `LC_ALL`, `TZ` — sem token Web, passphrase ou
  `KAIROS_HOME` para o script.
- Superfície: CLI `kairos cron monitor-set|monitor-clear|monitor-show|monitor-run`,
  grupo `kairos monitoring list|status|test` (dest `monitoring_command`), `--monitor`
  na criação; API `GET/PUT/DELETE /api/cron/jobs/{id}/monitor` e
  `POST /api/cron/jobs/{id}/monitor/run`; painel mostra fonte, última verificação e
  última mudança, com edição e teste da fonte por job. O notepad por job foi
  implementado no lote seguinte; blueprints seguem fora do executor.
- Regressões: decisão para first_run/no_change/source_error, hash persistido antes do
  stream, avanço de cadência em ticks suprimidos, orçamento e ledger intocados,
  pausado nunca executa fonte, `once`+monitor recusado em CLI e API, limpeza de
  monitor em job não monitorado, morte do grupo de processos no timeout, e superfícies
  CLI/API/Web coerentes.
- Validação local: **137 testes do cron + 12 subtestes**, 24 a mais que no lote
  anterior; `test_cli_surface` e superfícies de cron 39 testes/173 subtestes; Web
  93 testes/4.778 subtestes; vitest 167 (14 arquivos) e `tsc --noEmit` sem erros;
  Ruff, formato e imports em ordem. Manual: [Agendamentos](agendamentos.md).
  O inventário de comandos sem handler caiu de 25 para **24** com o grupo `monitoring`.
- Publicação ainda depende dos checks locais e remotos; entrega e aceite externo
  serão registrados após confirmação.

## Notepad por job — implementação e validação local

Branch `feat/cron-notepad`, base PR #33 integrada. Objetivo: memória KV durável e
persistente entre as execuções agendadas de um job (cursors, watermarks,
listas), mantendo o contrato do legado: escrita via CLI, sem tool de modelo.

- Armazenamento na migração **v4** do `state.db` (tabela `cron_notepad`, chave
  primária `(job_id, key)`); `SCHEMA_VERSION` subiu de 3 para 4 e a tabela entrou
  em `CANONICAL_TABLES`. Notepad vazio injeta string vazia — prompt byte-idêntico
  para jobs que não usam o bloco.
- Injeção: antes de cada turno, o bloco é anexado ao início do prompt com o
  cabeçalho literal `## Job notepad (persistent across runs)` e a instrução de
  uso pela CLI (`kairos cron notepad ID set/get/delete/list`).
- Limites documentados com rejeição sem escrita parcial: `MAX_KEY_CHARS` 128,
  `MAX_VALUE_BYTES` 16 KiB por valor (UTF-8), `MAX_JOB_TOTAL_BYTES` 64 KiB por
  job somando chave+valor. Excluir um job limpa o notepad de forma best-effort,
  nunca bloqueando a exclusão; volume fresco não materializa `state.db`.
- Superfícies: CLI `kairos cron notepad <id> [get|set|delete|list] [key] [value]`
  (padrão `list`); API `GET /api/cron/jobs/{id}/notepad`, `GET/PUT/DELETE
  /api/cron/jobs/{id}/notepad/{key}` e `DELETE .../notepad` (limpar); painel
  mostra o bloco de notas por job com salvar/remover anotações.
- Regressões: persistência e upsert, isolamento entre jobs, limites rejeitados
  sem escrita parcial, render vazio/string literal, injeção no scheduler com e
  sem notepad, limpeza na remoção, CLI real de ponta a ponta, API autenticada e
  superfícies CLI/API/Web coerentes.
- Validação local: **13 testes novos** de notepad; 302 testes do cron/schema/
  storage verdes; `test_cli_surface` e `test_local_diagnostics` atualizados para
  a versão 4; vitest **168** (14 arquivos) e `tsc --noEmit` sem erros; Ruff,
  formato e imports em ordem. Sweep completo: 2.224 aprovados, com
  apenas as duas reprovações esperadas do Codex. Manual: [Agendamentos](agendamentos.md).

## Guard do ciclo de vida do gateway — implementação e validação local

Branch `feat/lifecycle-guard`, base PR #34 integrada. Objetivo: fechar o laço de
reinício disfarçado de automação na **criação** do job. O guard legado era um
matcher de substring (barrava "pkill", "kill -9" e "docker restart" até em
prosa) exatamente o que o critério da T-09 proíbe ("padrão command-shaped que
não dispara em prosa"); foi substituído por um padrão ancorado.

- `kairos_cron/lifecycle_guard.py` novo: regex **command-shaped** de 5 ramos
  (ancorado em identificador concreto — `kairos (gateway) restart|stop`,
  `hermes gateway restart|stop`, `launchctl`/`systemctl` contra unit do
  gateway, `p?kill`/`killall` contra o processo, `docker restart|stop` contra
  container kairos), colapso de continuação de linha POSIX (`\`+nova linha) e
  debate de data-sink: `grep`/`journalctl`/`sqlite3`/`psql` passam como dados,
  `grep … | sh` continua barrado. `check_gateway_lifecycle(prompt, script)`
  levanta `LifecycleGuardError`; `dispatch.reject_gateway_restart_job` só
  re-exporta o guard por compatibilidade (API pública preservada).
- Aplicado em `JobStore.create` (instrução **e** monitor) e `JobStore.set_monitor`
  — pontos únicos por onde passam CLI e API. **Política de entrada**: a releitura
  do arquivo não re-roda o guard, senão um job salvo antes de um endurecimento
  do padrão tornaria o documento inteiro ilegível no boot.
- Superfícies: CLI imprime a justificativa e sai 1; API Web responde **422** com
  a mensagem informativa (em `operate`; mudança localizada em
  `kairos_web/cron_api.py`). A ferramenta `cronjob` do agente e o `terminal_tool`
  sob `_HERMES_GATEWAY=1` do legado **não existem** em kairos (divergência
  documentada: não há tool de modelo; o turno de cron só gera texto de modelo).
- Regressões: formas de comando rejeitadas na criação sem nada escrito, prosa
  citando gateway/restart aceita, diagnóstico em data-sink aceito e
  `… | sh` barrado, continuação de linha barrada, monitor rejeitado na criação
  e no `set_monitor` sem escrita parcial, e leitura tolerante de job salvo antes
  do endurecimento.
- Validação local: **13 testes novos** (unidade do guard, `test_cron.py` +
  operacional + superfícies CLI/API); suíte cron/schema/storage **176** verdes;
  vitest **168** (14 arquivos) e `tsc --noEmit` limpos; Ruff e formato em ordem;
  `ci.sh --fast` passa exceto "Testes (unitários)" pela causa Codex conhecida.
  Sweep completo: **2.237 aprovados**, 13 pulados, 24 desmarcados, 5.600
  subtests — apenas as duas reprovações esperadas do Codex. Manual:
  [Agendamentos](agendamentos.md).

## Integração com o DeliveryDispatcher do gateway — implementação e validação local

Branch `feat/cron-delivery`, base PR #35 integrada. Objetivo (T-10): a saída do
job percorre o **ledger durável de obrigações do gateway**, e os destinos
derivam dos **adapters registrados** — sem lista de plataforma hardcoded. O
legado derivava `cron_delivery_targets()` das plataformas configuradas e as
engovia também no `cronjob` do agente; kairos não tem tool de modelo, e o turno
de cron só gera texto — a entrega é um ônus de irmandade com o dispatcher.

- `kairos_cron/delivery.py` novo: `cron_delivery_targets(adapters)` deriva os
  alvos **exclusivamente** do conjunto de adapters recebido (nenhuma lista de
  plataformas no código); `validate_delivery(delivery, adapters)` normaliza o
  `plataforma:destino` (prefixo antes do primeiro `:` escolhe o adapter; não
  vazio, ≤200 chars, sem controle) e, quando adapters registrados são
  fornecidos, exige que o prefixo esteja entre eles; `record_cron_delivery`
  grava a obrigação `cron-<execution>` em `delivery_obligations` (`state.db`)
  truncando o payload a **64 KiB**. `DeliveryTargetError` mapeia a `422` com a
  justificativa (como o guard).
- `JobStore.create(..., delivery)` opcional: forma validada na criação e na
  releitura (adequação do adapter é decisão dinâmica do dispatcher). CLI
  `kairos cron create --deliver plataforma:destino`; API aceita
  `delivery: {"target": ...}` no `POST /api/cron/jobs`.
- Scheduler: acumula o texto `delta` do turno; **só** turno completado com
  `delivery` grava obrigação durável. Persistência é best effort (falha logada,
  nunca vira falha do turno); turno falho nunca gera obrigação; job sem
  delivery não abre `state.db`.
- `GET /api/cron/delivery-targets` autenticado: `local` implícito (só grava) +
  um alvo por adapter registrado em `app.state.delivery_adapters` (vazio por
  padrão → só `local`). Superfícies: CLI (criação) e API (criação + consulta);
  a UI Web agora expõe um campo na tela Agendamentos com datalist derivado.
- Regressões: derivação sem lista fixa, forma rejeitada na criação, plataforma
  desconhecida rejeitada quando há adapters registrados, obrigação gravada com
  o payload do turno, idempotência de re-gravação, turno falho sem obrigação,
  falha de storage sem quebrar o turno, CL/I + API persistentes e
  `delivery-targets` autenticado e derivado.
- Validação local: **25 testes novos** de delivery + 5 nas superfícies;
  suítes de cron/schema/storage e superfícies CLI/API verdes; Ruff e formato em
  ordem. Sweep completo e `ci.sh --fast` seguem a mesma linha dos lotes
  anteriores (apenas as duas reprovações esperadas do Codex). Manual:
  [Agendamentos](agendamentos.md).

## Blueprints de automação — implementação e validação local

Branch `feat/cron-blueprints`, base PR #36 (T-10) integrada. Objetivo (T-11):
catálogo tipado de automações agendadas onde **um schema de slots** gera as
quatro superfícies (formulário, slash command, prompt-semente e deep-link), e
`fill_blueprint` devolve os kwargs de `JobStore.create` — **sem segundo motor
de jobs**. Origem do legado: `cron/blueprint_catalog.py` (19) e o critério da
spec (77–81).

- `kairos_cron/blueprints.py` novo: `BlueprintSlot` (name/type
  time|enum|text|weekdays/label/default/options/optional/strict/help),
  `AutomationBlueprint` (key/title/description/category/schedule_template/
  prompt_template/slots/skills/tags), `WEEKDAY_PRESETS`, `CATALOG` com **12
  blueprints** autocontidos em português, `get_blueprint`,
  `blueprint_form_schema`, `blueprint_slash_command`, `parse_blueprint_slash`
  (roundtrip determinístico `/blueprint <key> slot=val`), `blueprint_deeplink`
  (`hermes://blueprint/{key}`), `blueprint_seed_prompt`,
  `_humanize_schedule`, `blueprint_catalog_entry` (reúne as quatro superfícies
  + `scheduleHuman`), `_resolve_schedule` (placeholders `{minute}/{hour}`,
  `{dow}`, `*/{interval_min}`, faixas `{start_hour}-{end_hour}/{interval_hours}`),
  `fill_blueprint` (valida slots desconhecidos, obrigatórios ausentes e enum
  strict; devolve `{name, prompt, schedule: {kind: cron, expr}, delivery}`),
  `BlueprintFillError`.
- Divergências kairos documentadas: **sem lista de plataformas** — o slot
  `deliver` é `text` com `strict=False` (a forma `plataforma:destino` é
  validada no JobStore e a adequação dinâmica do adapter é do dispatcher);
  `origin` tratado como `local`; jobs não carregam `skills`; prompts sem
  referências a skills externas.
- Web (`kairos_web/cron_api.py`): `GET /api/cron/blueprints`,
  `GET /api/cron/blueprints/{key}` (404 `blueprint não encontrado`),
  `POST /api/cron/blueprints/{key}/jobs` → `fill_blueprint` + `store.create`
  reutilizando o caminho exato de `create_job` (guard de ciclo de vida,
  validação de delivery e executor compartilhados); `BlueprintFillError`
  mapeado para `422` com a mensagem.
- CLI: `kairos cron blueprint list|show|create` (`create` aceita pares
  `slot=valor` e o slash command inteiro colado — roundtrip).
- Validação local: **37 testes novos** de catálogo/renderizadores/fill +
  **8 de superfície** (CLI/API reais, 404/422, guard e delivery ainda
  impor-se); suíte completa de cron/CLI verde (240). Sweep completo: 2266
  passed, apenas as duas reprovações conhecidas do Codex; vitest 168 + `tsc
  --noEmit` limpos. Manual: [Agendamentos](agendamentos.md).

## Blueprints na UI Web — implementação e validação local

Branch `feat/cron-blueprints-ui`, base PR #37 (T-11) integrada. Objetivo: fechar
o gap documentado entre o catálogo tipado de blueprints (backend completo) e a
tela Agendamentos (UI Web vanilla JS).

- `kairos_web/ui/js/api.js`: métodos `blueprints()`, `criarBlueprint(key,
  values)` e `alvosEntrega()` adicionados ao client API.
- `kairos_web/ui/js/views/cron.js`:
  - Campo **Entrega da saída (opcional)** no formulário de criação manual,
    com `<datalist>` derivado de `GET /api/cron/delivery-targets` (plataformas
    dinâmicas, sem hardcode). Valores distintos de `"local"` são enviados como
    `{delivery: {target}}` no body.
  - Secção **Automações prontas (blueprints)** com grid de cards derivado de
    `GET /api/cron/blueprints`. Cada card mostra `category`, `title`,
    `description`, `scheduleHuman` e `command`.
  - Botão **Usar** abre formulário dinâmico renderizado a partir do schema
    `fields` do blueprint (tipos `time`, `enum`, `weekdays`, `text`); submit
    chama `POST /api/cron/blueprints/{key}/jobs` com `{values}`. Erros do
    servidor são exibidos. Cancelar fecha o formulário.
  - `loadCatalog()` roda como refresh não bloqueante para não atrasar a
    primeira pintura da tela nem causar deadlock no path de disposed.
- `kairos_web/ui/styles/components.css`: estilos `k-tag`, `k-blueprint-grid`
  e `k-actions` adicionados.
- `web/src/__tests__/cron-flows.test.ts`: 2 testes novos — catálogo de
  blueprints renderiza cards, abre formulário e submete com valores variados;
  campo de delivery envia `plataforma:destino` no body e omite quando vazio
  ou `"local"`. Validação do datalist contra targets da API.
- Validação local: vitest **170** (14 arquivos) e `tsc --noEmit` sem erros;
  6 testes de `cron-flows.test.ts` (4 existentes + 2 novos) verdes; suítes
  Python intactas. Manual: [Agendamentos](agendamentos.md).

## Integrações próprias e memória do Kairos — P2 + P4 (ferramentas)

Branch `feat/integracoes-e-ferramentas`, base PR #38 (T-11 UI) integrada. Três
frentes fechadas no mesmo lote, com a mesma regra: **efeito real ou ausência**.

- **Tela Integrações (P2):** a rota de navegação *Mensageria* virou
  *Integrações* (`kairos_web/ui/js/views/integracoes.js`), abrigando duas abas:
  **Mensageria** (painel existente, filtrado por `mensageria.js`) e
  **Webhooks** — lista, criação e remoção de endpoints próprios. Cada endpoint
  vira uma entrada no arquivo de configuração. Backend dedicado em
  `kairos_web/messaging_api.py` (`GET/POST /api/messaging/webhook/endpoints`,
  `DELETE /api/messaging/webhook/endpoints/{name}`, `WebhookBody`), com
  validação **fail-closed 422** (endpoint sem `value`); helpers atômicos
  (`webhook_endpoints`/`add_webhook_endpoint`/`remove_webhook_endpoint`) em
  `kairos_gateway/adapters/config.py`.
  Client API enriquecido (`api.js`), estilos `.k-tabs` em `components.css`.
- **Ferramentas da tela (P4, texto):** `kairos_web/tools_api.py` agora anota o
  inventário com `chat`/`mutating` (derivados de `CHAT_TOOLS`/`MUTATING_TOOLS`,
  importados no momento da listagem) e os textos da tela distinguem
  "No Chat", "Fora do Chat" e "Exige aprovação" (`ferramentas.js`), sem
  privilégios inventados.
- **Alias `terminal`→`bash` adotado (P4):** o schema não ganhou segundo nome; a
  resolução ocorre só no despacho (`SANDBOX_ALIASES` + `_resolve_alias` em
  `kairos_tools/registry.py`), conforme D-08.3. Quem despacha `terminal` recebe
  o handler `bash`, e o inventário continua expondo `bash` único.
- **Toolset `memory` com executor real (P4):**
  - `kairos_tools/memory.py`: `MemoryStore` file-backed
    (`$KAIROS_HOME/memories/MEMORY.md` e `USER.md`), ações `list|add|replace|
    remove`, delimitação `\n§\n`, limites de caracteres (memória 2200, usuário
    1375) e guardas fail-closed herdadas do legado: arquivo presente porém
    ilegível → recusa (nunca tratar como vazio); deriva externa (conteúdo que
    não arredonda pelo parser ou entrada além do limite) → recusa com snapshot
    `.bak`; escrita atômica 0600 sob `credential_file_lock`.
  - Registrado no toolset próprio (`register_memory_tool`), **fora do**
    `CHAT_TOOLS` — o cinto estreito não expõe memória ao gate de aprovação do
    Chat (D-08.3).
  - CLI com efeito: `kairos memory status` lê as entradas do store real;
    `kairos memory off` limpa o store removendo os arquivos. O registro de
    linha 620 ("`memory` ainda não tem executor") está **superado**: o executor
    descrito lá é a ferramenta `store_*` do legado, substituída pelo store
    interno usado aqui; `verify` continua pendente.
- Validação local: **15 testes** de `test_messaging_api.py`, **57** de
  `test_tools.py`, **3** de `test_tools_inventory.py`, **22** de
  `test_memory_tool.py` (store, guardas, registro, despacho e CLI
  `kairos memory`) e **7** testes de integrações no vitest — todos verdes; Ruff e
  formato limpos. Sweep completo e ci.sh na linha dos lotes anteriores.

#### Aplicação em serviço (2026-09-16)

A autora autorizou a publicação ("pode publicar a imagem no kairos"): PR #63
squash-mergeado em `6b6124e`, imagem construída e testada, publicada pelo
procedimento privado de backup-verificado → troca de imagem → aceite read-only
(2º lote; o 1º foi o PR #29/#31), com registro privado em
`.local/share/kairos-production-backups/`.

- **Publicação:** `healthy_verified` no backup `20260916T093545Z`
  (`kairos-data.tar.gz` 86 MB, 4.264 arquivos, `integrity_check` ok, 10
  checkpoints e 2 baselines comparados byte a byte); aplicação trocada para
  `c010feb3…` (imagem do lote), anterior mantida como rollback; dados
  preservados (21 sessões, 66 mensagens, 8 usos de modelo, 11 sessões de
  runtime, 16 turns, 3.476 eventos); broker e keeper inalterados; runtime
  `ready` + database `available` (schema 5, WAL) + privacy `deny`.
- **Aceite pós-publicação (read-only, sem geração):** todas as 11 rotas API 200
  (incluindo `/api/tools/toolsets`), `/api/env` 410, CLI `kairos insights` ==
  API, `chat`/`mutating` consistentes em todas as ferramentas, Chromium nas
  larguras 390/900/1400 com a rota `Integrações` renderizando sem erro de JS ou
  overflow horizontal.
- **Incidente pré-existente corrigido no caminho:** a imagem do worker de
  sessões docker (`sha256:98125d…`, pin de `config.yaml`/`stack.env`) havia
  sumido do daemon e deixava o `kairos-runtime-broker` irremediável
  (`healthcheck.py`), sem relação com este lote. Recuperação deliberada: build
  de `docker/external-sandbox` (base mutável → digest novo `8e52de…`), pin
  atualizado em `config.yaml` + `stack.env` e container keeper recriado, tudo
  **antes** do deploy (registro privado
  `operations/worker-image-restore.json`).

#### Canal de entrada, experiências operacionais e documentação (2026-09-16)

Lote do PR #64 (branch `feat/telegram-inbound-experiencias`), a pedido da
autora ("commit e depois docs").

- **Canal de entrada Telegram:** long-poll `getUpdates` com offset persistido em
  `inbound-telegram.json`, allowlist fail-closed, idempotência
  `telegram:{update_id}`, `conversation_id=telegram:{chat_id}`, aprovações por
  teclado inline, chunking ≤4000 caracteres, drenagem por
  `.drain_request.json` e shutdown gracioso. CLI `telegram config|test|status|
  run|stop` reais; `test` não alega envio ("nada foi enviado").
- **Aprendizado operacional por experiência:** pacote `kairos_memory`
  (`ExperienceStore`, `ExperienceStatus`, `build_experience_context`), store
  JSON atômico, ajuste de confiança e auto-invalidação. CLI
  `kairos memory experiences list|add|confirm|reject|invalidate|record`.
- **Injeção por turno (ligada por padrão):** terminal (`--no-experiences`
  desliga) e `telegram.inbound.experiences` (padrão ligado); a experiência entra
  no conteúdo do turno atual, nunca no system prompt nem em turnos passados
  (cache de prompt).
- **Tela web de experiências:** `kairos_web/experiences_api.py`
  (`GET/POST /api/experiences`, `confirm`, `invalidate`, `DELETE`, `record`) e
  view `Experiências` no painel — fecha a divergência #2 do diagnóstico.
- **Ferramenta `git` gated:** `kairos_tools/git` expõe `status|diff|log|commit`
  com endurecimento (argv sem shell, hooks/assinatura desligados, pathspecs
  literais, env `GIT_*` esterilizado, paths relativos ao repo); toolset `git`
  com requisito (git instalado); `needs_tool_approval` pede aprovação por turno
  só nos subcomandos mutadores (`commit` hoje) — leitura flui.
- **Docs:** `docs/diagnostico-consolidado.md` (estado real CLI×web×canais e
  divergências), `docs/plano-ferramentas.md` (proposta priorizada, sem
  autorização) e `docs/uso-por-canal.md` (passo a passo, limites e dependências
  externas).
- **CLI × gateway (paridade de superfície):** `kairos slack` e `kairos whatsapp`
  ganharam `config|status` reais sobre o mesmo `messaging.json`/cofre que a web
  usa (`enabled`, `channel_default`, `phone_number_id`, `number_default`), e
  `test` passou a acionar o `verify()` do adapter sem enviar nem alegar envio
  (placeholder explícito aposentado). `kairos webhook list|status` passou a ler
  o `messaging.json` que o gateway e a API usam, aposentando o `webhooks.json`
  órfão que nada mais consumia.
- **Correção de instrução enganosa:** o hint do segredo Telegram apontava para
  `kairos auth add`, que não grava o cofre de plataforma (retorna
  não-implementado). Passou a apontar a tela de Integrações / `POST
  /api/messaging/telegram/credential`, que é o caminho real
  (`save_platform_secret`).
- **Merge:** PR #64 squash-mergeado em `38f36e0`; `main` mergeado verificado com
  a suíte inteira (2.611 passados, 14 pulados, 5.810 subtests) e `ruff` limpo.
- **Flake de CI corrigido à parte:** o job de testes reprovou sob carga em
  `tests/test_runtime_service.py::test_slow_subscriber_gets_resumable_gap_without_blocking_execution`
  (`sequence_gap` vazando pelo helper `terminal`). O helper passou a retomar
  pelo último cursor, como o transporte web, em PR #65 (`8b1be7f`), com teste
  determinístico que falha sem a correção.

#### Aplicação em serviço do canal inbound + experiências (2026-09-16)

Deploy autorizado pela autora ("pode fazer o deploy em producao") do commit
publicado `33e7df048d16…` (PR #64 + fix #65) sobre a produção que rodava
`6b6124e`. Sem mudança de schema (nenhuma migração em #64/#65), então apenas a
imagem da aplicação foi trocada.

- **Imagem:** construída no commit de deploy (`docker build
  --provenance=false --sbom=false -t kairos:inbound-experiencias .`), ID
  `sha256:c45a740d166a…`; smoke confirmou `kairos_memory` e
  `kairos_gateway.inbound` importáveis.
- **Publicação:** backup verificado `20260916T235206Z` (`kairos-data.tar.gz`
  86 MB, 4.255 arquivos, `integrity_check` ok, 10 checkpoints e 2 baselines
  conferidos byte a byte; `restore` idêntico ao `source`); app trocada para a
  imagem acima, anterior `sha256:c010feb3…` mantida como rollback; broker e
  keeper inalterados; dados preservados (21 sessões, 66 mensagens, 8 usos de
  modelo, 11 sessões de runtime, 16 turns, 3.476 eventos); runtime `ready`,
  database `available` (schema 5, WAL) e privacy `deny`.
- **Aceite read-only (sem geração):** 11 rotas API 200 (inclusive
  `/api/tools/toolsets`), `/api/env` 410, CLI `kairos insights` == API,
  `chat`/`mutating` corretos e as 11 rotas navegadas em Chromium nas larguras
  390/900/1400 sem erro de JS nem overflow.
- **Verificação dirigida das capacidades novas:** `kairos memory experiences
  list --json` responde sem erro (vazio) e `kairos telegram status --json`
  traz o hint corrigido do segredo (tela de Integrações / `POST
  /api/messaging/telegram/credential`), confirmando que o fix do hint está em
  produção.
- **Registro privado:** `.local/share/kairos-production-backups/operations/
  latest-inbound-experiencias.json` (`status: healthy_verified`).

### Merge do P1 do plano de ferramentas (2026-09-17)

PR #66 squash-mergeado em `bd2bb7a` (tela web de experiências, injeção por
padrão no terminal e Telegram, ferramenta `git` gated por toolset com
aprovação por subcomando). Merge verificado: `git diff HEAD~1..HEAD` sem
remoções acidentais; suíte local 2.616 passados (39 pulados, estações com imagem
ausente) + os 9 jobs do CI verdes no PR. Ainda não aplicado em produção.

### Merge da paridade CLI × gateway (2026-09-17)

PR #67 squash-mergeado em `e10a002` (slack/whatsapp config-status reais sobre
`messaging.json` + cofre, `test` acionando `verify()` sem envio, webhook
aposentando o `webhooks.json` órfão). Merge verificado: `git diff HEAD~1..HEAD`
sem remoções acidentais; suíte local 2.618 passados + os 9 jobs do CI verdes no
PR. Ainda não aplicado em produção.

### Registry canônico expandido (2026-09-17)

Doze providers canônicos (antes oito), todos OpenAI-compatible exceto os
nativos: **mistral**, **xai** (Grok), **together** e **perplexity** entram como
perfis declarativos (`kairos_providers/provider_profiles.py`), registrados no
gateway com rota de cobrança (`composition.py`) e com modelos curados de
fallback (`curated_catalog.py`). Os cards da tela **Provedores** vêm de
`list_descriptors()` e passam a listar os novos automaticamente (credencial →
cofre, `test` via `discover_models`, refresh igual aos demais).

- **Perplexity:** os modelos Sonar não têm tool calling — declarado em
  `tool_unsupported_models` e nos modelos curados (`tools=False`); demais novos
  anunciam `tools=True`.
- **Contratos:** matriz de composição estendida (12), payload do painel
  (`requires_credential`/`auth_methods` para os 4) e capacidade de ferramentas
  por provider cobertos em testes.

### Merge do registry canônico expandido (2026-09-17)

PR #68 squash-mergeado em `ebb8b79` (mistral, xai, together e perplexity
canônicos). Merge verificado: `git diff HEAD~1..HEAD` sem remoções acidentais;
suíte local 2.624 passados + os 9 jobs do CI verdes no PR. Ainda não aplicado
em produção.

### Canal de entrada WhatsApp (webhook da Cloud API) (2026-09-17)

O canal de entrada WhatsApp fecha o laço que a mensageria não tinha: `GET` e
`POST /api/inbound/whatsapp` recebem os webhooks da Meta e submetem o texto ao
mesmo `InteractionRouter` do Telegram/Web. Espelha o padrão fail-closed do
Telegram — só remetentes em `whatsapp.inbound.allowed_phone_numbers` (E.164)
falam com o agente; lista vazia = ninguém.

- **Segurança do próprio canal:** rota pública sem sessão (a Meta não tem
  cookie); o apertão de mão devolve `hub.challenge` só com Verify Token correto
  e o `POST` é verificado por `X-Hub-Signature-256` (HMAC-SHA256 do corpo cru
  com o App Secret) em tempo constante. Sem `app_secret`/`verify_token` no
  cofre ou assinatura divergente, recusa (503/401) — nada é processado
  (`kairos_gateway/whatsapp_inbound.py` + `kairos_web/inbound_api.py`).
- **Sem efeito fingido:** sem adapter de envio (token/`phone_number_id`) o
  turno não roda — não há efeitos sem canal de resposta. Aprovação de
  ferramenta não tem botões no WhatsApp: aviso honesto apontando o painel,
  nunca um "aprovado" falso.
- **Entrega assíncrona:** ack `EVENT_RECEIVED` imediato (a Meta espera
  resposta em segundos); dedupe por `wamid` em memória e idempotência
  `whatsapp:{wamid}`; resposta chunkada ≤4000 caracteres; experiências via
  `whatsapp.inbound.experiences` (padrão ligado).
- **Segredos por campo:** `app_secret`/`verify_token` gravados por
  `POST/DELETE /api/messaging/whatsapp/inbound-secret` com **merge** que
  preserva o `access_token`; o estado (`campo_secreto`) aparece em
  `GET /api/messaging` (`platforms[whatsapp].inbound`).
- **Cobertura:** `tests/test_whatsapp_inbound.py` (20: assinatura, apertão de
  mão, parsing, fail-closed, dedupe, chunk, aprovação) e
  `tests/test_inbound_api.py` (9: rotas públicas, 503/401, merge de segredos) +
  casos de config do bloco `whatsapp.inbound` em `test_messaging_config.py`.
- **Limite registrado:** aceite real do subscribe da Meta exige **URL pública**
  exposta ao WhatsApp (externo ao repositório); só texto é atendido (mesmo
  recorte do Telegram).

### Merge do canal de entrada WhatsApp (2026-09-17)

PR #69 squash-mergeado em `9b8a0cc` (webhook `GET/POST /api/inbound/whatsapp`,
segredos de entrada por campo com merge, estado `inbound` na mensageria).
Merge verificado: `git diff HEAD~1..HEAD` sem remoções acidentais; suíte local
2.657 passados (39 pulados, estações com imagem ausente) + os 9 jobs do CI
verdes no PR. Ainda não aplicado em produção.

### Canal de entrada Telegram por webhook (`inbound.mode`) (2026-09-18)

O canal de entrada Telegram ganhou um **segundo transporte** além do
long-poll: `telegram.inbound.mode = "webhook"` faz o servidor web atender
`POST /api/inbound/telegram` e o turno rodar fora do `kairos telegram run` —
troca a latência do poll por URL HTTPS pública, na mesma família do WhatsApp.

- **Config (`kairos_gateway/adapters/config.py`):** `telegram.inbound.mode`
  (`poll` padrão | `webhook`, fail-closed no desconhecido), campo não-secreto
  `telegram.webhook_url` (opcional, só leitura/estado) e o segredo de entrada
  `webhook_secret_token` agora no cofre (`INBOUND_SECRET_KEYS["telegram"]`).
- **Webhook (`kairos_gateway/inbound.py` + `kairos_web/inbound_api.py`):**
  `POST /api/inbound/telegram` (rota pública, `_OPEN_PATHS`) exige
  `X-Telegram-Bot-Api-Secret-Token` conferindo com o cofre (comparação em tempo
  constante). `accept_webhook` agenda o despacho assíncrono com ack `ok`; a
  idempotência é por `telegram:{update_id}`; auth do remetente = mesma allowlist
  do long-poll; updates irrelevantes/JSON malformado são acusados e descartados.
  `run()` recusa no modo `webhook` (a Bot API rejeita `getUpdates` com webhook
  ativo) e a rota recusa no modo `poll` — fail-closed dos dois lados.
- **CLI:** `kairos telegram webhook <url>` registra o webhook (setWebhook com
  `secret_token` e `allowed_updates`) e grava modo/URL; `webhook-off [--drop-pending]`
  cancela e volta a `poll`; `config --mode poll|webhook`; `status` mostra modo,
  URL e presença do segredo. `TelegramChannel.set_webhook/delete_webhook/
  webhook_info` cobrem a Bot API.
- **API de segredos (`kairos_web/messaging_api.py`):** os endpoints
  `POST/DELETE /api/messaging/{platform}/inbound-secret` são agora por
  plataforma (WhatsApp e Telegram) e rejeitam campo de outra plataforma (422);
  o merge preserva a credencial principal.
- **Cobertura:** +12 (`test_telegram_inbound.py`: set/deleteWebhook, authorize,
  accept, run/poll) +14 (`test_inbound_api.py`: rota telegram 503/401/ok, rota
  aberta, segredo por plataforma, campo de outra plataforma recusado) +5
  (`test_messaging_config.py`: mode padrão/persistência/inválido, webhook_url).
  Suíte local completa **2.680 passados** (39 pulados).
- **Limite registrado:** o webhook do Telegram só recebe updates reais com URL
  HTTPS pública e o servidor web rodando (externo ao repositório).

### Merge do canal de entrada Telegram por webhook (2026-09-18)

PR #70 squash-mergeado em `6c3ea6c` (inbound `mode=webhook` +
`POST /api/inbound/telegram`, segredo `webhook_secret_token` no cofre,
`inbound-secret` por plataforma, CLI `webhook`/`webhook-off`). Merge verificado:
`git diff HEAD~1..HEAD` sem remoções acidentais; suíte local 2.680 passados (39
pulados, estações com imagem ausente) + os 9 jobs do CI verdes no PR. Ainda não
aplicado em produção.

### CI/CD: deploy automático no Komodo (2026-09-18)

A `main` verde passou a **deployar sozinha**: um job `deploy` no
`.github/workflows/ci.yml` — só na `main` (`push`/`workflow_dispatch`), `needs`
os 8 jobs de verificação — chama a API REST do Komodo e um smoke pós-deploy
valida a saúde da stack no host. Guia completo em `docs/ci-cd-komodo.md`.

- **`scripts/komodo-deploy.sh`:** `POST /execute/DeployStack` com
  `X-Api-Key`/`X-Api-Secret` e **poll** de `POST /read/GetUpdate` até
  `Complete`+`success`. Fail-closed: sem `KOMODO_HOST`/`KOMODO_API_KEY`,
  HTTP ≥400 ou Update com `success=false`/timeout → exit 1 barulhento com a
  causa (logs do Update na falha). Segredos só por ambiente, nunca por argumento
  nem impressos.
- **`scripts/smoke-deploy.sh`:** `GET /api/health` (default
  `http://127.0.0.1:9119/api/health`; `KAIROS_HEALTH_URL`/
  `KAIROS_EXPECTED_STATUS` configuráveis) com fail-closed — rede, JSON ou
  status divergentes = erro, para rodar como action/procedure do Komodo no host.
- **Job `deploy`:** `if` `github.ref == main` + evento `push`/`workflow_dispatch`,
  `timeout-minutes: 25`, segredos do repo (`KOMODO_HOST`, `KOMODO_API_KEY`,
  `KOMODO_API_SECRET`) e nome da stack via variable `KOMODO_STACK` (default `kairos`).
- **Cobertura:** `tests/test_komodo_deploy.py` (**12**: sucesso com polls,
  falha do Update mostrando logs, timeout, 401, `KOMODO_API_KEY`/`KOMODO_HOST`
  ausentes, smoke ok/divergente/fora do ar/JSON inválido/esperado customizado)
  — rodam os scripts de verdade contra um servidor HTTP fake, sem tocar o
  Komodo de produção.
- **Setup único (externo ao repositório, documentado):** chave de API no Core
  com permissão na stack, acesso público do runner ao Core (ingress/Tailscale
  Funnel ou self-hosted runner no tailnet), secrets/variável do GitHub e a
  procedure/action do smoke no Komodo.

### Merge do CI/CD no Komodo (2026-09-18)

PR #71 squash-mergeado em `b111225` (job `deploy` no ci.yml,
`scripts/komodo-deploy.sh` + `scripts/smoke-deploy.sh`, 12 testes contra
servidor HTTP fake, guia `docs/ci-cd-komodo.md`). Merge verificado:
`git diff HEAD~1..HEAD` sem remoções acidentais; suíte local 2.692 passados (14
pulados, 26 deselected) + os 8 jobs do CI verdes no PR (o `deploy` skipa fora
da main). Pipeline pronto; primeiro deploy automático depende do setup único
(chave de API, acesso do runner ao Core, secrets/variable do GitHub e a
procedure/action do smoke) — ver `docs/ci-cd-komodo.md`.

### CI/CD operacional no Komodo — runner, service user e smoke pós-deploy (2026-09-20)

O setup único documentado em `docs/ci-cd-komodo.md` foi executado e validado em
produção. Detalhes completos no guia; resumo não sensível:

- **Runner self-hosted** no host do Core (`hermesserver`, tailnet), labels
  `self-hosted,linux,kairos`, v2.337.0 em `~/actions-runner`, gerenciado como
  serviço systemd **de usuário** (`~/.config/systemd/user/actions.runner.kairos.service`
  via `systemctl --user`; `Linger=yes` garante o boot sem login) — substitui o
  auto-start por cron `@reboot`, sem precisar de sudo. `KOMODO_HOST=
  http://100.87.25.101:9120`.
- **Service user `kairos-ci`** (id `6aaf2b28…`) com permissão `Execute` na stack
  `kairos`, e chave própria `kairos-ci-deploy` gerada para ele; os GitHub secrets
  `KOMODO_API_KEY/KOMODO_API_SECRET` apontam para esse par. A chave do **admin**
  usada no lote inicial foi **removida** após a troca validada (menor privilégio).
- **Smoke pós-deploy automático na stack:** `post_deploy` da stack `kairos`
  (shell-only: curl + `case`, até 60s contra `http://100.87.25.101:9119/api/health`)
  roda no host (periphery) logo após o `Compose Up`; o Update só termina
  `Complete`/`success=true` com `{"status":"ok"}`. Armadilha registrada e
  corrigida: o comando executa no **container do periphery**, que **não tem
  `python3`** — a primeira versão (python) falhou e foi trocada por shell puro.
- **Validação final pelo pipeline** (run `35479709833`): os 10 jobs verdes;
  update `DeployStack` executado **por `kairos-ci`** (`6aaf2de5…`,
  `Complete`/`success=true`) com `Post Deploy` `success=true` (`smoke pos-deploy
  ok`); stack `deployed_hash == latest_hash` da `main`.
- A procedure/action `kairos-smoke-deploy`/`kairos-smoke` (deno no Core)
  permanece disponível para disparo manual do smoke.

## Continuação — CLI honesta: efeito real ou recusa barulhenta (2026-09-20)

Recorte das pendências de CLI: comandos que **alegavam sucesso sem efeito** (ou
destruíam sem salvaguarda) deixaram de fingir. Regra aplicada (AGENTS.md): estado
fabricado (exit 0) é bug proposital; recusar barulhento com `ExitCode.
NOT_IMPLEMENTED` (69) é melhor que fingir. Nenhum comando saiu do registro; todos
mantêm handler e `Status.IMPLEMENTED` — a recusa informada é a divergência
deliberada entregue (registrada em `docs/decisoes.md`, D-CLI.9).

### O que mudou

- **Estado fabricado → recusa 69**, com mensagem que aponta o efeito real
  ausente. A apuração por consumidor (grep em todo o código, fora de
  `kairos_cli/`) confirmou que o estado gravado/lido não tem consumidor:
  - `verify`: alegava "Verificação concluída" por achar dois arquivos (com
    caminho errado) — o `verify` real exige o executor de receitas do legado
    (bootstrap/build/test + readiness de porta), não portado.
  - `acp status` (sem servidor ACP; `kairos_acp` só tem primitivas de protocolo),
    `claw` (`start`/`status`; sem run-time de browser), `gui` (`start`/`status`;
    sem app desktop), `console start` (o efeito real é `console eval`),
    `update` (deploy via pipeline Komodo na imagem; git em dev).
  - `hooks` (`hooks.json` não é lido; hooks reais vivem em `kairos_plugins` e são
    registrados por plugins no runtime), `skin` (`ui.theme` sem consumidor; a web
    usa CSS próprio), `prompt-size` (`prompt_size` sem consumidor; o endpoint
    `/api/ops/prompt-size` do painel não está registrado), `pause`
    (`autonomy.json` não é lido; não há atividade autônoma a pausar),
    `pairing`/`peer` (`pairings.json`/`peers.json` não são lidos; gateway sem
    pareamento/peer).
- **`uninstall` fail-closed**: exige `--yes` (sem ele, imprime o que seria
  removido e recusa com erro) e recusa dentro de container (o home é volume da
  stack; a desinstalação é decisão de operação, fora do container). O efeito real
  permanece com `--yes`.
- `acp help` e `console eval` continuam informacionais/reais (exit 0).

### Validação

- Suíte local: **2.695 testes + 5.801 subtestes** passaram, 39 pulados, 1
  deselecionado (runtime_live). Regressões em `tests/test_cli_surface.py`
  atualizadas para afirmar a recusa (69) e a ausência de escrita dos arquivos
  fabricados; novos testes: `verify` não alega sucesso, `uninstall` sem `--yes`
  não remove, `uninstall --yes` remove um home real, `uninstall` recusa em
  container mesmo com `--yes` (`.container-mode` presente).
- `scripts/ci.sh --fast` completo: tudo passou (ruff, format, shellcheck,
  hadolint/stub, frontends, lock, testes).

## Continuação — teste local Telegram→Kairos com Bot API fake (2026-09-21)

A pedido da operação, a conexão Telegram→Kairos ganhou um **harness local sem
nenhuma rede real**: o teste sobe dois servidores de loopback na stdlib
(`http.server`), imitando a Bot API do Telegram e um LLM OpenAI-compatible, e
percorre o laço inteiro pelo caminho de produção.

### O que cobre (`tests/test_telegram_local_harness.py`)

- **Servidor fake `api.telegram.org`**: `getMe`/`getUpdates`/`sendMessage`/
  `sendChatAction`/`answerCallbackQuery`, servindo exatamente um `update`
  autenticado (long-poll com `offset` respeitado — a mesma regra da API real).
- **Servidor fake LLM**: `GET /v1/models` (descoberta → snapshot do catálogo)
  e `POST /v1/chat/completions` em SSE com resposta determinística e **sem
  `tool_calls`** (portanto sem depender de execução de ferramentas nem de
  socket do runtime).
- **Canal de entrada real**: `TelegramInbound` com `InteractionRouter` real
  (`build_interaction_router`), gateway de provedores real e adapter `custom`
  (`OpenAICompatibleAdapter`) apontado para o LLM fake via
  `provider_settings.custom.base_url`. O único ponto "fingido" é o endpoint do
  provedor (stub determinístico), por monkeypatch de
  `kairos_gateway.inbound._TELEGRAM_API` — o transporte, a autenticação pela
  lista de `allowed_user_ids`, o envio chunkado e a persistência do high-water
  mark são o código de produção.
- **Home descartável com cofre real**: vault encriptado com passphrase sintética
  (`KAIROS_DISABLE_KEYRING=1` + `KAIROS_VAULT_PASSPHRASE_FILE`), token de bot
  fake via `save_platform_secret` e chave fake do provider `custom` no mesmo
  cofre — o mesmo caminho de credencial da CLI e da web, sem nenhuma credencial
  real.

### O que cobre o teste

- **Laço feliz**: mensagem de um usuário autorizado vira turno do agente, o
  provedor fake responde em SSE, e o bot fake recebe um `sendMessage` com a
  resposta determinística (chat_id e texto exatos); `consumed` avança no
  arquivo `inbound-telegram.json` e o `getMe` de verificação acontece.
- **Fail-closed**: um usuário fora de `allowed_user_ids` não vira turno — o
  bot fake não recebe `sendMessage` nem o LLM fake é chamado; o `consumed`
  avança (o update é aceito no poll e ignorado pelo cinto estreito).

### Validação

- Suíte local: **2.697 testes + 5.801 subtestes** passaram, 39 pulados, 1
  deselecionado (runtime_live) — os dois novos testes são offline (loopback)
  e rodam na suíte normal, sem opt-in.
- `ruff check` e `ruff format --check` limpos no novo arquivo.

### Merge do PR #72 — CLI honesta e teste local Telegram→Kairos (2026-09-21)

PR #72 squash-mergeado em `a1e16c5` — os dois recortes acima juntos: **CLI
honesta** (comandos sem efeito real recusam barulhento com exit 69 e apontam o
efeito ausente; `uninstall` fail-closed com `--yes` e recusa em container;
D-CLI.9) e o **harness local Telegram→Kairos** (Bot API + LLM fakes em loopback
da stdlib, laço pelo caminho de produção). Merge verificado:
`git diff HEAD~1..HEAD` sem remoções acidentais (20 arquivos, tudo do recorte).
Suíte local **2.697 passados + 5.801 subtestes** (39 pulados, 1 deselected
runtime_live) + os 9 jobs de verificação verdes no PR (o `deploy` roda só na
main, pós-merge, via Komodo). Com o merge, o deploy automático do pipeline
Komodo já publica este recorte.

## Continuação — entrega externa do cron por canal (2026-09-21)

Blueprints (T-11) e a entrega pelo ledger do gateway (T-10) já estavam na main;
o que faltava do ponto "entrega a canais" era **exercitar o caminho de entrega
externa inteiro** — o que em produção atravessa dois processos: o dashboard roda
o `Scheduler` e o serviço `main-kairos` roda o gateway, compartilhando
`state.db`. Sem rede externa, graças ao mesmo padrão do harness de entrada
(servidores de loopback, fmt da stdlib, monkeypatch do endpoint do transporte).

- `tests/test_cron_delivery_local_harness.py` novo (2 testes offline):
  - **Laço feliz da entrega externa**: job com `delivery: telegram:CHAT` roda o
    turno pelo caminho real (`build_interaction_service` + LLM fake SSE sem
    `tool_calls`), a obrigação `cron-<execution>` nasce no ledger com o texto
    exato do turno; o `GatewayService` com o `TelegramAdapter` real (construído
    do mesmo home: `messaging.json` + cofre) drena `1` obrigação e o bot fake
    recebe `sendMessage` com `chat_id` e texto exatos; ledger confirma
    (`delivered == 1`).
  - **Fail-closed sem adapter**: `telegram` habilitado mas sem segredo no cofre
    → `build_platform_adapters` não constrói adapter; o gateway não finge:
    `delivered == 0`, a obrigação permanece `pending` e **nenhum** `sendMessage`
    chega ao canal fake.
- Validação local: suíte completa **2.699 testes + 5.801 subtestes** passados
  (39 pulados, 1 deselected runtime_live); `ruff check`/`format --check` limpos.
  Plano: `docs/superpowers/plans/2026-09-21-cron-entrega-externa.md`.

### Merge do PR #73 — entrega externa do cron por canal (2026-09-21)

PR #73 squash-mergeado em `e120004` (harness offline `test_cron_delivery_local_
harness.py`, 2 testes de loopback, + docs). Merge verificado:
`git diff HEAD~1..HEAD` sem remoções acidentais (3 arquivos, tudo do recorte).
Suíte local **2.699 passados + 5.801 subtestes** (39 pulados, 1 deselected
runtime_live) e os 9 jobs de verificação verdes no PR (deploy só na main).
O deploy automático do pipeline Komodo publica o recorte a seguir.

## Continuação — paridade inbound/outbound dos canais (2026-09-21)

Item 2 (conectores de canais): os quatro canais configuráveis (Telegram,
WhatsApp, Slack, webhook) agora têm **entrada e saída**. O Slack só entregava
(incoming webhook) e o webhook só postava (endpoints); este recorte fecha as
duas lacunas com o mesmo fail-closed dos canais existentes, tudo offline.

- **Slack entrada (Events API por webhook)** — `kairos_gateway/slack_inbound.py`
  novo, espelhando o WhatsApp: rota pública `POST /api/inbound/slack`
  (em `_OPEN_PATHS`); assinatura `X-Slack-Signature` `v0` (HMAC-SHA256 do corpo
  cru com o Signing Secret) com anti-replay de 5 min pelo
  `X-Slack-Request-Timestamp`; handshake `url_verification` devolve o desafio;
  `event_callback` `message` sem `subtype` vira turno assíncrono; allowlist por
  user ID (`U…`); resposta no canal da conversa (`slack:{channel}`). Sem
  segredo/desabilitado → 503; assinatura/janela divergente → 401.
- **Webhook entrada (ingestão por token)** — `kairos_gateway/webhook_inbound.py`
  novo: rota pública `POST /api/inbound/webhook`; token de ingestão no cofre
  (`X-Kairos-Webhook-Token`, comparação em tempo constante) + fonte autorizada
  (`allowed_sources`; vazia = ninguém fala); corpo
  `{"text", "source?", "reply_url?", "id?"}`; resposta volta pelo adapter
  entrante para o `reply_url` (ou endpoint padrão); `id` opcional dá
  idempotência. Sem token/desabilitado → 503; token divergente → 401.
- Schema e painel: `slack.inbound`/`webhook.inbound` em `config.py`
  (`_INBOUND_SCHEMAS`, `_INBOUND_ALLOWLIST_ITEM`, `default_config`);
  `INBOUND_SECRET_KEYS` ganha `signing_secret`/`ingest_token`; `InboundSecretBody`
  do painel grava/dropa os novos campos no cofre e o status expõe
  `campo_secreto`.
- Princípios mantidos: sem adapter de envio o turno não roda (nada de efeito
  fingido); dedupe em memória; aprovação de ferramenta não tem botões — recusa
  honesta aponta o painel.
- Testes: `tests/test_slack_inbound.py` + `tests/test_webhook_inbound.py`
  (35 unitários, fakes) + rotas/segredo/schema em `test_inbound_api.py` e
  `test_messaging_config.py`. Suíte local completa **2.753 testes + 5.801
  subtestes** passados (39 pulados, 1 deselected runtime_live);
  `ruff check`/`format --check` limpos. Plano:
  `docs/superpowers/plans/2026-09-21-canais-paridade-slack-webhook-inbound.md`;
  `docs/uso-por-canal.md` documenta o uso dos dois canais de entrada.

### Merge do PR #74 — paridade inbound/outbound de Slack e webhook (2026-09-21)

PR #74 squash-mergeado em `1b99a94` (recorte de canais: `slack_inbound.py` e
`webhook_inbound.py` novos + schema/rotas/segredo + docs). Merge verificado:
`git diff HEAD~1..HEAD` sem remoções acidentais (13 arquivos, tudo do recorte).
CI 10/10 verdes — um job de sessões Docker deu flake (timing no journal de
recuperação) e passou no re-run, domínio sem interseção com o recorte. Suíte
local **2.753 testes + 5.801 subtestes** (39 pulados, 1 deselected
runtime_live). O deploy automático do pipeline Komodo publica o recorte a
seguir.

### Aceite operacional — MCP, plugins, skills, TUI/desktop e perfis isolados (2026-09-21)

Item 3 da sequência. As cinco superfícies existem como **camadas de componente**
sem consumidor vivo em runtime — decisão de desenho registrada (`docs/decisoes.md`
Tarefas 9–19; o worker desliga plugins/skill_search, não há processo MCP/TUI/
Desktop). O aceite exercitou as **entradas executáveis reais** em home
descartável e registrou o que NÃO foi certificado, sem efeito fingido.

- Suítes reais: Python `test_tui_host.py` + `test_mcp.py` + `test_plugins.py` +
  `test_skills.py` + `test_cli_surface.py` + `test_web.py` — **267 testes + 5.132
  subtestes verdes**; TUI vitest **17/17**; Desktop vitest **18/18**;
  `tsc --noEmit` limpo nas duas.
- CLI (24 execuções observadas, `bash /tmp/kairos-aceite-cli.sh`): `mcp list`,
  `plugins list` (vazio/semeado), `skills list`, seed `sync_bundled_skills`
  (4 skills de primeiro nível — o catálogo tem 201 embarcadas em 31 categorias
  aninhadas; o seed varre só filhos diretos, limitação honesta), `sync status`
  (4 rastreadas), `profile show|list` e `.profile-name`. Recusas fail-closed
  **69 sem efeito**: `mcp remove|test`, `plugins install|remove|update`,
  `skills add|install|remove|tap`, `profile delete`, `gui start|status`,
  `hooks list|use --hook`; `kairos tui` não existe.
- Web skills (TestClient, app real, home descartável): **10/10** — 401 sem
  token, 201 skills listadas com categorias, leitura builtin aninhada, PUT na
  raiz do usuário (arquivo real), travessia `..` → 400 e nada fora do home,
  toggle escreve `skills-disabled.json` de verdade.
- Contrato de plugins (script descartável): **9/9** — manifesto v2
  ACTIVE / DISABLED_MISSING_ENV (com o que falta), kind desconhecido coagido
  para standalone, hook inexistente recusa, HookRegistry run-all com plugin
  quebrado isolado, storage isolado em `<home>/plugin-data/`.
- Não certificado (e não fingido): consumidor runtime de MCP/plugins/skills não
  existe; `kairos mcp serve` não foi portado (as 2 ferramentas não-publicadas
  exigem a IPC de aprovação primeiro); instalação de plugins e tap de skills
  seguem como falha fechada (69).
- CI revalidou tudo (recorte só de docs; 8 jobs de verificação). Plano:
  `docs/superpowers/plans/2026-09-21-aceite-operacional-superficies.md`.

### Merge do PR #75 — aceite operacional de MCP, plugins, skills, TUI/desktop e perfis isolados (2026-09-21)

PR #75 squash-mergeado em `31d93a2` (recorte só de docs: plano de aceite +
seção acima). Merge verificado: `git diff HEAD~1..HEAD` sem remoções acidentais
(2 arquivos, 121 inserções, nenhuma deleção). CI 10/10 verdes. Registro do
incidente de infra: entre ~04:32 e ~11:55 UTC o GitHub Actions parou de
provisionar runners — todos os jobs de todo run (PR, push e `workflow_dispatch`)
falharam em ~3 s com zero steps e `runner_id: 0`, sem incidente no status
público; o repo era **privado** e o plano pessoal não tem segundos de reprodutor
próprio, consistente com esgotamento de cota de minutos de Ações. O repositório
foi tornado **público**, os runs voltaram a provisionar e a run `pull_request`
do PR (#35562873981, head `4f8be50ad7`) re-rodada passou. Suíte local na
branch: 2.753 testes + 5.801 subtestes.

### Merge do PR #76 — plano P2 refletido (2026-09-21)

PR #76 squash-mergeado em `d5876e8` (recorte só de docs:
`docs/plano-ferramentas.md`). Merge verificado via `git diff HEAD~1..HEAD`
(1 arquivo, 24 inserções / 2 deleções, tudo do recorte). CI 10/10 verdes. O
plano P2 fica com as entradas de Slack e webhook (item 2) fechadas como
implementadas; resta a única candidata P2 — calendário/lembretes — com a
decisão de produto formalizada **em aberto** (fonte local/`check_fn` vs Google
Calendar vs adiar para P3); o documento segue sendo proposta, nada foi
implementado por ele.

Nota: os runs da main de 04:32 (merge do PR #74) falharam na indisponibilidade
e **não publicaram** o recorte de canais no pipeline; o próximo deploy da main
publica os itens 2–4 juntos.

### Merge do PR #77 — calendário/lembretes (fonte local, gated) (2026-09-21)

PR #77 squash-mergeado em `4324e01` — a etapa 3 do plano de ferramentas para a
única candidata P2: ferramenta `calendar` lendo de **fonte local** `.ics`
(`calendar.source` em `<home>/config.yaml`), sem conta de terceiros nem rede
(opção 1 do plano, autorizada). Merge verificado via `git diff HEAD~1..HEAD`
(8 arquivos, 1.451 inserções / 1 deleção — só o recorte: `kairos_tools/ics.py`,
`kairos_tools/calendar.py`, `kairos_tools/__init__.py`,
`kairos_integration/chat_tools.py`, testes e plano datado). CI 10/10 verdes.

Escopo honesto documentado no plano datado
(`docs/superpowers/plans/2026-09-21-calendario-icnfonte-local.md`): RRULE é
lido e **marcado, não expandido** (v1); mutação (`add`/`rm`) exige arquivo
único e aprovação por turno (`today`/`range` fluem); diretório é somente
leitura; arquivo corrompido é erro nomeado fail-closed; flutuante assume fuso
local sinalizado. Exigência explícita de `limite` (1–200) em leituras, sem
defaults silenciosos.

### Merge do PR #78 — decisão do calendário fechada no plano (2026-09-21)

PR #78 squash-mergeado em `49adf2c` (só docs: `docs/plano-ferramentas.md`,
24+/22-). Merge verificado via `git diff HEAD~1..HEAD` (1 arquivo, 24 inserções
/ 22 deleções). CI 10/10 verdes — o run inicial falhou num teste de cancelamento
(`test_runtime_service` — TimeoutError numa corrida de asyncio, sem relação com
o PR de docs); re-run do job passou, confirmação de flake.

Fecha o ciclo da candidata P2 "Calendário / lembretes": decisão **fonte local
(opção 1)** escolhida pela usuária e v1 entregue (PR #77) passam a constar como
implementado no plano; o `Estado atual do toolset` ganhou `git` e `calendar`
(registrados mas ausentes da lista). Resta em aberto só a metade "lembretes
proativos" — regride apenas com uso real observado.

### Merge do PR #79 — monitor de calendário no cron (2026-09-22)

PR #79 squash-mergeado em `b9fd444` — a segunda metade da candidata P2:
lembretes proativos via `kairos_cron`, monitor de tipo `calendar` que lê o
`.ics` da fonte local **em processo** (sem shell) e dispara turno só com evento
novo na janela. Merge verificado via `git diff HEAD~1..HEAD` (17 arquivos,
1.113 inserções / 51 deleções, sem remoções acidentais). CI 10/10 verdes no PR.

- Núcleo em `kairos_cron/calendar_monitor.py`: `check_calendar_monitor` é
  fail-closed (fonte ausente/corrompida ⇒ `SOURCE_ERROR`, nunca "mudança");
  janela padrão 120 min (máx. 1440); lembrança única por evento/UID via estado
  `{remindidos, last_changed_at, last_checked_at}`; bloco injetado no prompt ao
  início do turno (`## Agenda próxima …`), batido no GPT depois do notepad.
- Baseado nos monitores de fonte do tipo `script` (PR anterior): `monitor.py`
  e `jobs.py` ficaram kind-aware (`validate_monitor_state`/`default_monitor_state`
  com default `"script"`, lote existente intacto), power um tick suprimido não
  reserva ocorrência nem grava no ledger.
- Superfícies: CLI `cron create --monitor-calendar [--window-minutes N]`,
  subcomando `monitor-calendar-set`, `monitor-run` despacha por tipo; API
  `MonitorSet {type, script, janela_min}` e `PUT /api/cron/jobs/{id}/monitor`;
  painel com `monitorInfo` genérica e calendar read-only; blueprint
  `agenda-lembrete` (catálogo 12→13, teste virou piso `>= 12`).
- Validação local: suíte completa **2.814 aprovados / 39 skips (imagem) /
  1 deselect (runtime_live) / 5.806 subtests**; Ruff, formato, tipos e
  `scripts/ci.sh --fast` verdes (inclui tsc+vitest dos frontends).
  Plano datado: `docs/superpowers/plans/2026-09-22-lembretes-monitor-calendario.md`.

A metade "lembretes proativos" da candidata P2 **fechou**: regride apenas com
uso real observado (job de agenda + `.ics` reais). Próximo passo do plano:
v2 do calendário com RRULE **expandido** via `python-dateutil` (passo 3) e,
em seguida, ferramentas via MCP de terceiros (passo 4).

### Merge do PR #80 — calendário v2: RRULE expandido na janela consultada

- **`feat(calendar)` steps 3 do plano de ferramentas.** `python-dateutil`
  promovida a dependência **direta** (`>=2.9.0.post0`, já transitiva via
  `croniter` — o `uv.lock` só subiu o status; nada de novo no grafo).
- `kairos_tools/calendar.py`: `occurrences_in_window()` expande a recorrência
  **dentro da janela consultada** — ancorada em `DTSTART`, honra
  `FREQ`/`INTERVAL`/`COUNT`/`UNTIL`/`BYDAY` via `dateutil.rrule`; nunca
  materializa a série inteira (janela-bounded). Teto de 5.000 ocorrências por
  evento na janela ⇒ `IcsParseError` fail-closed ("refine o intervalo"), nunca
  truncamento silencioso de lembrete. `today`/`range` devolvem **cada
  ocorrência**; `_serialize_event` emite `"recorrencia": "expandida"` + o
  `rrule` cru no lugar do marcador v1. RRULE inválido ⇒ `success: False`
  fail-closed, mesmo tom de arquivo corrompido.
- `kairos_cron/calendar_monitor.py`: usa a mesma expansão — a janela lista as
  ocorrências e o monitor lembra **uma vez por ocorrência** (chave
  `start_utc|uid` já distinguia dias distintos). Um evento diário lembra todos
  os dias, não só na DTSTART.
- Escopo honesto documentado (docstrings + `docs/plano-ferramentas.md`):
  `EXDATE`/`RECURRENCE-ID` continuam fora — a expansão honra só o `RRULE` do
  VEVENT; mutação continua escrevendo evento único (criar recorrência via
  ferramenta não é deste lote).
- Testes: 6 novos (expansão na janela futura, DTSTART também aparece, `today`
  pega ocorrência recorrente, `COUNT` finito não estoura, RRULE inválido
  fail-closed, e no monitor: lembrete por ocorrência em dias seguidos +
  `check_calendar_monitor` expandindo na janela). Validação local: suíte
  completa **2.820 aprovados / 39 skips / 1 deselect / 5.806 subtests**; Ruff,
  formato, `uv lock --check` e `scripts/ci.sh --fast` verdes. Plano datado:
  `docs/superpowers/plans/2026-09-22-calendar-rrule-v2.md`.
- Pós-merge: `git diff HEAD~1..HEAD` = 13 arquivos, 355+/47–, **0 remoções
  acidentais** (linhas removidas = marcador v1, `_matches`/`_window_match`,
  docstrings antigos e reordenamento em `SOURCES.txt`).

Com isso a candidata P2 calendário está **fechada por completo**: ferramenta +
lembretes proativos + recorrência. Próximo passo do plano: **passo 4 — P3,
ferramentas por MCP de terceiros** (decisão da usuária de 2026-09-22, junto com
a do `python-dateutil` deste lote).

### Merge do PR #81 — passo 4: ferramentas de terceiros por MCP (P3)

- **Candidata P3 do plano de ferramentas entregue:** consumidor MCP com cinto
  estreito — servidores em `mcp_servers` (chave top-level, ref. MCP-02) no
  `<home>/config.yaml` expõem ferramentas no turno com namespace da spec
  `mcp__<servidor>__<ferramenta>` (delimitador duplo) e **aprovação por turno
  obrigatória para toda** chamada `mcp__*` (fail-closed: schema de terceiro não
  permite inferir mutação).
- Runtime cliente **stdio em stdlib, zero dependência nova**
  (`kairos_mcp/runtime.py`): `subprocess.Popen` + JSON-RPC 2.0 (1 linha por
  mensagem), leitura crua do fd com `select` + `os.read` (sem double-buffer de
  wrapper textual), `_StderrSink` drenando stderr, sessão **por chamada** com
  encerramento limpo terminate→kill→join (nunca zombie), paginação de
  `tools/list` (teto 10 páginas), resposta a requisições do servidor com
  `-32601`, blocos não-textuais viram descritores honestos (`[bloco MCP image
  — <uri>]`), `isError` do servidor ⇒ erro nomeado fail-closed, resultado pelo
  `truncate_mcp_text_result` no teto rígido (acima do spillover, T-21).
- Toolset `mcp` gated e honesto (`kairos_tools/mcp_tools.py`): sem `mcp_servers`
  válido ⇒ **zero ferramentas** (fail-closed). Boot lê o cache de schema
  (`<home>/mcp/`) **sem spawn**; cache ausente sincroniza no registro (nunca
  sob pytest nem `KAIROS_MCP_OFFLINE=1`); `sync_mcp_servers(home)` é o on-ramp
  explícito com relatório; servidor configurado que falha ⇒ zero ferramentas
  daquele server + log, nunca "sucesso sem efeito". Transportes http/sse são
  recusados barulhentos. `_load_config` blindado (interpretador YAML que lança
  `ValueError`/`RecursionError` em config venenosa não derruba mais o import
  em subprocessos como o `healthcheck` do broker).
- Chat (`kairos_integration/chat_tools.py`): `_is_chat_tool` = allowlist
  estática **ou** prefixo `mcp__`; `needs_tool_approval("mcp__*") is True`
  sempre; docstring atualizada (nunca despachamos runtime/git/calendar
  internos nem blueprints no Chat).
- Testes com **servidor MCP fake real** (`tests/fake_mcp_server.py`, stdio
  JSON-RPC de verdade — nenhum mock de transporte): sync pelo pipe, registro
  sem spawn via cache, paginação (`KAIROS_FAKE_MCP_PAGES`), notificações e
  requisição do servidor não interrompem a resposta, stderr ruidoso drenado,
  bloco não-textual, `isError`, servidor que morre no `tools/call`, recusa no
  `initialize`, config inválida/sem config não expõe nada, transporte não-stdio
  recusado barulhento, aprovação `mcp__*` sempre no Chat.
- Validação local: suíte completa **2.837 aprovados / 39 skips / 1 deselect /
  5.806 subtests**; Ruff, formato, `uv lock --check` e `scripts/ci.sh --fast`
  verdes. Plano datado: `docs/superpowers/plans/2026-09-22-mcp-terceiros.md`.
- Pós-merge: `git diff HEAD~1..HEAD` = 12 arquivos, 1233+/9–, **0 remoções
  acidentais** (linhas removidas = decisões provisórias do plano alinhadas ao
  desenho final e `resources`/`instructions` fora do escopo no plano).

Com isso a candidata P3 "ferramentas por MCP de terceiros" está **entregue**.
Próximo passo natural do plano: T-28 (mail/email/lembretes por canais) e a
candidata restante do P3 (execução de código isolada por sessão) seguem na
fila, regredindo apenas com uso real observado.

## Entrega do lote — executor real do `kairos verify` (2026-09-25)

O `verify` saiu da recusa honesta (D-CLI.9) para efeito real, encerrando a
promessa daquele recorte: detecta a receita, roda fases e prova readiness.

- Executor baseado na receita (`kairos_cli/verify_recipe.py`): `Recipe` com
  `to_dict`/`from_dict` tolerante (aliases do legado), detecção por kind na
  ordem do legado (package.json → Python django/fastapi/flask/genérico → Go →
  Rust → Maven → Gradle → Makefile → compose), `detect_package_manager` por
  lockfile, inferência de porta do comando de start, manifesto em
  `.kairos/environment.json` (`load_manifest` tolerante a corrompido,
  `save_manifest` com envelope versionado, `load_or_detect` — manifesto vence
  a detecção).
- Executor de fases (`kairos_cli/verify_runner.py`): `PhaseResult`/
  `ReadinessResult`/`VerifyResult` (com `ok` e `to_dict`), tail 2000,
  timeout por fase, stop-on-failure, poll de readiness (HTTPError = serviço de
  pé), teardown do grupo (`start_new_session` + killpg — subprocessos do dev
  server não ficam órfãos).
- **Sem shell (D-CLI.10)**: o gate SEC-SRC-004 (auditoria de segurança do
  repo, HIGH, teste de repositório exige zero achados severos) derrubou o
  port 1:1 do `shell=True`. Execução via `shlex.split` com recusa barulhenta
  (`UnsupportedCommand`) para metacaracteres que o executor não honra —
  melhor recusar que executar errado (fail closed).
- Comando (`kairos_cli/verify.py` + `main.py` + `handlers.py`): raiz
  `--path`/cwd, não-diretório → 2, sem receita → 1 apontando o manifesto,
  `--json` em linha única com shape `{ok, recipe, source, phases, readiness,
  unsupported}`, `--save`, `--detect-only`, `--phase` (bootstrap/build/
  test/start), `--timeout`, `--ready-timeout`, `--skip-start`, `--port`.
  Relatório humano com PASS/FALHA/TIMEOUT/RECUSADO.
- Testes em subprocesso real (sem mock de transporte): `tests/test_verify_
  recipe.py` (detecção por kind + pacote manager, manifesto roundtrip/
  corrompido/prioridade, aliases), `tests/test_verify_runner.py` (fases com
  true/false/timeout, readiness com `http.server` + porta que não responde +
  verificação de porta devolvida ao SO, recusas de metacaractere), `tests/
  test_cli_verify.py` (projeto fake Makefile, shape do JSON, exits 0/1/2).
  `test_verify_nao_alega_sucesso` virou `test_verify_agora_tem_efeito_real_.
  _e_recusa_projeto_nao_reconhecido`.
- Fora de escopo (registrado no plano): `kairos_tools` intacto (verify é CLI
  de dev), sem storage novo, ausência de receita = recusa honesta que ensina
  o manifesto.
- Validação local: suíte completa verde (2.884 aprovados no recorte/suíte
  com auditoria + 39 skips + 1 deselect + 5.806 subtests), Ruff + `ruff
  format --check` e 132 testes do recorte verdes. Plano datado:
  `docs/superpowers/plans/2026-09-25-verify-executor.md`, divergência
  registrada como D-CLI.10 em `docs/decisoes.md`.

Próximos da fila (ordem aceita): `kairos mcp serve`, T-28 (mail/lembretes por
canais) e execução de código isolada por sessão (P3).

## Entrega do lote — servidor MCP `kairos mcp serve` (2026-09-25)

T-24 só declarava o lado servidor; o protocolo e a entrada chegam agora como
`kairos mcp serve` — servidor **stdio puro em stdlib**, sem o pacote `mcp`
(D-MCP.11), espelhando o que o cliente `kairos_mcp/runtime.py` já consome
(JSON-RPC 2.0, uma mensagem por linha UTF-8, `2024-11-05`).

- Contrato (`kairos_mcp/serve.py`): primeiro plano, stdin/stdout dedicados a
  JSON-RPC apenas, encerra 0 no EOF; `initialize` → `notifications/initialized`
  → `tools/list` → `tools/call`; requisição desconhecida `-32601`, notificação
  descartada, JSON inválido `-32700`.
- Ferramentas com dono real, nunca sucesso inventado: `conversations_list`
  (sessões `hidden=0`, busca textual como a tela, filtro `platform` honesto),
  `conversation_read` (transcrição em ordem, conteúdo truncado a 2000),
  `session_info` (seleção de modelo/contagens/custo/tags), `conversation_search`
  (SearchIndex FTS5→trigram→CJK→LIKE), `events_poll` (EventBridge com baseline
  por sessão; cursor = id global de mensagem), `messages_send` (envia agora via
  adapter e **grava a obrigação no ledger durável** — `record` → `claim` →
  adapter → `confirm`/`release`/`abandon` — plataforma não entregável é recusa
  honesta, não entrega fingida), `platforms_list`. **`attachments_list` não é
  publicada** (nada persiste anexo no Kairos → publicar seria sucesso sem
  efeito; vai a `UNPUBLISHED_TOOLS`); `events_wait` (long-poll) não portado.
- Comando (`commands.py`/`handlers.py`): `kairos mcp serve` sai de
  inexistente para primeiro plano; o próprio druk da sessão CLI herda a
  superfície das conversas do Kairos.
- Testes (`tests/test_mcp_serve.py`): processo real em subprocesso
  (stdio de verdade, sem mock de transporte), shape do `tools/list`,
  recusa honesta de plataforma não entregável, `initialize`/erros JSON-RPC,
  fim limpo no EOF.
- Divergências D-MCP.11 em `docs/decisoes.md`; plano datado:
  `docs/superpowers/plans/2026-09-25-mcp-serve.md`. Validação local do lote:
  suíte completa verde, Ruff + `ruff format --check`, `scripts/ci.sh --fast`.

Próximos da fila (ordem aceita): T-28 (mail/lembretes por canais) e execução
de código isolada por sessão (P3).

## Entrega do lote — canais de e-mail e lembretes por agenda (2026-09-28)

T-28 entrega o **e-mail como canal de saída** (gateway de delivery por SMTP em
biblioteca padrão) e o **lembrete por agenda `once`** — o par calendário/cron
que anota e, no acionamento, dispara a mensagem pelo canal com a hora local do
destinatário.

- Canal (`gmail`/`smtp`) em `kairos_gateway/adapters/email_adapter.py`:
  obrigações idempotentes entregues por ordem (anexos não são suporte — carpem
  o ledger com `permanent_failure`); envio por `smtplib` + certificado nativo,
  sem lib nova; `KAIROS_SMTP_CONNECT_TIMEOUT`, `KAIROS_SMTP_OPEN_TIMEOUT` e
  `email_password` criptografado no vault. **Teste contra sink SMTP real em
  processo** (`tests/smtp_sink.py`).
- Compartilhamento da cadeia: `direct_send` é o módulo único do encaminhamento
  imediato (telegram, slack, webhook, whatsapp e agora email chamam a mesma
  função), com rotação por `pending_outbound_messages`.
- Lembretes: `kairos remind "mensagem" once "2026-09-30T14:00"` agendo no
  cron; `kairos_cron/remind.py` dispara no vencimento com o `render scheduler`
  portado e hora local (que não muda no meio da vida do agendamento — D-T28.1).
- `kairos email test` **recusa com falha real** quando o canal está desabilitado
  (exit não-zero), em vez de "sucesso" sem efeito, e o `manifest` do canal
  mostra SMTP lendo `email_password` do vault.
- Divergências D-T28.1–5 em `docs/decisoes.md`; plano datado:
  `docs/superpowers/plans/2026-09-27-t28-email-lembretes.md`. Validação: suíte
  completa verde, Ruff, `scripts/ci.sh --fast`.

### Merge do PR #84 — canais de e-mail e lembretes por agenda (2026-09-28)

Merge squash `581999b`; verificado o diff do merge sem remoções.

## Entrega do lote — fronteira de execução por sessão (P3, 2026-09-28)

Recorte confirmado: **só consertar** a fronteira existente do caminho de agent
runtime, sem superfície nova (a "sandbox externa para o turno comum" fica
registrada como rastreabilidade — D-RT.1).

- `code_execution.*` com efeito real (`kairos_runtime/execution.py`):
  `ExecutionLimits` com padrões da spec (timeout 300 s, stdout 50 KB, stderr
  10 KB — D-RT.3), parse **fail-closed** (config malformado levanta, tetos de
  sanidade) e `load_execution_limits(home)` lendo `config.yaml`. Aplicado a
  `DockerWorker.execute` (substitui os 5000 ms/64 KiB hardcoded) e ao CLI
  experimental (`--config-home`), com os limites aplicados reportados na saída.
- Camada 1 com consumidor real: `kairos approvals test --isolated-backend`
  aciona `CONTAINER_SKIP` (backend atestado: o sandbox é a fronteira —
  D-RT.2). Teste em subprocesso real: `rm -rf /` → allow na Camada 1 com a
  flag, deny sem ela.
- Fail-closed do turno `agent_runtime` (`kairos_integration/router.py`):
  sessão de agent runtime sem host → recusa nomeada (`unavailable`) no CLI e
  na web, **nunca** degrada para o modo model nem explode em `AttributeError`;
  `aclose` tolera `runtime_client=None`. Cobertura web de ponta a ponta com
  roteador real + socket ausente.
- Decisões D-RT.1–3 em `docs/decisoes.md`; plano datado:
  `docs/superpowers/plans/2026-09-28-p3-fronteira-sandbox.md`. Validação:
  suíte completa **2937 passed, 39 skipped, 1 deselected**, Ruff, `ruff format
  --check`, `scripts/ci.sh --fast`.

### Merge do PR #85 — fronteira de execução por sessão (P3) (2026-09-28)

Merge squash `5fe6d4f`; verificado o diff do merge sem remoções.

## Entrega do lote — sandbox do turno comum (P3, Opção 2, 2026-09-28)

Recorte confirmado com a usuária em 2026-09-28: **só `bash`/`terminal`** do
turno comum dentro do worker Docker atestado por sessão; nada mais muda de
superfície.

- `kairos_integration/chat_sandbox.py`: `ChatBashSandbox` por serviço, um
  worker atestado por conversa (lazy, reutilizado entre turnos; worker falho
  autofechado não é reutilizado). `bash`/`terminal` (via `SANDBOX_ALIASES`) →
  `worker.execute(["/bin/sh","-c",command], cwd, limits)`; outros nomes
  delegam ao `registry.dispatch`, no host, inalterado.
- Opt-in `config.yaml → chat.sandboxed_bash: true`, com parse fail-closed
  (`parse_chat_sandbox_config`; não-bool → `ValueError`) ligado na composição
  (`build_chat_sandbox`). `kairos config check` valida só o YAML — o gate real
  é o parse no caminho de composição.
- **Sem fallback para o host**: sandbox indisponível (docker ausente, falha de
  fábrica) é erro nomeado `unavailable` (`is_error=True`); o host só executa
  `bash` quando a chave está off.
- `DockerWorker.execute` ganhou `cwd` (default `/workspace`, validado sem
  escape) — aditivo; `timeout` efetivo do bash = `min(timeout_arg,
  code_execution.timeout_seconds)`; `cwd` fora de `/workspace` →
  `invalid_arguments`.
- Aprovação por turno do `bash` inalterada (`MUTATING_TOOLS`); turno completo
  com sandbox ativo e com sandbox indisponível cobertos por teste.
- Tests: 15 novos em `tests/test_chat_sandbox.py` (contrato do despacho com
  worker-double, ciclo de vida, gate fail-closed, indisponibilidade sem
  fallback host) + integração Docker offline em
  `tests/test_external_sandbox_integration.py` (bash/terminal no container
  atestado, host intacto, worker por conversa removido após `aclose`).
- Decisão **D-RT.4** em `docs/decisoes.md`; plano datado:
  `docs/superpowers/plans/2026-09-28-p3-sandbox-turno-comum.md`. Validação:
  suíte completa **2962 passed, 41 skipped, 1 deselected**, Ruff, `ruff format
  --check`, `scripts/ci.sh --fast`.

## Entrega do lote — CLI oficial, lote 1: shell, config e contexto (2026-09-29)

Recorte confirmado com a usuária em 2026-09-29 (plano
`docs/superpowers/plans/2026-09-29-cli-oficial.md`): shell interativo +
`config set/edit` + `kairos context` + guia de extensão + home unificado,
**mantendo o parser argparse declarativo** (sem rewrite).

- `kairos` sem comando em **TTY** abre um shell de acolhimento (`kairos_cli/
  shell.py`): menu numerado (analisar projeto / chat interativo / contexto /
  sair) e linha livre (comando conhecido direto; senão prompt rápido `run`).
  Cada opção vira o argv exato de `main(...)` — sem lógica duplicada, mesma
  árvore, mesmos handlers, mesmo core (D-PC.1). Sessão do shell:
  `KAIROS_SHELL_SESSION` (padrão `cli`). **Fora de TTY** (pipe/CI) continua
  ajuda + `ExitCode.USAGE`; `main([]) == 2` preservado por teste.
- `config set KEY VALUE`: scalar YAML tipado (`true`→bool, `42`→int, texto
  comum→str), cria nós pontilhados e preserva o resto do arquivo (tmpfile +
  `os.replace` via `save_config`). `config edit`: `$EDITOR`/`VISUAL`, fallback
  `vi`, sentido `spawn` injetável; erro do editor é exit 1 — recusa, não
  silêncio.
- `kairos context` (`kairos_cli/context.py`): leitura honesta de `state.db` —
  total de sessões e a mais recente (id, fonte, `execution_kind`, `message_
  count`) + contorno do ambiente (home, perfil, container, versão). Sem banco,
  responde "nenhum turno persistido ainda" **sem criá-lo** (regra do
  `insights`). `--json` para script.
- `KAIROS_HOME` unificado: `config.get_config_path()` passou a usar
  `startup_fast.resolve_kairos_home` (com `expanduser`) — era resolvido em dois
  lugares e divergia no uso de `~`.
- Guia de extensão `docs/guia-cli-comandos.md` (árvore declarativa → handler →
  testes; recusa 69; "sem lógica core na CLI").
- Decisões **D-CLI.11** (shell é guard de TTY que delega, não parser novo) e
  **D-CLI.12** (`kairos context` é leitura honesta do estado) em
  `docs/decisoes.md`. Comando `context` entrou em `PROPRIOS_DO_KAIROS` no
  teste de superfície (evidência de 48 herdados preservada).
- Testes: `tests/test_cli_shell.py` (29). Validação: suíte completa **2991
  passed, 41 skipped, 1 deselected**, Ruff, `ruff format --check`,
  `scripts/ci.sh --fast`.

## Entrega do lote — hooks de plugin de verdade (2026-10-02)

O lote escolhido (Opção A) fecha a lacuna mais irritante da spec de plugins:
`HookRegistry`, `load_manifest` e `resolve_state` existiam testados e **sem
nenhum consumidor no build** — um plugin podia declarar `provides_hooks` e nunca
ser chamado.

- **Descoberta e registro** (`kairos_plugins/loader.py`): `<home>/plugins/*/`
  com `plugin.yaml` + `plugin.py`; registro cruzado com `provides_hooks`
  (D-PLUG.1); falha suave com `error`/`missing_env` visíveis; bundled tem
  precedência sobre o usuário; `plugins.disabled` desliga sem desinstalar
  (D-PLUG.4). Parse de config **fail-closed**, regra única em
  `disabled_from_config`.
- **Emissor** (`kairos_plugins/emitter.py`): `EMITTED_HOOKS` como fonte única do
  emissor **e** do relatório do CLI — os dois não podem divergir. Seis hooks de
  observação; `transform_*` e `pre_verify` explicitamente fora (D-PLUG.2).
  Callback síncrono vai para `asyncio.to_thread` (D-PLUG.3). Emitir um hook sem
  emissor é `UnknownHook`, não no-op.
- **Núcleo** (`kairos_integration/interaction_service.py`): o serviço aceita
  `hooks=` e emite `on_session_start`/`on_session_end` no ciclo do turno,
  `pre_llm_call`/`post_llm_call` por rodada do provedor e
  `pre_tool_call`/`post_tool_call` **só na ferramenta que rodou** — recusa por
  aprovação e limite de ferramentas não passam pelo par, porque não houve
  execução. `build_plugin_hooks` devolve `None` sem plugin nenhum: instalação
  sem plugins não paga nada por ter emitter no caminho.
- **CLI**: `plugins list` e `hooks list` leem o registro real (estado por
  plugin, hooks declarados × registrados, os quatro números de hooks);
  `hooks use` segue em **69** dizendo o que governs (D-PLUG.5).
- **D-PLUG.6** (recorte de 2026-10-03, opção "A" escolhida pela usuária): o hook não
  decide o desfecho do turno — falha e até `CancelledError` de callback viram
  log, enquanto cancelamento de quem aguarda continua cancelando. O `outcome`
  distingue `turn_end`/`turn_error`/`interrompido`, e o `GeneratorExit` do
  fechamento normal do async generator deixou de ser contado como
  interrupção (bug encontrado pelo teste: todo turno normal dizia
  "interrompido" ao plugin).
- **Decisões**: D-PLUG.1 a D-PLUG.6 em `docs/decisoes.md`.
- **Testes**: `tests/test_plugin_hooks.py` (36) — descoberta, falha suave,
  precedência, parse fail-closed, emissor, ponte `<home>/plugins` → registro →
  emissor → turno com um plugin de verdade escrevendo em disco, e os dois
  comandos da CLI com `KAIROS_HOME` temporário, desfecho do turno e
  cancelamento externo. Validação: suíte completa
  **3027 passed, 41 skipped, 1 deselected**, `ruff check .`,
  `ruff format --check .`.

## Entrega do lote — família stream de plugin (2026-10-03)

Segundo recorte da unit `plugins`, escolhido pela usuária: a família `STREAM`
(RF-08, **Must**), que estava registrada desde o lote anterior e nunca disparada.
`on_stream_start`, `on_stream_delta` e `on_stream_end` são **Must** da spec
(`_reversa_sdd/plugins/requirements.md:49`): disparados assincronamente fora do
caminho do token, com payload normalizado, observando sem transformar.

- **Despachante** (`kairos_plugins/stream_dispatcher.py`): `enqueue` síncrono,
  sem `await` e sem alocar quando ninguém escuta; fila **bounded por callback e turno**
  (256) com thread daemon exclusiva por callback e turno; fila cheia descarta o
  mais antigo, conta e loga esparso; `aclose` esvazia a fila com teto de 2 s e
  cancela o worker que travou.
- **Dois modos, sem sobreposição** (`kairos_plugins/emitter.py`): `ENQUEUED_HOOKS`
  ao lado de `EMITTED_HOOKS`, disjuntos, e `emit` **recusa** a família stream com
  `UnknownHook` — observar por `await` virou erro de programação, não
  degradação silenciosa.
- **Núcleo** (`kairos_integration/interaction_service.py`): `on_stream_start` na
  abertura de cada stream do provedor (com `attempt`, que é o que distingue
  retry de reconexão), `on_stream_delta` por delta de texto e de reasoning,
  `on_stream_end` no fechamento com `final_text`/`finished`/`error`; dreno no
  `finally` do turno.
- **Entrega do desfecho após limpeza operacional e antes do dreno**: o produtor
  fecha histórico, gateway e posse antes de entregar `turn_end`; só o dreno
  dos observadores ocorre depois. Filas exclusivas do turno preservam outro
  turno ativo, e a sentinela espera capacidade sem perder um evento adicional.
  O timeout de 2 s também cobre essa espera. O stream fecha até 2 s depois do
  `turn_end`, e nunca antes.
- **Shutdown isolado do executor do core**: callback bloqueado não ocupa
  `asyncio.to_thread` nem impede a saída do CLI. O teste roda um subprocesso
  com callback que nunca retorna e confirma sua saída sem liberar o callback.
- **Fim observado após fechamento do provider**: `on_stream_end` reflete uma
  falha de `aclose`, preservando a falha original quando ambas ocorrem.
- **CLI**: `hooks list` distingue o que o runtime **emite (await)** do que ele
  **enfileira (stream)**, com as duas contagens; `on_interim_message` segue
  **SEM EMISSOR** — não há superfície de mensagem interina no Kairos (o legado
  emite para o TUI), e emitir seria inventar uma.
- **D-PLUG.7** em `docs/decisoes.md`: observar não vira intervir (o callback
  recebe `callback(**item)`, dict novo dele — a não transformação é estrutural,
  não uma guarda); fila cheia perde o passado, nunca o presente nem o
  `on_stream_end`; dreno do turno com timeout; **ordem só existe dentro de um
  hook** (workers distintos em threads distintas, sem ordem entre `start`, `delta`
  e `end`).
- **Fora de escopo, declarado**: transformação de stream (RF-09/RF-11),
  `transform_api_error_classification` (RF-12) e `telemetry_schema_version`.
- **Testes**: `tests/test_plugin_stream_hooks.py` — plugin em disco
  escrevendo anotações, critério de aceitação da spec (callback que reescreve o
  delta não altera o texto do usuário), isolamento entre callbacks, callback
  travado que não segura o `turn_end`, fila cheia com drop contador, payload de
  `start`/`end` com `final_text` e `error` de provedor, retry com `attempt`, e
  `emit` recusando a família stream. Validação: suíte completa
  **3041 passed, 41 skipped, 1 deselected**, `ruff check .`,
  `ruff format --check .`.

Revisão de 2026-10-06, após atualizar a branch com os PRs #90 e #91:
as regressões reproduziram o fechamento de filas de outro turno, o descarte
adicional pela sentinela, o sucesso entregue antes de falha de limpeza, a
observação de sucesso antes de falha do `aclose` do provider e o shutdown preso
no executor padrão. Correções verificadas por 21 testes de stream e revisão
independente. `scripts/ci.sh` completo verde: **3111 passed, 16 skipped,
26 deselected, 5860 subtests passed**; imagem real **25 passed e 25 subtests**;
lint, shell, recall, lock e os três frontends verdes.

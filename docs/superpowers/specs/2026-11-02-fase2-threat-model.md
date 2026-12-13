# E0.4 — modelo de ameaças e classificação de dados

Revisão de arquitetura: produto `c6a083f51e12aaddeac8720185ecc55a27d010de`, 02/11/2026. Fontes: [SPEC v0.2](2026-11-02-kairos-evolucao-v0.2.md), [plano mestre](../plans/2026-11-02-kairos-fase2-plano-mestre.md), [baseline E0.1](../reports/2026-11-02-fase2-baseline.md) e [matriz de plataforma](../reports/2026-11-02-fase2-plataforma.md).

**Estado:** o modelo original passou por revisão independente em 02/11. O [aceite limitado do E0 em 22/11](../reports/2026-11-02-fase2-plataforma.md#parecer-e0-para-o-primeiro-incremento--22112026) foi registrado depois. A [revisão de E1.4b](#revisão-para-e14b--exceções-de-auditoria) foi revisada em 26/11/2026 como desenho para implementação do primeiro recorte; não atesta eficácia, não habilita exceções e não cobre a migração das aprovações genéricas do chat.

## Intenção, escopo e invariantes

Proteger credenciais, dados de projeto e autoridade enquanto o Kairos evolui para auditoria e delegação. Reusar InteractionService, AgentRuntimeService/RuntimeStore, filesystem, cofre e ciclo de skills existentes. Resultado convincente do modelo não é autorização nem evidência de execução.

Invariantes para o design de I1/E4: uma fonte canônica de cada estado; Principal derivado no backend; alvo/revisão/permissão revalidados antes da leitura/efeito; privilégio do filho limitado ao do pai; resultado incompleto visível; segredo não sai por evidência; cancelamento continua acessível e só conclui após inatividade comprovada. Esses invariantes guiam as próximas entregas, sem alterar o comportamento do produto nesta revisão.

Fora do aceite deste documento: resistência a administrador do host/daemon comprometido, multiusuário pronto, pentest, STT/TTS, autopromoção, alvo ativo arbitrário, prevenção infalível de prompt injection e certificação de toda a cobertura.

## Ativos e limites de confiança

Topologia confirmada pela usuária em 04/11/2026: navegador no Mac como cliente; núcleo, estado, credenciais e workers no servidor Linux existente. A fronteira cliente/API atravessa a rede: validar autenticação, origem, transporte protegido/TLS, reconexão e revogação no acesso efetivo. A decisão não autoriza abrir portas ou expor serviços adicionais. AppArmor e peer credentials aplicam-se ao executor Linux, não ao navegador; portabilidade nativa e Docker Desktop no Mac ficam fora do uso inicial.

| Ativo | Proteção/representação atual | Fronteira e lacuna |
| --- | --- | --- |
| Credenciais, tokens, passphrase, referências | [CredentialService](../../../kairos_security/credentials/service.py), cofre/keyring e [CredentialSecret](../../../kairos_security/credentials/contracts.py) | O adaptador autorizado resolve o segredo; metadado/mascaramento não tornam o valor público. Backend/host continuam confiáveis. |
| Estado e journals | SQLite de sessões/runtime/skills, journal operacional privado | Persistência e ACL de operador não equivalem a segregação multiusuário/projeto. Texto permitido ainda pode conter dados sensíveis. |
| Código, snapshots e árvore de projeto | [captura por descritor](../../../kairos_filesystem/tree.py), identidade/inventário e limites | Origem no executor pode mudar durante leitura. Cliente web não concede acesso ao filesystem local do Mac; transferência/captura exigem contrato próprio. Snapshot de projeto não autoriza lê-lo. |
| Políticas e aprovações | Workspace, allowlists, identidade de diretório, aprovações do chat/runtime | Vínculo comum com Principal/ação/digest/expiração/revogação ainda é E1.4a/b. |
| Artefatos e relatórios | Findings/JSON, documentos, backups e versões de skills | Artefato pode conter código/dado privado; falta contrato comum de referência, ACL, tamanho e retenção por tarefa/projeto. |
| Memória e skills | Experiências candidatas/ativas, memória curada, proveniência e publicação | Conteúdo não ganha autoridade por ser recuperado; escopo na recuperação/procedência ampliada ainda é E5. |

Fluxo conceitual; linhas tracejadas são contratos futuros, não componentes implantados:

```mermaid
flowchart LR
    O[Operadora] --> UI[Navegador no Mac / outros clientes]
    UI --> A[Autenticação e transportes no servidor Linux]
    A --> C[InteractionService / núcleo]
    C --> P[Política atual / workspace]
    P --> F[Ferramentas e filesystem]
    C --> R[AgentRuntimeService]
    R --> S[RuntimeStore: turno / lease / journal]
    R --> W[Worker Docker atestado]
    C --> V[Serviço de credenciais]
    V --> AD[Adaptador autorizado]
    C --> AD
    AD --> L[Provider externo]
    C --> M[Memória / skills]
    C --> J[Eventos / relatórios]
    X[Página / arquivo / resultado não confiável] --> C
    C -. E1.4a .-> G[Principal / AuthorizedTarget / grant]
    C -. E4 .-> D[Tarefa pai / filho com autoridade limitada]
```

Fronteiras: cliente/API; núcleo/conteúdo externo; núcleo/LLM e ferramentas; processo/estado; filesystem/worker; rede/egress; futuro pai/filho. O LLM e seus resultados ficam do lado de dados não confiáveis, inclusive quando a resposta tem formato de comando ou decisão.

## Atacantes e premissas

- Cliente sem autenticação ou com sessão de outro recurso; tenta consultar/alterar artefatos e aprovações.
- Página, arquivo, ferramenta MCP, resposta de provider ou futuro filho malicioso; tenta converter dados em instrução, solicitar segredo ou ampliar escopo.
- Escritor concorrente do projeto; substitui links, diretórios, conteúdo, mounts ou política entre observação e efeito.
- Dependência/plugin comprometido; executa código com os privilégios que recebeu. Pin/integridade não provam que seu conteúdo é benigno.
- Processo do mesmo UID, administrador e daemon Docker: estão fora da promessa de isolamento forte entre usuários. Permissões privadas, descritores e locks reduzem riscos específicos, mas não defendem contra controle administrativo do host. O acesso ao daemon é autoridade de host e não deve chegar ao worker.

Premissas a validar no destino: integridade do host/daemon, atestações realmente observáveis, usuário e filesystem compatíveis, estado com privilégios mínimos e ausência de fallback. Quando uma premissa falha, a capacidade dependente precisa ser marcada indisponível; não se transforma isso em aprovação textual.

## Classificação e destinos

A tabela define requisitos para o design seguinte. Não descreve um classificador global já implantado. Conflitos usam a classe mais restritiva; conteúdo externo não é declarado público só porque veio de uma ferramenta.

| Classe | Exemplos | Destinos permitidos e ACL exigida | Sanitização e retenção |
| --- | --- | --- | --- |
| Público | Documentação publicada, código explicitamente público, métricas agregadas sem identidade | Superfície autorizada e finalidade declarada; origem/fonte preservadas | Remover segredos acidentais e identificadores desnecessários; retenção conforme finalidade. |
| Interno por projeto | Código privado, prompts, resultados, snapshots, nomes/caminhos, experiências | Apenas operador e recursos do projeto; envio ao provider somente pelo caminho autorizado para aquela tarefa | Reduzir escopo/tamanho e associar projeto/revisão; evitar conteúdo bruto em logs. |
| Pessoal/sensível | Conversas, incidentes, identificadores e conteúdo de terceiros | Acesso mínimo, exportação explícita e artefato restrito quando necessário; não compartilhar por conveniência | Minimização, mascaramento/classificação e trilha de acesso; prazo e teto definidos antes da coleta. |
| Segredo/credencial | Tokens, chaves, cookies, passphrase e material de recuperação | Somente serviço local protegido e componente autorizado que precisa autenticar; nunca prompt de modelo, UI, evidência ou memória como valor bruto | Usar referência ou sentinela; não tratar os 30 dias propostos como licença de retenção de segredo. |

Retenção de 30 dias, teto de armazenamento, alerta e preservação de incidente são propostas da SPEC, não garantia transversal atual. Hoje o journal operacional gira por tamanho e há contratos próprios de histórico/backup. E1.7 deve definir retenção efetiva, acesso, falhas de gravação e descarte sem perder holds; E5 revisa memória. Até lá, não declarar uma política global aplicada.

## Matriz de ameaças, controles e testes

A matriz abaixo registra a base de 02/11. Responsável indica o componente/entrega que deve responder pelo contrato, não uma atribuição já acordada a uma pessoa. Evidências listadas são testes existentes exercitados no CI Linux da base; lacunas exigem novos testes e revisão, não checkboxes presumidos.

| ID / ameaça | Controle atual e evidência delimitada | Lacuna / controle exigido | Responsável / gate |
| --- | --- | --- | --- |
| T01 Cliente não autenticado ou acesso cruzado | Token de sessão, cookies/tickets e [SessionTokenTests](../../../tests/test_web.py); peer por UID no socket runtime Linux onde há SO_PEERCRED | Principal do backend e ACL por recurso/projeto, inclusive relatório e aprovação; validar transporte/origem/sessão remota. Sem SO_PEERCRED a checagem atual retorna sem verificar UID: lacuna para eventual portabilidade, não mecanismo de autenticação do navegador Mac. | E0.2 + E1.4a; E6 para multiusuário. |
| T02 Prompt/resultado vira permissão | [workspace](../../../kairos_tools/workspace.py), [policy](../../../kairos_tools/policy.py) e [test_workspace_tools](../../../tests/test_workspace_tools.py) recusam handlers/escapes no escopo restrito | Autoridade não pode vir de JSON/texto do modelo; revalidar ação, destino, parâmetros e política imediatamente antes do efeito. | E1.4a/b; atualizar antes de E4. |
| T03 Filho amplia autoridade, cria recursão ou outro executor | Listas de política e wire reconhecem delegação; isso não demonstra AG-01–AG-09 | Interseção de grants, um nível inicial, admissão canônica, limites e cancelamento durável; TaskRecord somente projeção, sem fila/terminalidade concorrente. | Nota TaskService + E4; não habilitado por esta revisão. |
| T04 TOCTOU, symlink/hardlink, mount ou filesystem divergente | [TreeIOTests](../../../tests/test_tree_io.py), [fronteiras](../../../tests/test_security_file_boundaries.py), validação por descritor/identidade e testes de imagem | AuthorizedTarget antes de captura; comprovar capacidades no backend do destino e recusar ausência. Não substituir por normalização de path. | E0.2 + E1.2/1.4a. |
| T05 Scanner exfiltra a própria linha | H0 usa sentinela nos três produtores; [regressão integrada](../../../tests/test_security_redaction.py) exige achados reais e ausência de segredo/contexto em JSON/CLI/dataclass/repr | Não cobre nomes de arquivos/targets, Findings arbitrários ou saída bruta de detector futuro; integrar captura e fronteira de divulgação. | E1.2; atualizar para cada produtor novo. |
| T06 Ausência de coleta vira aprovação | [SecurityReport](../../../kairos_security/models.py) e testes atuais demonstram regra por severidade, não completude | Separar execution_state, CheckResult obrigatório e policy_outcome; coleta vazia/incompleta não passa; alto/crítico continua fail; exceções fechadas inicialmente. | E1.1 após E1.4a. |
| T07 Aprovação reutilizada após mudar ação/alvo | [runtime approvals](../../../tests/test_runtime_approvals.py) são persistidas; chat genérico usa futures vinculadas à conversa | Digest, expiração, revisão/revogação e recurso precisam do vínculo comum. Exceções exigem aprovação autenticada própria; booleano do modelo não serve. | E1.4a/b; sem exceção real em E1.1. |
| T08 Reinício duplica efeito ou cancela cedo | RuntimeStore, leases/fencing/reconciliação e [recuperação](../../../tests/test_runtime_recovery.py); [contratos de cancelamento](../../../tests/test_cancellation_contracts.py) | Manter uma fonte canônica; AuditRun sem turno artificial; idempotência por operador/projeto/digest; efeito incerto não é reenviado automaticamente. | Design TaskService + E1/E4. |
| T09 Worker escapa ou conecta a destino arbitrário | [WorkerPolicy](../../../kairos_runtime/experimental/worker_policy.py) atesta rede none, mounts vazios, imagem/UID/caps/recursos; [testes offline reais](../../../tests/test_external_sandbox_integration.py) | Atestar cada worker e perfil no destino. Perfil ativo exige egress/DNS/redirect controlados fora do worker e autorização exata. | E0.2; Trilha S posterior. |
| T10 Memória/CPU/PIDs/disco/tempo esgotam | Worker limita recursos; [ExecutionLimits](../../../kairos_runtime/execution.py) e [test_execution](../../../tests/test_execution.py) validam timeout/bytes | MAX_TOOL_CALLS é rastreabilidade, não enforcer das chamadas internas; tokens/custo desconhecidos não são zero. Perfil com teto obrigatório sem mecanismo verificável fica indisponível. | E0.3 + admissão E1/E4. |
| T11 Segredo/texto privado entra em journal, LLM ou UI | H0 redige linhas; [public errors/allowlists](../../../kairos_runtime/redaction.py), [runtime security](../../../tests/test_runtime_security.py) e [journal](../../../tests/test_service_events.py) limitam formas/campos | Allowlists preservam texto/JSON permitido, não são redaction universal. Classificar antes de persistir/exportar; falha de evidência obrigatória bloqueia novo efeito dependente, preservando negação/cancelamento. | E1.2/1.7; interfaces de I1. |
| T12 Artefato substituído, exposto ou retido além do permitido | Capturas/skills/backup têm identidade e verificações próprias | Referência por tarefa/projeto, tamanho/tipo/path, ACL, retenção/teto e hold. Relatório bruto não vai ao cliente/LLM só por existir. | E1.2/1.7, atualizar antes de E4/S. |
| T13 Memória ou skill promove conteúdo malicioso | [learn](../../../tests/test_learn_interaction.py), [publicação](../../../tests/test_skill_publication_service.py) e [proteção](../../../tests/test_skill_org_policy.py) exercitam confirmação/proveniência | ExperienceStore.find ainda não recebe filtro de projeto; recuperar com escopo, origem e classe. Candidato não ganha autoridade; A3 permanece desabilitado. | E5, com harness/baseline próprios. |
| T14 Dependência/plugin/artefato comprometido | Lock, Actions por SHA, pin+checksum Codex e builds/testes no [CI da base](https://github.com/Patricia7sp/kairos/actions/runs/41539207915) | Integridade não prova ausência de vulnerabilidade; análise de advisories/perfil, capacidades mínimas e promoção revisada continuam necessárias. Não instalar automaticamente em produção. | E1.3 e entrega que propuser dependência; E5 para promoção. |

## Pontos de integração a revisar antes de código

O primeiro corte de [E1.4a](2026-11-22-e14a-autoridade-de-leitura.md) entrou em `ea6844e`: deriva identidade no despacho Web interno, vincula projeto/alvo/revisão e revalida permissão antes da leitura. E1.1 (`bd5ec2e`) separou cobertura, coleta e política com exceções fechadas. E1.2 (`83b39c0`) conecta a captura autorizada aos detectores estáticos e de segredos com sanitização, sem anunciar cobertura fora do snapshot ou criar rota de auditoria. O auditor local legado ainda usa seu caminho próprio.

Antes de TaskService/TaskRecord/migrações, a nota própria fixa referências por FK, composição de estados/resultados e adaptação da admissão; RuntimeStore continua canônico para turnos e AuditRun para coleta. Aprovações existentes precisam de migração compatível, não de troca por um booleano ou nova fila.

## Aceite e limites da revisão

Revisão independente deste artefato deve conferir: distinção atual/proposto; cobertura de ativos/fronteiras; ameaças com teste/responsável/lacuna; dados e destinos; separação servidor Linux/cliente Mac sem presumir controles; preservação dos mecanismos existentes. Revisar novamente antes de E1.4b, E4 e Trilha S.

Revisão documental executada em 02/11/2026 por GPT-6 Luna/high, com contexto isolado, somente leitura e conferência das afirmações relevantes no código: nenhum achado material ou pergunta nova para este escopo. Não executou teste de eficácia nem concedeu aceite E0. O registro está no [baseline](../reports/2026-11-02-fase2-baseline.md).

Os testes existentes cobrem contratos específicos com fixtures sintéticas e integrações Linux; não constituem pentest, teste adversarial de toda a cadeia ou certificação do host. Cobertura de subprocessos contém fragmentos inválidos registrados no baseline. Nenhum dado real sensível foi coletado para esta documentação.

## Revisão para E1.4b — exceções de auditoria

Base revisada: `83b39c0`, 25/11/2026; revisão de desenho atualizada em 26/11/2026. O limite continua sendo o Service HTTPS privado, com navegador no Mac e autoridade, relógio, auditor e SQLite no servidor Linux. O [desenho de E1.4b](2026-11-25-e14b-excecoes-de-auditoria.md) propõe duas novas passagens por essa fronteira: apresentar a projeção sanitizada de um achado observado e confirmar ou revogar uma exceção ligada a ele. Possuir o cookie da instância não concede acesso a qualquer projeto por si só. O cliente, a conversa e o modelo fornecem dados, não autoridade; uma credencial compartilhada continua sem atribuição por pessoa.

Os dados novos são internos por projeto: prova mínima de observação, intenção de confirmação, concessão, revogação e avaliação com exceção. O desenho os destina ao store privado e à projeção restrita da operadora, com teto e prazos próprios. Nunca persistir conteúdo bruto do snapshot, credenciais ou caminho em decisões. Namespace, montagem e proteções locais da E1.4a não defendem contra restaurar uma cópia antiga por ação administrativa; a retomada depois de uma restauração precisa invalidar a autoridade antiga. Guardas de incidente e retenção geral continuam em E1.7.

| Ameaça e fronteira | Controle já existente em `83b39c0` | Lacuna e teste de aceite do recorte |
| --- | --- | --- |
| T01/T02/T07: outro cliente, transporte ou conteúdo tenta fabricar/confirmar aprovação | O [despacho interno](../../../kairos_web/audit_authority.py) verifica origem e cookie, deriva principal, e o store limita a ação a `read_snapshot`. | Adaptador Web e autoridade de exceção: provar no despacho real que login sem grant apropriado, leitura sem permissão de aprovação, troca de origem, replay e campos de autoridade no payload não gravam decisão nem expõem prova. |
| T04/T07/T12: achado forjado ou aprovação deslocada para outra ocorrência/exportação | A [autoridade](../../../kairos_tools/authorization.py) fixa alvo e conteúdo da captura, e o auditor verifica a cópia; o relatório atual não atesta a origem de um achado recebido de fora. | Despacho e store: só prova do servidor pode originar decisão. Testar seletor inventado, mesmo commit em outro projeto, troca de revisão/versão do detector e chave duplicada; nunca reaproveitar bloqueio aceito para outro achado. |
| T06: exceção faz ausência de coleta virar aprovação | A [política](../../../kairos_security/policy.py) separa cobertura e bloqueio, sem exceções. | Política: testar `partial + unknown` com exceção válida e outro check obrigatório ausente, `partial + fail` com bloqueante não coberto e recusa quando o próprio detector produtor ficou incompleto. |
| T07/T08: revogação não vence leitura antiga, perda de resposta repete efeito ou restauração reativa privilégio | Locks, epoch, revogação e prazos protegem a leitura de E1.4a. Não há decisão de exceção persistida hoje. | Store: testar ambas as ordens sob lock, expiração, duplicata, falha de commit, reinício e procedimento de restauração. Exigir decisão durável para usar exceção e estado histórico datado para efeitos já observados. |
| T05/T10/T11/T12: projeção leva segredo para fora do serviço ou prova cresce sem limite | E1.2 omite caminhos e conteúdo bruto no snapshot report; o alcance atual está descrito em [test_security_snapshot.py](../../../tests/test_security_snapshot.py). | Custódia Web/store: testar sentinelas em conteúdo, nome e erro e filtrar antes de persistir ou exibir; testar isolamento de leitura, teto de armazenamento e falha ao registrar, sem liberar exceções sem prova. |

**Revisão de desenho (26/11/2026):** aprovada como base para implementação do primeiro recorte, condicionada aos invariantes do spec (fonte de verdade no store/despacho, chave inequívoca, concorrência sob lock, custódia sanitizada e recuperação sem replay/ressurreição). Não atesta eficácia; a revisão da implementação deve provar os casos da tabela com despacho real, store real e concorrência controlada. A migração das aprovações genéricas do chat tem análise própria antes de fechar E1.4b. Rever novamente antes de E4 e Trilha S.

## Adendo proposto para E1.4b — aprovações do Chat

Base observada: `fa43fd5`. O [desenho do segundo recorte](2026-11-28-e14b-aprovacoes-do-chat.md) propõe escopo Web protegido para criar um único arquivo novo com texto de catálogo. O cadastro e o grant de escrita são propostos no SQLite protegido do Chat. Exceções de auditoria e aprovações nativas do runtime permanecem em seus stores e não conferem autoridade ao Chat. Os controles abaixo são requisitos propostos.

| Ameaça | Controle proposto e evidência antes de habilitar |
| --- | --- |
| T01/T02/T07 — mensagem, outro transporte, outro turno ou enumeração vira autoridade | Cookie/origem no upgrade protegido e no POST de decisão/status; principal, grant, conversa, geração de conexão e holder vinculados. Namespace reserva o pré-gate sem consultar existência. Testar matriz de respostas e desconexão com `Future` bloqueada, incluindo ticket legado, Telegram e tentativa de downgrade. |
| T04/T07 — escritor legado ou troca de alvo afeta o mesmo recurso | Guard no dispatch mais raiz gravável apenas pelo executor dedicado, UID/namespace atestados e canal local restrito. Plano congelado e criação exclusiva por descritor. Provar recusas por superfície e por I/O direto no deployment; testar links, mudança de raiz/pai, conflito de criação e ordem de revogação/admissão. Sem barreira comprovada, não habilitar. |
| T08 — reinício, concorrência, desconexão ou perda da resposta duplica mutação | Lease, geração de política/conexão, grant, intenção e claim serializados no mesmo SQLite, com fencing explícito. Testar processos distintos, commits incertos e perda do dono antes/depois do claim e da escrita, preservando `effect_unknown` sem replay nem inspeção mutadora. |
| T05/T10/T11/T12 — resumo cego, vazamento de parâmetros ou esgotamento | Mostrar todos os bytes de um template não sensível, recusar texto livre, manter parâmetros em memória e HMAC privado, projetar v1 e transcript sem argumentos executáveis, contabilizar teto com reserva lógica para terminais. Testar sentinelas até a chamada seguinte ao provider, consulta fora do escopo e recusa/observabilidade sob pressão de capacidade. |

O desenvolvimento foi autorizado com esses riscos remanescentes. Revisão independente do código e CI verde precedem merge. O gate de habilitação exige efeito e recusas reais no workspace e no transporte HTTPS previsto, além de comprovar isolamento e inventário de escritores no deployment alvo. Template-only é o limite de conteúdo; ampliação exige nova análise de ameaça.

## Fronteira pai/filho — E4.2

Base: `bffe2e2` mais a branch `feat/e42-autoridade-delegada`, 12/12/2026. A fronteira tracejada `C -. E4 .-> D` passa a ter um recorte implementado para um único tipo de filho: a coleta estática `snapshot_static` de uma exportação cadastrada, pedida por uma tarefa `runtime` raiz. O [desenho do TaskService](2026-12-10-task-service-design.md#admissão-e-autoridade) é a referência. O despacho de tarefas `runtime` continua bloqueado desde E4.1, então nenhum filho do runtime executa nesta entrega.

| Ameaça e fronteira | Controle implementado | Evidência e lacuna |
| --- | --- | --- |
| T03 Filho amplia autoridade ou cria recursão | O grant ancestral é a concessão administrativa `delegate_snapshot_audit`, distinta do grant de captura Web, e não captura nada sozinho. A [admissão](../../../kairos_state/repositories/tasks.py) recusa pai que não seja raiz `runtime`, sem direito de delegar, sem escopo gravado, com cancelamento iniciado ou fora do prazo. O [escopo](../../../kairos_integration/task_scope.py) do filho é a interseção exata de ferramentas, destinos e limites do pai com o perfil escolhido pelo servidor; nome novo não herda permissão, e limite que o backend não impõe recusa a delegação. | `tests/test_task_authority.py`. Lacuna: o escopo dos filhos `runtime` é gravado e intersectado na admissão, mas o enforcer no executor depende do despachante de tarefas, ainda inexistente. |
| T02/T07 Texto do modelo ou saída do filho vira permissão | O pedido só propõe o objetivo; perfil, destino, limites e concessão saem do servidor e o objetivo não entra no digest do escopo. O filho recebe somente objetivo, contrato e referências conferidas contra o projeto da tarefa. A [entrega](../../../kairos_integration/task_service.py) revalida o grant ancestral, a geração e a exportação e confere o relatório pelo mesmo contrato da saída do coletor; campo fora do contrato é `output_invalid`, e o resultado chega ao pai imutável e marcado como não confiável, sem as `ref`s dos achados da E1.7, que são validadas mas ficam fora do contexto do pai. | `tests/test_task_authority.py`. Lacuna: o coletor estático não interpreta o objetivo; um filho com LLM ainda exige teste adversarial próprio (E4.4). |
| T01/T12 Memória, artefato ou credencial de outro projeto | Referências aceitas: tarefa ou `AuditRun` do mesmo operador, projeto e revisão. Memória é recusada por não ter vínculo de projeto, e credencial nunca é contexto de filho. A FK composta de `runtime_tasks` para `audit_runs` impede vincular a tarefa a coleta de outro projeto. O processo coletor deixa de herdar o ambiente: só uma allowlist explícita de variáveis passa. | `tests/test_task_authority.py`, `tests/test_task_schema.py`. Lacuna: o worker continua sem `RLIMIT` (pendência de E1.5). |
| T07/T08 Revogação, prazo, geração ou reinício durante a delegação | O grant delegado é único por tarefa, adaptador e ação, vinculado a operador, projeto, revisão, digest da exportação, digest do escopo efetivo, prazo e ancestral; a captura revalida os dois grants e só o aceita junto da própria tarefa, cuja coleta tem a chave `task:<id>`. Submissão, leitura e cancelamento Web recusam o grant delegado, e a entrega ao pai revalida o grant delegado e o prazo da tarefa. Revogação concorrente à admissão é serializada pela trava da autoridade e cai na janela posterior ao commit. Antes de liberar o snapshot, prazo ou revogação gravam `deadline_exceeded` ou `authority_denied` na fonte sem captura. Efeito incerto não é redespachado: a repetição devolve a referência e a consulta reconcilia como `interrupted` ao comprovar a parada. | `tests/test_task_recovery.py`. Lacuna: o ponto de controle do coletor fica antes da análise; uma revogação durante os detectores só é vista na confirmação final, que descarta o resultado. |
| T11 Recusa sem evidência ou com dado sensível | `task.delegation_denied` e `task.delegation_blocked` no diário E1.6, correlacionados à sessão do pai, ao projeto e às tarefas, com código sanitizado; objetivo e grants não entram. | `tests/test_task_authority.py`. Recusa sem pai atribuível ao operador não gera evento, porque o projeto pedido vem do cliente. |

Fora deste recorte: fila e orçamento global de trabalho pesado, kill switch e cancelamento em árvore com confirmação de inatividade (E4.3), e o percurso coordenador → executor → analista (E4.4). Revisão independente do código e CI verde precedem o merge.

## Fila, orçamento, cancelamento e reinício — E4.3

Base `f2928df` mais a branch `feat/e43-fila-orcamento-cancelamento`, 12/12/2026.

| Ameaça e fronteira | Controle implementado | Evidência e lacuna |
| --- | --- | --- |
| T10 Duas execuções pesadas ou orçamento esgotado | Vaga pesada global durável (`task_heavy_slot`) tomada na transação de admissão de toda coleta e liberada na transação do registro terminal; orçamento explícito do pai (filhos e segundos pesados) conferido na admissão; limites declarados por backend, com recusa de perfil cujo limite exigido não é imposto. | `tests/test_task_lifecycle.py`, `tests/test_task_control_schema.py`. Lacuna: memória e CPU do coletor sem `RLIMIT`; o valor padrão do orçamento é decisão pendente. |
| T03/T08 Filho continua depois do cancelamento, ou cancelamento confirmado cedo | Intenção durável antes da entrega; cada membro cancelado pelo serviço canônico; árvore `cancelled` só com todos inativos e algum membro cancelado na fonte depois da intenção (terminal de sucesso ou falha prevalece); árvore já terminal não grava intenção; nenhum filho admitido depois da intenção; reinício retoma a entrega sem redespachar. | `tests/test_task_lifecycle.py`. Lacuna: turno `runtime` despachado depende do cancelador do broker, e tarefas `runtime` ainda não são despachadas. |
| T08 Queda ou OOM durante o efeito | A vaga fica com a coleta até a fonte registrar o fim; a consulta reconcilia como `interrupted` ao comprovar a parada; `SIGKILL` do OOM killer encerra como `failed`, liberando vaga e grant delegado. | `tests/test_task_lifecycle.py`. |
| T02/T07 Kill switch | Interruptor durável com autor, hora e motivo de vocabulário fechado, evento `task.admission_control`; recusa novas admissões de tarefas e cancela as execuções controladas sem disputar a vaga, isolando a falha de cada raiz; turnos interativos seguem admitidos. Pai cancelado pela pausa continua cancelado depois da retomada. | `tests/test_task_lifecycle.py`. Lacunas: quem pode acionar e por qual superfície é decisão pendente (hoje só o backend confiável); a pausa não alcança coletas Web e do cron, e estendê-la é decisão da usuária. |
| T08 Vaga presa por outro backend | A vaga aceita detentor `runtime_turn`, mas só a coleta a toma hoje; término, interrupção, limpeza de órfãs e restauração liberam as vagas de coleta. | `tests/test_task_lifecycle.py`, `tests/test_task_cron_slot.py`. Lacuna: não há reconciliação de vaga `runtime_turn`; o executor de tarefas `runtime` precisa trazê-la junto. |

## Coleta agendada pelo broker — E1.7-impl

Base `0501e67` mais a branch `feat/e17-impl-auditoria-broker`, 13/12/2026. O tick do cron no processo Web pede a coleta de auditoria ao broker pelo socket de runtime (`audit.collect`); a autoridade, a âncora e o `AuditService` ficam só no broker, como na E2.

| Ameaça e fronteira | Controle implementado | Evidência e lacuna |
| --- | --- | --- |
| T01 Quem chama `audit.collect` | A fronteira é a do socket da E2: arquivo `0600` e peer pelo mesmo UID (`SO_PEERCRED`). O broker não confia no chamador para a autorização: exige o digest da ativação e resolve, ele mesmo, o grant de leitura vigente do principal para o projeto e a revisão; o `AuditService` revalida grant, escopo e exportação na captura e no registro. Principal, projeto, revisão, digest e chave têm forma estrita; pedido fora dela, ou com campo extra, é `invalid_event`, sem coleta. Toda consulta, inclusive de uma chave já admitida, resolve de novo o grant e exige o mesmo principal, projeto, revisão e digest da admissão: quem tem acesso legítimo a outro projeto não lê a coleta de uma chave alheia. O tick confere projeto, revisão e perfil do `run` devolvido; divergência é `invalid_result`. | `tests/test_cron_audit_broker.py`. Lacuna: um processo do mesmo UID lê `cron/jobs.json` e o digest; com ele pode pedir a coleta de um projeto que já tem grant vigente. É leitura estática sob a vaga única, sem efeito novo, e o mesmo UID já lê o `state.db`; o isolamento contra o mesmo UID segue fora do modelo (ver T01). |
| T07 Grant exposto no transporte, log ou diário | O grant não atravessa o socket: só o digest da ativação (SHA-256 com prefixo de domínio). Resultado e erros levam códigos fixos; o broker não registra o pedido. | `tests/test_cron_audit_broker.py` registra todo o tráfego do socket, o log e o diário e não encontra o grant nem trechos dele. |
| T08 Coleta longa prende o broker | A admissão entra na cerca compartilhada só para resolver o grant (autoridade com prazo de 5 s) e disparar a coleta; a coleta e a espera pelo desfecho ficam fora da cerca, e recuperação e conta (exclusivas) seguem. Até 8 coletas em curso por broker, com a vaga do teto reservada antes do `await` (admissões simultâneas não o furam). Teto, trava da autoridade ocupada e vaga pesada ocupada são espera (`pending`), com o teto de 24 h e o alerta `audit_collection_stalled`, nunca alerta de falha. Reinício do broker no meio retoma a admissão pela mesma chave, sem coletar de novo. No `stop` normal a coleta termina no próprio prazo (60 s mais a carência, dentro dos 90 s do broker); se o processo morrer, a admissão seguinte comprova a parada do coletor, marca a execução `interrupted` e libera a vaga na mesma transação. | `tests/test_cron_audit_broker.py`, `tests/test_cron_audit_broker_review.py`. |
| T11 Indisponibilidade silenciosa | Broker ausente, sem o método ou sem âncora: `audit_unavailable` no estado do job e alerta na transição; vaga ocupada atravessa o socket como espera e entra no teto de `audit_collection_stalled`. Eventos de segurança só no tick, uma vez. | `tests/test_cron_audit_broker.py`, `tests/test_compose_config.py`. Cadastro do projeto preso a outra identidade de montagem (todo deploy recria o broker; reboot muda o boot) é detectado por leitura do cadastro, sem vazar caminho nem identidade, e alertado como `audit_project_registration_stale`; a ativação abre episódio novo, então reativar sem recadastrar volta a alertar. Lacuna de desenho: o monitor não sobrevive a deploys até a autoridade atestar o catálogo por uma identidade estável entre recriações. A âncora é opt-in por overlay; sem ela, a recusa é a visível. Âncora configurada, mas ausente ou sem escrita (por exemplo, overlay aplicado antes do `compose.worker-admin.yaml`), desliga a ponte na partida com erro no log, sem o caminho. |


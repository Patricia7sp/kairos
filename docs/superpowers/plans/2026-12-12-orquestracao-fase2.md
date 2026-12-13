# Orquestração da Fase 2 — backlog, responsáveis e retomada

Estado verificado em 12/12/2026 sobre `origin/main` = `c88caea` (CI da main verde
nos quatro últimos merges, #144, #148, #149 e #150). Este arquivo é o backlog
persistente e o painel de acompanhamento. Ele vale mais que a memória de qualquer
sessão: ao retomar, comece por aqui e confira os SHAs citados antes de confiar no
status. Cada linha só muda de estado com a evidência indicada; relato de agente
não basta.

## Coordenação com outras sessões

Em 12/12, por volta das 17:00 UTC, uma **sessão Codex** passou a trabalhar neste
repositório (worktrees `.worktrees/codex-*`) a partir deste backlog e abriu os PRs
#167 e #168. Para não haver trabalho duplicado: cada item tem um responsável na
coluna "Dono"; ninguém escreve na branch nem nos arquivos de um item reservado
por outro. PR #173 (`feat/experiencia-kairos`, modernização do início e assistente por voz) era de outra sessão, fora desta orquestração; **mergeado pela usuária em 12/12 22:10 UTC** (`6c3cf93`). O orquestrador não altera as branches `codex-*` e só integra esses
PRs quando a sessão Codex os marcar como prontos (fora do rascunho).

## Regras de operação

- **Isolamento:** uma worktree e uma branch por frente, criadas de `origin/main`.
  Nenhum arquivo tem dois escritores ao mesmo tempo. Os arquivos de cada frente
  ficam listados abaixo.
- **Gate de aceite:** testes de comportamento, `ruff`, suíte completa local,
  **revisão independente** (Fable 5.2; quem implementou não revisa) e CI verde
  no SHA publicado. Para UI, use o harness Playwright (`qa/`) nas larguras 390, 900
  e 1400 px.
- **Merge e deploy:** um merge na `main` dispara o deploy automático no Komodo
  (produção). Por isso, o merge depende de confirmação da usuária para cada PR
  (ver Bloqueios). As frentes entregam a branch pronta: revisada, com suíte verde
  e PR em rascunho.
- **Teto de agentes:** no máximo 4 simultâneos, contando o orquestrador
  (preferência permanente `multiagent-orchestrator`). A distribuição segue em
  ondas.
- **Trabalho de terceiros:** uma sessão Codex é dona da frente E2/E4.1/E1.5
  (`docs/desenho-painel-delegacao`, worktree `~/.codex/worktrees/aa95`). Nenhum
  agente desta orquestração escreve nos arquivos dela.

## Equipe e modelos (efetivos)

| Persona | Modelo despachado | Responsabilidade |
| --- | --- | --- |
| Orquestrador | `claude-opus-5-5` (sessão principal) | Backlog, contratos, integração, verificação |
| Astra | `openai/gpt-6.3-astra` | UI/UX, harness Playwright, correções visuais |
| Opus | `claude-agent/opus` | Back-end, segurança, integrações |
| Fable | `claude-agent/fable` | Revisão independente de cada entrega |
| Terra | `openai/gpt-6.1-terra` | Dados, regras de negócio, consistência |
| Luna | `openai/gpt-6-luna` | Testes, documentação, investigação de falhas |

Os IDs `opencode/*` falham com "balance is empty" (12/12, 04:3x UTC). As duas
primeiras sessões Opus terminaram sem produzir código. Não use esse provedor
até que o saldo seja reposto.

## Backlog

Status: `feito` (merge na main com CI), `em revisão`, `em execução`,
`pronto` (dependências satisfeitas), `bloqueado` (motivo na coluna), `aguarda`
(depende de outra linha).

| ID | Item | Dono | Status | Depende de | Aceite |
| --- | --- | --- | --- | --- | --- |
| E0 | Base, destino, benchmark, threat model | — | feito | — | Aceite de 22/11 em `reports/2026-11-02-fase2-plataforma.md` |
| E1.1/E1.2/E1.4a | Política, snapshot e autoridade de leitura | — | feito | — | #137–#139 |
| E1.4b-1 | Exceções de auditoria | — | feito (aceite de eficácia pendente) | — | #140–#141 |
| E1.4b-2 | Aprovações do Chat vinculadas ao efeito, composição isolada, HTTPS, seleção de modelo | — | feito no código; **habilitação depende do aceite no destino** | operadora | #142–#150; matriz de escritores no deployment |
| E2-L / E4.1 / E1.5 | Painel E2, TaskRecord `runtime` e AuditRun | Opus (`claude-agent/opus`), assumida da sessão Codex | **PR #163 aprovado pelo Fable na 3ª rodada (E2, E4.1 e E1.5: aprovar)**; atualizado com a `main` (`ed9e636`); aguarda CI e gate | — | CI verde e gate `OK` |
| E2-FUP + SEC-3 | Prazos da autoridade, `MutationFence`, eventos de recusa, aprovação Web restrita a sessões próprias | Opus (`claude-agent/opus`) | **na `main`** (#166, `bffe2e2`); Fable aprovou na 3ª rodada (estresse com 400 tarefas e cancelamentos aleatórios: 0 violações; invariantes do runtime mantidos); CI e gate `OK`; **em produção** (CI da `main` 49000107700 verde, deploy ok, `kairos` e `kairos-runtime-broker` healthy, `runtime status` ok) | — | — |
| E4-D | Nota de desenho TaskService | Codex | em revisão (Fable revisou o desenho) | — | `specs/2026-12-10-task-service-design.md` aprovada |
| E1.3 | Perfis `runtime_config` e `dependency_advisories` (parte local) | Opus (`claude-agent/opus`) | PR #156 em rascunho (`bcfc9ea`); Fable aprovou (2 rodadas) e a rodada final foi conferida pelo orquestrador | — | 104 testes de segurança; 48 mutações mortas |
| E1.3-int | Ligar os perfis da E1.3 ao `AuditService`, Web e CLI | Opus (sessão da E1.3) | **PR #186** (`8980704`): anúncio honesto (`SERVICE_PROFILES` como fonte única; a CLI parou de oferecer `semanal-ampla`, sempre recusada). **Os perfis seguem desligados, por decisão da usuária:** o `runtime_config` precisa de canal (inspeção no administrador de workers ou atestado do `status`), autoridade sobre workers efêmeros e migração do `AuditRun`; as dependências dependem da fonte de advisories. Fable **não aprovou**: (alta) o cálculo na importação de `security_monitor` carrega `kairos_security` e `kairos_tools` na partida da CLI (de 53 ms para 530 ms) e quebra 2 testes de isolamento. Também: travar a relação entre anúncio e execução (constantes `_PROFILE` separadas) e corrigir o texto (sem Docker só com o overlay `worker-admin`). A falha intermitente `BrokenBarrierError` é preexistente (a base falha sob carga). Corrigido em `cb26759` (sobre `e1944ea`): `kairos_security/profiles.py` sem imports, com o `__init__` do pacote carregando os nomes sob demanda (PEP 562, mudança ampla); import do monitor de volta a cerca de 60 ms; trava do anúncio por desempacotamento; texto da topologia corrigido; 1058 testes. Fable **aprovou** na 2ª rodada (API pública preservada, 8 nomes nos mesmos objetos; import do monitor em 91 ms contra 139 ms na base; trava falha fechado; baixa: o erro da trava é um `ValueError` genérico). Merge depois do #178; ambos mexem em `docs/decisoes.md` (atualizar e conferir) | E1.3, E1.5 | perfis anunciados como ativos só quando ligados |
| E1.3-ext | Consulta externa de advisories | — | bloqueado | decisão da usuária sobre o serviço e o egress | — |
| E1.6 | Eventos de segurança, retenção e investigação | Opus (`claude-agent/opus`) | PR #157 em rascunho (`fe484e5`, inclui o #153); Fable aprovou (2 rodadas) e a rodada final foi conferida pelo orquestrador com a sonda do revisor | #153 | 609 testes focados; inundação de 3.400 min: 43% do teto, retenção sem `warning_failed` |
| E1.6-ctx | `security_context` por turno e `tool_call_id` no `InteractionService` | sessão Codex | **na `main`** (#168, `75dacc7`) | — | — |
| E1.6-int | Emissão de `auth.denied` na autenticação HTTP e no WebSocket da Web | Opus (`claude-agent/opus`) | **na `main`** (#177, `09c812e`); 2 rodadas do Fable, CI e gate `OK`; **em produção** (CI 49041915395 verde, deploy ok, gate `OK`; `/api/config` sem token continua 401 e gravou em `events-20261213.auth.jsonl` um evento `auth.denied` com `target_ref=route:api.config` e `reason=session_token_missing`, sem token, IP nem cabeçalhos). Baixas para depois: orçamento `.auth` esgotável em cerca de 5 min (contido); share de sessão protegida sem evento; 5 mutações | — | — |
| E4.1-prazo | Prazo de tarefa consultado só para a sessão ativa | sessão Codex | **na `main`** (#167, `4df2ff4`) | — | — |
| E1.7 | Monitor cron de auditorias | Opus (`claude-agent/opus`) | **na `main`** (#172, `92c1af2`); Fable aprovou na 3ª rodada; CI e gate `OK`; **em produção** (CI da `main` 49025932741 verde, deploy ok, containers healthy, `kairos cron list` ok com o job existente preservado, sem erros no log). Em produção fica em `audit_unavailable` até a E1.7-impl | — | — |
| E1.7-fup | Baixas da 3ª rodada da E1.7 | Opus | **na `main`** (#175, `81f0da5`); **em produção** (CI 49033103772 verde junto com o #173, deploy ok, cron ok, gate `OK`). Baixas restantes vão para a E1.7-impl | — | — |
| E1.7-impl | Auditoria agendada pedida ao broker pelo socket de runtime | Opus (`claude-agent/opus`) | **na `main`** (#183, `67a16cd`): 3 rodadas do Fable; CI e gate `OK`; **em produção** (CI 49060975051 verde, deploy ok, containers healthy, cron ok, broker sem erros no log, gate `OK`). **A coleta em produção depende dos passos manuais (autorização da usuária) e da decisão AUTH-PERSIST** (o monitor não sobrevive a deploys) | — | tick em produção coletando pelo broker |
| AUTH-PERSIST | **Decisão de desenho:** o cadastro de projetos da autoridade (E2) está preso à identidade da montagem; cada recriação do broker (todo deploy do Komodo) e cada reinício do host invalidam cadastros e grants. Monitores e vínculos não sobrevivem a deploys. Opções: identidade estável sem o namespace de montagem (com outra prova de integridade da exportação); recadastro automático atestado na partida do broker; ou aceitar e operar com recadastro manual | usuária decide | — | E2, E1.7-impl | monitor sobrevive a deploy |
| E4.2 | Autoridade pai/filho e grant delegado | Opus (`claude-agent/opus`) | **na `main`** (#171, `f2928df`): 4 rodadas do Fable, CI e gate `OK`. Backup prévio verificado em `~/.local/share/kairos-production-backups/20261212T213321Z-pre-pr171-merge/` (SHA-256 `35c38a88a4a3…`, schema 17, 1777 sessões, `integrity_check` ok). **Em produção:** CI 49029187784 verde, deploy ok, schema 18, `integrity_check` ok, 0 violações de FK, 1777 sessões e 183 mensagens preservadas, gate da `main` `OK`. Autoridade de produção **não** migrada para v3 (a delegação fica recusada, fail closed, até haver chamador) | — | — |
| E4.2-fup | Entrega da E4.2 exige as versões vigentes (modo `findings_optional`) | Opus | **na `main`** (#179, `77ad9ab`): refatoração com complexidade 32 → 2 e teste do coletor; Fable confirmou; CI e gate `OK`; **em produção** (CI 49049222773 verde, deploy ok, containers healthy, gate `OK`) | — | — |
| E4.3 | Fila, orçamento, cancelamento, kill switch | Opus (`claude-agent/opus`) | **na `main`** (#180, `0501e67`): 2 rodadas do Fable, CI e gate `OK`. Backup prévio verificado em `~/.local/share/kairos-production-backups/20261213T002816Z-pre-pr180/` (SHA-256 `1b4bb8714103…`, schema 18, 1780 sessões). **Em produção:** CI 49045923418 verde, deploy ok, schema 19, `integrity_check` ok, 0 FK, 1780 sessões e 183 mensagens preservadas, tabelas `task_heavy_slot`/`task_cancel_requests`/`task_admission_control` criadas, cron ok, gate `OK` | — | — |
| E4.3-fup | Precedência do estado do pai na árvore e 4 mutações | Opus | **na `main`** (#181, `44a4829`): Fable aprovou; CI e gate `OK`; **em produção** (CI 49051794481 verde, deploy ok, containers healthy, gate `OK`) | — | — |
| E4.4 | Cenário auditor→executor→analista | Opus (`claude-agent/opus`) | **parcial na `main`** (#182, `67eca38`): portão `security_conclusion` e cenário com 7 testes; 2 rodadas do Fable; CI e gate `OK`; **em produção** (CI 49053846283 verde, deploy ok, containers healthy, gate `OK`). **O analista e uma conclusão definitiva em produção aguardam as decisões da usuária** (item 5 de Ações da usuária) | E4.3 | cenário ponta a ponta |
| E4.4-fup + AUD-JSON-fup | Baixas da E4.4 e do AUD-JSON | Opus (sessão da E1.6) | **na `main`** (#185, `db9396f`); Fable aprovou; CI e gate `OK`; **em produção** (CI 49063183423 verde, deploy ok, gate `OK`) | — | — |
| AUD-JSON | JSON gravado de auditoria corrompido | Opus (sessão da E1.6) | **na `main`** (#184, `b144503`): 2 rodadas do Fable; CI e gate `OK`; **em produção** (CI 49058293800 verde, deploy ok, containers healthy, gate `OK`) | — | — |
| QA-1 | Harness Playwright e baseline de UI | Astra | PR #151 em rascunho (`4c7193f`); Fable aprovou e as ressalvas foram corrigidas; CI verde; aguarda merge | — | vitest 227/227, tsc e resumo do harness verificados pelo orquestrador |
| UI-1 | Correções de UI fora dos arquivos do Codex | Astra | PR #151 (junto com QA-1) | QA-1 | 39 telas sem overflow nem violação axe séria ou crítica |
| UI-2/UI-3 | Menu móvel e tela Runtime | Astra | **na `main`** (#164, `e83ec52`) | — | Playwright verde nas 42 combinações |
| QA-CI | Playwright no CI como gate de deploy | Astra | **na `main`** (#165, `fd8fa7e`); job `qa` verde também no deploy de `e561c0f` | — | — |
| SONAR-JS | Enviar a cobertura do vitest (`kairos_web/ui/js`) ao Sonar; hoje todo PR de SPA reprova `new_coverage` (#148: 66,3%, #151: 0%) | Astra (`openai/gpt-6.3-astra`) | PR #158 em rascunho (`3ff45e3`); conferir o artefato e o gate no CI | — | lcov local com 80,46% das linhas em 25 arquivos; 8 arquivos abaixo de 80% |
| UI-COV | Testes de comportamento para as views com pouca cobertura | Astra | PR #160 (empilhado sobre o #158); Fable aprovou, ressalvas tratadas (18/18 mutações direcionadas mortas); bug de escape em `em-breve.js` corrigido | #158 | 271 testes; linhas da SPA 92,79% |
| V0 | Harness de avaliação (12 cenários) | Terra (`openai/gpt-6.1-terra`) | PR #154 em rascunho (`79af032`); duas rodadas do Fable, ressalvas tratadas; baseline inconclusivo (4 aprovados, 8 indisponíveis) | — | proveniência e candidato defeituoso verificados pelo orquestrador |
| V0-ganchos | Ganchos de produção para os 8 cenários indisponíveis | Opus | aguarda | E4.1–E4.3, E1.5 | novo baseline com os cenários executados |
| ENV-1 | `uv run pytest` falhava na coleta (4 módulos importam `scripts`) | Orquestrador | PR #152 em rascunho | — | coleta de 4.720 testes; os 4 módulos com 39 aprovados |
| ENV-2 | Falhas de ambiente na suíte local: Codex de outra versão no PATH e fixtures v8/v10 ausentes em worktree nova | Orquestrador | PR #155 em rascunho (os testes do Codex pulam com motivo quando a versão diverge; nota no `AGENTS.md`) | — | 0.177.3: pulo explícito; 0.154.0: os 2 testes passam |
| ENV-3 | Teardown `KeyError: runtime_client` (pytest 9.2.0 fora do lock; no 9.2, o desfazer de `monkeypatch.setattr` sobre o `State` do Starlette apaga em vez de restaurar) | Luna (`openai/gpt-6-luna`) | PR #159 (`d9767a5` + regra no `AGENTS.md`); **Fable aprovou** (309 aprovados nas duas versões do pytest e nas duas ordens; nenhum vazamento de `app.state` na suíte inteira) | — | — |
| ENV-4 | O bootstrap documentado (`uv pip install -e ".[dev]"`) ignora o `uv.lock`; 4 de 5 worktrees ficaram com pytest 9.2.0 | Orquestrador | PR #155 (`f106bfd`): bootstrap passa a ser `uv sync --python 3.11 --extra dev`; venvs das worktrees sincronizadas | — | venvs locais com as versões do lock |
| ENV-5 | `tests/test_mcp_tool_integration.py` falhou (13) na suíte completa do revisor, inclusive em `f11370b` | Luna | **não reproduzido isolado**: com venv no lock e `basetemp` curto, o arquivo passa 17/17 e `tests/test_mcp*.py`, 73/73. A falha ocorreu com duas suítes completas em paralelo na máquina, o que indica carga ou ordem. Observar nas próximas suítes completas | — | — |
| FD-1 + FLAKY-1 | Descritores por componente de caminho e por operação de publicação; motivo da recusa do backup no diário | Opus (`claude-agent/opus`) | **na `main`** (#174, `a453098`): 3 rodadas do Fable, CI e gate `OK`; **em produção** (CI 49035507973 verde, deploy ok, containers healthy, gate `OK`; `kairos logs --service backup` disponível e ainda sem eventos: nenhuma recusa desde o deploy). Baixas vão para o FD-2 | — | — |
| FD-2 | Identidade por `(device, inode)` na prova de árvore da remoção de skills, mais as baixas do FD-1 | Opus (`claude-agent/opus`) | **PR #178** (`c67cd92`, sobre `a453098`): `TreeEntry.handle` com a geração do inode (sem handle, a comparação continua por `(dev, ino)`; provas antigas válidas); 5 comparadores ajustados; `_retain` fecha em erro; liberação idempotente; chave com o handle bruto; 8 mutações; 893 testes em ext4. As 40 repetições não separam os lados (a `main` também passou 40/40); a prova vem dos testes determinísticos de reuso. Fable **reprovou**: (alta) a serialização com `"handle": null` faz o manifesto antigo nunca bater com o texto regravado; depois da atualização, um home com histórico de remoção recusa toda mutação de skill, e na reversão o código anterior quebra (a versão 11 não mudou). A correção de identidade funciona (reuso forçado: base 39/39 aceitos, branch 0/39). Corrigido em `886ebe7` (sobre `0501e67`): `handle` omitido quando `None` (idêntico byte a byte); **schema 20**, migração vazia (a 19 é do #180), com o código anterior recusando de forma limpa; abaixo de 20, grava no formato antigo; `metadata.json` v1/v2; testes de atualização e reversão com o cliente real `a453098` (`scripts/prepare-skill-v18-client.sh`, no CI); `same_inode` estrito; 909 testes. Fable **aprovou com ressalvas** na 2ª rodada (home da base funciona na branch; reversão recusa sem traceback; manifesto com o mesmo SHA-256 nas 3 versões). Corrigido em `f71f951`: `metadata.json` de plugins sempre em v1 (identidade de plugins vai para o FD-3); leitura recusa pela versão com mensagem própria; reversão de mão única documentada (voltar exige restaurar o backup anterior); todas as mutações detectadas; 1222 testes. Fable **aprovou** na 3ª rodada (reversão de plugins ok com `67eca38` e `a453098`; schema futuro recusado sem alterar nada; banco corrompido não confundido; TOCTOU 40/40). CI do `fd2ee9f` (atualizado com `db9396f`) **falhou**: 6 testes em `test_ci_sonar_local.py` não encontram `scripts/prepare-skill-v18-client.sh` (o repositório fake do teste não inclui o script novo que o FD-2 pôs no `ci.sh`); as revisões não rodaram esse arquivo. Corrigido em `0b90c64` (o fixture cria stub para todo `prepare-skill-v*-client.sh` existente e falha se não achar nenhum; 35 testes de CI e 959 do FD-2). CI novo em curso; merge depois, com **backup prévio** (migração 20). **Merge exige backup prévio** (migração 20) | FD-1 | `CONFLICT` com reuso determinístico |
| FD-3 | Identidades `(dev, ino)` gravadas em colunas do ledger e do estado (adoção e evidência de instalação, identidade de projeto do runtime, exportação autorizada, vínculo do coletor de auditoria): mesmo risco de reuso de inode; exige migração de esquema | pronto depois do merge do #178; inclui as baixas do FD-2 (backup em schema futuro dá a recusa genérica sem evento; mutação em `require_known_schema`; `ValueError` cru com versão textual) | — | FD-2 | identidade com geração do inode nas colunas persistidas |
| FLAKY-1 | Recusa intermitente do backup | Opus | causa não confirmada (não reproduzida no container; hipótese: `dashboard` migrando o `state.db` durante o backup). Agora a recusa grava `backup.publication_refused` com `stage`/`check`/`errno` sanitizados no diário operacional (mesma branch do FD-1); diagnóstico na próxima ocorrência | FD-1 | evento com motivo na próxima recusa |
| SONAR-TAINT | Gate da `main` vermelho por 4 alertas de taint do #145 | Terra (`openai/gpt-6.1-terra`) | **PR #161** (Fable aprovou; ressalvas tratadas) | — | gate da `main` `OK` após o merge e a marcação dos 3 falsos positivos pela operadora |
| SEC-1 | Callback de aprovação do Telegram ignorava allowlist e canal desabilitado (alta) | Orquestrador | PR #153 em rascunho | — | 3 testes RED→GREEN; 78 testes de Telegram e inbound |
| SEC-2 | Aprovação do Telegram vinculada ao usuário que pediu (decisão da usuária em 12/12) | Opus (`claude-agent/opus`) | Fable aprovou com ressalvas (sem corrida nem bypass; 7/7 mutações mortas; o bug do lock foi confirmado na `main`); Opus corrige o vazamento do vínculo quando o envio do teclado falha | — | 137 testes de Telegram, inbound e eventos |
| REV | Revisão independente de E1.3, E1.6, QA-1 e UI-1 | Fable | QA-1/UI-1 aprovadas com ressalvas; E1.3/E1.6 aguardam | entregas | parecer sem achados bloqueantes |
| HYG | Triagem de 73 branches e de cerca de 30 worktrees antigas | Orquestrador | pronto | — | lista com destino de cada uma; nada é apagado sem confirmação |
| E3 | Voz | — | fora da fase mínima | autorização própria | — |
| E5/E6/S | Evolução, extensões, testes ativos | — | fora da fase mínima | autorização própria | — |

## PRs em rascunho (revisados)

"Verde" significa todos os jobs aprovados **e** o Quality Gate do Sonar `OK`, conferido pela API (`qualitygates/project_status`). Contar jobs sem ler a lista inteira já produziu um registro errado aqui (D-ORQ.6).

Estado em 12/12, ~14:30 UTC:

| PR | Conteúdo | Estado |
| --- | --- | --- |
| #153, #152, #159, #155 | Lote 1 | **na `main`**, CI e deploy verdes |
| #158, #154, #156 | Lote 2a | **na `main`** (`4debdfd`), CI e deploy verdes |
| #157 | E1.6 | **na `main`** (`61ac0c7`), CI e deploy verdes, `/api/health` ok |
| #160 | Testes das views da SPA | **na `main`** (`f11370b`) |
| #151 | Harness Playwright e UI | **na `main`** (`ffb4b84`); gate `OK` com 90% de cobertura em código novo, depois de tratar `qa/` como teste no Sonar |
| #161 | Triagem de taint e defesa em profundidade no `worker_admin` | **na `main`** (`97c2d22`) |
| #162 | Telegram por usuário (SEC-2) | **na `main`** (`3a10b3c`) |
| #163 | Frente E2/E4.1/E1.5 | **na `main`** (`604f7f9`). Antes do merge, backup de produção verificado (`~/.local/share/kairos-production-backups/20261212T151448Z-pre-pr163/`, SHA-256 `d37bbe89…`, `integrity_check` ok); CI e deploy verdes; produção migrada para v17: `integrity_check` ok, 5 tabelas novas, 1.771 sessões e 183 mensagens preservadas (iguais ao backup), conexão nova só com `main` |
| #161 | Triagem dos alertas de taint | rascunho; CI em execução |

**Quality Gate da `main`:** `ERROR` por `new_security_rating` = 3 desde `a41a166`
(9/12), **antes** desta orquestração (estava `OK` em `c81da3c`, 30/11). Causa:
alertas de taint do PR #145 em `worker_admin.py`/`worker_stream.py`. Triagem
(Terra, `8ac6912`): 3 falsos positivos e 1 defesa em profundidade corrigida. Em
revisão (Fable). Marcar os falsos positivos como seguros exige a UI do Sonar
(operadora).

Próximos: #165 (bloqueado pelo gate do Sonar; aguarda a operadora) → `fix/fd1-publicacao-descritores` (Opus).

## Bloqueios que dependem da usuária

1. **Merge e deploy de cada PR:** o merge na `main` publica em produção pelo Komodo.
2. **Serviço de advisories (E1.3-ext):** escolha do serviço (ex.: OSV) e
   autorização de egress do servidor.
3. **Habilitação da E1.4b-2 no destino:** cadastro administrativo, grants e prova
   da matriz de escritores no deployment real (exige acesso administrativo ao host
   e ao Komodo).
4. **Decisões de produto da E4.3** (sem elas o comportamento é fail closed, então não bloqueiam o merge):
   - valor padrão do orçamento por pai (filhos e soma dos prazos) e quem o define na concessão da tarefa raiz; hoje, pai sem orçamento não delega;
   - quem pode acionar o kill switch de admissões e por qual superfície (CLI local, Web, cron); hoje é só API interna;
   - limites de memória e CPU do coletor (`RLIMIT`), que exigem medir o consumo real; hoje ficam declarados como desconhecidos, e um perfil que os exija é recusado.
5. **Decisões da E4.4 (PR #182):**
   - **Analista:** (a) o turno do pai resume, hoje bloqueado; (b) um analista determinístico, sem LLM, que resume referências e limites a partir do relatório estruturado, **recomendado agora**; ou (c) um enforcer verificável de `tool_calls` no Codex, que libera (a) e as tarefas `runtime` (decisão maior).
   - **Retentativa de coleta:** um filho interrompido mantém a conclusão `inconclusive` mesmo depois de uma nova coleta bem-sucedida. Substituir a coleta exige marcar a substituição.
   - **Coordenador sem LLM:** o turno da raiz não é despachado; depende da opção (c).
6. **Persistência da autoridade entre deploys (AUTH-PERSIST):** o cadastro de projetos e os grants ficam presos à identidade da montagem do broker. Cada deploy (o Komodo recria o broker) e cada reinício do host exigem recadastro manual, e o monitor de auditoria não sobrevive. Decidir: identidade estável, recadastro automático atestado, ou aceitar a operação manual.
7. **Perfil `runtime_config` (E1.3-int, PR #186):** (a) canal: operação de inspeção sanitizada no administrador de workers, ou aceitar o atestado do `status` com divergência = `unknown`; (b) quem pode auditar qual worker (efêmero, por sessão); (c) migração do `AuditRun` para alvo de runtime. Dependências: junto com a decisão de advisories.
8. **Ativação da coleta de auditorias em produção (PR #183, depois do merge):** passos manuais descritos em `docs/agendamentos.md`, seção "Implantação da coleta pelo broker":
   1. criar a âncora no host (`install -d -o 10000 -g 10000 -m 0700 /srv/kairos-audit-anchor`);
   2. no Komodo, definir `KAIROS_AUDIT_ANCHOR_HOST` e incluir o overlay `compose.audit-anchor.yaml`;
   3. provisionar o registro de auditoria com `kairos` e `runtime-broker` parados (breve indisponibilidade) e reaplicar a stack;
   4. criar e ativar o monitor dentro do broker, com o grant.

   O orquestrador só executa com autorização explícita da usuária. Sem esses passos, o monitor fica em `audit_unavailable` (visível).
9. **SonarCloud (marcação manual):** os 3 falsos positivos de taint do
   `worker_admin`/`worker_stream` (texto em
   `docs/superpowers/reports/2026-12-12-sonar-taint-worker-admin.md`), o quarto
   alerta de `_serve` se continuar aberto, e o `githubactions:S8541` do job `qa`
   no PR #165 (build editável do próprio projeto). Sem isso, o gate da `main`
   segue `ERROR` e o #165 não entra.
10. **Aceites com contas reais:** subscribe da Meta e webhook do Telegram com URL
   pública, geração OpenRouter com `data_collection: deny`, Slack.
11. **Retomada automática (autorizada em 12/12):** automação
   `aut_26a54ac390016y92E6f6JN7Pwa` envia um prompt de retomada a esta sessão a
   cada 2 h até 19/12/2026 12:00 UTC. **Entrega validada:** o disparo de teste
   (`aut_26a54ac4a001BAGjDYT7SCmJX6`) chegou a esta sessão e foi registrado às 2026-12-12T13:00:47Z.

## Higiene do repositório (HYG) — executada em 12/12 com autorização da usuária

Removidas **61 branches locais** (com PR `MERGED` ou cópias `pr-*`), junto
com suas worktrees, e **59 branches remotas** com PR `MERGED`. Ficaram
preservadas: branches com PR aberto, sem PR, a do checkout principal, as
worktrees gerenciadas pelo Codex (`~/.codex/worktrees`) e
`fix/hotfix-segredos-h0`, que tem trabalho não commitado.

Para recuperar uma branch, use `git branch <nome> <sha>` (os commits originais
continuam acessíveis por `refs/pull/<n>/head` no GitHub).

<details><summary>Branches locais removidas (nome e SHA)</summary>

- `chore/fechamento-a2-planejamento-b1` `703189d`
- `docs/e14b-excecoes-auditoria` `f73da09`
- `docs/fase2-corte-https-e0` `3a62f1c`
- `docs/fase2-e0` `a9baff2`
- `docs/fechamento-learn-e-triagem` `cb2f887`
- `docs/fechamento-ledger-109` `ea34c5f`
- `docs/indice-automatico-cli` `5b6be7e`
- `docs/learn-cli-design` `babc86e`
- `docs/proveniencia-skills` `4ff49b9`
- `docs/registro-skills-identify` `126a0fa`
- `docs/revisao-e14b-primeiro-recorte` `d889611`
- `feat/autoria-skills` `731d942`
- `feat/benchmark-e03-temporario` `d89fa50`
- `feat/catalogo-skills` `b55947f`
- `feat/cli-automation` `9c0b743`
- `feat/cli-mcp-admin` `9cac43d`
- `feat/cli-skills` `9ee15e5`
- `feat/cli-skills-adoption` `e2dce51`
- `feat/cli-skills-identify` `ebb32d6`
- `feat/cli-tools-mcp` `9e8c0f4`
- `feat/e11-cobertura-auditoria` `00ed8c6`
- `feat/e12-auditoria-snapshot` `6b04f5b`
- `feat/e14a-autoridade-leitura` `d29a647`
- `feat/e14b-selecao-modelo` `b348498`
- `feat/hooks-de-stream` `dc6e07e`
- `feat/publicacao-skills-b2` `0aa2694`
- `feat/remocao-segura` `1ffa3d9`
- `feat/runtime-worker-admin` `d9c1ea8`
- `feat/sonar-advisory` `5ea30a0`
- `feat/workspace-guard` `0cc8c12`
- `fix/backup-orientacao-retentativa` `8482571`
- `fix/backup-sincrono` `f9d881e`
- `fix/backup-state-db-fronteira` `c3f81e5`
- `fix/build-dependencias-lock` `b93fb42`
- `fix/cancelamento-cleanup` `4246804`
- `fix/chat-protegido-contabiliza-falhas` `6524994`
- `fix/chat-protegido-texto` `1fd4d03`
- `fix/credencial-ativa` `2bff6c1`
- `fix/e03-transporte-consolidacao` `cf2dbc4`
- `fix/e14b-guard-escrita` `9a31b1d`
- `fix/e14b-transporte-protegido` `0e8d085`
- `fix/email-verificacao-tls` `b413402`
- `fix/isolamento-testes-locais` `559968a`
- `fix/promocao-skills-preserva-destino` `5f89262`
- `fix/pytest-pythonpath` `95570b7`
- `fix/recuperacao-snapshot-estavel` `4089915`
- `fix/sonar-arquivos` `c0bff57`
- `fix/sonar-escopo-local` `e181c28`
- `fix/sonar-limites-execucao` `fadc098`
- `fix/sync-skills-categorias` `575d441`
- `fix/telegram-callback-allowlist` `c16c220`
- `fix/testes-codex-fixado` `f106bfd`
- `fix/triagem-fronteiras-arquivos` `804c9ee`
- `perf/reuso-ledger-por-checagem` `5c55de2`
- `pr-111` `7fd4a12`
- `pr-112` `dff9a0f`
- `pr-114` `0aa2694`
- `pr-121` `c35186b`
- `pr-147` `f093f90`
- `pr121` `c35186b`
- `pr126` `ed09068`

</details>

<details><summary>Branches remotas removidas (nome e SHA)</summary>

- `chore/fechamento-a2-planejamento-b1` `703189d`
- `docs/continuidade-promocao-segura` `1b8e4b3`
- `docs/e14b-aprovacoes-chat` `3393086`
- `docs/e14b-excecoes-auditoria` `f73da09`
- `docs/fase2-corte-https-e0` `3a62f1c`
- `docs/fase2-e0` `a9baff2`
- `docs/fechamento-learn-e-triagem` `cb2f887`
- `docs/fechamento-ledger-109` `ea34c5f`
- `docs/indice-automatico-cli` `5b6be7e`
- `docs/learn-cli-design` `babc86e`
- `docs/proveniencia-skills` `4ff49b9`
- `docs/registro-skills-identify` `126a0fa`
- `docs/revisao-e14b-primeiro-recorte` `d889611`
- `feat/autoria-skills` `731d942`
- `feat/benchmark-e03-temporario` `d89fa50`
- `feat/catalogo-skills` `b55947f`
- `feat/cli-automation` `9c0b743`
- `feat/cli-mcp-admin` `9cac43d`
- `feat/cli-skills` `9ee15e5`
- `feat/cli-skills-adoption` `e2dce51`
- `feat/cli-skills-identify` `ebb32d6`
- `feat/cli-tools-mcp` `9e8c0f4`
- `feat/e11-cobertura-auditoria` `00ed8c6`
- `feat/e12-auditoria-snapshot` `6b04f5b`
- `feat/e14a-autoridade-leitura` `d29a647`
- `feat/e14b-selecao-modelo` `b348498`
- `feat/hooks-de-stream` `dc6e07e`
- `feat/publicacao-skills-b2` `0aa2694`
- `feat/remocao-segura` `1ffa3d9`
- `feat/runtime-worker-admin` `d9c1ea8`
- `feat/sonar-advisory` `5ea30a0`
- `feat/workspace-guard` `0cc8c12`
- `fix/backup-orientacao-retentativa` `8482571`
- `fix/backup-sincrono` `f9d881e`
- `fix/backup-state-db-fronteira` `c3f81e5`
- `fix/build-dependencias-lock` `b93fb42`
- `fix/cancelamento-cleanup` `4246804`
- `fix/chat-protegido-contabiliza-falhas` `6524994`
- `fix/chat-protegido-texto` `1fd4d03`
- `fix/credencial-ativa` `2bff6c1`
- `fix/e03-transporte-consolidacao` `cf2dbc4`
- `fix/e14b-guard-escrita` `0476a3c`
- `fix/e14b-transporte-protegido` `65a5f81`
- `fix/email-verificacao-tls` `b413402`
- `fix/healthcheck-administrador-worker` `7627766`
- `fix/hotfix-segredos-h0` `b7a3920`
- `fix/isolamento-testes-locais` `559968a`
- `fix/promocao-skills-preserva-destino` `5f89262`
- `fix/pytest-pythonpath` `95570b7`
- `fix/recuperacao-snapshot-estavel` `4089915`
- `fix/runtime-namespace-relay` `d1365d6`
- `fix/sonar-arquivos` `c0bff57`
- `fix/sonar-escopo-local` `e181c28`
- `fix/sonar-limites-execucao` `fadc098`
- `fix/sync-skills-categorias` `575d441`
- `fix/telegram-callback-allowlist` `c16c220`
- `fix/testes-codex-fixado` `f106bfd`
- `fix/triagem-fronteiras-arquivos` `804c9ee`
- `perf/reuso-ledger-por-checagem` `5c55de2`

</details>

Ainda dependem de decisão: fechar os PRs obsoletos #101 e #112 e destinar as
branches sem PR (`experimento/reversa-forward`, `docs/medicao-ledger-pos-b2`,
`docs/reuso-ledger-por-checagem`, `fix/e03-diagnostico-*`,
`fix/pr131-evidencias`, `fix/build-broker-base-lock`,
`fix/cobertura-local-limpa`, `recovery/autoria-skills-20261010`).

## Histórico de decisões da orquestração

- **D-ORQ.9 (12/12):** PRs verdes isoladamente podem quebrar juntos (#160 × #151:
  texto do estado vazio). Depois de cada lote, atualizar com a `main` os PRs
  pendentes que tocam os mesmos módulos e esperar o CI deles, em vez de confiar
  no CI anterior.

- **D-ORQ.8 (12/12):** a operação passou a 4 subagentes simultâneos mais o
  orquestrador (5 no total), acima do teto de 4 da preferência permanente
  `multiagent-orchestrator`, que conta o orquestrador. Motivo: pedido explícito e
  mais recente da usuária para não deixar agentes ociosos com tarefa executável.

- **D-ORQ.7 (12/12):** os testes locais rodaram com versões fora do lock
  (pytest 9.2.0) porque o bootstrap documentado usa `uv pip install`. Parte
  das "falhas idênticas na `main`" de ENV-3 era artefato disso. As suítes completas
  locais anteriores a esta data valem só como indício; o gate é o CI e as suítes
  locais com `uv sync --extra dev`.

- **D-ORQ.6 (12/12):** registrei #151 e #154 como verdes depois de ler a
  saída truncada do `gh pr checks`. Os dois tinham o Quality Gate do Sonar
  reprovado. Correção: "verde" passa a exigir a contagem completa dos checks e
  a consulta do Quality Gate pela API.

- **D-ORQ.5 (12/12):** provedor `opencode` sem saldo. Opus e Fable passam a
  usar `claude-agent/*`; Terra e Luna, `openai/*`. A revisão segue com Fable
  pelo provedor `claude-agent`, independente da implementação.

- **D-ORQ.1 (12/12):** diagnóstico refeito sobre `origin/main`. A estimativa
  anterior usou a `main` local desatualizada (`43cf04d`) e tratava como abertos
  E0 e o corte da E1.4b, que já estavam integrados.
- **D-ORQ.2 (12/12):** a frente E2/E4.1/E1.5 fica com a sessão Codex que a
  conduz. Duplicá-la ou escrever nos mesmos arquivos geraria conflito, sem ganho.
- **D-ORQ.3 (12/12):** o harness Playwright fica num pacote próprio (`qa/`). Assim
  não altera as dependências de `web/` nem o job `frontends` do CI antes da
  revisão.
- **D-ORQ.4 (12/12):** a ordem do pedido da usuária (autonomia contínua) se
  concilia com o teto de 4 agentes. Os modelos escolhidos por ela substituem, nesta
  orquestração, os papéis padrão Sol/Terra/Luna da skill.

## Ambiente

- `/tmp` é um tmpfs de 3,6 GB. Suítes completas em paralelo esgotam a quota e
  geram centenas de falhas falsas. Cada frente usa
  `TMPDIR=/home/paty7sp/.cache/kairos-orq-tmp/<frente>` e
  `uv run python -m pytest --basetemp="$TMPDIR/pt"`.
- **Limpeza de 12/12, 13:10 UTC (autorizada):** encerrados 19 processos órfãos da
  sessão Codex (pytest e `codex-linux-sandbox` com 20 h a 2 dias de idade, na
  worktree removida `e14b-texto` e em cópias temporárias da frente E2/E4.1/E1.5).
  Todos saíram com SIGTERM. No `/tmp`, foram apagadas só a cache do uv
  (`kairos-pr150-uv`, 1,5 GB) e `kairos-pr150-env`. Esta última, além da venv,
  continha dados de cobertura da validação do PR #150 (já integrado), que **não**
  foram preservados. As outras 20 pastas `kairos-*` (714 MB, incluindo pareceres
  `kairos-fable52-*`) foram movidas para
  `~/.cache/kairos-orq-tmp/arquivo-tmp-codex-20261212/`. O `/tmp` passou de 80%
  para 18% de uso.

## Pendência de verificação levantada na revisão

- O Fable suspeita que o `docker inspect` real substitua `seccomp=<caminho>` pelo
  JSON do perfil. Nesse caso, `WorkerPolicy.validate` e o controle de seccomp
  nunca casariam no modo sandbox. O comportamento é anterior a esta orquestração;
  confirmar com `KAIROS_RUNTIME_SANDBOX_TEST=1` antes de ligar o E1.3 ao runtime
  (E1.3-int).

## Registro das retomadas automáticas

- **12/12 14:58 UTC:** `origin/main` em `3a10b3c` (#151, #161 e #162), com CI
  da `main` em execução (as execuções intermediárias de `ffb4b84` e `97c2d22` foram
  canceladas pela concorrência). #163 com CI em execução (7 aprovados, 2
  pendentes). Nenhum agente rodando. Todos os itens restantes dependem do merge do
  #163 (E2-FUP, SEC-3, rebase de `fix/ui-runtime-menu`, FD-1, FLAKY-1, QA-CI) ou de
  decisão da usuária (advisories; marcar os falsos positivos no Sonar, sem o que o
  gate da `main` segue `ERROR`/`new_security_rating` 3). Encerrado sem despachar
  trabalho.

- **12/12 16:58 UTC:** a `main` está em `bffe2e2` (#166), com CI em execução. Detectada a sessão Codex (#167, #168). E4.2 e E1.7 reservados e despachados, porque o E1.5 e a E4.1 já estão na `main`.

- **Falhas da suíte completa também na base `bffe2e2`:** `test_skill_adoption_state`, `test_skill_publication_processes` e `test_skill_publication_writers` falham com `--basetemp=/dev/shm` (relatado pelo E1.7). Provável relação com o orçamento de descritores do FD-1; o Fable confere na revisão do FD-1.

- **12/12 18:29 UTC:** a `main` está em `e561c0f`. A sessão da usuária/Codex integrou o #165, o #167, o #168 e o #169. CI e deploy verdes (Playwright incluído), **Quality Gate da `main` `OK`**: os alertas do Sonar foram tratados, e o bloqueio do item 4 de "Ações da usuária" acabou. Novo PR em rascunho da sessão Codex: #170 (devcontainer). Falha determinística fora do CI: `test_skill_publication_writers.py::…test_batch_releases_source_descriptors_after_complete_operations` (`unavailable`) com `--basetemp=/dev/shm`, também na `main`; o CI está verde, então é ambiental, provavelmente o orçamento de descritores do FD-1.

- **12/12 18:58 UTC (retomada automática):** a `main` está em `547cca7` (#170, devcontainer, integrado pela sessão Codex), com CI em execução. O deploy anterior (`e561c0f`) está verde, o gate da `main` está `OK` e o `/api/health` responde ok. O #171 tem CI verde, mas o código está em correção; o #172 tem CI em curso e está em revisão. Três agentes ativos (Opus E4.2, Fable E1.7, Opus FD-1) mais o orquestrador: no teto, então nada novo foi despachado. Na fila, quando abrir vaga: FD-2 e E1.7-impl.

- **12/12 20:58 UTC (retomada automática):** a `main` está em `547cca7`, com CI e deploy verdes, gate `OK` e `/api/health` ok. Três agentes ativos (Opus em E4.2/#171 no último ajuste, Fable em E1.7/#172 na 3ª rodada, Opus em FD-1/#174 com a retenção híbrida) mais o orquestrador: no teto, nada novo despachado. Fila de merge quando a revisão e o CI estiverem verdes: #171 → #172 → #174, um por lote. Na fila de despacho: FD-2 e E1.7-impl.

- **12/12 22:59 UTC (retomada automática):** a `main` está em `a453098` (#174), com CI e deploy em execução e gate `OK`. A usuária abriu o PR #176 (`feat/consumo-da-conversa`), fora desta orquestração. Limpeza das frentes integradas: worktrees e branches locais e remotas removidas (`fix/ui-runtime-menu`@`5fc6eac`, `ci/playwright-qa`@`0b00398`, `fix/e2-fup-sec3`@`8431217`, `feat/e17-monitor-auditorias`@`603d149`, `feat/e42-autoridade-delegada`@`6ca9b46`, `fix/fd1-publicacao-descritores`@`1bb4c23`, `fix/e17-fup-monitor`@`37dd035`). E1.6-int despachada; ativos: Opus E4.3 (rebase), Opus FD-2, Opus E1.6-int.

- **Lição (FD-2):** a suíte não pegou uma quebra de compatibilidade porque nenhum teste lia dados no formato anterior. Toda mudança de formato persistido (ledger, manifesto, JSON gravado) precisa de um teste com fixture gerada pela versão anterior, de atualização e de reversão.

- **13/12 00:57 UTC (retomada automática):** a `main` está em `0501e67` (#180), com CI e deploy verdes, gate `OK` e `/api/health` ok. Três agentes ativos (Opus na E1.7-impl com a suíte completa rodando, Opus no FD-2 com a compatibilidade do manifesto, Fable revisando o #181), mais o orquestrador: no teto, nada novo despachado. Fila de merge: #179 (aguarda CI e gate da branch atualizada) → #181 (após a revisão) → #178 (após a correção e a revisão). Prontos aguardando vaga: E4.4, E1.3-int, FD-3.

- **13/12 02:58 UTC (retomada automática):** a `main` está em `b144503` (#184), com o CI e o deploy em execução, gate `OK` e `/api/health` ok. Três agentes ativos (Fable na 3ª rodada da E1.7-impl/#183 e do FD-2/#178; Opus nas baixas da E4.4 e do AUD-JSON), no teto. Limpeza das frentes integradas: worktrees e branches locais e remotas removidas (`fix/e42-fup-entrega-versoes`@`ff18edc`, `feat/e43-fila-orcamento-cancelamento`@`35c2b02`, `fix/e43-fup-arvore`@`cd8f01b`, `feat/e44-cenario-auditoria`@`3930abd`, `fix/aud-json-resultado-corrompido`@`cf4aa12`, `feat/e16-int-auth-denied`@`1c64969`). Fila: #183 e #178 depois da 3ª rodada. Prontos aguardando vaga: FD-3 (depois do #178) e E1.3-int. Decisões da usuária pendentes: AUTH-PERSIST, analista e retentativa da E4.4, orçamento e kill switch da E4.3, advisories.

- **#176 (`feat/consumo-da-conversa`, da usuária)** entrou na `main` em `e1944ea` (consumo acumulado da conversa no Chat); CI da `main` verde.

- **13/12 04:58 UTC (retomada automática):** a `main` está em `e1944ea` (#176 da usuária), com CI e deploy verdes, gate `OK` e `/api/health` ok. Nenhum agente ativo: só o observador do CI do #178. Fila de merge: #178 (FD-2, com backup prévio da migração 20) e depois #186 (E1.3-int). Limpeza: `fix/e44-audjson-baixas`@`aefeec1`, `feat/e17-impl-auditoria-broker`@`c49f5c6`, . PR #187 (`feat/descoberta-gratuitos`) é de outra sessão. Itens prontos: só o FD-3, depois do #178. Todo o resto depende de decisões da usuária (AUTH-PERSIST, `runtime_config`, advisories, analista da E4.4, orçamento e kill switch da E4.3, passos manuais da coleta).

## Como retomar

1. `git fetch origin` e conferir `origin/main` contra a primeira linha deste arquivo.
2. `git worktree list | grep -E 'qa-ui|e13-|e16-|orquestracao'` e
   `git log --oneline origin/main..<branch>` de cada frente.
3. Para cada linha `em execução`, verificar se há commits novos; para `em revisão`,
   localizar o parecer do Fable no relatório da frente.
4. Despachar o próximo item `pronto`, respeitando o teto de agentes e a propriedade
   de arquivos.

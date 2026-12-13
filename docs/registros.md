# Registros operacionais

Em **Configuração → Registros**, consulte eventos de Web, Chat, Busca e
Agendamentos. Os filtros escolhem serviço, nível e quantidade; **Atualizar** busca
os eventos mais recentes. Horários são exibidos em UTC.

O mesmo diário pode ser consultado pelo terminal:

```bash
kairos logs
kairos logs --service chat --level error --limit 20
kairos logs --json
```

Use o mesmo `KAIROS_HOME` da instalação que deseja observar. A leitura não cria
estado e não precisa abrir o cofre. Retorno 0 indica leitura válida, mesmo sem
eventos correspondentes; retorno 1 indica diário indisponível ou erro de leitura.
Argumentos inválidos são rejeitados pelo parser antes da leitura.

Cada evento do Chat descreve uma chamada ao modelo. Uma resposta com busca pode
produzir uma chamada inicial, um evento de busca e outra chamada para a resposta
final. Os contadores de chamadas incluem tentativas de repetição daquela rodada;
tokens só aparecem quando informados pelo provedor. Conclusão de uma chamada não
certifica a conclusão de todo o turno. Consulte a conversa para o resultado final
e o histórico de Agendamentos para o estado persistido de cada execução.

Os registros contêm apenas horário, tipo de evento e contadores aprovados. Não
incluem prompts, consultas de busca, respostas, identificadores de conversa,
URLs, credenciais ou detalhes de exceções. A proteção OpenRouter
`data_collection: "deny"` continua independente e permanece ativa por padrão.

O diário conserva até dois arquivos de 512 KiB em `logs/` dentro de `KAIROS_HOME`;
os eventos antigos saem na rotação. Gravações são best effort: contenção ou falha
de armazenamento pode perder eventos sem interromper as funcionalidades. O diário
não substitui o banco de conversas, a contabilidade nem o histórico de execuções.
Não há garantia de auditoria completa ou recuperação automática de arquivo
corrompido. Ausência, lista vazia e falha de leitura são estados distintos na tela.

Para integrações, `GET /api/logs` autenticado usa os mesmos filtros e retorna
`state: ready | unavailable | error`. O antigo `/api/env` foi aposentado com
HTTP 410; use as configurações de provedores e cofre existentes.

## Eventos de segurança

Negações e mudanças relevantes para segurança ficam em um diário separado,
`logs/security/` dentro de `KAIROS_HOME` (diretório `0700`, arquivos `0600`,
um segmento por dia UTC). O diário operacional acima não muda.

```bash
kairos security-events status               # uso do teto e degradação acumulada
kairos security-events status --reset-degradation   # zera o acumulado (registrado)
kairos security-events list --project meu-projeto --limit 20
kairos security-events timeline --project meu-projeto --since 2026-12-01T00:00:00Z
kairos security-events investigate --hours 24
kairos security-events retention            # plano, sem alterar nada
kairos security-events retention --apply    # avisa e descarta conforme a política
kairos security-events hold --id inc-1 --start 2026-11-20 --end 2026-11-22
kairos security-events release --id inc-1
```

`--json` vale para todos. Leitura não cria estado; retorno 1 indica diário
ausente ou ilegível, 2 indica argumento recusado. `list`, `timeline` e
`investigate` aceitam `--tolerate-corruption`, que isola linhas inválidas e
declara a limitação em vez de recusar a leitura.

Cada evento tem `schema_version`, `event_id`, horário UTC, componente, ação,
decisão, resultado, código de justificativa, alvo estrutural, revisões de
política/configuração e — quando vinculado a uma tarefa — sessão, projeto,
tarefa e tarefa-pai. Eventos de ferramenta guardam `tool_call_id`, os nomes
dos argumentos e um digest com chave local; nunca os valores. Não há campo de
texto livre: prompts, raciocínio, caminhos absolutos, remetentes e credenciais
não são gravados, e valores com forma de segredo são recusados.

Hoje emitem eventos: recusa de ferramenta no registry, recusa do workspace
(fora da raiz, local protegido, link), recusas do Chat protegido (cookie,
transporte, origem, sessão desconhecida, troca de sessão, aprovação recusada,
escopo do catálogo) e recusas dos canais Telegram (inclusive botão de
aprovação), Slack, WhatsApp e Webhook (assinatura/token e remetente fora da
lista), e recusas de projeto do Assistente. A admissão de turno em sessão
vinculada recusada pelo broker gera `runtime.project_denied`, vinculado à
sessão e ao projeto do vínculo (motivo `grant_unavailable` ou
`export_changed`), com a mesma cota por minuto das negações globais contada
por sessão; o excedente entra no resumo `security_journal.suppressed`. Leitura recusada no Assistente (resumo, revisões, sessão e
WebSocket) e criação de sessão vinculada recusada geram
`assistant.project_denied`, global, com motivo `read_refused` ou
`bind_refused` e alvo fixo da superfície; o projeto pedido vem do cliente e
não é registrado. Recusas de ferramenta e de workspace só são gravadas quando o turno
abre um contexto de segurança; sem ele a negação continua valendo e a emissão
aparece como `unbound` na degradação. Dentro de uma chamada de ferramenta, as
recusas do workspace viram um evento por motivo com `count`.

A autenticação da Web gera `auth.denied`, global e sem credencial alguma no
registro. Os pontos cobertos:

- o middleware de `/api/*`: motivo `session_token_missing` ou
  `session_token_invalid`;
- o login com token errado: `login_token_invalid`;
- os WebSockets `/ws/chat` e `/ws/runtime`: `websocket_credential_missing` ou
  `websocket_credential_invalid`;
- o Assistente e a criação de sessão de projeto sem o cookie do navegador:
  `browser_session_required`;
- a criação ou parada de sessão de projeto vinda de outra origem:
  `origin_mismatch`.

- o link público `/shared/{token}` com token inexistente, revogado ou
  expirado: `share_token_unknown` (possível adivinhação; o token não entra).

O alvo é o template da rota (`route:api.sessions.-session_id.messages`),
nunca o caminho com IDs. Caminho sem rota conhecida vira `route:unmatched`.
Token, prefixo de token, cabeçalhos, cookies e IP não entram. A gravação roda
fora do laço de eventos. Se ela falhar, inclusive na resolução da rota, o log
operacional recebe só `auth_denied_record_failed` com o motivo e o tipo da
exceção, e a resposta (status e corpo, 401/403/4401) continua a mesma.
`/api/health`, `/api/auth/me`, a interface estática, os webhooks de canais e
o preflight `OPTIONS` não geram `auth.denied`: os canais têm `inbound.*`, e o
Chat protegido, `protected_chat.*`. As recusas do Chat protegido sem
diário próprio do fluxo vão para o home da aplicação.

`auth.denied` tem cota e orçamento próprios. A cota é de 60 por minuto por
motivo, somadas todas as rotas: espalhar a rajada pelas rotas não aumenta a
taxa. O orçamento são os arquivos `.auth`, com até 10% do teto, separados das
demais negações anônimas (20%) e dos resumos (5%). Esgotar o de
`auth.denied` não suprime `assistant.project_denied`, `inbound.*` nem eventos
vinculados, que mantêm pelo menos 65% do teto. O excedente entra no resumo
`security_journal.suppressed` (`rate_limited` ou `anonymous_budget`), e
`status` mostra o uso em `web_auth_bytes`.

O Chat comum abre o contexto no produtor do turno antes de entrar no
workspace quando há ferramentas, catálogo, busca, aprendizado ou workspace
selecionado. O diário identifica a sessão por um digest com chave local
(`chat-…`) e cada turno por um novo `turn-…`. Sem projeto autenticado, o
agrupamento `chat-unassigned-…` separa as conversas e não confere autoridade.
Se a chave estiver indisponível, um aviso sanitizado indica que a referência
temporária vale só naquele turno. Por processo, a cota de 60 recusas por
minuto vale por conversa, tipo e motivo, inclusive entre turnos e ferramentas.
Referências temporárias compartilham uma cota para que a falha da chave
não reinicie o limite. O excedente alimenta os resumos de supressão.
A política fica como `unknown` e a revisão
de configuração reflete o arquivo observado na abertura do turno.
A recusa no registro de ferramentas preserva o identificador da chamada
apenas nos formatos de chamada com prefixo `call_`, `call-`, `toolu_` ou `fc_`
aceitos pelo diário. Os demais recebem uma referência opaca por chamada. A recusa de acesso continua valendo se o diário falhar.

O monitor de auditoria do cron (E1.7, `docs/agendamentos.md`) emite
`audit.collection_failed` em falha de coleta (motivos `detector_failed` e
`target_unavailable`) e em perda de cobertura (`coverage_lost`), e
`audit.findings_changed` para achados novos, agravados ou reincidentes (um
evento por motivo, com `count`). Os dois são vinculados ao projeto do job e à
tarefa `cron-<job>`; não são negações, então não usam `denial_scope` nem a cota
por minuto, e o volume fica limitado a um alerta por tick devido do job.

A delegação de coleta a uma tarefa filha (E4.2) gera `task.delegation_denied`
quando a admissão é recusada (ferramenta, destino ou limite fora da interseção
com o pai, referência de outro projeto, memória, credencial, delegação
recursiva, pai sem direito de delegar ou em cancelamento, dependência fora dos
irmãos, grant ancestral indisponível, troca de geração ou prazo) e
`task.delegation_blocked` quando o efeito de um filho admitido é bloqueado
antes ou depois de liberar o snapshot, ou quando a saída do filho falha na
validação de contrato (`output_invalid`). Os dois se vinculam à sessão do pai,
ao projeto e às tarefas pai e filha; objetivo e grants não entram. Uma recusa
sem pai atribuível ao operador não gera evento, porque o projeto e o pai
pedidos vêm do cliente.

Um resultado de coleta gravado que não serve recebe um de dois rótulos, conforme
a verificação que falhou:

- `audit_result_corrupt`: o registro não se lê como resultado. Ou não decodifica
  como objeto, ou sai do contrato de leitura de resultados persistidos (modo
  legado, que aceita execuções antigas). É o que `status` e a leitura do serviço
  de auditoria informam, e também o que a conclusão de segurança informa quando o
  registro não decodifica.
- `output_invalid`: o registro decodifica, mas a saída não serve à entrega ao
  pai, cujo contrato é mais estrito (versões vigentes, coerência entre estado e
  cobertura). É o que `deliver_result`, `task.delegation_blocked` e a conclusão
  de segurança informam.

Por isso o mesmo objeto adulterado aparece como `audit_result_corrupt` no
`status` do filho e como `output_invalid` na conclusão. As duas verificações
falharam, e cada leitor nomeia a sua. Em ambos os casos não há evidência e a
conclusão fica `inconclusive`.

Tráfego sem credencial não esgota o diário: suas negações usam no máximo 20%
do teto e 60 por minuto por tipo/alvo; o excedente é resumido em
`security_journal.suppressed` com a contagem (até 5% do teto, no máximo um
resumo por hora por tipo sob inundação contínua). Contagens ainda não
resumidas se perdem se o processo cair. `status` mostra o uso, o
orçamento anônimo e a degradação acumulada entre processos.

Retenção (`config.yaml`):

```yaml
security_events:
  retention_days: 30      # padrão
  max_bytes: 8388608      # teto total, padrão 8 MiB
  warn_lead_hours: 24     # aviso mínimo antes do descarte
```

Configuração inválida não descarta nada; a gravação continua com os padrões e
registra `retention.config_invalid`. Nenhum segmento sai sem um aviso
(`retention.discard_scheduled`) registrado com a antecedência configurada;
acima de 80% do teto os segmentos mais antigos — nunca o do dia — são
avisados. Um hold de incidente impede o descarte do período coberto, e a
liberação exige aviso novo. Ao atingir o teto, novas gravações são recusadas
de forma explícita (`storage_full`), não sobrescritas. A retenção roda quando
`retention --apply` é chamado; ainda não há agendamento automático.

`investigate` aplica regras fixas (rajada de negações, acesso fora do escopo,
mudança de política/credencial/skill seguida de negações) e devolve hipóteses
com confiança, nunca confirmação de intrusão. Diário ausente ou inválido não é
"nada encontrado". A investigação só lê: não aplica retenção, não apaga e não
executa ações.

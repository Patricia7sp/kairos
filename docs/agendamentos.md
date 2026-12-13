# Agendamentos

O Kairos executa instruções pelo modelo padrão em horários definidos. Cada
execução tem uma conversa própria, disponível no histórico de sessões. A tela
**Agendamentos** permite criar, pausar, retomar, excluir e consultar execuções.

O serviço Web verifica os jobs a cada 60 segundos. Precisa permanecer ativo;
`kairos tick` e `kairos cron tick` executam uma verificação avulsa na CLI. Dois
processos apontando para o mesmo `KAIROS_HOME` não executam o mesmo tick em paralelo.
Não há jobs criados automaticamente pela instalação ou migração.

```bash
kairos cron create --name 'Resumo periódico' --prompt 'Escreva um resumo breve' --every 60 --times 3
kairos cron list --json
kairos cron pause ID
kairos cron resume ID
kairos cron history ID --json
kairos cron remove ID
```

Na criação, use apenas uma opção de agenda:

- `--at '2026-10-01T09:00:00-03:00'`: uma execução, data ISO com fuso explícito.
- `--every 60`: intervalo em minutos a partir da criação.
- `--expr '0 9 * * *'`: expressão cron de cinco campos em UTC.

A interface recebe uma data/hora local e envia o instante com fuso. As expressões
cron são sempre UTC. `croniter`, antes opcional, agora é instalado junto do Kairos.
Sem limite, trabalhos recorrentes repetem até serem pausados/excluídos. Para limitar,
use `--times N` na CLI ou o campo opcional **Limite de ocorrências (opcional)** na tela, com um
inteiro de 1 a 1.000.000. `once` continua com no máximo uma ocorrência.

O limite conta ocorrências reservadas antes do envio ao modelo: sucesso, falha e
resultado desconhecido consomem uma ocorrência cada. Ao atingir o limite, a agenda
encerra; pausar/retomar não renova o limite. Repetições HTTP internas do turno não
criam outra ocorrência. Isso limita disparos, não gastos financeiros ou tokens.
A tela mostra o consumo e a recorrência ilimitada quando aplicável.

As execuções usam as preferências globais vigentes no início de cada turno e podem
consumir créditos. Este fluxo gera respostas de modelo; execução de ferramentas
continua na superfície Agent Runtime. O histórico distingue sucesso, falha e
resultado desconhecido. Falha de autenticação, política do provedor, timeout ou
ausência de evento terminal de sucesso nunca são apresentados como conclusão.

Pausar ou excluir impede próximos disparos; um turno já iniciado pode terminar.
Excluir o job preserva seu histórico e as conversas. A CLI pode consultar o histórico
mesmo após a exclusão. Se o serviço ficar desligado, o backlog colapsa para um único
disparo por job. Cada turno tem prazo de 300 segundos, seguido do fechamento do stream.

As definições ficam em `cron/jobs.json`; execuções na tabela `executions` de
`state.db`, introduzida pela migração v3. O ledger registra a ocorrência antes de
avançar o JSON e antes de enviar ao provedor. A unicidade `(job_id, scheduled_at)`
impede repetição se o processo morrer entre as duas gravações. Esse caso pode
consumir uma ocorrência sem gerar resposta; será registrado como resultado
desconhecido, sem tentar novamente automaticamente. O consumo é reconciliado com
o ledger antes de novas reservas, inclusive após reiniciar o serviço; JSON atrasado
não permite ultrapassar o limite. Ocorrência duplicada não consome duas vezes.

A API de criação aceita `times` inteiro opcional (null ou ausente para recorrentes
ilimitados). Jobs existentes permanecem como foram criados; não há edição de limite
de um job existente. `repeat.completed` no formato persistido é o contador de
ocorrências consumidas, apesar do nome histórico; não é contagem de sucessos.

A posse exclusiva do arquivo `cron/tick.lock` dura até o encerramento do stream.
Ela também permite reconciliar execuções abandonadas sem confundir PIDs entre
containers que compartilham o volume. A implantação atual usa Linux e `flock`;
o ticker em Windows ainda não foi validado. Não remova arquivos de lock ativos.

## Monitores de fonte

Um agendamento recorrente pode ter um **monitor de fonte**: o agente só roda
quando a fonte muda. A fonte é um comando executado a cada tick devido, e o
resultado é comparado com a última saída:

- **Primeira verificação ou mudança** → o agente roda como num tick comum, e o
  novo hash da saída é gravado junto com o claim (uma única reescrita do JSON).
- **Saída igual** → o tick é **suprimido**: o agente não roda, nenhuma ocorrência
  é reservada e nenhuma linha existe no ledger. A cadência avança para o próximo
  horário e o evento `cron.no_change` é registrado.
- **Fonte falhou** (tempo excedido, saída não nula, executável ausente) → **erro,
  nunca mudança**. O hash anterior fica intocado, a fonte não dispara o agente e
  o evento `cron.monitor_error` é registrado. Um erro não rebaixa a decisão para
  "nada mudou": continua sendo reportado como erro de fonte.

```bash
# Definir/consultar/remover a fonte de um job na CLI:
kairos cron create --name 'Vigiado' --prompt 'Aja a partir da fonte' --every 60 \
  --monitor '/opt/kairos/bin/check-status'
kairos cron monitor-show ID --json
kairos cron monitor-run ID      # executa a fonte uma vez, sem tocar em agenda
kairos cron monitor-clear ID

# O grupo dedicado:
kairos monitoring list
kairos monitoring status
kairos monitoring test ID
```

A execução da fonte é deliberadamente estreita:

- **Sem shell** (`shell=False`): a linha é dividida por `shlex.split`. `|`, `;`,
  `&&` são argumentos literais, não operadores. Use o caminho completo do
  executável e argumentos separados.
- **Ambiente mínimo**: só `HOME` (=KAIROS_HOME), `PATH`, `LANG`, `LC_ALL` e
  `TZ`. `KAIROS_HOME`, `KAIROS_WEB_TOKEN` e a passphrase do cofre **não** são
  passados ao script.
- **Orçamentos**: prazo padrão 30 s, máximo 120 s; saída padrão 64 KiB, máximo
  256 KiB. No timeout, o grupo de processos é morto por inteiro.
- **Sem dispatcher**: a fonte não invoca ferramentas nem envia mensagens. Falha e
  sucesso são determinados apenas pelo código de saída e pela saída capturada.

O campo persistido é `monitor: {"type": "script", "script": "<comando>"}`. O
estado fica em `monitor_state: {last_output_hash, last_changed_at,
last_checked_at}`. Além de `script`, existem `calendar` e `security_audit`
(seção abaixo); `once` com monitor é recusado na criação. Suprimir/encontrar erro não consome o limite de ocorrências — o orçamento
remanescente é o mesmo após um tick suprimido. Pausar um job evita até a execução
da fonte. Habilitar o monitor de um job existente redefine o estado: o próximo
tick devido é tratado como primeira verificação.

A API Web expõe `GET/PUT/DELETE /api/cron/jobs/{id}/monitor` e
`POST /api/cron/jobs/{id}/monitor/run` (teste avulso da fonte); o painel mostra a
fonte, a última verificação e a última mudança de cada job monitorado.

## Monitor de auditoria de segurança (E1.7)

O tipo `security_audit` vigia a auditoria estática de um projeto exportado. A
fonte **não** é o `run_script` genérico (que segue com o mesmo prazo e a mesma
saída): é o resultado estruturado do `AuditService` (E1.5). O agente só roda
quando a auditoria **muda**; coletar não depende do modelo.

```bash
# Cria DESATIVADO; exige o grant de leitura vigente (autoridade E1.4a).
# O grant nunca vai na linha de comando: stdin, arquivo 0600 ou ambiente.
printf '%s' "$GRANT" | kairos cron audit-create --name 'Auditoria diária' \
  --proposal diaria-leve --project UUID --revision SHA --grant-stdin
kairos cron audit-activate ID --grant-file ~/.kairos-grant   # revalida e ativa
kairos cron audit-status ID --json             # último estado, motivos, atraso
```

O grant de leitura vem de **uma** fonte: `--grant-stdin`, `--grant-file`
(arquivo regular do próprio usuário, modo `0600`, sem link simbólico) ou
`KAIROS_AUDIT_GRANT`; sem nenhuma, num terminal, a CLI pergunta sem eco.
`--grant VALOR` é recusado, porque o valor apareceria em `ps`.

- **Criação desativada.** O job nasce `paused` numa única escrita. Retomar pela
  CLI/API genérica (`kairos cron resume`, `PATCH /api/cron/jobs/{id}`) é recusado
  com 422/saída 1: ativar exige `audit-activate`, que revalida o grant de leitura
  vigente. Propostas: `diaria-leve` (`0 6 * * *`, perfil `snapshot_static`) e
  `semanal-ampla` (`0 5 * * 1`), esta **recusada** enquanto o `AuditService`
  não oferecer `dependency_advisories`/`runtime_config` — rodar o perfil leve com
  o nome "ampla" seria alegar cobertura inexistente. A disponibilidade deriva
  de `SERVICE_PROFILES`; a CLI só oferece (e só lista na ajuda) as propostas
  disponíveis.
- **Ativação registrada.** `audit-activate` grava em `monitor_state.activation`
  o digest do grant revalidado e o horário, na mesma escrita que libera a
  agenda; pausar apaga o registro. A ativação também abre um episódio novo: a
  falha corrente é esquecida, e a próxima falha alerta de novo, mesmo com o
  mesmo código (uma reativação que não resolve nada não fica em silêncio). Um job ativo sem esse registro (por exemplo,
  `enabled`/`paused` editados à mão em `cron/jobs.json`) não coleta: o tick
  registra a falha `audit_activation_missing`. A ativação fica presa ao grant
  autorizado: cada coleta usa o grant vigente cujo digest bate com o registro.
  Se esse grant foi trocado (revogado, expirado ou outro boot) e há outro grant
  vigente, o tick não coleta com ele e registra `audit_activation_stale`, com
  um alerta, até uma nova `audit-activate`; sem grant vigente nenhum, a falha
  continua `authority_denied`. **Limite do modelo de ameaça:**
  quem escreve em `KAIROS_HOME` também pode forjar esse registro e já tem
  acesso ao `state.db`; a barreira efetiva contra esse acesso é o grant de
  leitura vigente na autoridade, exigido em cada coleta. O registro pega o
  desvio comum (edição manual, ferramenta genérica), não um adversário local.
- **Estado corrompido isolado.** Os horários do `monitor_state`
  (`pending_since`, `last_*`, `activation.activated_at`) são ISO 8601 com fuso.
  Um estado ilegível de um job `security_audit` não invalida o `jobs.json`: o
  job carrega com o estado bruto preservado, o tick não coleta nem chama o
  modelo, avança a agenda e registra `cron.monitor_error` e
  `audit.collection_failed` (`state_invalid`); os demais jobs seguem. Na
  primeira vez do episódio o modelo avisa o operador (uma ocorrência; a marca
  `audit_state_alerted_at` fica no job, fora do estado ilegível, e sai quando o
  estado volta a ser legível). O `audit-status`/`GET .../audit` mostra
  `state_error: "audit_state_invalid"`, e a lista de jobs, `GET .../monitor` e
  `PATCH` mostram `monitor_state: {"state_error": "audit_state_invalid"}`, nunca
  o conteúdo bruto. Pausar sempre funciona e apaga a ativação do estado bruto
  (o resto fica como evidência); reativar é recusado: remova e recrie o job.
- **Monitor fixo.** Trocar ou remover o monitor de um job de auditoria pela
  via genérica (`PUT`/`DELETE /api/cron/jobs/{id}/monitor`, `monitor-set`,
  `monitor-clear`) é recusado. Desligar a vigilância é pausar ou remover o
  job; ativar, pausar e remover emitem `audit.monitor_changed` no diário.
- **Sem credencial no job.** O monitor guarda só `principal`, `project`,
  `revision` e `profile`. O grant de leitura é resolvido a cada tick; sem grant
  vigente (expirado, revogado, outro boot), a coleta é falha `authority_denied`.
- **Coleta supervisionada.** Cada ocorrência tem uma chave idempotente derivada
  de `(job, horário devido)`. Uma admissão existente nunca reinicia a coleta: um
  tick que morreu no meio é retomado pela mesma chave, e a execução interrompida
  aparece como falha `audit_interrupted`. Coleta ainda em curso noutro detentor,
  ou a vaga única do coletor ocupada (`audit_capacity_unavailable`,
  `audit_storage_busy`, como numa coleta mais longa que o intervalo), fica
  `pending`, sem alerta e sem avançar a agenda; o próximo tick tenta de novo.
  A espera tem teto: `pending_since` guarda a primeira ocorrência não coletada
  e `delay_seconds` conta desde ela. Acima de `min(max(2 cadências, 1 h), 24 h)`, a espera
  vira a falha `audit_collection_stalled`, com alerta uma vez por episódio e
  `audit.collection_failed` (motivo `collection_stalled`); quando a coleta
  volta, o alerta `collection_recovered` fecha o episódio. O máximo de 24 h é
  deliberado: numa agenda semanal ou mensal, duas cadências deixariam a
  vigilância parada por semanas sem aviso; um dia sem coleta já merece alerta
  num monitor de segurança.
- **Sem replay após suspensão.** Só a **última** ocorrência devida é coletada;
  `last_due_at`, `delay_seconds` e `missed_occurrences` mostram o atraso e as
  ocorrências puladas. A agenda segue do presente.

A decisão é `evaluate_audit_change(previous, current)` (`kairos_cron/security_monitor.py`).
A normalização exclui horário e duração e inclui a base da política (perfil e
versões, limiar, versões dos detectores), o desfecho, a cobertura por check e os
achados abertos:

| Observação | Alerta (agente roda) | Estado |
|---|---|---|
| Mesmo resultado com outro horário/duração | não (`cron.no_change`, sem LLM) | inalterado |
| Achado novo, agravado ou reincidente | sim | achados atualizados |
| Falha da coleta (crash, interrupção, autoridade, serviço ausente, espera acima do teto) | sim, na transição; a mesma falha repetida não realerta até a próxima ativação, que abre um episódio novo | achados **intocados** |
| Coleta volta depois de `audit_collection_stalled` | sim (`collection_recovered`) | achados comparados normalmente |
| Perda de cobertura | sim | ausência **não** resolve |
| Mudança de política/perfil/detector | sim | ausência não resolve nesse tick |
| Achado ausente com cobertura completa na mesma base | não | resolvido (base da reincidência) |

**Ausência causada por falha nunca resolve um achado**: resolver exige nova
evidência válida, cobertura completa, mesma base de política e mesmas versões de
detector. Uma coleta parcial também não "melhora" o desfecho da política.

Granularidade: o `AuditRun` traz, por achado, uma `ref` sanitizada (digest do
fingerprint escopado ao projeto e ao perfil, sem caminho, trecho ou segredo),
a severidade, o check e o código da regra; o monitor compara achado a achado,
inclusive a troca de um achado por outro da mesma severidade. Execuções antigas
sem essa identificação, ou com mais de 48 achados (`findings: null`), caem na
comparação por **contagem** (`granularity: "counts"`), em que essa troca não é
distinguível e um agravamento aparece como achado novo na severidade maior. O
resumo volta a ser por achado assim que todo achado aberto estiver identificado.
A `ref` não usa chave secreta: quem lê o `state.db` e conhece o código pode
confirmar um palpite de achado, como já acontece com o digest de caminho do
snapshot e a chave de achado do E1.4b.

O estado fica em `monitor_state` (`summary`, `last_outcome`, `last_reasons`,
`last_run_id`, `last_due_at`, `delay_seconds`, `missed_occurrences`, marcos) e
é gravado na **mesma** reescrita atômica que avança a agenda (tick suprimido) ou
que reserva a ocorrência (alerta). O bloco injetado no prompt traz só códigos e
contagens. No diário de segurança (catálogo E1.6), falha de coleta e perda de
cobertura emitem `audit.collection_failed` (motivos `detector_failed`,
`target_unavailable`, `coverage_lost`) e achados novos, agravados ou
reincidentes emitem `audit.findings_changed` (um evento por motivo, com a
contagem), correlacionados ao projeto e ao job.

Limite de ocorrências (`times`) é **recusado** no monitor de auditoria:
esgotá-lo encerraria a agenda e também a coleta, deixando o projeto sem
vigilância em silêncio. Para parar, pause ou remova o job.

Onde a coleta roda:

- **Processo Web (produção).** O tick do serviço Web declara-se processo Web e
  **nunca** abre a autoridade: pede a coleta ao broker de runtime pelo socket
  Unix (`audit.collect`, `kairos_cron/audit_bridge.py`), como as demais
  consultas de projeto da E2. O broker monta o `AuditService` real, porque só
  ele tem a autoridade, a âncora e o `state.db`. Sem broker no socket, com um
  broker antigo sem o método ou sem a âncora configurada nele, cada tick devido
  é a falha visível `audit_unavailable`.
- **Processo único (CLI e host).** O `kairos cron tick` compõe o
  `AuditService` local com `configured_audit_service`, se houver as três
  variáveis: `KAIROS_PROJECT_AUTHORITY_HOME`, o `state.db` do `KAIROS_HOME` e
  `KAIROS_AUDIT_ANCHOR` (absolutos). Sem elas, `audit_unavailable`.

Contrato de `audit.collect`: o pedido leva principal, projeto, revisão, chave
idempotente da ocorrência e o **digest da ativação**. O grant **nunca**
atravessa o socket: o broker procura, entre os grants de leitura vigentes, o
que bate com o digest (troca de grant ⇒ `audit_activation_stale`; nenhum
vigente ⇒ `authority_denied`). No broker, a admissão entra na cerca de mutações
em modo compartilhado (cerca → autoridade com prazo de 5 s), e a coleta longa
roda fora dela, numa tarefa de fundo: a chamada espera no máximo 2 s e devolve
`pending`; o tick seguinte, com a mesma chave, pega o desfecho. Os códigos de
espera (`audit_capacity_unavailable`, `audit_storage_busy`) e de falha chegam
intactos no corpo da resposta, então `pending`, o teto de espera e
`audit_collection_stalled` funcionam como no processo único. Se o broker
reiniciar no meio, a mesma chave volta à admissão existente sem coletar de novo.
Os eventos de segurança continuam emitidos só pelo tick, uma vez.

### Implantação da coleta pelo broker

O `compose.yaml` base não monta a âncora: sem ela o monitor fica em
`audit_unavailable`, visível no estado do job. A âncora entra pelo overlay
opcional `compose.audit-anchor.yaml`, que acrescenta ao `runtime-broker` o bind
**gravável** `/opt/audit-anchor` (a trava é aberta para escrita e o selo é
atualizado a cada mutação de auditoria) e `KAIROS_AUDIT_ANCHOR=/opt/audit-anchor`.
A aplicação Web não recebe âncora nem autoridade.

Pré-requisitos (os mesmos da E2, `docs/superpowers/plans/2026-12-10-painel-e2.md`):

- perfil `agent-runtime` com `KAIROS_RUNTIME_EXTERNAL=1`. No modo interno não
  há broker separado, e o monitor fica em `audit_unavailable`;
- `KAIROS_PROJECT_AUTHORITY_HOME` definido na stack, com a autoridade já
  inicializada, e o catálogo montado no broker e listado em
  `agent_runtime.project_catalogs`;
- o projeto cadastrado na autoridade (UUID) e a revisão exportada (SHA). O
  grant de leitura é emitido no passo 4, dentro do broker.

Passos manuais, uma vez, no host de produção (o deploy pelo CI não os executa).
Os scripts abaixo usam heredoc com `'PY'` entre aspas e leem os caminhos do
ambiente **do contêiner**; o shell do host não expande nada.

1. Criar a âncora fora de `/opt/data` e da autoridade, do UID do broker:
   `install -d -o 10000 -g 10000 -m 0700 /srv/kairos-audit-anchor`.
2. No Komodo, definir `KAIROS_AUDIT_ANCHOR_HOST=/srv/kairos-audit-anchor` e
   incluir `compose.audit-anchor.yaml` na lista de arquivos da stack, **depois**
   de `compose.worker-admin.yaml` quando ele estiver em uso. Aquele overlay
   redefine os volumes do broker com `!override`; na ordem invertida o bind some
   e o broker desliga a ponte na partida com o erro "âncora de auditoria
   configurada, mas ausente ou sem escrita" no log. Fazer o deploy desta versão
   (a Web migra o `state.db`).
3. Provisionar o registro de auditoria com os consumidores parados (E1.5).
   Rodar no diretório da stack, com as mesmas variáveis do Komodo (o `.env` da
   stack): sem elas, o Compose falha em `KAIROS_AUDIT_ANCHOR_HOST` ou a
   autoridade fica vazia. `ARQUIVOS` é a mesma lista de `-f` da stack, incluindo
   o overlay da âncora.
   ```sh
   docker compose $ARQUIVOS --profile agent-runtime stop kairos runtime-broker
   docker compose $ARQUIVOS --profile agent-runtime run --rm --no-deps -T \
     --entrypoint /opt/kairos/.venv/bin/python runtime-broker - <<'PY'
   import os
   from pathlib import Path
   from kairos_security.service import AuditService
   from kairos_tools.authorization import AuditAuthority
   AuditService(
       AuditAuthority(Path(os.environ["KAIROS_PROJECT_AUTHORITY_HOME"])),
       Path(os.environ["KAIROS_HOME"]) / "state.db",
       anchor=Path(os.environ["KAIROS_AUDIT_ANCHOR"]),
   ).provision()
   PY
   docker compose $ARQUIVOS --profile agent-runtime up -d
   ```
   Preserve a âncora na custódia administrativa; nunca a apague à mão.
4. Emitir o grant, criar e ativar o monitor **dentro** do broker, num único
   processo: o grant não é impresso nem sai do contêiner. Troque `PROJETO`,
   `REVISAO`, `DESTINO` e a validade. O destino de entrega é obrigatório
   (`plataforma:destino` de um adapter registrado no gateway, por exemplo o
   canal Telegram da operadora): sem ele o alerta ficaria só no histórico e não
   chegaria a ninguém, e a criação é recusada. **Se o projeto foi cadastrado
   antes do deploy do passo 2** (ou de qualquer deploy ou reboot posterior), o
   cadastro já pertence a outra montagem: use a receita de recadastro da seção
   seguinte em vez deste passo.
   ```sh
   docker exec -i kairos-runtime-broker /opt/kairos/.venv/bin/python - <<'PY'
   import os, time
   from pathlib import Path
   from kairos_cron.jobs import JobStore
   from kairos_cron.security_monitor import (
       activate_security_audit_job, create_security_audit_job)
   from kairos_tools.authorization import WEB_PROJECT_OPERATOR, AuditAuthority
   PROJETO, REVISAO = "UUID-DO-PROJETO", "SHA-DA-REVISAO"
   DESTINO = "telegram:ID-DO-CHAT-DA-OPERADORA"
   authority = AuditAuthority(Path(os.environ["KAIROS_PROJECT_AUTHORITY_HOME"]))
   grant = authority.grant(
       WEB_PROJECT_OPERATOR, PROJETO, REVISAO, expires=int(time.time()) + 30 * 86400)
   store = JobStore(Path(os.environ["KAIROS_HOME"]))
   job = create_security_audit_job(
       store, authority, principal=WEB_PROJECT_OPERATOR, project=PROJETO,
       revision=REVISAO, grant=grant, name="Auditoria diária", proposal="diaria-leve",
       delivery={"target": DESTINO})
   activate_security_audit_job(store, authority, job["id"], grant=grant)
   print(job["id"])
   PY
   ```
   O job fica no `cron/jobs.json` do volume compartilhado, e o tick da Web o
   executa pelo broker. A proposta `diaria-leve` roda às 06:00 **UTC**. Pela CLI
   no broker, o equivalente é `kairos cron audit-create ... --deliver DESTINO
   --grant-stdin`.

### O monitor não sobrevive a deploys (limite do desenho atual)

**No desenho atual, o monitor para a cada deploy da `main` e a cada reinício do
host.** O cadastro do projeto na autoridade fica preso à identidade de montagem
do catálogo (boot, namespace de montagem, dispositivo, inode e id da montagem),
e a captura exige a mesma identidade. O Komodo recria o contêiner do broker a
cada deploy, e o namespace de montagem muda; um reboot muda o boot. Depois
disso:

- o tick alerta uma vez `audit_project_registration_stale` (no diário,
  `audit.collection_failed` com motivo `target_unavailable`) e não coleta;
- **um grant novo não resolve**, nem recadastrar a mesma revisão (a autoridade
  recusa a identidade divergente). Reativar o mesmo job é aceito, mas o tick
  seguinte falha de novo; a ativação abre um episódio novo, e o alerta reaparece
  em vez de silenciar;
- o job antigo não serve: o monitor é fixo no UUID do projeto, e o recadastro
  gera outro UUID.

Mudar isso, por exemplo atestando o catálogo por outra identidade estável entre
recriações, é decisão de desenho da autoridade de projetos (E1.4a/E2), fora do
escopo do monitor. Até lá, depois de **cada deploy ou reboot**, recadastre e crie
um monitor novo, dentro do broker, num único processo:

```sh
docker exec -i kairos-runtime-broker /opt/kairos/.venv/bin/python - <<'PY'
import os, time
from pathlib import Path
from kairos_cron.jobs import JobStore
from kairos_cron.security_monitor import (
    activate_security_audit_job, create_security_audit_job)
from kairos_tools.authorization import WEB_PROJECT_OPERATOR, AuditAuthority
PROJETO_ANTIGO, JOB_ANTIGO = "UUID-DO-PROJETO-ANTIGO", "ID-DO-JOB-ANTIGO"
CATALOGO, REVISAO = Path("/projects/versions"), "SHA-DA-REVISAO"
DESTINO = "telegram:ID-DO-CHAT-DA-OPERADORA"
authority = AuditAuthority(Path(os.environ["KAIROS_PROJECT_AUTHORITY_HOME"]))
store = JobStore(Path(os.environ["KAIROS_HOME"]))
store.remove(JOB_ANTIGO)           # evento audit.monitor_changed (removed)
authority.retire(PROJETO_ANTIGO)   # apaga cadastro, exportações e TODOS os grants dele
projeto = authority.register(CATALOGO, REVISAO)  # UUID novo, identidade atual
grant = authority.grant(
    WEB_PROJECT_OPERATOR, projeto, REVISAO, expires=int(time.time()) + 30 * 86400)
job = create_security_audit_job(
    store, authority, principal=WEB_PROJECT_OPERATOR, project=projeto,
    revision=REVISAO, grant=grant, name="Auditoria diária", proposal="diaria-leve",
    delivery={"target": DESTINO})
activate_security_audit_job(store, authority, job["id"], grant=grant)
print(projeto, job["id"])
PY
```

Cuidados da receita:

- `retire` apaga **todas** as concessões do projeto, inclusive as da E2
  (`view_assistant_project`, `bind_runtime_project`): reemita-as para o UUID novo
  como na E2, ou o Assistente perde o projeto.
- Cada revisão do projeto em uso precisa de um `register` próprio depois do
  `retire`; a receita recadastra só `REVISAO`.
- `CATALOGO` é o caminho **dentro** do broker em que o catálogo foi cadastrado
  (o bind `/projects/versions` do `compose.yaml`).
- A receita está coberta por
  `test_receita_documentada_religa_o_monitor_depois_de_recriar_o_broker`
  (`tests/test_cron_audit_broker_round3.py`).

Outras armadilhas:

- **Validade do grant.** Ao fim da validade, o monitor alerta
  `authority_denied` (ou `audit_activation_stale`, se houver outro grant
  vigente). Sem reboot nem deploy no meio, basta um grant novo e uma nova
  ativação do mesmo job (o mesmo script do passo 4, trocando a criação por
  `activate_security_audit_job(store, authority, JOB, grant=grant)`).
- **Desligamento com coleta em curso.** No `stop` normal, o broker espera a
  coleta terminar no próprio prazo (60 s mais a carência, dentro dos 90 s de
  `stop_grace_period`), e o desfecho é registrado. Se o processo morrer
  (`SIGKILL`), a coleta fica `running` com a vaga pesada tomada; a primeira
  admissão seguinte, de qualquer chave, comprova a parada do coletor, marca a
  execução `interrupted` e libera a vaga na mesma transação. Na mesma
  ocorrência, o tick alerta `audit_interrupted`, e a seguinte coleta.

`GET /api/cron/jobs/{id}/audit`
expõe o estado; `monitor-run`/`POST .../monitor/run` são recusados para esse
tipo (a coleta só roda no tick devido). A tela de agendamentos mostra o último
desfecho, a falha e o atraso, sem botão de teste avulso.

## Bloco de notas persistente por job

Cada job tem um **notepad**: um KV durável que sobrevive entre execuções
agendadas, usado para cursors, watermarks e listas de vigilância. A escrita é
feita pela CLI; o conteúdo é **injetado no final do prompt** antes de cada
execução do job, como um bloco no formato:

```text
## Job notepad (persistent across runs)
This durable scratchpad survives between scheduled runs of this job. Update it via the CLI, e.g.:
`kairos cron notepad ID set <key> <value>` (also: get/delete/list;
`kairos cron notepad ID delete <key>` removes an entry).

- cursor: 42
```

```bash
kairos cron notepad ID list              # lista as anotações do job
kairos cron notepad ID get cursor        # valor de uma chave (ou "null")
kairos cron notepad ID set cursor 42     # cria/atualiza uma chave
kairos cron notepad ID delete cursor     # remove uma chave
```

O notepad é chaveado por id do job, mas **não exige que o job exista** no momento
da escrita: o bloco acompanha o id e pode ser usado como memória de apoio mesmo
em fluxos avulsos. Notepad vazio injeta **string vazia** — jobs que nunca usam a
funcionalidade mantêm o prompt byte-idêntico. Excluir o job limpa seu notepad de
forma best-effort (a exclusão nunca é bloqueada por isso).

Limites documentados, com rejeição sem escrita parcial:

- `MAX_KEY_CHARS`: 128 caracteres por chave.
- `MAX_VALUE_BYTES`: 16 KiB por valor, medido em bytes UTF-8.
- `MAX_JOB_TOTAL_BYTES`: 64 KiB somando chave+valor de todas as chaves do job.

Os dados ficam na tabela `cron_notepad` de `state.db` (migração v4). A API Web
expõe `GET /api/cron/jobs/{id}/notepad`, `GET/PUT/DELETE
/api/cron/jobs/{id}/notepad/{key}` e `DELETE /api/cron/jobs/{id}/notepad`
(limpar tudo); o painel mostra o bloco de notas de cada job e permite salvar e
remover anotações.

## Guard do ciclo de vida do gateway

Na **criação** (nunca na execução) o guard rejeita jobs cuja **instrução** ou
**script de monitor** contém comando no formato que reiniciaria o próprio
processo que os executa — `kairos (gateway) restart|stop`, `hermes gateway
restart|stop`, `launchctl`/`systemctl` contra uma unit do gateway, `p?kill`/
`killall` contra o processo, `docker restart|stop` contra um container kairos.
É imposto em `JobStore.create` e `JobStore.set_monitor`, o que cobre toda
superfície de escrita: CLI `kairos cron create`/`monitor-set` e API Web
`POST /api/cron/jobs`/`PUT /api/cron/jobs/{id}/monitor`.

O padrão é **command-shaped**: ancora num identificador de comando concreto,
então **não dispara em prosa**. Um prompt que só cita comportamento de gateway
em inglês (ex.: "Kong API gateway restart behavior") ou comandos de
diagnóstico em data sink (`grep 'systemctl restart kairos' /var/log/syslog`,
`sqlite3 … LIKE '%pkill -f kairos%'`) é aceito; `grep … | sh` continua barrado.
Também colapsa continuações de linha POSIX (`\` + nova linha) antes de
comparar.

É **política de entrada**: a releitura do arquivo de jobs não re-roda o guard
(um job salvo antes de um endurecimento do padrão não pode tornar o documento
inteiro ilegível no boot). A recusa é um `ValueError` (`LifecycleGuardError`):
a CLI imprime em vermelho e sai 1; a API responde `422` com a justificativa.

## Entrega da saída pelo ledger do gateway

Um job pode pedir **entrega** da saída do turno completo com `delivery:
{"target": "plataforma:destino"}` (CLI `--deliver plataforma:destino`; a API
aceita o campo `delivery` no `POST /api/cron/jobs`). O alvo segue a mesma
semântica do gateway: o **prefixo antes do primeiro `:` escolhe o adapter**, o
resto é o endereço no destino.

Os destinos oferecidos nunca vêm de uma lista de plataformas hardcoded: derivam
dos **adapters registrados** no processo (`app.state.delivery_adapters` da
composição Web). `GET /api/cron/delivery-targets` sempre devolve o `local`
implícito (só grava) e, além dele, um alvo por adapter registrado — sem nenhum
adapter registrado, só `local` aparece. Na criação web, quando há adapters
registrados, o prefixo do target precisa estar nesse conjunto (senão `422` com
a plataforma citada). Sem adapters declarados, apenas a forma
`plataforma:destino` é exigida na criação; a adequação dinâmica do adapter
continua sendo decisão do dispatcher (`kairos_gateway.service`), que suspende
obrigações cujo adapter ainda não existe.

Quando o turno termina com sucesso e o job tem `delivery`, o scheduler grava a
saída (texto do turno, truncado a 64 KiB) como **obrigação durável** em
`delivery_obligations` (`state.db`), estado `pending`, id `cron-<execution>`.
O gateway drena essa obrigação pelo mesmo ledger que qualquer outra entrega —
não há um segundo sistema de delivery. A persistência é best effort: falha ao
gravar a obrigação não vira falha do turno (fica no log); turnos que falharam
nunca geram obrigação. A UI Web agora expõe um campo **Entrega da saída
(opcional)** no formulário de criação manual, com datalist derivado de
`GET /api/cron/delivery-targets` e suporte livre ao formato
`plataforma:destino`.

## Blueprints de automação

Um **blueprint** é uma automação agendada tipada: um schema de slots
parametriza uma recorrência e um prompt, e o preenchimento gera os kwargs de
`JobStore.create` — o mesmo executor, guard de ciclo de vida e validação de
delivery das demais superfícies, sem segundo motor de jobs. Uma definição única
renderiza as quatro superfícies:

- **Web** — `GET /api/cron/blueprints` (catálogo), `GET /api/cron/blueprints/{key}`
  (entry completo), `POST /api/cron/blueprints/{key}/jobs` (cria o job a partir
  de `{"values": {slot: valor}}`; `422` na validação com a justificativa do fill).
- **CLI** — `kairos cron blueprint list [--category X]`, `show KEY`, `create KEY
  slot=valor ...` (defaults quando o slot é omitido).
- **Agente** — `seedPrompt` injeta o prompt-semente já preenchido.
- **Catálogo/docs** — cada entry reúne as quatro superfícies com `command`
  (slash command), `seedPrompt`, `appUrl` (`hermes://blueprint/{key}`) e
  `scheduleHuman` (a descrição amigável da agenda).

A UI Web renderiza um catálogo de cards (**Automações prontas**) com
`title`, `category`, `description`, `scheduleHuman` e o `command`
com copiar. Um botão **Usar** abre um formulário dinâmico gerado a partir
do schema `fields` do blueprint (tipos `time`, `enum`, `weekdays`, `text`).
O preenchimento e o envio acionam `POST /api/cron/blueprints/{key}/jobs`
com `{values: {slot: valor}}`; em caso de erro, a UI exibe a mensagem do
servidor. A seção é alimentada de forma não bloqueante — o carregamento
do catálogo não atrasa a primeira pintura da tela de agendamentos.

```bash
kairos cron blueprint list --json
kairos cron blueprint show weekly-review --json
kairos cron blueprint create custom-reminder time=09:00 'what=testar o deploy'
kairos cron blueprint create '/blueprint important-mail interval_min=60'  # roundtrip
```

O slash command é uma serialização determinística: `parse_blueprint_slash`
decodifica `/blueprint <key> slot=valor ...` de volta em `(key, values)`, então
CLI, chat e deep-link consomem a mesma forma. O `create` aceita o comando
inteiro colado.

O catálogo não hardcoda plataformas: o slot `deliver` é texto livre
(`strict=False`, default `local`); a validação real continua no `JobStore`
(forma `plataforma:destino` e, na API, adequação aos adapters registrados).
O `origin` do legado é tratado como `local` — não há canal de origem em kairos.
Prompts do catálogo são autocontidos, escritos em português e sem referências a
skills; jobs kairos não carregam `skills` (a lista fica como metadados).

Slots desconhecidos, obrigatórios ausentes e enum strict fora das opções
levantam `BlueprintFillError` com a mensagem citando o slot — a API responde
`422` e a CLI imprime o erro e sai 1.

Blueprints e schedulers externos não estão ligados a este executor. Campos sem
implementação são recusados pela API.

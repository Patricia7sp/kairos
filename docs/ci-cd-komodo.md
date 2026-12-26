# CI/CD: deploy automático no Komodo

Guia do pipeline que leva a `main` verde até a stack rodando — o job `deploy`
do CI dispara o `DeployStack` via API REST do Komodo e um smoke pós-deploy
confirma a saúde da stack no host. É um procedimento operacional: sua existência
não registra que a implantação tenha sido executada.

## Arquitetura

```
push/merge em main ──> CI (8 jobs) ──verde──> job deploy
                                              │
        POST /execute/DeployStack (X-Api-Key) ▼
        POST /read/GetUpdate (poll até Complete+success)
                                              │
                                    Komodo Core (remoção)
                                              │
                                    periphery (host): git clone + docker compose build/up
                                              ▼
                        smoke pós-deploy: GET /api/health no host
```

Peças:

- **Job `deploy`** (`.github/workflows/ci.yml`): roda só na `main`
  (`push`/`workflow_dispatch`), atrás dos 8 jobs de verificação. Executa
  `scripts/komodo-deploy.sh`.
- **`scripts/komodo-deploy.sh`**: chama `POST /execute/DeployStack`
  `{"stack": "kairos"}` com `X-Api-Key` (+`X-Api-Secret` se existir) e faz
  **poll** de `POST /read/GetUpdate` até o Update terminar. Fecha com erro
  (fail-closed) se não houver segredo, se o Komodo recusar (401/403/...) ou se
  o Update terminar em falha ou timeout — nunca "reporta sucesso" sem o deploy
  ter terminado.
- **`scripts/smoke-deploy.sh`**: consulta `GET /api/health` (default
  `http://127.0.0.1:9119/api/health`) no host da stack e fecha com erro se o
  status divergir de `ok`, se o corpo não for JSON esperado ou se não houver
  resposta. Roda **no host** (action/procedure do Komodo), não no runner do
  GitHub.

Segredos passam por ambiente (`KOMODO_API_KEY`, `KOMODO_API_SECRET`), nunca por
argumento — o valor não aparece em `ps` e o script não o imprime.

## Setup único

### 1. Chave de API no Komodo

Uma API key do Komodo é **um par** `Key` + `Secret` (formato `K_…_K` /
`S_…_S`), criado em *Settings → API Keys → New API Key*. O `Secret` é mostrado
**uma única vez** — copie os dois. A autenticação REST usa os headers
`X-Api-Key` e `X-Api-Secret` **juntos**; sem o secret a chamada é recusada
("missing X-API-SECRET").

A chave não é "por stack" nem "por template": ela autentica **como o usuário
para o qual foi criada** (herdando as permissões dele), e `DeployStack` exige
`Execute` na Stack alvo. Aqui o deploy usa menor privilégio: um *service user*
`kairos-ci` com permissão `Execute` na stack `kairos` (Execute inclui o `Read`
do poll do `GetUpdate` sobre a mesma stack), e o par Key+Secret
`kairos-ci-deploy` foi gerado **para esse service user**
(`CreateApiKeyForServiceUser`), não para o admin. A chave do admin usada na
primeira entrega foi **removida** depois que a troca foi validada por um deploy
de pipeline.

> Não confunda com a **chave de onboarding** que o Komodo mostra ao conectar um
> servidor (o `public key` do Core, `X-API-SIGNATURE`+`X-API-TIMESTAMP`). Esse é
> um handshake de assinatura para parear o Periphery — **não** é uma chave REST e
> não serve para o pipeline.

A stack `kairos` **já é um recurso cadastrado** neste Komodo (server
`hermesserver`, repo `Patricia7sp/kairos@main`). Não é preciso criar nada — só a
chave.

Validação **só-leitura** (host, auth e acesso à stack, sem publicar nada):

```sh
HOST=http://SEU-CORE
# 1) autentica e devolve os dados do Core
curl -fsS -X POST "$HOST/read/GetCoreInfo" \
  -H 'Content-Type: application/json' \
  -H "X-Api-Key: $KOMODO_API_KEY" \
  -H "X-Api-Secret: $KOMODO_API_SECRET" \
  -d '{}'
# 2) resolve a stack kairos (precisa Read; admin tem)
curl -fsS -X POST "$HOST/read/ListStacks" \
  -H 'Content-Type: application/json' \
  -H "X-Api-Key: $KOMODO_API_KEY" \
  -H "X-Api-Secret: $KOMODO_API_SECRET" \
  -d '{"query":{},"options":{"pagination":{"page":0,"per_page":50}}}'
```

Um 401/403 aponta para par key+secret errado ou usuário sem acesso — corrija
antes de seguir. O passo único que só valida num deploy real é o *trigger*
`DeployStack` (não há dry-run); ele é exatamente o que `komodo-deploy.sh`
dispara.

### 2. Acesso do runner ao Core (obrigatório)

Os runners `ubuntu-latest` do GitHub **não alcançam** rede privada (a stack e o
Core publicam só em `100.87.25.101`, Tailscale). O `KOMODO_HOST` precisa ser uma
URL que o runner atinja:

- **Opção A:** expor o Core por um ingress/reverse proxy público com TLS (ex.:
  Tailscale Funnel + domínio), servindo as rotas `/execute` e `/read` — mantém o
  job no runner do GitHub.
- **Opção B (em uso neste projeto):** rodar um self-hosted runner dentro do
  tailnet e apontar `KOMODO_HOST` para `http://100.87.25.101:9120`.

Por isso o job `deploy` do CI usa `runs-on: self-hosted`. **Registre o runner**
para esta repo (`settings → Actions → Runners → New self-hosted runner`) antes
de esperar o deploy — sem runner registrado o job fica pendurado em `Queued`.
Sem isso o job falha com erro de configuração barulhento — deploy sem gatilho
real não é fingido como sucesso.

### 3. Segredos e variável no GitHub

No *Settings → Secrets and variables → Actions* do repositório:

| nome | tipo | valor |
|---|---|---|
| `KOMODO_HOST` | secret | URL do Core alcançável pelo runner (sem barra final) |
| `KOMODO_API_KEY` | secret | a chave de API |
| `KOMODO_API_SECRET` | secret | o segredo de API em chaves key+secret (opcional) |
| `KOMODO_STACK` | variable | nome da stack; se ausente, o job usa `kairos` |

### 4. Smoke pós-deploy no Komodo

O job do GitHub valida **que o deploy terminou com sucesso**, mas não que a
stack responde — o smoke faz isso.

> Use `https://kairos.taild36cf5.ts.net/api/health` nos dois smokes. A porta
> `127.0.0.1:9119` serve para diagnóstico local do backend no host; consultá-la
> não verifica o DNS, o certificado nem o encaminhamento do Service.

Implementação em uso (criada e validada no Core):

- **Action `kairos-smoke`** (script TypeScript/deno que roda no **Core** =
  host `hermesserver`): faz `fetch` em `https://kairos.taild36cf5.ts.net/api/health`,
  exige `HTTP 200` e `{"status":"ok"}`, e lança erro caso contrário.
- **Procedure `kairos-smoke-deploy`**: um estágio com `RunAction kairos-smoke`.
  Em sucesso deriva `Complete`/`success=true`; em falha, `Failed` com o log do
  fetch — exatamente o tipo de sinal que o Update do job `deploy` carrega.
- **Smoke pós-deploy automático na stack (em uso):** a stack `kairos` tem
  `post_deploy` (`SystemCommand`, `shell_mode: true`) que executa no **host**
  (periphery) imediatamente após o `Compose Up` — um laço **shell-only**
  (curl + `case`, até 60s) contra o mesmo endereço HTTPS. Uma resposta com
  `status=ok` permite ao Update terminar `Complete`/`success=true`;
  se não responder, o Update termina `success=false` com o motivo no estágio
  `Post Deploy`. O job `deploy` do CI depende apenas do poll do Update — o smoke
  passa a ser condição do próprio deploy. A procedure acima continua disponível
  para disparo manual.

> Armadilha já corrigida: o `post_deploy` roda no **container do periphery**, que
> **não tem `python3`** nem `jq` garantido. Fique em shell puro (curl + `case`/`grep`).

Para disparar na mão (ou após deploy) — CLI/API:

```sh
curl -fsS -X POST $HOST/execute/RunProcedure \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $JWT" \
  -d '{"procedure":"kairos-smoke-deploy"}'
```

Para verificar o mesmo caminho a partir do host, passe a URL do Service ao script:

```sh
KAIROS_HEALTH_URL=https://kairos.taild36cf5.ts.net/api/health bash scripts/smoke-deploy.sh
```

## Migração da Web para HTTPS privado

**Corte concluído em 22/11/2026 (UTC).** A stack usa `compose.yaml` e `compose.https.yaml`.
A [matriz de plataforma](superpowers/reports/2026-11-02-fase2-plataforma.md#corte-do-http-remoto-em-produção--22112026-utc) registra o resultado. O roteiro abaixo descreve a migração e sua reversão.
O destino escolhido é um [Tailscale
Service](https://tailscale.com/kb/1552/tailscale-services) próprio (`svc:kairos`),
com HTTPS em 443 no **nome do Service**. O HTTPS em 443 do **nome do nó** já
atende `127.0.0.1:8090`. Usar outra porta ou caminho nesse mesmo nome não
separa o cookie de sessão entre os dois serviços.

1. **Cadastrar somente o proxy.** O servidor é administrado por Tailscale SSH:
   sua identidade permanece a mesma. O projeto Compose `kairos-https` contém
   um único nó Tailscale em modo userspace, com socket e volume de identidade
   próprios. Ele não publica portas no host. O Service `svc:kairos` (`tcp:443`)
   e a tag `tag:kairos-host` já foram definidos no painel. **A tag é só para o
   proxy**, não para `hermesserver`. Conferir os grants efetivos: a regra atual
   `* → *` permite tráfego no tailnet, não restringe o acesso ao Mac.

   Na raiz do checkout no Linux, iniciar o projeto separado (não acrescentar
   este arquivo à lista de arquivos da stack principal):

   ```sh
   docker compose -p kairos-https -f compose.https-proxy.yaml up -d proxy
   ```

   Na primeira instalação, `NeedsLogin` é esperado. Pelo terminal privado do
   operador no servidor, executar **dentro do contêiner** e abrir no Mac o link
   de autenticação exibido. Não copiar esse link para a conversa. Não é preciso
   criar uma auth key. O volume `kairos-https_identidade` preserva o cadastro
   em reinícios/recriações; não refazer o login em cada deploy.

   ```sh
   docker exec -it kairos-https-proxy tailscale up --hostname=kairos-https-proxy --advertise-tags=tag:kairos-host --accept-dns=false --ssh=false
   ```

   Conferir em *Machines* que **kairos-https-proxy** está online com a tag e
   `hermesserver` segue sem ela. Antes de mudar a stack, registrar os arquivos,
   profiles e smokes atuais e o estado de Serve/Funnel do host.
2. **Abrir a transição.** Com a revisão que implementa `Secure` disponível
   na stack, selecionar nela estes três arquivos, nesta ordem, preservando o
   projeto, os profiles e o ambiente do Komodo. O projeto do proxy já deve ter
   criado a bridge interna `kairos-https-backend`. Só a aplicação se junta a
   ela, com o alias `kairos-web.invalid`; o broker continua na rede anterior.
   Conferir a composição antes de aplicar (Compose 2.24.4+ para `!override`):

   ```sh
   docker compose -f compose.yaml -f compose.https.yaml -f compose.https-transicao.yaml config --quiet
   ```

   Após o deploy, `docker port kairos 9119/tcp` deve listar somente
   `127.0.0.1:9119` e `100.87.25.101:9119`. O smoke antigo continua válido;
   conferir também `/api/health` em loopback **no host**. A autoridade HTTP
   legada exata é a única exceção a `Secure`. Para os demais hosts, login e
   logout usam `Secure` mesmo que o proxy encaminhe HTTP ao backend.
3. **Publicar no nome dedicado.** Antes de anunciar, confirmar que o proxy
   alcança o `/api/health` do Kairos pelo alias do Docker (HTTP 200, campos
   `app=kairos` e `status=ok`). `127.0.0.1` dentro do proxy é o próprio proxy.
   Conferir no painel que o Service está reservado para a stack, sem outro
   anunciante, e executar no **daemon do contêiner**:

   ```sh
   docker exec kairos-https-proxy wget -qO- http://kairos-web.invalid:9119/api/health
   docker exec kairos-https-proxy tailscale serve --service=svc:kairos --https=443 http://kairos-web.invalid:9119
   docker exec kairos-https-proxy tailscale serve status --json
   docker exec kairos-https-proxy tailscale funnel status --json
   ```

   Em *Services → kairos*, aprovar **kairos-https-proxy** se estiver pendente.
   Conferir o destino do Service, a rota anterior
   do nó para 8090 e a ausência de Funnel. Usar o **FQDN do Service** para
   validar o certificado, sem ignorar erros de TLS. Enquanto ambos os binds
   existem, apontar e executar o `post_deploy` **no periphery** e a action
   `kairos-smoke` **no Core** contra `https://<FQDN-do-Service>/api/health`.
   Ambos devem obter HTTP 200 e `status=ok` de seus próprios ambientes.
4. **Aceitar no Mac antes do corte.** Em janela privada, entrar pelo HTTPS,
   confirmar `/api/auth/me` autenticado e cookie `kairos_session` host-only,
   `Secure`, `HttpOnly` e `SameSite=Lax`. Verificar tráfego WSS, reconexão com
   ticket novo e recusa de reuso do primeiro ticket ainda dentro do TTL. Em
   janela combinada, confirmar que o logout remove o cookie e invalida um
   ticket ainda pendente: a revogação de tickets é global. Registrar resultados
   sem valores de cookies, tokens, tickets ou URLs que os contenham.
5. **Retirar o HTTP remoto.** Remover `compose.https-transicao.yaml` da stack
   no Komodo e reaplicar apenas `compose.yaml` e `compose.https.yaml`. Conferir
   com `docker port kairos 9119/tcp` que o único bind é `127.0.0.1:9119`.
   Com `KAIROS_WEB_HTTP_COOKIE_HOST=none`, o cookie de sessão é sempre `Secure`.
   Usar o HTTPS do Service para login e logout; login via HTTP não é suportado
   nem em loopback. O smoke local em `http://127.0.0.1:9119/api/health` continua
   disponível sem login. No Mac, conferir que uma nova conexão a
   `http://100.87.25.101:9119/api/health` não se estabelece (sem enviar
   credenciais), e repetir o login/reconexão no HTTPS. Confirmar os dois
   smokes, o serviço anterior em 443 e Funnel desativado. Registrar SHA, nome
   validado e resultados na [matriz E0](superpowers/reports/2026-11-02-fase2-plataforma.md).

**Reversão:** se o corte falhar e for necessário reabrir o acesso legado,
reaplicar a composição de transição. Verificar o acesso antigo e restaurar
os alvos anteriores dos dois smokes enquanto os dois binds existem. Para
desfazer a publicação, conferir que o Service ainda aponta para o destino
desta migração, executar `docker exec kairos-https-proxy tailscale serve drain svc:kairos`,
aguardar as conexões existentes e usar `docker exec kairos-https-proxy tailscale serve clear svc:kairos`.
Voltar à lista original de arquivos no Komodo, reaplicar e verificar binds,
smokes, Serve e Funnel contra o estado anterior. Só depois de desconectar a
aplicação da bridge, parar o projeto dedicado com `docker compose -p kairos-https -f compose.https-proxy.yaml down`
(sem `-v`, para preservar a identidade). O daemon Tailscale do host não participa da reversão.

## Como o deploy funciona

1. `push` em `main` (ou `workflow_dispatch` na `main`) com os 8 jobs verdes
   dispara o job `deploy`.
2. `scripts/komodo-deploy.sh` envia `DeployStack` e imprime o `update` id.
3. O script pole `GetUpdate` (intervalo `KOMODO_POLL_INTERVAL`, default 10s) até
   `Complete`. Em `Complete`+`success=true` saí 0; em falha, imprime os logs do
   Update (a causa está lá — o Update não tem campo `error`) e saí 1.
4. Smoke: a stack roda o `post_deploy` automaticamente — um laço shell-only no
   **host** (periphery) consulta `https://kairos.taild36cf5.ts.net/api/health` até 60s;
   só com `{"status":"ok"}` o Update termina `Complete`/`success=true` (falhou =
   `success=false` com o motivo no estágio `Post Deploy`). A procedure
   `kairos-smoke-deploy` (`RunAction kairos-smoke`, deno no Core) continua
   disponível para disparo manual.

## Reprodução local e testes

O script é o mesmo que o CI chama; dispará-lo à mão com o ambiente do GitHub
reproduz o passo:

```sh
KOMODO_HOST=http://100.87.25.101:9120 \
KOMODO_API_KEY=SUA_CHAVE \
KOMODO_API_SECRET=SUA_CHAVE_SECRET \
KOMODO_STACK=kairos \
bash scripts/komodo-deploy.sh
```

## Atestação do proxy do Chat protegido (E1.4b)

O dashboard aceita evidência de HTTPS/WSS encaminhada somente do endereço
IPv4 privado exato em `KAIROS_WEB_PROTECTED_PROXY_IP`, nas faixas da RFC 1918. O complemento
`compose.https.yaml` deixa a variável vazia por padrão. A definição fornece
evidência de transporte ao ingresso, enquanto a composição do executor e o
cadastro protegido continuam sujeitos aos gates do spec. [Especificação da E1.4b](superpowers/specs/2026-11-28-e14b-aprovacoes-do-chat.md#upgrade-wss-e-migração-da-spa) · [RFC 1918](https://datatracker.ietf.org/doc/html/rfc1918#section-3)

Para ensaiar, use uma bridge interna exclusiva do proxy e do backend. Ao
provisionar essa bridge pelo Compose do proxy, combine
`compose.https-proxy.yaml` com `compose.https-proxy-protected.yaml`. Configure
`KAIROS_WEB_PROTECTED_PROXY_SUBNET` com a sub-rede reservada e configure
`KAIROS_WEB_PROTECTED_PROXY_IP` com o mesmo IPv4 privativo no proxy e no
backend. Confira o endereço observado no proxy após recriar o contêiner e
antes de habilitar o ingresso. Para adaptar uma bridge existente, drene seus
clientes e planeje a recriação do backend com a sub-rede antes de aplicar
o complemento.

O proxy deve substituir o header recebido do cliente por um único
`X-Forwarded-Proto: https` depois de terminar TLS no Service privado. O
dashboard confere o peer da conexão antes de aplicar o middleware legado.
`FORWARDED_ALLOW_IPS` continua governando os headers do dashboard legado.
No ingresso protegido, uma lista, CIDR, wildcard ou endereço de loopback
falha na inicialização quando fornecido como valor do proxy dedicado.

No Service descartável, confirme o upgrade WSS, a sessão com cookie, a Origin
esperada, a decisão e o recibo na SPA. Repita com header ausente ou duplicado e
com a mesma solicitação vinda de um peer distinto. Submeta as recusas sempre
com dados de teste. Para retirar a delegação antes de mudar a rede, esvazie
a variável no ambiente da stack e reaplique a configuração do dashboard.

### Inventário de bloqueio de workspaces protegidos

Em uma composição isolada para a E1.4b, a administração entrega o mesmo
inventário ao executor e aos processos que usam o workspace legado. Configure
`KAIROS_PROTECTED_WORKSPACE_INVENTORY` com o caminho absoluto do JSON, em um
mount somente leitura. O arquivo regular deve ter um único link e ser
gravável apenas pela administração na origem. A ausência ou invalidade do
arquivo, com a variável definida, recusa as operações que dependem do
inventário.

```json
{"version":1,"directories":[{"path":"/catalog","device":42,"inode":1001}]}
```

Registre o caminho absoluto canônico e os valores de dispositivo e inode
observados pelo executor para cada raiz e cada diretório intermediário até
o pai autorizado a receber o arquivo. Confira as identidades nas montagens
do destino. O guard legado recusa esses caminhos e identidades durante a
abertura por descritor. O executor exige a correspondência entre caminho e
identidade ao cadastrar, preparar e executar. Sessão, destino e grant continuam
sujeitos ao repositório protegido.

Antes de mudar raízes, mounts ou o inventário, drene os produtores e encerre
os processos que usam a revisão anterior. Revogue os vínculos afetados e
recrie a composição com o inventário atualizado antes de cadastrar os
destinos. Confira que o executor tem o único mount gravável e que os
processos legados não alcançam a raiz por outro mount, descritor ou pelo
daemon Docker. O ensaio de habilitação precisa provar essa barreira sob as
identidades de todos os escritores do destino. [Critérios de aceite da E1.4b](superpowers/specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)

### Composição dedicada da E1.4b

As provas a fazer no destino, antes de conceder escrita, estão no
[roteiro de aceite](aceite-chat-protegido.md).

`compose.protected-chat.yaml` descreve uma instância separada para um destino
de catálogo. Use o arquivo sozinho, em host ou VM cujo Docker, filesystem e
credenciais administrativas estejam fora do alcance do runtime legado. O
administrador de workers do runtime mediado tem acesso ao daemon legado.
Uma segunda stack nesse daemon serve para ensaios de processo com dados
sintéticos. O isolamento para habilitação depende do destino separado.

Provisione `KAIROS_E14B_DIRECTORY` fora de mounts legados, em filesystem
local. Restrinja a pasta-base à administração. Os binds exigem os diretórios
abaixo já existentes, sem links simbólicos.

| Diretório | Dono, grupo e modo | Conteúdo |
| --- | --- | --- |
| `catalog` | `12001:12003`, `0700` | Diretório exclusivo de escrita do executor. |
| `channel` | `12001:12003`, `2750` | Socket privado e lock de exclusão administrados pelo executor. |
| `state` | `12001:12003`, `2770` | SQLite em WAL, compartilhado com o coordenador. |
| `inventory` | Administração, `0755` | `workspaces.json` modo `0444`, com dispositivo e inode de `/catalog`. |
| `key` | `12001:12003`, `0700` | Arquivo `key` de 32 bytes aleatórios, modo `0400`. Preserve-o na recuperação do mesmo deployment. |
| `home` | `12002:12003`, `0700` | `web-token` aleatório, modo `0600`, e configuração privada do provider. |
| `web-secrets` | `12002:12003`, `0700` | `vault-passphrase` modo `0600` para o cofre do coordenador. |

Selecione a imagem local da revisão aprovada com `KAIROS_E14B_IMAGE`. Use
`KAIROS_E14B_SESSION` para a sessão `protected_` seguida de 32 dígitos
hexadecimais minúsculos e `KAIROS_E14B_FILENAME` para o nome simples no
catálogo. Configure `KAIROS_E14B_PROVIDER` e `KAIROS_E14B_MODEL` com um
modelo habilitado para ferramentas e credenciais próprias da instância.
O acesso de saída do coordenador atende ao provider. O executor roda sem rede.
No reinício, o executor obtém o lock e verifica que não há listener antigo
antes de substituir um socket residual e revogar a concessão anterior.

Provisione a bridge externa do backend com uma sub-rede IPv4 privada.
Reserve dois endereços distintos nela e passe o do proxy em
`KAIROS_WEB_PROTECTED_PROXY_IP` e o do coordenador em `KAIROS_E14B_BIND_IP`.
Forneça `KAIROS_E14B_NETWORK` e `KAIROS_E14B_ORIGIN`. O coordenador e seu
healthcheck usam apenas o endereço reservado na bridge. O Service privado
encaminha para `http://kairos-protected-web.invalid:8443`. Depois do login, a SPA abre a
sessão protegida informada pelo coordenador. O dashboard serve a SPA, a
autenticação, o WSS protegido e a consulta e decisão de pedidos.

No primeiro provisionamento, suba apenas `protected-executor` e execute o
cadastro no namespace dele. O comando cria e vincula a sessão ao catálogo
atestado no SQLite com os rótulos usados no pedido. A inicialização apenas
prepara o SQLite e desativa concessões anteriores da sessão configurada.
Suba `protected-web` depois do cadastro para que ele fixe a geração do catálogo.

```sh
docker compose -f compose.protected-chat.yaml up -d --wait protected-executor
docker compose -f compose.protected-chat.yaml exec -T protected-executor \
  /opt/kairos/.venv/bin/python -I -B -m kairos_integration.protected_executor \
  register --project "Projeto" --label "Catálogo"
docker compose -f compose.protected-chat.yaml up -d --wait protected-web
```

Para conceder acesso após o aceite, execute o comando administrativo separado.
Defina `KAIROS_E14B_EXPIRES_AT` com o prazo UTC em segundos Unix.

```sh
docker compose -f compose.protected-chat.yaml exec -T protected-executor \
  /opt/kairos/.venv/bin/python -I -B -m kairos_integration.protected_executor \
  grant --expires-at "${KAIROS_E14B_EXPIRES_AT:?Informe o prazo em segundos Unix}"
```

Use `revoke` no lugar dos argumentos de `grant` para retirar a concessão.
Use `retire` para retirar o cadastro e invalidar sua geração. Depois de um
novo cadastro, reinicie o coordenador para carregar a geração atual. Drene
o WSS e pare os dois serviços antes de alterar mounts ou restaurar o banco.
A troca de mount exige nova atestação e nova concessão. Na restauração,
aplique o procedimento offline do ledger e suba com o escopo desativado.
[Preparação offline de uma cópia SQLite](superpowers/specs/2026-11-28-e14b-aprovacoes-do-chat.md#preparação-offline-de-uma-cópia-sqlite)

## Estado verificado (2026-09-20)

- A stack `kairos` é recurso registrado (server `hermesserver`, repo
  `Patricia7sp/kairos@main`, status `running`) — nada a criar.
- **Runner self-hosted `hermesserver-kairos`** (labels `self-hosted,linux,kairos`,
  v2.337.0, `~/actions-runner`) registrado na repo e **online** no tailnet.
  Gerenciado como serviço systemd **de usuário**
  (`~/.config/systemd/user/actions.runner.kairos.service`, `systemctl --user
  enable --now`; `Linger=yes` no host garante o boot sem login); o auto-start por
  cron `@reboot` foi **removido**.
- API key do pipeline = par `kairos-ci-deploy` **do service user `kairos-ci`**
  (id `6aaf2b28…`, permissão `Execute` na stack `kairos`): autentica, resolve a
  stack e executa `DeployStack`, **sem privilégios de admin**. A chave do admin
  usada na primeira entrega foi deletada (`ListApiKeys` do admin = 0).
- Segredos `KOMODO_API_KEY`/`KOMODO_API_SECRET` = par do service user,
  `KOMODO_HOST=http://100.87.25.101:9120` (Opção B), variável
  `KOMODO_STACK=kairos`.
- **Deploy real pelo pipeline** (validação final, run `35479709833`): 10/10 jobs
  verdes; update `DeployStack` executado **por `kairos-ci`**
  (`6aaf2de5…`, `Complete`/`success=true`) com o estágio **`Post Deploy`**
  `success=true` (`smoke pos-deploy ok`).
- **Smoke pós-deploy automático validado** no caminho da stack: primeiro
  comando usava `python3` e falhou (periphery não tem python3); substituído por
  curl+`case` e revalidado. A procedure `kairos-smoke-deploy` (deno no Core)
  permanece validada (`Complete`/`success=true`; `smoke kairos ok:
  {"status":"ok",...}`).
- Deploys via CI em `6a8857a`, `0976e68` e no commit de docs seguinte — sempre
  com a stack terminando `deployed_hash == latest_hash`.

Os testes (`tests/test_komodo_deploy.py`) rodam os dois scripts de verdade
contra um servidor HTTP fake que imita a API do Komodo e o `/api/health` — não
tocam produção. Cobre: sucesso, falha do Update, timeout, chave inválida,
segredos ausentes, smoke ok/ruim/fora do ar.

## Falhas e rollback

| sintoma | onde procurar | ação |
|---|---|---|
| job `deploy` falhou no trigger | step do GHA: msg "Komodo recusou (HTTP …)" | chave/permissão no Core ou `KOMODO_HOST` inalcançável |
| job esperou e deu timeout | "não terminou em Ns" | Update no Komodo → logs do build/up; `docker compose ps` no host |
| Update falhou | script imprime os logs do Update | inspecione o último estágio (build de imagem, healthcheck de serviço) |
| smoke vermelho na procedure | saída do smoke no Komodo | subiu mas não responde? verifique a stack e o bind 9119 |

Se a imagem anterior for compatível com os dados atuais, reverta o commit na
`main` e deixe o CI publicar novamente. A stack em modo Git segue o HEAD da
`main`. Antes de reverter uma versão que migrou o banco, confira a
[compatibilidade do schema e o backup](providers-e-chat.md#backup-e-rollback).
O deploy da imagem anterior não restaura o volume de dados.

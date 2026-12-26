# E1.4b — inventário de escritores e ensaio de isolamento

> **Leia primeiro a [situação em 26/12/2026](#situação-em-26122026).** As seções
> abaixo são o registro de cada data, de 30/11 a 03/12, e não foram reescritas. Várias
> pendências citadas nelas já foram resolvidas.

Coleta em 30/11/2026 no host Linux do Komodo. O checkout da stack apontava para `c81da3cd682781819a08245b9cdaeac66509af82`. O inventário cobre os processos e mounts ativos observados e as entradas legadas identificadas no código. O estado de aceite é **pendente**. [Spec da E1.4b](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão) · [Deploy #142](https://github.com/Patricia7sp/kairos/actions/runs/46336440863)

## Produção observada

| Escritor ou entrada | Identidade e acesso observado | Consequência para a composição protegida |
| --- | --- | --- |
| Web, gateway e CLI no contêiner da aplicação | Os dois serviços Kairos rodam com UID/GID `10000:10000`. O supervisor s6 inicia como root com capabilities efetivas. O volume `/opt/data` está em leitura e escrita. O UID `10000` não vê o socket Docker. | A raiz protegida e seu ancestral devem ficar fora do mount da aplicação, incluindo o contexto do supervisor. |
| Telegram, cron, dispatch do registry, helpers, plugins e MCP | São entradas legadas no escopo do inventário. A coleta observou a identidade dos processos da aplicação. Atividade de cada entrada e efeitos via despacho real ainda precisam de ensaio. | Provar cada recusa pelo guard e repetir a prova de escrita sob os perfis efetivamente usados. |
| Broker e subprocesso Codex observado | UID/GID `10000:10000`, grupo suplementar `983`, sem capabilities efetivas. Compartilham `/opt/data` gravável com a aplicação. O broker recebe socket Docker com GID `983` e modo `0660`. `os.access` sob a identidade do broker indicou permissão de escrita no socket. | A negação por UID só cobre escrita direta. O controle do daemon deve permanecer no perímetro administrativo confiável e fora do alcance dos processos legados. |
| Mantenedor da imagem do worker | UID/GID `10000:10000`, sem capabilities efetivas, rootfs somente leitura e sem volume de dados ou socket Docker. A coleta observou o mantenedor em repouso. | Atestar separadamente os mounts dos workers durante sessões, inclusive aliases de projeto. |
| Proxy HTTPS e Komodo | O proxy observado monta apenas o volume de identidade do Tailscale. O periphery administra a stack com acesso ao daemon. | Conferir o transporte pelo Service e registrar a fronteira administrativa do deploy. |

Aplicação, broker e mantenedor apresentaram namespaces de montagem distintos para os processos de sondagem e o mesmo namespace de usuário. O volume comum gravável e a identidade compartilhada entre aplicação e broker impedem atribuir a autoridade exclusiva a uma subpasta de `/opt/data`. A composição padrão mantém o fluxo protegido desativado. O ingresso protegido atual recebe `ProtectedChatFlow`, que chama diretamente o escritor e o repositório. A integração no alvo ainda precisa separar esse contexto do legado e passar pelo canal privado previsto na spec. [Compose](../../../compose.yaml) · [Fluxo do Chat](../../../kairos_integration/protected_chat.py) · [Gate do deployment](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#riscos-remanescentes-e-gates)

## Ensaio descartável no mesmo daemon

As sondas usaram os IDs das imagens instaladas da aplicação (`257a37550f28`), do broker (`3cf7fcfee195`) e do worker (`05096dbc7992`). Cada contêiner executou somente uma sonda Python de criação exclusiva com um volume sintético, rede desligada, rootfs somente leitura, cota de 0,25 CPU e 96 MiB sem swap. A inicialização do volume usou `CHOWN` para atribuir os diretórios de modo `0700` aos UIDs da fixture. A sonda do broker reproduziu o grupo `983` e omitiu o socket Docker.

| Cenário | Resultado observado |
| --- | --- |
| Aplicação e broker no controle legado, em diretório do UID `10000` | Ambos criaram arquivos distintos no mesmo inode de diretório, confirmando escrita legítima. |
| Imagens de aplicação, broker e worker, UID `10000`, com mount gravável do diretório protegido do UID sintético `12001` | As três tentativas no mesmo inode falharam com `EACCES`. |
| UID sintético `12001` com o mesmo diretório montado somente para leitura | A criação falhou com `EROFS`. |
| Processo com UID `0` e sem mount da fixture | O diretório protegido estava ausente, conforme verificação da sonda. |
| Processo com UID sintético `12001` e mount gravável do mesmo diretório protegido | Criou o único arquivo presente. A verificação leu os bytes esperados da fixture. |

O ensaio comparou dispositivo e inode antes da escrita. Os containers foram executados sequencialmente, portanto os identificadores de namespace observados entre sondas podem ter sido reutilizados. O resultado comprova as recusas de escrita direta e a separação de montagem nos perfis sintéticos. A prova do executor dedicado, do canal e do despacho real continua condicionada à composição isolada. Ao final, a consulta por label encontrou zero containers e zero volumes de fixture, o host manteve o boot e o smoke HTTPS retornou `ok`. Aplicação e broker estavam saudáveis com zero reinícios.

Reexecutadas três regressões com SQLite temporário sobre a árvore publicada no PR #142. O restauro offline invalidou a autoridade sem repetir o efeito, a desconexão do WSS no ASGI encerrou o pedido com reconexão só para consulta, e a aplicação sem composição protegida recusou o fluxo. O pytest registrou `3 passed in 4.71s`. [Testes de restauro](../../../tests/test_protected_chat_create.py) · [Testes do Chat](../../../tests/test_web_protected_chat.py)

## Protótipo com executor separado

O ensaio descartável reutilizou a imagem da aplicação `257a37550f28` e o código do checkout implantado. O coordenador Web rodou como UID `12002` e o executor como UID `12001`, com namespaces de montagem distintos observados enquanto os dois estavam ativos. Apenas o executor recebeu a raiz do catálogo. O SQLite sintético em WAL foi compartilhado exclusivamente pelos dois processos confiáveis por meio do GID `12003`, com diretório `2770` e arquivo `0660`. Ambos tinham rootfs somente leitura e nenhum recebeu o socket Docker. O executor rodou sem rede. O coordenador publicou uma porta HTTPS transitória apenas em loopback. [Spec da E1.4b](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#riscos-remanescentes-e-gates) · [SQLite WAL](https://www.sqlite.org/wal.html)

O adaptador do laboratório encadeou o `InteractionService` e o `ProtectedChatCreate` pelo socket Unix. Cada ponta conferiu o UID da outra com `SO_PEERCRED`. O protocolo aceitou apenas preparação e execução para o destino fixo da fixture, com validação dos vínculos pelo ledger real. Um cliente sob UID `10000` e o mesmo GID `12003` conseguiu alcançar o socket e foi recusado antes do processamento da mensagem. O provider era sintético e emitia apenas a proposta de catálogo.

| Prova | Resultado observado |
| --- | --- |
| TLS e autenticação HTTP/WSS | Certificado da fixture validado no cliente TLS e pinado por chave pública no Chromium headless. O navegador confirmou cookie host-only com `Secure`, `HttpOnly` e `SameSite=Lax`. WSS sem cookie e WSS com cookie e Origin divergente foram recusados. O navegador negociou `kairos.chat.v1.protected`. |
| Desconexão com pedido pendente | A reconexão consultou `interrupted_not_executed`. A decisão anterior recebeu `404`. O catálogo continuava vazio após a desconexão e antes do `allow` do novo turno. |
| Efeito vinculado | O navegador recebeu o resumo com o texto integral e a quantidade de bytes. O novo `allow` recebeu `200`, a repetição recebeu `409` e o turno chegou a `succeeded`. Apenas o arquivo esperado existia, com bytes de catálogo e UID do executor. |
| Restauração offline | Um backup pela API SQLite foi obtido enquanto o segundo pedido estava `pending`. Após o efeito e a parada confirmada dos dois processos, `prepare-restore` em outra cópia desativou o escopo e marcou o pedido como `effect_unknown`. A decisão antiga foi recusada e o arquivo preservou inode, mtime e bytes. |

O SQLite criado automaticamente pela primeira montagem usou modo `0640`, e o coordenador recebeu `SQLITE_READONLY` ao adquirir o lease. O provisionamento passou a criar o arquivo com `0660` no grupo confiável antes de inicializar o esquema. O ensaio de ponta a ponta passou em modo rollback journal e foi repetido com WAL, catálogo verificado antes do `allow` e restauração offline aprovada. O script verificou o mesmo boot antes e depois, removeu os recursos Docker da fixture e obteve `status: ok` no smoke HTTPS da stack.

## SPA, transporte do Service e regressões legadas

O ensaio seguinte carregou a rota protegida na **SPA servida pela própria aplicação** no Chromium headless. A UI negociou o subprotocolo sem ticket, exibiu destino e conteúdo integral, fez apenas a consulta de estado no fechamento do WSS e, ao recarregar, não reenviou mensagem ou decisão. O botão **Permitir** do novo turno enviou um único POST autenticado por cookie, sem header de sessão, e a SPA exibiu o recibo da criação real. O catálogo estava vazio antes do `allow`. Depois da parada dos processos, a restauração em WAL repetiu `effect_unknown`, recusa da decisão antiga e preservação do arquivo.

No **Service HTTPS privado do Tailscale**, a coleta de leitura confirmou os hashes dos três módulos servidos (`chat-client.js`, `api.js`, `views/chat.js`), `status: ok` e recusa HTTP `403` do upgrade WSS sem sessão. O proxy em `v1.104.7` anuncia o Service na porta 443 e encaminha para `http://kairos-web.invalid:9119` na bridge privada. O Uvicorn da imagem em execução confiava apenas em `127.0.0.1` para os headers encaminhados, sem `FORWARDED_ALLOW_IPS` explícito. O endereço observado do proxy na bridge não está nessa lista. [Composição e transporte atuais](../../ci-cd-komodo.md#migração-da-web-para-https-privado)

A reprodução no middleware do Uvicorn confirmou que a política atual preserva `http` e `ws` ao receber `X-Forwarded-Proto: https` do endereço do proxy da bridge. Com confiança limitada ao peer do proxy, a mesma solicitação resultou em `https` e `wss`. Um peer de outro endereço com o mesmo header e o peer confiável sem o header preservaram os esquemas internos. O WSS sem sessão no Service atesta a recusa de autenticação. A prova com sessão válida ainda depende da composição do executor e de um transporte que o ingresso consiga atestar. [Gate de transporte da E1.4b](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#upgrade-wss-e-migração-da-spa) · [Configuração de proxy do Uvicorn](https://www.uvicorn.org/settings/#http)

| Superfície | Evidência adicional |
| --- | --- |
| Web, CLI, Telegram, runtime, ownership, workspace e fronteiras de arquivos | **177 testes** passaram nos oito módulos de regressão indicados pela spec, em 32,44 s com limites de recursos. |
| CLI com `--allow-tool write_file` | O comando real tentou usar uma sessão protegida numa imagem descartável sem rede. Retornou `protected_transport`, código de saída 1, e o workspace de teste permaneceu vazio. |
| Callback Telegram contra pedido protegido | O handler e o roteador reais receberam o identificador de um pedido pendente criado pelo WSS da fixture. O callback retornou aprovação não encontrada, o estado permaneceu `pending` e nenhum arquivo foi criado. A saída para o Telegram foi capturada em memória. |
| HTTP e WebSocket legados | A API de sessão não abriu o namespace protegido e a matriz recusou origem, credenciais e escopos inválidos. Os dois testes Web e a sonda do callback passaram em 3,51 s. |

O host manteve o mesmo boot. Aplicação e broker ficaram saudáveis e a limpeza deixou zero containers, volumes e redes da fixture.

## Próxima evidência de aceite

Faltam a composição versionada para o destino, a prova de despacho e I/O sobre o mesmo recurso protegido para todas as superfícies do inventário e a aceitação da SPA por um Service HTTPS privado configurado para o protótipo. A primeira mudança é definir e testar como o ingresso atesta HTTPS/WSS atrás do proxy confiável, com recusa de headers vindos de peers não autorizados. A habilitação depende dessas evidências. [Critérios de implementação e revisão](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)

## Tentativa de aceite na revisão `0e8d085`

**Barreira lógica reprovada.** Duas sondas com catálogo cadastrado pelo repositório real compararam dispositivo e inode e usaram a mesma raiz gravável da fixture. O `ToolRegistry` com o `write_file` nativo criou o arquivo na raiz cadastrada. O `kairos run` com sessão legada, `--workspace` apontado para essa raiz e `--allow-tool write_file` também concluiu a criação e retornou `0`. O controle do registry escreveu em um diretório legado distinto. O resultado demonstra a lacuna do guard central quando o processo legado tem acesso gravável à raiz, condição que a barreira física também deve excluir. [Cadastro e barreira de escrita](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#cadastro-e-barreira-de-escrita) · [PR #143](https://github.com/Patricia7sp/kairos/pull/143)

**Barreira física demonstrada para um perfil no laboratório.** A tentativa por UID legado `10000` e GID `12003` recebeu temporariamente um mount gravável para o mesmo inode que o executor. A seleção do workspace e o `open` direto foram recusados com `EACCES`. O registry desse processo escreveu em um workspace legado distinto. Em seguida, o Chromium obteve aprovação pelo caminho protegido e somente o executor criou o arquivo esperado, com bytes e UID conferidos. A restauração em WAL preservou o arquivo. A stack descartável não representa os caminhos de despacho e mounts de todas as superfícies do deploy.

**Service real pendente.** O proxy atual anuncia `svc:kairos`. O nome `svc:kairos-e14b-aceite` ainda não resolveu no tailnet durante a coleta. O ensaio com Service novo depende da definição no painel e, se exigida pelo tailnet, da aprovação do host anunciado. O roteiro foi preparado para apontar somente o Service de teste ao laboratório, verificar TLS com a cadeia de confiança do navegador e conferir a configuração original do proxy após a limpeza. O Service de produção respondeu `status: ok`. [Provisionamento de Tailscale Services](https://tailscale.com/docs/features/tailscale-services)

Em 01/12/2026, o DNS do novo Service resolveu e o proxy anunciou o backend descartável. O Tailscale registrou o host como pendente de aprovação administrativa. Ao fim do prazo, os recursos do laboratório foram removidos e o Service de teste foi anunciado novamente com uma resposta de texto estático para permitir a aprovação no painel. O Service de produção respondeu `status: ok`, e aplicação e broker ficaram saudáveis com zero reinícios. A aceitação pelo navegador no Service permanece pendente.

## Aceite de transporte pelo Service real em 01/12/2026

Após a aprovação de `kairos-https-proxy`, o Service `svc:kairos-e14b-aceite` respondeu ao teste estático por IPv4 e IPv6 com certificado válido. O proxy Tailscale terminou TLS e encaminhou HTTP para a bridge interna descartável. O laboratório reutilizou a imagem de produção e os arquivos candidatos de `0e8d085`, com provider e dados sintéticos. A primeira tentativa completou login, upgrade WSS e consulta após desconexão, porém o recibo não chegou dentro do limite de 8 s da automação. A repetição ampliou o limite de observação do recibo para 20 s, acrescentou diagnóstico e concluiu com exit `0`. A causa do primeiro timeout não foi determinada.

Na repetição, o Chromium verificou o certificado pelo hostname do Service e confirmou cookie host-only com `Secure`, `HttpOnly` e `SameSite=Lax`, subprotocolo protegido e recusa de `Origin` divergente. A SPA consultou o estado após desconexão sem reenviar o pedido, mostrou o catálogo e enviou uma única decisão por cookie no novo turno. O catálogo estava vazio antes da decisão. A SPA exibiu o recibo real de criação, e o preparo de uma cópia offline do SQLite em WAL marcou o estado como `effect_unknown`, recusou a decisão antiga e preservou inode, mtime e conteúdo do arquivo. O outro peer da bridge recebeu `403`, e o controle legado escreveu em diretório distinto.

A verificação de encerramento removeu a rota do Service de teste e os recursos Docker da fixture. A configuração do Service de produção foi conferida, o host manteve o boot e o smoke HTTPS retornou `status: ok`. **A prova de transporte foi concluída no candidato.** O aceite para habilitação da E1.4b permanece pendente pelo guard central e pela matriz integral de escritores sob a composição versionada do destino. [PR #143](https://github.com/Patricia7sp/kairos/pull/143) · [Critérios de aceite](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)

## Guard central verificado em 01/12/2026

A branch local `fix/e14b-guard-escrita`, no commit `640baf0` derivado de `0e8d085`, passou na seleção de regressões Web, CLI, Telegram, runtime, filesystem e Compose com **375 testes e 4.793 subtestes**. As regressões usam o cadastro real do SQLite e exercitam a CLI, o registry, os overrides nativos e o patch em lote. Também conferem a recusa se o inventário estiver ausente, inválido ou em mount gravável quando configurado e se o executor observar uma identidade divergente.

O ensaio Docker reutilizou a imagem instalada e montou o código candidato e o inventário em somente leitura. O executor cadastrou a raiz sintética antes das sondas. Em um contêiner sob o mesmo UID do executor, o Linux permitia escrita no catálogo, mas o guard recusou a seleção do workspace e o despacho de `write_file`. A sonda verificou o mesmo dispositivo e inode e criou um arquivo em um workspace legado distinto. Sob o UID legado, a tentativa de escrita direta no mesmo inode retornou `EACCES`. O coordenador não recebeu o volume do catálogo nem acesso ao daemon Docker, e o canal local recusou o peer legado.

Por HTTPS/WSS em loopback, o Chromium confirmou a desconexão sem escrita e a decisão pela SPA. O executor criou o único arquivo esperado, com os bytes do catálogo e o UID conferidos. O preparo de uma cópia offline em WAL preservou inode, mtime e conteúdo, desativou o escopo e recusou a decisão antiga. A limpeza removeu todos os recursos com o label do ensaio. O host manteve o boot, a aplicação e o broker ficaram saudáveis com zero reinícios e o smoke HTTPS respondeu `ok`.

A habilitação continua condicionada a provar a matriz de escritores no deployment versionado, incluindo o acesso ao daemon pelo broker e as montagens efetivas de sessões, serviços e extensões legados. [Critérios de aceite](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)

## Composição dedicada ensaiada

O Compose dedicado iniciou um coordenador Web e um executor sem rede, com
UIDs distintos, binds exclusivos e limites de 0,35 CPU e 160 MiB por serviço.
O daemon da produção forneceu a imagem já instalada. Os módulos candidatos
foram montados somente para leitura e o provider do ensaio foi sintético.
A revisão não foi construída nem implantada em produção durante o ensaio.

O SQLite iniciou sem linhas de grant. O comando administrativo autorizou
explicitamente o destino. O coordenador continuou sem a raiz, a chave e o
socket Docker. A sonda com UID legado e o mesmo grupo do canal verificou o
dispositivo e inode do catálogo, recebeu `EACCES` ao criar nele, recebeu
recusa do canal e gravou o controle em `/tmp`. As rotas legadas de runtime e
configuração retornaram `404` na instância protegida.

O Chromium abriu a SPA em HTTPS de loopback, após login por cookie. O WSS
rejeitou Origin diferente e negociou o subprotocolo protegido. A desconexão
com pedido pendente consultou apenas o estado e o recarregamento não
reenviou a mensagem. Uma decisão nova pelo navegador criou o único arquivo,
com o UID e os bytes esperados. O comando de revogação desativou o grant.
A restauração da cópia em WAL marcou `effect_unknown`, recusou a decisão
anterior e preservou inode, mtime e conteúdo. A limpeza deixou zero
contêineres, redes e volumes do projeto descartável. A produção manteve
o boot e zero reinícios, com smoke HTTPS `ok`.

A repetição com a revisão final também reiniciou apenas o executor
descartável com uma concessão anterior e confirmou a desativação no SQLite.
A seleção local passou com **379 testes Python e 4.793 subtestes**.
Passaram os **226 testes Web**, a verificação TypeScript e o Ruff dos
arquivos alterados.

O ensaio no daemon compartilhado verifica as permissões dentro dos
contêineres. O aceite exige host ou VM com filesystem e daemon fora do
alcance do broker legado, revisão independente e repetição das provas no
destino. [Critérios de aceite](../specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)

### Revalidação após revisão independente

No commit `9a31b1d`, a composição recusou o grant antes do cadastro
administrativo. O comando de cadastro vinculou a sessão, o catálogo e seus
rótulos sem conceder escrita. A SPA exibiu o rótulo cadastrado, o conteúdo
literal e a indicação de quebra de linha final. A revisão revalidou a conferência
de geração e identidade entre coordenador e executor, além da revogação
transacional em disputa com o claim. A repetição descartável passou pelo efeito
único, restauro e reinício do executor com o grant desativado. A produção
manteve o boot, ficou saudável com zero reinícios e respondeu `ok` no smoke.
Passaram **380 testes Python e 4.793 subtestes** e os **36 testes Web afetados**
pela última revisão. [PR #144](https://github.com/Patricia7sp/kairos/pull/144)

## Ensaio do administrador de workers no HermesServer em 02/12/2026

O protótipo executou a imagem instalada do broker, com os módulos candidatos
montados somente para leitura. Um serviço com UID `12004` recebeu o socket
administrativo. A sonda com os mesmos UID e GID primário do broker recebeu
somente o canal Unix e ficou sem o socket e o grupo do daemon. O Docker
confirmou a indisponibilidade de acesso direto pela sonda. Um peer do mesmo
grupo e UID distinto foi recusado antes da leitura do pedido.

O serviço criou um worker com a imagem instalada por ID imutável e verificou
o perfil AppArmor `docker-default`, seccomp, UID, capacidades, rede e limites
de recursos observados. A repetição da criação reutilizou o worker. O limite
de um impediu uma segunda criação. O serviço confirmou a remoção e sua
repetição idempotente. As tentativas de operar um contêiner sintético sem
vínculo com a instância foram recusadas e ele conservou o ID e o estado.

A sonda legada recebeu `EACCES` ao tentar criar um arquivo no mesmo dispositivo
e inode do catálogo de teste e gravou o arquivo de controle no diretório
legado. A limpeza deixou zero contêineres e volumes da fixture. O boot foi
preservado, a aplicação e o broker mantiveram estado saudável e zero reinícios,
e o smoke de produção respondeu `ok`. O ensaio do plano de controle não
executou o broker real pela interface nova. Esse corte ainda depende dos
streams da sessão Codex, checkpoints e recuperação pelo canal restrito.

O commit local `fe9367b` inclui as correções revalidadas em revisão
independente. O serviço atesta a configuração estática antes de iniciar ou
remover e solicita a remoção apenas do contêiner. A reserva de criação
incerta bloqueia novas admissões após reiniciar até haver evidência da
criação anterior. A seleção final registrou **239 testes aprovados e 16
opt-ins pulados**.

## Sessões Codex e recuperação pelo administrador em 02/12/2026

O broker descartável operou pelo canal Unix, sem mount do daemon, com
imagem do worker conferida por ID imutável e a política de isolamento
validada pelo administrador. Os módulos candidatos foram montados em
somente leitura sobre as imagens instaladas, e as respostas do modelo
foram sintéticas. A configuração do overlay também foi renderizada e
testada para conservar os mounts de projeto e restringir o socket Docker
ao administrador.

O Codex executou uma ferramenta sobre o workspace da fixture. O runtime
salvou os checkpoints de workspace e home, recuperou a mesma thread e
executou o turno seguinte sem alterar a origem. O SIGKILL durante a criação
antes da confirmação do broker deixou um registro que o substituto
reconciliou pelo canal. Um segundo ensaio interrompeu um turno Codex em
andamento, observou a alteração provisória na cópia de trabalho e confirmou
que a recuperação preservou o checkpoint anterior, marcou o turno como
interrompido e só retomou a thread após um pedido explícito.

As execuções foram limitadas a uma instância de worker por vez e removeram
os contêineres e volumes de teste. A aplicação e o broker de produção
mantiveram o mesmo boot e zero reinícios. O smoke HTTPS de produção respondeu
`ok`.

O commit local `c008e23` também recupera um socket residual após confirmar
que terminou o listener anterior e limita a uma a quantidade de importações
simultâneas por instância. Depois de SIGKILL e reinício do próprio
administrador descartável com o mesmo volume, a repetição completou o
ensaio de interrupção de um turno e retomada explícita. A revisão
independente revalidou as duas correções. A seleção final registrou
**248 testes aprovados e 16 opt-ins pulados**.

## Retomada após o reinício do HermesServer em 02/12/2026

O [PR #145](https://github.com/Patricia7sp/kairos/pull/145) estava aberto em
rascunho no commit `c008e23`. Os jobs obrigatórios do
[CI dessa revisão](https://github.com/Patricia7sp/kairos/actions/runs/46803290732)
passaram. O job unitário registrou 4.568 testes e 6.657 subtestes
aprovados. O PR #144 permanecia no commit `9a31b1d`, com
[CI verde](https://github.com/Patricia7sp/kairos/actions/runs/46683821639).

Os logs da tentativa interrompida registraram um broker descartável sem
socket Docker, dois turnos Codex offline com retomada da mesma thread e
reconciliação da criação de worker interrompida antes da confirmação.
O coordenador protegido aceitou o WSS e retornou HTTP 200 para a decisão
da SPA. A execução chegou à parada do coordenador e do executor, mas o
registro disponível não inclui o resultado do restauro offline. O journal
do boot anterior termina às 03:38:33 UTC e o boot seguinte começa às
03:52:29 UTC. Os cinco contêineres descartáveis não indicavam OOM no
Docker. A causa do travamento não foi determinada.

A limpeza após o reinício conferiu o estado parado, os rótulos e os
consumidores antes de remover cinco contêineres, três redes e um volume
exclusivos da fixture. A consulta seguinte confirmou zero recursos com o
nome da tentativa.

A primeira renderização do overlay contra o Compose ativo parou porque o
CLI tentou ler automaticamente o `.env` operacional, que tem acesso
restrito. A repetição de leitura usou um arquivo de ambiente vazio e
reproduziu as variáveis de montagem com os metadados dos contêineres. A
renderização preservou o volume de estado e as três origens de projeto
somente leitura, retirou o grupo Docker do broker e reservou o socket
administrativo ao novo serviço. O ID da imagem do worker e a dependência
do healthcheck do administrador também foram conferidos. O diretório
persistente do canal proposto ainda não existia. Aplicação e broker
estavam saudáveis no mesmo boot antes e depois da renderização.
Na consulta de leitura ao SQLite do broker ativo, não havia turno
pendente nem worker registrado naquele instante.

Os 33 testes direcionados do administrador de workers e do Compose passaram
fora do sandbox da sessão. Dentro dele, a política do host bloqueou o envio
de descritores Unix e impediu a validação desse canal. A repetição do ensaio
conjunto foi preparada no workspace, com registro persistente de etapas e
sem sobreposição com a suíte unitária.

### Resultado do ensaio conjunto

O ensaio com `c008e23` e `9a31b1d` concluiu com exit `0` às 18:51:47 UTC.
Usou somente as imagens instaladas, módulos candidatos montados em leitura,
uma instância de worker por vez e respostas de modelo sintéticas. A primeira
repetição parou no provisionamento de um segredo sintético. A ordem de
propriedade dos arquivos e diretórios foi corrigida na fixture.

- O broker descartável iniciou sem o socket administrativo e o administrador
  atestou o ID da imagem. Dois turnos Codex offline preservaram a thread e os
  checkpoints. Um novo broker reconciliou um worker criado antes da
  confirmação, depois de SIGKILL no processo anterior.
- O broker e o administrador estavam ativos durante a aprovação na SPA.
  Para o mesmo dispositivo e inode, a ferramenta legada e o I/O direto
  recusaram a escrita, enquanto o controle criou um arquivo em destino
  legado. O executor protegido criou apenas o arquivo aprovado.
- O Chromium validou TLS no endereço de loopback da fixture, cookie seguro,
  subprotocolo WSS e recusa de Origin divergente. A desconexão consultou o
  estado, o reload não reenviou a mensagem e o clique enviou uma única
  decisão por cookie. A SPA recebeu o recibo do efeito.
- O backup foi feito em WAL antes da decisão. Com os serviços parados, a
  restauração marcou `effect_unknown`, desativou o escopo e recusou a decisão
  anterior sem mudar inode, mtime ou bytes. O reinício do executor também
  deixou a concessão desativada.
- Ao final havia zero contêineres, redes ou volumes da fixture. O servidor
  conservou o boot, a aplicação e o broker mantiveram zero reinícios e o
  smoke HTTPS de produção respondeu `ok`.

O ensaio conjunto confirma a coexistência no laboratório. O aceite de
habilitação ainda depende da matriz de escritores e da verificação dos
mounts, do daemon e do ingresso no deployment efetivo.

### Suíte local do broker

A suíte local inicial atingiu o limite de 25 minutos antes do resumo.
As duas falhas de progresso apontaram para o teste de compatibilidade do
app-server e o teste de retenção do lock do host. Ambos usam o executável
`codex` do PATH. A versão padrão do host era `0.173.0` e o runtime exige
`0.154.0`. Os dois testes passaram com a versão fixada, selecionada
somente para o subprocesso. O Ruff também passou para todo o checkout
do broker.

A complementação local cobriu a faixa 3.341–4.592 da coleta, com oito
casos de sobreposição, e repetiu os dois testes do Codex fixado. Terminou
com exit `0`, **1.252 testes e 5.331 subtestes aprovados**, com dois skips.
As evidências locais cobrem a suíte unitária em partes. O CI registra a
execução unitária integral para o mesmo commit. O resultado do ensaio
conjunto também foi registrado no [PR #145](https://github.com/Patricia7sp/kairos/pull/145).

## Preparação do corte autorizado no Komodo

O estado inicial observado seguia na revisão `c81da3c` e na composição
`compose.yaml` + `compose.https.yaml`. Aplicação e broker estavam saudáveis,
sem reinícios durante a checagem. O smoke pelo HTTPS privado retornou `ok`.
A consulta anterior à janela encontrou zero turnos pendentes e zero
workers registrados. O pin configurado pelo broker foi comparado ao ID
exato do contêiner mantenedor e coincidiu.

As três imagens em execução receberam tags de rollback com verificação dos
IDs, e os dois arquivos Compose foram preservados. A composição de
recuperação por ID e o overlay candidato passaram na renderização de leitura.
O modelo candidato conserva o volume de estado e os três binds de projeto,
retira o grupo e o socket Docker do broker e dá ao administrador o canal
e o mount administrativo previstos.

A revisão independente encontrou lacunas de drenagem, fixação da imagem
do administrador e retirada do serviço no rollback. O roteiro de corte
registra o fechamento da admissão, a conferência do registry e do daemon,
o backup na janela e a retirada explícita do administrador durante a
reversão. A aplicação do overlay exige acesso administrativo à stack.
O provisionamento de `/srv/kairos-worker-admin` retornou que o
`sudo` requer autenticação interativa.

Durante a verificação da recuperação foi reproduzida a perda de prontidão
quando o broker chega antes do listener. O ajuste configura o reinício do
administrador e limita a espera do broker por um socket ausente, sem
listener ou temporariamente indisponível. As verificações da identidade,
do ID da imagem do worker e do registry permanecem obrigatórias. A seleção
com Codex `0.154.0` registrou **107 testes aprovados e um skip**.
O verificador de imagem recusou uma tag e confirmou o ID imutável
instalado do broker. Essa conferência do verificador usou a imagem atual
como controle. O ID da revisão candidata deve ser atestado depois do build.

O ajuste foi revisado de forma independente e publicado no PR #145 em
`d9c1ea8`. O ensaio conjunto dessa revisão com `9a31b1d` concluiu com exit
`0` às 20:51:03 UTC. Confirmou retomada de thread, aprovação na SPA,
restauro offline sem replay, ausência de recursos residuais e saúde da
produção no mesmo boot. Os nove jobs obrigatórios do CI de `d9c1ea8`
passaram. O job unitário registrou 4.571 testes e 6.657 subtestes aprovados.
[CI da nova revisão](https://github.com/Patricia7sp/kairos/actions/runs/46967214149)

O canal foi provisionado por SSH no HermesServer. A inspeção do host
confirmou `12004:10000` e modo `2750`. A renderização de leitura voltou
a passar e o smoke HTTPS respondeu `ok`. A alteração da configuração
da stack no Komodo ainda depende de acesso de edição.

## Integração inicial do broker em 03/12/2026

O operador confirmou acesso de edição no Komodo. Antes do squash, foi
feito um backup consistente do volume de produção com os dois serviços
parados e zero turnos ou workers ativos. A cópia privada restaurada em
outro volume passou em `integrity_check` nos dois bancos. O broker abriu
15 pares de checkpoints e conferiu seus digests. Os serviços originais
voltaram saudáveis e o smoke HTTPS respondeu `ok`.

O PR #145 foi integrado por squash em `52e6ebc`. A comparação Git
confirmou o mesmo conteúdo do head revisado `d9c1ea8` sobre `c81da3c`.
O [CI da main](https://github.com/Patricia7sp/kairos/actions/runs/47014904100)
disparou o fluxo que disponibiliza a imagem candidata na configuração ativa.

Os nove jobs obrigatórios e o deploy pelo Komodo passaram. O checkout da
stack confirma `52e6ebc`. A imagem instalada do broker contém o módulo
administrativo, e a referência local do broker coincide com o ID a usar
no overlay. A imagem do worker em execução continua igual ao pin do
runtime. O smoke HTTPS retornou `ok`.

A renderização com os valores a salvar no Komodo conferiu os mounts,
a preservação do volume e dos projetos em leitura, a ausência de socket
Docker no broker previsto e o canal existente. As imagens de rollback
originais continuavam presentes e a consulta mostrou zero turnos, conversas
em andamento ou workers registrados. A configuração mediada aguarda a
edição persistente da stack pelo operador.

No preparo do segundo deploy, o rótulo
`com.docker.compose.project.environment_file` da aplicação e do broker
confirmou o uso do `.env` local preexistente. O Komodo grava os valores do
campo Environment no caminho de Env File Path. O corte aguarda a confirmação
de que `.env.worker-admin` será o arquivo gerado e de que `.env` figura em
Additional Env Files. Assim a composição recebe as duas origens sem
sobrescrever a configuração local. [Configuração do Komodo](https://komo.do/docs/deploy/compose)

O operador confirmou `.env.worker-admin`, `.env` adicional e rastreamento
ativo. O corte preservou o arquivo `.env` do host e gerou o arquivo
separado. Um novo backup na janela, com zero turnos e workers ativos,
passou pelo restauro dos dois bancos e pelos 15 pares de checkpoints.

A segunda tentativa do [deploy](https://github.com/Patricia7sp/kairos/actions/runs/47014904100)
subiu a aplicação, mas o Compose reteve o broker pelo healthcheck do
administrador. O mesmo teste passou manualmente em 3,16 s com o limite de
CPU configurado, acima do prazo de 3 s. A recuperação aplicou um overlay
local temporário com prazo de 12 s e período inicial de 30 s. O
administrador e o broker ficaram saudáveis, e o HTTPS respondeu `ok`.
A inspeção dos containers confirmou o administrador com rede desativada,
o broker sem socket Docker e sem o grupo do daemon, com o canal Unix
operacional e os três projetos montados em leitura.

A correção persistente entrou no [PR #146](https://github.com/Patricia7sp/kairos/pull/146).
Os 14 testes do Compose passaram e a revisão independente confirmou que a
prontidão continua condicionada ao listener. A CI também encontrou `SC2336`
no bootstrap já existente. A cópia das skills passou a preservar links
explicitamente, com o comportamento sem sobrescrita confirmado na sonda.
Passaram 46 testes de container e 41 subtestes. A segunda revisão
independente aprovou esse ajuste de shell.

A primeira sessão sintética em produção criou o worker e confirmou o envio,
mas o turno falhou. A chamada controlada ao provedor retornou `model_not_found`
para `gpt-5.5` com a conta dedicada. Há falhas de turno anteriores ao corte.
O `gpt-5.6-sol` constava no catálogo da conta e concluiu uma resposta pelo
transporte dedicado. Após backup privado e substituição atômica do único
campo, o broker reiniciou com o novo modelo e voltou saudável. O novo turno
completo ainda falhou. As sessões sintéticas foram encerradas e o HTTPS
respondeu `ok` durante o diagnóstico.

## Diagnóstico do turno Codex em 03/12/2026

O Codex `0.154.0` reproduziu a falha com `gpt-5.6-sol` em uma fixture Docker
sem rede e sem dados de produção. A requisição continha um `namespace` com
ferramentas `function` e `custom` em `input[].tools` de um item
`additional_tools`. O relay devolveu HTTP `400` antes de chamar o transporte.

A correção foi testada em um broker descartável com o módulo candidato
montado em somente leitura. O Codex real executou o turno até o estado
`completed` com a resposta sintética. A mesma requisição gerada na fixture
obteve HTTP `200` e o evento `response.completed` pelo transporte da conta
dedicada. A regressão confirma o encaminhamento do namespace local e a
recusa de ferramentas hospedadas, estruturas inválidas e aninhamento.
A revisão independente aprovou a correção no commit `da035cf`. A revisão
integrada `f093f90` passou em 97 testes de relay, runtime e Compose. O PR
da correção usa temporariamente a base do PR de prontidão, que já resolve
o aviso `SC2336` do ShellCheck. [PR #147](https://github.com/Patricia7sp/kairos/pull/147)

O ensaio removeu seus recursos. Um contêiner parado e seu volume de uma
tentativa anterior foram identificados pelo rótulo da fixture e removidos.
A aplicação, o broker e o administrador de workers seguiram saudáveis e
com zero reinícios. O aceite integrado em produção continua pendente.

## Situação em 26/12/2026

Conferência de leitura no HermesServer, com a `main` em `6963914`. Não foi encontrado
desenvolvimento pendente neste recorte. **Estado: pronta no código, não habilitada.**

| Pendência registrada acima | Situação | Evidência |
| --- | --- | --- |
| Broker com socket e grupo do Docker | Resolvida | Em produção, `kairos` e o broker rodam sem o socket e sem o grupo `983`. Só o administrador de workers (`12004`) monta o socket. [PR #145](https://github.com/Patricia7sp/kairos/pull/145) |
| Barreira lógica reprovada em `0e8d085` | Resolvida | Guard por caminho e inode, com testes na CLI, no registry e no patch em lote. [PR #144](https://github.com/Patricia7sp/kairos/pull/144) |
| Atestação de HTTPS/WSS atrás do proxy | Resolvida | [PR #143](https://github.com/Patricia7sp/kairos/pull/143) |
| Composição versionada para o destino | Resolvida | `compose.protected-chat.yaml`. [PR #144](https://github.com/Patricia7sp/kairos/pull/144) |
| Prontidão do administrador e turno do Codex | Resolvidas no código | [PR #146](https://github.com/Patricia7sp/kairos/pull/146) e [PR #147](https://github.com/Patricia7sp/kairos/pull/147) |
| Destino fora do alcance do runtime legado | Existe, conferido só com leitura | Instância separada no Mac da operadora, descrita abaixo |
| Recusas, criação única e arquivo já existente pelo navegador | Provadas em ensaio descartável, com provedor sintético | [Ensaios já feitos](../../aceite-chat-protegido.md#ensaios-já-feitos) |
| Criação aprovada no destino, com provedor real | **Pendente** | [Roteiro de aceite](../../aceite-chat-protegido.md) |

**Destino no Mac.** A instância está saudável, e o Kairos completo não roda no mesmo
Docker. O executor não tem rede. O coordenador não vê o catálogo, a chave nem o socket
do Docker. O catálogo fica em ext4, com a identidade igual à do inventário de bloqueio.
O banco não registra nenhuma concessão nem pedido de escrita, e o catálogo está vazio:
em dezembro, só a conversa de texto foi usada ali. A sonda de barreira da etapa 3 não
foi executada nesse destino.

**Observações do ensaio, sem efeito na segurança.** Ao expirar, a tela mostra `Falha`
em vez de `Expirada`, porque `toolStateLabel` só distingue a recusa. E o fluxo protegido
exige `finish_reason` igual a `tool_calls`, enquanto o adapter do Ollama repassa o valor
do daemon; o comportamento com um Ollama real não foi verificado.

Também entraram a conversa sem concessão de escrita
([#149](https://github.com/Patricia7sp/kairos/pull/149)), a troca de modelo
([#148](https://github.com/Patricia7sp/kairos/pull/148)) e o registro de consumo em
falhas ([#150](https://github.com/Patricia7sp/kairos/pull/150)). Os 117 testes de
guard, composição, executor e ingresso protegidos passaram nessa revisão.

O guard cobre as ferramentas nativas de arquivo. Shell, git e servidores MCP iniciam
processos próprios e não passam por ele. Contra eles, a proteção é o isolamento do
destino: host ou VM cujo Docker e disco o runtime legado não alcança. A stack de
produção não monta a raiz protegida nem define o inventário de bloqueio.

# Providers, modelos e Chat

O Chat da SPA e o comando `kairos chat` usam o mesmo `InteractionService`.
Provider e modelo são resolvidos uma vez por turno; a seleção efetiva, as
mensagens, o uso e o custo conhecido são persistidos no `state.db`.

## Preparação

Confira o cofre antes de configurar uma credencial:

```bash
kairos auth vault-status --json
```

Na SPA, abra **Provedores**, informe a chave e use **Testar conexão**. A chave
vai direto ao keyring ou ao cofre criptografado, o campo é limpo após o envio e
as APIs nunca devolvem o segredo nem um fragmento dele.

No terminal, `kairos login --provider openai` solicita a chave em um prompt
oculto e usa o mesmo serviço de persistência da SPA. `kairos logout --provider
openai` remove todas as credenciais locais desse provedor; sem `--provider`,
remove as do perfil ativo. O cofre deve estar acessível nesse processo; veja
[as condições de autenticação na CLI](guia-cli-comandos.md#credenciais-de-provedores).

Login e substituição pela SPA selecionam `primary` para as próximas requisições
do provedor, sem apagar as credenciais anteriores. A seleção é persistida no
perfil junto ao backend do cofre e vale para geração, descoberta e teste de
conexão. Se o backend mudar, o Kairos recusa a conta de outro cofre e pede
restauração do backend ou novo login explícito. Cada turno fixa a
credencial durante suas tentativas; falha de autenticação ou indisponibilidade
da conta ativa exige intervenção, sem troca automática para uma conta antiga.
Em perfis anteriores sem seleção explícita, `primary` tem precedência. Sem ela,
uma única credencial legada é aceita; várias exigem seleção ou novo login.

O cartão separa o estado da credencial do estado da conexão. **Credencial
configurada** confirma somente que o cofre recebeu a chave; **Conexão não
testada**, **Conexão verificada** e **Falha na conexão** registram o resultado
da descoberta solicitada pelo usuário. Substituir uma credencial invalida o
teste anterior. Mesmo uma conexão verificada não garante que uma geração terá
sucesso, pois saldo, limites e disponibilidade do modelo podem mudar depois da
descoberta.

Ollama não exige credencial. Ele fica utilizável quando o daemon local responde
no endpoint configurado. O Kairos não habilita silenciosamente outro provider
quando a seleção falha.

## Modelos e OpenRouter

A página **Modelos** mostra provider, capacidades, contexto, estabilidade,
origem do catálogo e preço conhecido. Previews ficam ocultos por padrão.
OpenRouter oferece o filtro **Somente gratuitos**; gratuidade é atributo do
catálogo, não promessa de disponibilidade ou limite da conta.

No chat comum, abra o seletor e clique em **Buscar gratuitos do OpenRouter**.
A ação consulta o [catálogo público](https://openrouter.ai/docs/api_reference/models)
sem enviar uma chave. Ela limpa a busca e o filtro de favoritos e mostra
as opções gratuitas do OpenRouter. Se a atualização ao vivo falhar, confira
o aviso sobre os dados locais. Só a escolha de uma opção troca o modelo.
Para enviar mensagens, configure uma chave em **Provedores**.

O Kairos reconhece os identificadores `:free` e `openrouter/free` apenas
no OpenRouter. Uma tarifa diferente de zero para entrada, saída ou requisição
exclui o modelo do filtro, mesmo com um desses identificadores. Nos demais
casos, os três preços precisam estar disponíveis e zerados. Ao reabrir,
uma tarifa do catálogo em cache ainda válido tem precedência sobre a curadoria.
Se o OpenRouter omitir uma tarifa antes informada, o Kairos mantém o valor
diferente de zero até o vencimento original ou uma nova cotação explícita.
Um zero antigo não preenche um preço desconhecido.

Os filtros **Raciocínio** e **Contexto mínimo** usam os metadados devolvidos
pelo catálogo. Um modelo só passa pelo filtro de raciocínio quando declara um
parâmetro compatível (`reasoning`, `include_reasoning` ou
`reasoning_effort`); capacidade desconhecida não é inferida pelo nome do
modelo. Ao marcar **Incluir previews**, a página solicita ao servidor um
catálogo que inclui esses registros antes de filtrá-los.

O routing padrão do OpenRouter nega coleta de dados, exige parâmetros
compatíveis e permite fallback apenas entre endpoints do mesmo modelo. O
Kairos não troca o ID escolhido por outro modelo pago.

Trocar a seleção afeta o próximo turno e não reinicia a conversa. A interface
também permite começar uma conversa nova com a escolha.

## Fixar uma conversa

No histórico do chat, abra o menu **⋯** de uma conversa e escolha **Fixar**.
No celular, abra o histórico primeiro. As conversas fixadas aparecem no
topo, da mais recente para a mais antiga. O servidor guarda essa escolha,
que também aparece na página **Conversas**.

Você pode fixar outra conversa sem sair da atual nem perder o rascunho.
Para devolver a conversa à ordem por data, use **Desafixar** no mesmo menu.

## Organizar conversas em pastas e favoritas

No histórico, abra **⋯ → Organizar…** na conversa desejada. Escolha uma pasta
existente ou digite um nome de até 60 caracteres. Marque **Favorita** se quiser
encontrá-la pelo botão de estrela. Clique em **Salvar**. Você pode fazer isso
sem abrir a conversa nem interromper o rascunho atual.

Use o seletor de pastas e a estrela ao lado da busca para filtrar o histórico.
Os dois filtros funcionam juntos com a busca por texto. A estrela filtra as
favoritas e **Fixar** mantém uma conversa no topo da lista.

Cada conversa pode ficar em uma pasta. Para movê-la, troque o nome no campo
**Pasta**. Para retirá-la, apague o nome e salve. A lista de pastas reúne os
nomes usados nas conversas abertas e visíveis. Se você mover a última conversa
de uma pasta selecionada, o filtro continua mostrando o resultado vazio até
você escolher outra opção.

O servidor guarda a organização junto à conversa. Ao recarregar a página,
o histórico volta a mostrar todas as pastas. A organização vale para o
histórico comum do perfil e não concede acesso a projetos ou sessões protegidas.

## Exportar uma conversa pelo chat

Abra o histórico e escolha **⋯ → Exportar…** na conversa que deseja salvar.
Confira o título e escolha **Exportar Markdown** para ler o texto ou **Exportar
JSON** para obter os dados da sessão e as mensagens em formato estruturado.
O navegador baixa o arquivo sem trocar de conversa nem incluir rascunhos.

O arquivo contém o histórico salvo no servidor e pode incluir informações
privadas. Confira o conteúdo antes de compartilhar. O download não cria um
link público.

## Consumo por conversa

No chat comum, abra **Consumo** ao lado do seletor de modelos. O painel
mostra as chamadas registradas e os tokens de entrada e saída da conversa,
inclusive após trocar de modelo. Ele consulta os dados persistidos quando
você reabre a conversa e ao terminar um turno. O número de chamadas pode
superar o de mensagens se houver novas tentativas.

O **custo informado** e o **custo estimado** aparecem separadamente em dólares.
Não some os dois valores. Quando faltam preços, o painel identifica os valores
parciais ou mostra que o custo é desconhecido. O preço do catálogo e a
cobrança registrada para o turno são informações distintas.

O detalhe autenticado de uma sessão de modelo em
`GET /api/sessions/{id}` inclui `conversation_usage`. A consulta agrega apenas
as linhas daquela conversa em `session_model_usage` e usa o mesmo cálculo de
`kairos insights`. Sem registros ou com dados inválidos, o campo vale
`null`. Os totais acumulados não medem o saldo da assinatura, a janela de
contexto disponível nem os gastos de um período específico.

## Usar a assinatura do Claude

O Kairos pode responder com a sua assinatura do Claude, pelo Claude Code oficial da
Anthropic. Vem desligado. Para usar:

1. Em **Provedores → Conta Claude**, copie o comando mostrado e rode-o no terminal da
   máquina do Kairos. O login acontece no Claude Code; o Kairos não recebe senha nem token.
2. Volte ao cartão, toque em **Verificar de novo** e em **Usar minha assinatura**.
3. No Chat, escolha um modelo do provedor `claude`.

O cartão e o Chat mostram quanto da sessão de 5 horas e da semana já foi usado. O limite
é o mesmo dos outros aplicativos do Claude, e o teto de gastos do Kairos não se aplica.
A Anthropic pode restringir este uso sem aviso. **Parar de usar** desliga no Kairos e
mantém o login no Claude Code; para sair dele, rode o mesmo comando com `logout` no lugar
de `login`. O backup não inclui esse login: depois de restaurar em outra máquina, entre de novo.

O consumo da conta usada pelos agentes de runtime aparece em **Runtime → Conta OpenAI**.
O da conta ChatGPT do Chat fica no site da OpenAI, pelo link **Gerenciar uso**.

## Limite de gastos

Em **Ajustes → Gastos** ficam o gasto de hoje e do mês e os dois limites, em dólares.
Eles valem para modelos cobrados por uso no Chat, na Assistente Central, nos
agendamentos, nos canais e no terminal. Ao atingir um limite, o Kairos não chama o
modelo e explica o motivo; a partir de 80%, o Chat avisa. Modelos gratuitos, locais e
contas de assinatura continuam funcionando.

Provedores que cobram sem informar o preço ficam bloqueados até você liberá-los na
mesma tela. O gasto deles não entra no total. O Chat protegido e os agentes de runtime
não passam por este limite.

## Terminal

```bash
kairos chat --session homologacao "olá"
kairos chat --session homologacao --provider openrouter --model openrouter/free "olá"
kairos chat --session homologacao --json "resuma a conversa"
```

`--json` produz NDJSON no protocolo v1, igual ao WebSocket. Não inclua chaves em
argumentos de linha de comando.

## Verificação e deploy

Sem consumir créditos:

```bash
uv run pytest -q --deselect tests/test_container.py::RealImageTests
npm --prefix web test
npm --prefix web run typecheck
docker compose config --quiet
curl -fsS http://100.87.25.101:9119/api/health
```

Uma chamada real só deve ocorrer com credencial configurada e autorização
explícita. Antes do deploy, registre commit, imagem, saúde e estado do cofre sem
copiar identificadores sensíveis.

## Backup e rollback

Preserve o volume `kairos-data`, o arquivo de passphrase administrado e o
`web-token`. Nunca execute `docker compose down -v`.

A primeira abertura do banco nesta versão cria `session_organization` e
migra o schema de 21 para 22. Antes da atualização, interrompa as gravações
e valide um [backup consistente](guia-cli-comandos.md) do perfil e do banco.
O cliente anterior recusa o schema 22. Para voltar a ele, preserve também o
estado mais recente e restaure o conjunto compatível anterior à migração em
ambiente isolado. Confira os dados e trate as gravações posteriores ao backup
antes de trocar o volume. Não edite a versão do schema manualmente.

Após voltar a versão, valide saúde, acesso ao banco e
`kairos auth vault-status --json` antes de reabrir o Chat.

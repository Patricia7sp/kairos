# Decisões de reconstrução — Kairos

Registro das divergências deliberadas em relação ao legado. Cada entrada
nomeia a tarefa que a produziu e a evidência que a justifica.

## Agent Runtime — host compartilhado

### D-AR.1 — O cliente nunca inicia o host

Cada `KAIROS_HOME` canônico possui no máximo um host de runtime, protegido por
`run/runtime.lock`. Web e CLI usam conexões separadas em `run/runtime.sock` e
fecham apenas seus clientes; o subprocesso Codex e os turnos pertencem ao host
explicitamente iniciado. A configuração ausente ou `enabled: false` mantém um
host ocioso somente para status, evitando ciclos de restart sob supervisão.

### D-AR.2 — O lock acompanha o subprocesso

O host conserva o descritor original do `flock` e entrega um `dup` ao
supervisor, que o herda no App Server e só o fecha após reap confirmado. Assim,
uma morte abrupta do host não permite outro App Server enquanto o filho antigo
continuar vivo. Socket, diretório e lock recusam symlinks, tipos inesperados ou
outro proprietário.

### D-AR.3 — Recuperação fecha a fronteira de despacho

O monitor marca o host indisponível e fecha um gate sincronizado com o limite
entre lease, journal e `turn/start` antes de reiniciar o App Server. A pausa só
termina depois que os runners da geração morta, inclusive os que já estão
registrando perda, ficam quiescentes. Entradas `queued/not_sent` permanecem
duráveis sem envio até `recover()` terminar e o host reabrir o gate. Assim, a
recuperação não pula runners antigos em memória nem readmite trabalho cedo.

## Providers e Chat — runtime canônico

### D-PC.1 — Web e CLI usam uma única execução

`InteractionService` é a única fronteira de execução de turnos. A SPA e o
terminal somente traduzem envelope e eventos v1; seleção, credencial,
persistência, retry, usage e custo não são reimplementados nas superfícies.

### D-PC.2 — O frontend herdado saiu do runtime

A SPA principal já cobre Chat, Modelos e Provedores. `/legacy` responde 404 e
os adapters antigos foram removidos; o facade `ProviderManager` permanece
somente para converter catálogo a consumidores externos antigos.

### D-PC.3 — O wheel descobre subpacotes

Setuptools usa descoberta `kairos*` e inclui os arquivos da SPA como package
data. Isso impede que adapters, repositórios ou a interface desapareçam do
wheel enquanto a imagem Docker continua funcionando por copiar a árvore.

---

## Tarefa 01 — Schema do Banco de Dados

### D-01.1 — `gateway_routing` ganha `session_id` com FK

**Divergência.** No legado, o `session_id` ficava enterrado dentro de
`entry_json` e não havia chave estrangeira; `session_key` órfão era possível.

**Por quê.** A relação é **N:1** — `session_key` é identidade de
*roteamento*, `sessions.id` é identidade *durável*. Foi essa relação, e o
fato de o banco não a enxergar, que produziu o bug #64934: os guards eram
chaveados pela coluna da esquerda enquanto o transcript pertence à do meio,
e `switch_session()` torna a relação N:1 — nenhum guard por chave de
roteamento vê a colisão.

**A regra que fica verificável.** Sempre que uma relação N:1 separa a chave
de coordenação da chave do dado, **o lock tem que estar do lado do dado**.
`session_turn_leases.conversation_id` referencia `sessions.id`, e há teste
provando isso (`test_lease_de_turno_e_chaveado_pela_identidade_duravel`).

Origem: `_reversa_sdd/erd-complete.md` §2 e §6; decidido em 2026-08-23.

### D-01.2 — `SCHEMA_VERSION` do Kairos começa em 1

**Divergência.** O plano diz "schema v26". O legado chegou ao 26 por 26
migrações sucessivas; o Kairos nasce com a **forma final** delas.

**Por quê.** Herdar o número 26 sem herdar as 26 migrações seria mentir
sobre o histórico do banco e quebraria qualquer migrador futuro, que
esperaria encontrar 25 degraus atrás. `LEGACY_SHAPE_VERSION = 26` registra a
correspondência para rastreabilidade.

### D-01.3 — Índice CJK é opcional e falha-aberto

`initialize_schema(cjk=True)` só deve ser chamado quando a extensão nativa
`fts5_cjk` (Tarefa 04) estiver carregada. Sem ela, a busca degrada por
FTS5 base → trigram → `LIKE`. Um índice ausente reduz a qualidade da busca;
**nunca** derruba o agente.

### D-01.4 — `PRAGMA foreign_keys=ON` é herança, não mudança

O ERD marcava com 🔴 que o PRAGMA "não foi confirmado" no `state.db`
principal. **Verificado em 2026-08-23: está ligado** — `hermes_state.py:3430`
e `:4182`, e a migração de schema o desliga numa janela controlada e o religa
depois (`hermes_state_schema.py:737-811`). O 🔴 era lacuna de documentação,
não defeito. O Kairos herda o comportamento; sem ele, as FKs declaradas
seriam decorativas, porque o SQLite mantém o pragma OFF por padrão e por
conexão.

### D-01.5 — Timeout de conexão curto, por desenho

`connect(timeout=1.0)`. O handler de ocupado embutido do SQLite usa
escalonamento determinístico que produz efeito comboio sob concorrência
alta. A paciência real é da escada de retry com jitter da camada de
aplicação (unit `hermes-state`, T-13), não deste timeout.

### D-01.6 — Suíte em `unittest`, executável por `pytest`

A suíte é escrita em `unittest` da biblioteca padrão, e `pytest` a executa
sem alteração — ambos verificados, 18/18 nos dois. A escolha não é sobre
preferência de framework: um conjunto de testes de schema não deve depender
de terceiros **para existir**. `pytest` entra pelo relatório, não pela
capacidade de rodar.

### D-01.7 — Toolchain fixada em Python 3.11 via `uv`

O host tem Python **3.14.4**; o legado fixa **3.11**. Reconstruir contra 3.14
enquanto as specs descrevem comportamento observado em 3.11 introduziria uma
variável que nenhuma spec cobre. O projeto passa a provisionar o 3.11 pelo
`uv` (`.python-version`, `uv.lock`), independente do interpretador do sistema.

Nota de ambiente: a máquina não tinha `pip`, `venv`, `uv` nem `pytest`, e
`sudo` exige autenticação interativa (logo, `apt` está fora). O `uv` resolve
tudo sem privilégio, instalando em `~/.local/bin` — por isso é ele a
dependência de entrada do projeto, e não o gerenciador de pacotes do sistema.

---

## Tarefa 02 — Entidades de Domínio

### D-02.1 — Regras de runtime e regras de processo ficam separadas

Dos 7 grupos de `domain.md` §2, nem tudo é comportamento de software.
*"Reject PRs that tell users to set X in your .env"* e *"menus interativos de
CLI devem usar curses"* são instruções para quem revisa código.

`kairos_domain/rules.py` registra **todas** as ~45, classificadas em
`RUNTIME` e `PROCESS`. As de runtime apontam para a função que as impõe; as
de processo apontam para `docs/rubrica-de-contribuicao.md`. Um teste garante
que os dois conjuntos são não-vazios e que somam o total.

O motivo de não codificar as de processo: nenhuma execução as exercitaria, e
o teste correspondente só provaria que uma constante existe. Registrá-las
mantém a contagem dos 7 grupos auditável sem produzir código falso.

### D-02.2 — `Platform` tem 24 membros, não 23 — e resolve plugins dinamicamente

A spec (`data-dictionary` §2.1) diz *"23 valores"* e então **lista 24**. A
contagem está errada; a lista está certa. Verificado em
`gateway/config.py:317-341`.

Mais relevante: a spec **omitiu** o mecanismo. O enum define `_missing_()`,
que cria membros dinâmicos sob demanda — `Platform("irc")` funciona sem
alterar o núcleo, e o membro fica cacheado para que a comparação por
identidade permaneça estável. É a Lei 2 aplicada ao enum: plataforma de
plugin não exige mudança no core. Reproduzido, com `is_builtin` distinguindo
os dois casos.

### D-02.3 — O registro de invariantes nomeia quem ainda não impõe

`kairos_domain/invariants.py` lista os 15 com o local de imposição:
`DOMAIN` (aqui, com teste), `SCHEMA` (Tarefa 01) ou `DEFERRED` (unit futura).
Hoje são **9 impostos e 6 diferidos** (1, 6, 11, 12, 13, 14), e há um teste
que fixa esse conjunto — se ele crescer, houve regressão.

A alternativa seria não registrar os diferidos, e aí um invariante sem dono
desapareceria em silêncio.

### D-02.4 — `Message` recusa o estado impossível na construção

`active=1` **e** `compacted=1` não é um estado válido — significaria estar no
contexto do modelo e arquivada por compressão ao mesmo tempo. O construtor
levanta, em vez de deixar `visibility` escolher arbitrariamente. As três
visibilidades ficam sendo de fato três.

### D-02.5 — Alternância de papéis isenta `tool`

`check_role_alternation` não conta mensagens de papel `tool`: uma chamada do
assistente pode produzir vários resultados em sequência, e isso é a forma
normal do protocolo. Aplicar a regra literalmente reprovaria histórico
válido.

---

## Tarefa 03 — Máquinas de Estado

### D-03.1 — A máquina de aprovação de comando ganha o estado `never`

`state-machines.md` §10 traz a nota: *"COLAPSO SEMÂNTICO: o ACP oferece deny
E deny_always, mas o Hermes só tem 'deny' — NÃO existe negação permanente."*

**A nota está errada, e é a mesma afirmação já corrigida em G-22.**
`approvals.deny` existe (`tools/approval.py:623-651`), é editável pelo usuário
em `config.yaml`, e fica **acima** do bypass de yolo na cadeia de 7 camadas
(`hermes_cli/approvals_test.py:1-30`). A spec repete o erro em dois lugares:
aqui e em `gaps.md` G-22.

Coerente com a decisão de `questions.md#pergunta-12`, a máquina do Kairos tem
`never` como estado próprio, distinto de `deny`.

### D-03.2 — A máquina de aprovação de edição reflete o piso de workspace

`state-machines.md` §11 desenha `policy=session → auto_aprovado` sem
qualificação de caminho. Pela decisão de `questions.md#pergunta-11` (G-16), o
workspace vira **piso**: a transição para `auto_aprovado` exige estar dentro
dele, e caminho externo vai para `pergunta_sempre` em qualquer política.

### D-03.3 — O despacho da aprovação de edição é um estado, não duas setas

A spec desenha **dois** pontos de entrada (`[*] --> bypass` e
`[*] --> avaliando`). Isso deixou `bypass` inalcançável, e o validador da
primitiva pegou — foi o primeiro erro que ele encontrou.

Na verdade é um ponto de entrada só, seguido de uma decisão: *o ContextVar
está ligado?* Modelado como estado `despacho`, a decisão fica visível em vez
de escondida numa seta. Para CLI, gateway e cron a guarda é **inexistente**,
não "permissiva" — distinção que importa ao auditar quem é protegido por ela.

### D-03.4 — 13 entidades, 14 objetos de máquina

A tabela-resumo (§15) lista 13 entidades com estado. São 14 objetos porque a
delegação assíncrona tem **dois eixos ortogonais** (`state` e
`delivery_state`) que evoluem independentemente — uma delegação pode estar
`completed` na execução e `pending` na entrega, que é exatamente o gap que o
ledger de obrigação existe para cobrir.

A linhagem de sessão (§2) não vira máquina: é classificação de parentesco,
não ciclo de vida, e vive em `Lineage` desde a Tarefa 02.

### D-03.5 — Transição não declarada é recusada por construção

A primitiva (`statemachine.py`) valida na construção — estado inalcançável,
beco sem saída não declarado terminal, transição citando estado inexistente,
saída a partir de terminal — e `transition()` é o ponto único por onde
qualquer mudança passa. Uma cadeia de `if` deixaria a transição não prevista
cair num `else` silencioso; aqui ela levanta, e a mensagem lista os alvos
válidos.

Isso é o que dá ao invariante 7 (terminais do ledger são imutáveis) uma
segunda imposição, independente da de `scheduling.assert_terminal_immutable`.

---

## Tarefa 04 — native (`fts5_cjk`)

### D-04.1 — A lacuna 🟡 da spec foi fechada lendo a fonte

`native/requirements.md` marcava 🟡: *"O conteúdo de `fts5_cjk.c` (9,6 KB) não
foi lido linha a linha — as faixas exatas de codepoint tratadas como CJK não
foram extraídas."*

São **12 blocos**, agora documentados no próprio C:

| Bloco | Faixa |
|---|---|
| Sílabas Hangul | `AC00..D7A3` |
| Hangul Jamo | `1100..11FF` |
| Hangul Jamo compat | `3130..318F` |
| Hangul Jamo ext-A | `A960..A97F` |
| Hangul Jamo ext-B | `D7B0..D7FF` |
| Ideogramas CJK unificados | `4E00..9FFF` |
| CJK ext A | `3400..4DBF` |
| Ideogramas CJK compat | `F900..FAFF` |
| CJK ext B..F, compat sup | `20000..2FA1F` |
| Hiragana | `3040..309F` |
| Katakana | `30A0..30FF` |
| Katakana fonético ext | `31F0..31FF` |

Hangul aparece **cinco vezes** porque o coreano moderno usa sílabas
pré-compostas enquanto texto decomposto, teclados e dados legados usam Jamo —
tratar só as sílabas deixaria de fora exatamente o material mais irregular.

### D-04.2 — A marca d'água é uma FRONTEIRA, não um progresso

O bug mais instrutivo da tarefa, encontrado por um teste que falhou com
`constraint failed`. A divisão de trabalho é:

```
id  >  high_water   →  responsabilidade do GATILHO (ao vivo)
id  <= high_water   →  responsabilidade do BACKFILL
```

O gatilho de INSERT do schema consulta `fts_cjk_rebuild_high_water` e só
indexa **acima** dela. A marca não é "até onde o backfill chegou" — é a
fronteira fixa entre os dois, definida no instante em que o índice nasce
sobre um banco populado.

Eu havia implementado a marca como cursor de progresso, o que fazia o backfill
reindexar exatamente as linhas que o gatilho já inserira. O avanço passou a
ser rastreado por um **cursor separado** (`fts_cjk_rebuild_cursor`).

Num banco vazio a fronteira fica em `-1`, o gatilho cobre tudo e não há
backfill. Num banco populado, `ensure_cjk_index` fixa a fronteira no maior id
existente, e daí em diante os dois caminham sem se cruzar. Há teste para
exatamente esse cenário.

### D-04.3 — O build vendorizado foi exercitado de verdade

Este host **não tem** `/usr/include/sqlite3ext.h`, então o caminho de RF-03
não é hipotético: a compilação usou `vendor/` e passou com `-Wall -Wextra`
sem warnings. Há um teste que afirma a ausência do header do sistema antes de
concluir que o build vendorizado funcionou — se alguém instalar
`libsqlite3-dev` na máquina, o teste avisa que o requisito deixou de ser
exercitado ali, em vez de passar por engano.

### D-04.4 — Testes que dependem da extensão são pulados, não falhados

`@requires_ext` pula quando o `.so` não compila. Isso não é conveniência: é
o comportamento sob teste. A extensão é opcional, e uma suíte que falhasse
sem ela afirmaria o contrário do RF-12.

Os testes de degradação (`DegradationTests`) rodam **sempre**, inclusive o de
`.so` inválido — carregar lixo não pode levantar.

### D-04.5 — Override de caminho quebrado não cai no padrão

`KAIROS_FTS5_CJK_SO` apontando para caminho inexistente devolve `None`, em vez
de silenciosamente usar `~/.kairos/lib`. Um override quebrado é erro de
configuração e deve aparecer; contorná-lo faria o operador acreditar que está
usando um `.so` que não está.

---

## Tarefa 05 — hermes-state

### D-05.1 — Correção da Tarefa 01: WAL é condicional

A Tarefa 01 aplicava `PRAGMA journal_mode=WAL` incondicionalmente. A spec
(§1) é explícita: **WAL é condicional, não obrigatório**. Ele exige memória
compartilhada e falha em NFS, em alguns FUSE e em montagens de rede — casos
reais, não exóticos: `state.db` num home montado por rede é comum em ambiente
corporativo.

`apply_wal_with_fallback` cai para `DELETE` (o default pré-WAL), que degrada a
concorrência mas mantém a durabilidade. E não insiste: flipar `journal_mode`
com outras conexões abertas é caminho conhecido de corrupção.

### D-05.2 — Bug de trigger encontrado só agora: FTS standalone vs external-content

Os triggers de `messages_fts_trigram` e `messages_fts_cjk` usavam o comando
`INSERT INTO t(t, ...) VALUES('delete', ...)`. Esse comando **só existe para
tabelas external-content ou contentless**. As duas são **standalone**, e numa
standalone ele devolve `SQL logic error`.

Só `messages_fts` é external-content (`content='messages'`) e podia usá-lo.

O bug atravessou as Tarefas 01 e 04 porque nenhuma das duas suítes fazia
`UPDATE` numa linha de `messages` — e o trigger de update é o único caminho
que exercita a remoção. Apareceu na primeira compactação, que é justamente um
`UPDATE` em massa.

### D-05.3 — A instrumentação de contenção entrou junto com a escada (T-13)

Conforme `questions.md#pergunta-9`. Três orçamentos, e a ordem entre eles
codifica o custo da falha:

| Orçamento | Paciência | O que custa falhar |
|---|---:|---|
| `activity` | 0,5 s | Nada — a próxima janela repete |
| `routine` | 20 s | Atraso de UI/background |
| `transcript` | 60 s | **O turno do usuário** |

`gaveup_total` do orçamento `transcript` é o número que mais importa:
diferente de zero significa turno destruído por banco ocupado.

Duas escolhas de medição que valem registro. **Esperas bem-sucedidas também
são registradas** — medir só as falhas esconderia a degradação progressiva
que as antecede. E as amostras de percentil usam janela deslizante, para que
um processo de longa vida não tenha o p99 dominado pela primeira hora de
uptime.

### D-05.4 — A paciência é por tempo, com jitter, e o `busy_timeout` é curto

`BUSY_TIMEOUT_MS = 1000`, deliberadamente baixo. O handler de ocupado embutido
do SQLite usa escalonamento determinístico, o que sob concorrência alta faz
vários escritores acordarem juntos — efeito comboio. A paciência real fica na
camada de aplicação, com jitter aleatório que os escalona naturalmente.

E é por **tempo**, não por tentativa: um orçamento contado em tentativas perde
a corrida contra um checkpoint TRUNCATE ou um VACUUM de processo irmão, e a
falha aparece como turno destruído mesmo com o banco saudável e apenas
ocupado.

### D-05.5 — A linhagem de compactação e seus três filtros negativos

A spec chama de *"a regra de negócio mais valiosa da unit"*, e registra que
**estava ausente** da própria versão anterior dela. A CTE recursiva só sobe
enquanto quatro condições valem: pai encerrado por `compression`, e o filho
**não** sendo branch, **não** sendo delegação e **não** tendo `source='tool'`.

Sem os três filtros negativos, um branch arrastaria a conversa de onde
ramificou e uma delegação arrastaria a do pai que a despachou — em ambos os
casos o usuário veria, no próprio transcript, falas que nunca fez. Há um teste
por filtro.

Acrescentei um teto de profundidade (`MAX_LINEAGE_DEPTH = 1000`): uma linhagem
legítima tem dezenas de degraus, e milhares indicam ciclo por corrupção — a
CTE giraria até estourar memória.

### D-05.6 — A posse do lock é verificada dentro da transação de commit

Entre adquirir o lock de compactação e chamar `archive_and_compact` passou uma
**chamada de LLM inteira**. O lease pode ter expirado e sido tomado nesse
intervalo. Verificar fora da transação deixaria uma janela de corrida do
tamanho da sumarização.

### D-05.7 — Contabilidade coalescida, com devolução à fila em falha

Streaming produz dezenas de deltas por turno. Um `UPDATE` por delta faria da
contabilidade — que é acessória — a principal fonte de contenção no
`state.db`, exatamente quando o turno precisa gravar o transcript.

Se o flush falha, o lote **volta para a fila**: contabilidade perdida é
irrecuperável, e uma falha transitória não deve custar os números do turno.
`drain_at_exit` engole exceção de propósito — no encerramento não há para
quem propagar.

### D-05.8 — A busca tem quatro degraus, independentes entre si

FTS5 base → trigram → bigrama CJK → `LIKE`. Cada um é opcional
**separadamente**: a ausência do trigram não afeta o CJK, e a ausência dos
dois não afeta o índice base. `LIKE` está sempre no fim e nunca é removido —
é o único caminho que existe quando o SQLite foi compilado sem FTS5.

Um índice presente mas inutilizável (corrompido, tokenizador sumido entre a
sondagem e a consulta) cede à rota seguinte em vez de propagar: busca pior é
melhor que busca quebrada.

O `%` e o `_` digitados pelo usuário são escapados no caminho `LIKE` — sem
isso, buscar `%` casaria tudo.

---

## Tarefa 06 — i18n

### D-06.1 — G-30 era falso: os gates de paridade existem, e são dois

A lacuna afirmava que o *"keep keys in sync"* era convenção de cabeçalho sem
teste. **É falso.** `tests/agent/test_i18n.py` traz dois gates parametrizados
sobre todos os idiomas, e o CI roda a suíte inteira em fatias:

1. **Chaves**, nos **dois sentidos** — reprova a que falta e a que sobra. Só
   o primeiro sentido deixaria passar chave órfã de uma remoção incompleta no
   inglês: nunca aparece na tela, ninguém percebe.
2. **Placeholders** — nenhuma spec mencionava este. Verifica que os tokens
   `{...}` do valor traduzido batem com os do inglês, porque *"a mistranslated
   placeholder would either raise KeyError at runtime or silently drop the
   interpolated value"*. Pega o caso em que a chave existe, o texto está
   traduzido, e mesmo assim o valor some.

A tarefa passou de "adicionar um gate" para "herdar dois". Registrado como
**E-06** na errata; é a **terceira** ocorrência de ausência tratada como fato,
depois do PRAGMA (E-01) e do `approvals.deny` (E-04). Desta vez o gate foi
procurado nos workflows e nos catálogos — não na suíte de testes.

### D-06.2 — `covers` e `intends` são perguntas diferentes

A decisão de G-32 declara cobertura por superfície. Ao implementar o aviso ao
usuário (T-11), apareceu uma ambiguidade que o teste expôs: o aviso olha o que
a superfície **entrega** ou o que **pretende**?

Só "entrega" é honesto. O desktop *pretende* cobrir japonês, mas o catálogo
ainda não existe (Tarefa 19) — dizer que cobre, com respaldo de um arquivo de
declaração, seria mentir com aparência de rigor. `covers()` responde runtime,
`intends()` responde planejamento, e o aviso usa a primeira.

### D-06.3 — Entrega e alvo são campos distintos, para a dívida não sumir

`SurfaceCoverage` tem `locales` (o que existe) e `target_locales` (o que o
legado tinha). Sem os dois, ou o build fica vermelho por conteúdo que ninguém
escreveu, ou a dívida desaparece de vista.

O Kairos entrega **3** catálogos (`en`, `pt`, `es`) contra um alvo herdado de
**17**. Os 14 restantes são trabalho de **tradução humana**, não de
reconstrução de mecanismo — e fabricá-los seria inventar conteúdo que não
posso verificar. Um teste fixa os números para que a diferença permaneça
visível.

### D-06.4 — PyYAML é a primeira dependência do Kairos

O RF-12 diz "não introduzir dependência nova — usa o PyYAML já presente". No
Kairos `dependencies` estava **vazio**, então PyYAML *é* nova.

Adicionada mesmo assim: os catálogos são YAML, e o `config.yaml` — que a
Tarefa 15 vai precisar — também. A intenção do requisito é "não adicione uma
dependência **só** para i18n", e ela é respeitada: a mesma biblioteca serve às
duas coisas.

### D-06.5 — Sufixo regional cai para a base, não para o inglês

`pt-BR` resolve para `pt` quando o catálogo base existe. O legado só compara
com a lista exata. Cair no inglês por causa de um sufixo regional é pior que
mostrar português europeu para um usuário brasileiro.

### D-06.6 — Todo caminho de leitura degrada

YAML inválido, arquivo ausente, catálogo que não é mapa, `config.yaml`
quebrado, parâmetro faltante na substituição — nenhum levanta. É a invariante
da unit levada a sério: uma chave pontilhada aparecendo na tela é feia e
diagnóstica, e infinitamente melhor que um `KeyError` no meio de um prompt de
aprovação, que é exatamente quando o usuário mais precisa da interface.

---

## Tarefa 07 — container

### D-07.1 — O shim de exec é uma correção de bug, não uma conveniência

O bug que ele resolve tinha **sintoma contraditório**, e é por isso que era
difícil: os processos supervisionados rodam como UID 10000, mas
`docker exec <c> kairos login` roda como **root** e grava `auth.json` como
`root:root` modo `0600`. A partir daí o gateway responde "authentication
failed" em toda mensagem — **enquanto `docker exec <c> kairos chat -q ping`
continua funcionando**, porque root lê o próprio arquivo. A mesma ferramenta
funciona por um caminho e falha por outro.

O shim fica primeiro no `PATH` e derruba privilégio quando invocado como root.
Custo: um fork extra **só** nesse caminho.

### D-07.2 — A imunidade a `PATH` vem do caminho absoluto, não de sentinela

O shim executa `/opt/kairos/.venv/bin/kairos` por caminho absoluto, de modo
que o segundo salto não pode reentrar nele **independentemente do estado do
`PATH`**. A alternativa comum — uma variável sentinela — falha quando o
ambiente é limpo entre os saltos, que é exatamente o que `/init` faz.

Há um teste que põe um `kairos` hostil no `PATH` e confirma que não há
recursão.

### D-07.3 — Degradar é seguir rodando, e anunciar

O s6-overlay exige ser PID 1. Em Fly Machines, `docker run --init` e algumas
configurações de Nomad/K8s ele nunca será. O dispatcher escolhe o caminho e
**avisa em stderr** que os serviços supervisionados ficam indisponíveis
naquele runtime — mas executa o comando pedido.

Falhar em silêncio seria pior; seguir em silêncio também. O operador precisa
saber por que o dashboard não sobe.

### D-07.4 — A ordem `01 → 015 → 02` é o mecanismo, não erro de digitação

A ordem entre scripts de `cont-init.d` é **lexicográfica**, e é a única
garantia de sequência. `015-supervise-perms` precisa do UID já remapeado pelo
`01`; `02-reconcile-profiles` precisa do `$KAIROS_HOME` já semeado. O `015`
entre `01` e `02` é intencional.

Há um teste que fixa a ordenação — se alguém "corrigir" o `015` para `03`, ele
reprova.

### D-07.5 — O bootstrap não derruba privilégio e não executa o CMD

Duas coisas que o stage2 deliberadamente **não** faz, e ambas por razão:

- **Não derruba privilégio**, porque precisa continuar root para
  `usermod`/`groupmod`/`chown`. A queda acontece por serviço, no `run` de cada
  um.
- **Não executa o CMD**, porque scripts de `cont-init.d` rodam sem argumentos
  — os args do usuário nem chegam ali. É por isso que bootstrap e execução são
  separados, e é o contrato que o shim legado avisa ter mudado.

### D-07.6 — Grep em texto de script casa com o comentário, não com o código

Um teste meu afirmava "o stage2 não usa `s6-setuidgid`" e falhou — porque o
**comentário** que explica por que ele não usa contém a palavra. O teste
afirmava o contrário do que pretendia.

Introduzido `code_only()`, que remove comentários antes de qualquer asserção
de comportamento sobre shell. É uma armadilha genérica: quanto melhor o
comentário explica o que o código *não* faz, mais provável que o grep quebre.

### D-07.7 — O build real achou três bugs que o `--check` não podia achar

`docker build --check` valida a **estrutura** do Dockerfile. Não valida nada
que dependa do sistema de arquivos, de listas mantidas em dois lugares ou do
`PATH` de runtime. Os três bugs mais graves da tarefa só apareceram
construindo a imagem de verdade:

**1. Deriva entre `pyproject.toml` e o Dockerfile.** O `COPY` lista os pacotes
um a um; `kairos_container`, adicionado nesta mesma tarefa, ficou de fora. São
duas listas mantidas à mão, e a deriva é invisível até o `pip install -e .`
falhar. Virou teste: todo pacote declarado precisa ter um `COPY`.

**2. `install` não cria o diretório de destino.** `/opt/kairos/bin`,
`/etc/cont-init.d` e `/etc/s6-overlay/s6-rc.d` não existiam. Erro trivial,
invisível sem executar.

**3. O shim dependia do `PATH` para achar o `s6-setuidgid` — e falhava
exatamente no cenário para o qual existe.** Num `docker exec` cru o `PATH` não
inclui `/command`: quem o semeia é o `/init`, que não roda nesse caminho.
Resultado: o shim caía no fallback e executava **como root**, reintroduzindo o
bug de UID que ele existe para prevenir.

O teste unitário passava porque eu injetava um `s6-setuidgid` stub no `PATH` do
harness. O stub escondia a dependência que era o bug.

### D-07.8 — Não conseguir derrubar privilégio virou recusa, não aviso

Consequência direta do bug 3. A versão anterior avisava em `stderr` e seguia
como root. Isso é **o mesmo bug com passos extras**: ninguém lê o stderr de um
`docker exec ... kairos login`, e o sintoma aparece uma hora depois como falha
de autenticação contraditória.

Agora o shim tenta `/command/s6-setuidgid`, depois
`/package/admin/s6/command/s6-setuidgid`, depois o `PATH`, depois `setpriv` —
e, não conseguindo nenhum, **recusa com exit 77** apontando o opt-out. Falhar
alto agora é melhor que corromper agora e confundir depois. Quem realmente
quer root já tem `KAIROS_DOCKER_EXEC_AS_ROOT=1`.

### D-07.9 — O dashboard pode cair sem derrubar o container

`dashboard/finish` sai com `0`; `main-kairos` **não tem** `finish`. O gateway
define a vida do container, o dashboard é acessório. Foi para poder expressar
isso que o s6 substituiu o tini: um reaper de zumbis não distingue serviço
essencial de acessório.

Confirmado na imagem real: com os dois serviços falhando, o log mostra
`kairos: dashboard encerrou` e o container continua — quem o encerra é o
`main-kairos`.

---

## Fechamento de pendências (antes da Tarefa 08)

### D-X.1 — O registro de invariantes pegou dois apontando para tarefa concluída

Os invariantes **6** e **11** estavam marcados `DEFERRED` para a Tarefa 05 —
que fechou. Dívida invisível: o registro parecia em ordem enquanto ninguém os
havia imposto. É exatamente o que ele existe para pegar, e o mecanismo só vale
se for consultado.

Acrescentado `test_nenhum_invariante_aponta_para_tarefa_ja_concluida`, para a
próxima ocorrência não depender de alguém lembrar de olhar.

### D-X.2 — Invariante 6: a verificação é a imposição

*"Linhas canônicas nunca são modificadas pelo reparo."* `repair_derived_objects`
recria índices FTS, views e gatilhos, e compara a **impressão digital** das
tabelas canônicas antes e depois — levantando se mudou.

Um comentário dizendo "não toque em `messages`" não é imposição. A distinção
importa mais no reparo do que em qualquer outro caminho: um índice corrompido
é reconstruível, o transcript não, e confundir os dois num momento de pânico é
como se perde o dado do usuário.

A impressão digital é `(contagem, max(rowid))` por tabela. Não detecta edição
de conteúdo em linha existente — deliberadamente: o reparo não tem caminho que
faça isso, e um hash de conteúdo custaria varredura completa a cada
verificação.

### D-X.3 — Invariante 11 vive no harness, e ganhou um nível de imposição

É o único cuja violação vem do **teste**, não do código de produção — então a
imposição não pode morar no código de produção. `tests/conftest.py` tem duas
fixtures `autouse`:

1. **Escopo de sessão**: aponta `KAIROS_HOME` para um diretório descartável.
   Cobre o caminho normal.
2. **Por teste**: compara mtime e tamanho do `~/.kairos/state.db` real antes e
   depois. Cobre o resto — caminho absoluto escrito à mão, `Path.home()`
   direto, default que escapou.

`autouse` é essencial: a proteção não pode depender de cada teste lembrar de
pedi-la, porque é o esquecimento que ela cobre.

Introduzido o nível `Enforcement.HARNESS` para distinguir este caso — chamá-lo
de `DOMAIN` seria mentir sobre onde ele é imposto.

---

## CI

### D-CI.1 — Um workflow com jobs por ferramenta

O legado tem 28 workflows porque tem 28 superfícies. Aqui a divisão é por
**ferramenta**, e um job existe quando falha por um motivo distinto dos
outros. Um job a mais que não distingue nada só adiciona espera.

O `image` é separado do `tests` de propósito: uma falha de build não pode se
confundir com falha de lógica no relatório.

### D-CI.2 — Actions fixadas por SHA

Tag é mutável. Confiar nela significa executar código arbitrário do mantenedor
da action a cada push. O legado já faz assim; herdado.

### D-CI.3 — `scripts/ci.sh` existe para o CI não ser ficção

O repositório ainda não tem remoto — o workflow não roda em lugar nenhum.
Sem um espelho local, ter o arquivo seria fingir cobertura.

Vale mesmo depois do remoto existir: descobrir uma quebra no push é um ciclo
de minutos, aqui é de segundos. E o script **pula com aviso** em vez de
silenciosamente quando falta ferramenta — pular calado seria a mesma ficção em
menor escala.

O script é linted por ele mesmo, e não passou na primeira tentativa.

### D-CI.4 — Conjunto de regras deliberado, e cada exceção argumentada

`[tool.ruff.lint.select]` lista famílias escolhidas, não o default inteiro.
Cada `ignore` traz o motivo em uma linha; um ignore sem justificativa é dívida
disfarçada de configuração.

A distinção que guiou o triagem dos 60 achados iniciais:

- **Cosmético** (`I`, `RUF022`, `UP`) → auto-corrigido.
- **Real** (`F401`, `B017`, `RUF012`, `PLW2901`) → corrigido de fato. O `B017`
  era um `assertRaises(Exception)` que passaria até com `TypeError` de
  assinatura errada — o teste tinha deixado de significar o que dizia.
- **Deliberado** (`BLE001`, `S110`, `S311`, `S608`) → `noqa` **por sítio, com
  justificativa**, nunca regra desligada em bloco. Regra de segurança
  silenciada globalmente deixa de proteger o caso que ninguém previu.

### D-CI.5 — Formatador adotado agora, que é o momento mais barato

`ruff format` reformataria 27 arquivos. Inspecionei o diff num arquivo antes
de decidir: mudanças de quebra de assinatura, sem tocar comentários nem
tabelas. Adotado e passa a ser exigido — o custo só cresce com o tempo.

### D-CI.6 — `str, Enum` → `StrEnum`

`UP042`. Além de modernizar para o alvo 3.11, resolve a razão de existir do
helper `_label()` de `statemachine.py`: com `StrEnum`, `str(membro)` já devolve
o valor em vez de `Classe.MEMBRO`. Os 310 testes passaram sem alteração,
incluindo o `Platform._missing_` que cria membros dinâmicos.

### D-CI.7 — O hadolint achou um bug de tamanho de imagem

`DL3046`: `useradd` com UID alto sem `-l` cria entradas em `lastlog`/`faillog`
indexadas por UID, gerando arquivos esparsos de centenas de MB. Corrigido, não
silenciado — e o teste que fixava a string exata do `useradd` quebrou junto,
o que o expôs como específico demais: agora afirma a **propriedade**, não a
ordem das flags.

### D-CI.8 — UI ponta a ponta com Playwright

O job `qa` exercita o que Vitest e TypeScript não verificam sozinhos: a SPA
servida pelo Kairos, o login por cookie, a navegação por teclado e o layout no
Chromium em 390, 900 e 1400 px. O harness sobe Web e broker em loopback e
socket Unix, com `KAIROS_HOME` temporário, autoridade de projetos vazia e
`agent_runtime` desabilitado. Não usa segredos do CI, provedores ou produção.

**Obrigatório para merge e deploy.** Três execuções locais consecutivas, com
um worker e sem retries, passaram nas 42 combinações de rota e largura por
rodada (de 4min04s a 5min30s). Como uma regressão nessa integração pode passar
pelos testes isolados, `qa` entra em `deploy.needs`. O job tem limite de 20
minutos, com até 15 para os testes e margem para instalação e diagnóstico.
No [runner do PR #165](https://github.com/Patricia7sp/kairos/actions/runs/48992811003/job/150691026638),
o job passou em 1min57s, dos quais 1min16s foram de testes.

Reprovam o job as falhas de interação ou montagem, erros de console e de rede,
HTTP a partir de 400, overflow horizontal do documento e violações `serious`
ou `critical` do axe. Candidatos a corte e sobreposição são pistas de revisão:
uma tabela pode rolar dentro do próprio contêiner. O resumo lista os achados;
o resultado dos testes é o do Playwright. Com `CI=true`, o Playwright também
reprova `test.only` para impedir que a seleção de um caso reduza o gate.

Para reproduzir, siga [UI ponta a ponta](../README.md#ui-ponta-a-ponta-playwright).
`scripts/ci.sh` inclui `npm test --prefix qa` no modo completo; pula com aviso
em `--fast` ou se faltarem npm ou `qa/node_modules`. No CI, a instalação do Chromium sempre
verifica as dependências do sistema, inclusive com o navegador em cache.

Se o passo de testes falhar ou for cancelado, inclusive por timeout, o upload
preserva os arquivos disponíveis em `qa/test-results/` por sete dias no artefato
`qa-playwright-<tentativa>`. Baixe e extraia o arquivo na seção **Artifacts** da
execução. Cada largura tem capturas PNG e diagnósticos JSON por rota. Abra o
trace do teste com `npx --prefix qa playwright show-trace caminho/trace.zip`.
O trace pode conter o token descartável daquela execução.

O job `qa` instala as dependências do `uv.lock` com
`--frozen --no-build --no-install-project`. Se faltar uma wheel compatível, a
instalação falha. O harness executa `.venv/bin/python -m kairos_cli.main` na
raiz do checkout para gerar o token e iniciar o broker. A construção do pacote
e o executável instalado continuam cobertos pelos testes de imagem e da CLI.
O job instala as dependências do Playwright com `npm ci --ignore-scripts`
e usa o binário local de `qa/node_modules/.bin`.

### D-CI.SONAR — Análise SonarQube Cloud, advisory e subordinada ao Ruff

O CI mede lint (Ruff), testes e build, mas não enxerga **cobertura em código
novo**, duplicação e complexidade por PR. O SonarQube Cloud entra como
**observabilidade**, não como segundo lint nem gate de vaidade.

O repositório é público, então o produto certo é o **SonarQube Cloud** (plano
gratuito para projetos públicos). **Não** entra servidor self-hosted: o
Community Build analisa só a branch principal (PR/branch é recurso pago), exige
Postgres e upgrade mensal — custo operacional sem retorno.

Decisões que a integração respeita:

- **Ruff continua sendo a autoridade de lint.** O conjunto de regras do
  `pyproject.toml` é deliberado (import tardio `PLC0415`, `E501`,
  `RUF001-003`). O Sonar não reabre esses temas: onde há contraparte Sonar
  confirmada, a regra é silenciada via `sonar.issue.ignore.multicriteria`, com
  o motivo do Ruff citado (começa pelo `python:S103`, espelho do `E501`).
  Silenciar um padrão deliberado é a resposta — nunca "corrigir" o padrão para
  agradar o Sonar.
- **Advisory, nunca gate.** `sonar.qualitygate.wait=false`: o job reporta e
  **não** bloqueia merge, e **não** entra em `deploy.needs`. Ligar um gate
  bloqueante fica documentado, não ativado.
- **Não rodar a suíte duas vezes.** O job `sonar` **consome** o `coverage.xml`
  do job `tests` e o `web/.coverage.vitest/lcov.info` do job `frontend`
  pelos artefatos `coverage` e `coverage-js`. O `npm test --prefix web`
  mede com V8 a SPA em `kairos_web/ui/js/**`. Os caminhos `SF:` são relativos
  à raiz do repositório, mesmo com o Vitest instalado em `web/`.
- **Cobertura inclui subprocessos.** 44 dos 210 arquivos de teste spawnam
  processos; sem instrumentar o filho o número sairia artificialmente baixo.
  O `coverage` (>=7.13) instala um `.pth` permanente que chama
  `process_startup()` quando `COVERAGE_PROCESS_START` está no ambiente — não há
  enabler manual. (`scripts/coverage-enable-subprocesses.py` foi cogitado e
  **descartado**: o `.pth` nativo o tornaria redundante e instrumentaria o
  filho duas vezes. Divergência registrada na spec.)
- **Sem token, sem scan — nunca finge.** PR de fork não recebe `SONAR_TOKEN`.
  O passo é condicional e, sem token, o job passa sem scanear, com mensagem
  explícita de que a análise foi pulada. Nunca reportar sucesso de análise que
  não ocorreu.
- **Destino local explícito (29/10/2026).** Um token herdado não solicita
  exportação. `scripts/ci.sh` pula o scan por padrão; `--sonar-pr N` seleciona
  um PR da branch de origem, e `--sonar-main` exige a branch `main`. O checkout
  deve estar limpo, com branch/commit observáveis e metadados Git da própria
  raiz analisada. Os argumentos vinculam destino e SHA; token continua no
  ambiente. Recusa ou erro do scanner permanece falha, sem afetar a detecção
  automática do job remoto. Isso corrige o envio local sem escopo observado
  durante a validação do PR #123.
  Na revisão de 31/10, o contrato foi fechado para recusar overrides ambientais
  de árvore, metadados ou índice (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`,
  `GIT_INDEX_FILE`). Comparar apenas a raiz informada pelo Git permitia vincular
  bytes locais ao SHA de outro repositório. Worktrees vinculadas são descobertas
  normalmente pelo próprio `.git`, sem esses overrides.
- **Sinal para humano, não para loop.** Cobertura do Sonar é sinal para
  revisão; não é alvo de otimização por agente autônomo — perseguir o número
  produz teste de fachada.

Para confirmar a análise, confira a revisão e o Quality Gate no SonarCloud.
Em PR da SPA, verifique a importação do LCOV no log do scanner e a cobertura
de `kairos_web/ui/js` no painel. O sucesso do envio não comprova aprovação.

---

## Tarefa 08 — tools

### D-08.1 — A ordem das camadas de aprovação é a política (T-27)

`resolve()` é o **ponto de entrada único**, e isso é o desenho, não
conveniência. Expor as camadas individualmente permitiria a um chamador
consultá-las fora de ordem — e um `if allowlist: allow` escrito antes do
`user_deny` em qualquer lugar do código anularia a camada 4.

A propriedade que não pode se perder, com teste que a fixa:

```
4. approvals.deny    ← ACIMA do bypass
5. yolo / mode=off   ← ABAIXO da negação do usuário
6. command_allowlist
```

**`--yolo` amplia o que é permitido e nunca alcança o que foi proibido.**
`Layer` é `IntEnum` justamente para que a ordem seja comparável em teste, e
`Decision.bypassable` expõe a propriedade sem que o chamador precise conhecer
os números.

### D-08.2 — As duas camadas veem exatamente as mesmas variantes

A desofuscação (`detection_variants`) alimenta tanto o `approvals.deny` quanto
a detecção de padrão perigoso. Se divergissem, a ofuscação viraria caminho de
contorno de uma e não da outra — a pior combinação possível, porque criaria a
impressão de proteção onde ela é seletiva.

`r\m -rf /`, `g\i\t st""atus` e `rm${IFS}-rf${IFS}x` recebem o mesmo veredito
das formas simples.

### D-08.3 — A mensagem de recusa fala com o modelo, não com o humano

*"NÃO tente de novo nem reformule o comando; o usuário o proibiu
explicitamente."* Uma recusa genérica inicia uma busca por sinônimo: o modelo
tenta `unlink` depois de `rm`, `python -c "os.remove"` depois disso. A recusa
precisa **encerrar a tentativa**.

### D-08.4 — Allowlist e blocklist, cada uma onde faz sentido

Sandbox por **allowlist** (7): ferramenta nova nasce invisível até alguém
decidir o contrário. Uma blocklist esqueceria o que ainda não existe.

Delegação por **blocklist** (5): o subagente é o mesmo agente com menos
autoridade, então herdar tudo menos exceções nomeadas é o default correto. E
cada exceção carrega o **motivo** — é o que impede a lista de virar folclore,
e `delegate_block_reason` devolve o motivo em vez de um booleano porque sem
ele o modelo tenta por outro caminho achando que foi acidente.

Ambas `frozenset`: política mutável em runtime não é política, é sugestão.

### D-08.5 — Requisito não atendido OMITE a ferramenta

Um schema que o modelo pode chamar e que sempre erra é pior que ferramenta
ausente: ele tenta, falha, e tenta de novo achando que errou os argumentos.
E um requisito que **levanta** conta como não satisfeito — propagar
transformaria a montagem do prompt inteiro em falha por causa de uma sonda de
ambiente.

### D-08.6 — Correção de spec: o critério de paralelizabilidade existe

A unit marcava 🔴: *"o critério que decide quais ferramentas de um lote são
paralelizáveis não foi localizado"*. Ele existe, em
`agent/tool_dispatch_helpers.py:44-73` — a busca anterior olhou `tools/`, e
ele mora em `agent/`.

São quatro classes, e a terceira é a interessante: **arbitragem por
sobreposição de caminho**. Leitores compartilham subárvore entre si; um
escritor conflita com qualquer reserva sobreposta. A razão está no próprio
código: impedir que um `search_files`/`read_file` em lote observe estado
**pré-mutação** quando o modelo os agrupa junto com o `patch`/`write_file` de
que dependem — *"the classic same-block write→read race"*.

### D-08.7 — Dois testes meus afirmavam a propriedade errada

Ao testar a segmentação, assumi que "ordenado" significava "segmentos
separados". Não significa: trechos sequenciais adjacentes são **fundidos**, e
a fusão preserva a ordem. A propriedade real é **não estarem na mesma corrida
paralela**, e virou o helper `assert_ordenados`.

O segundo era mais sutil: misturei caminho absoluto no corpo do patch com
caminho absoluto no leitor, sem perceber que cabeçalhos de patch são
**relativos à raiz do repositório**. O teste realista usa a forma relativa nos
dois lados. E acrescentei o caso complementar: o leitor do `path=` obsoleto
**não** deve ser ordenado atrás, porque o patch não toca aquele arquivo.

### D-08.8 — O teste de deriva do Dockerfile funcionou

`kairos_tools` entrou no `pyproject` e não no `COPY`. O teste criado na
Tarefa 07 — depois de o build real pegar exatamente isso com
`kairos_container` — reprovou sozinho, antes de qualquer build. É a diferença
entre aprender com um bug e prevenir o próximo.

---

## Tarefa 09 — skills

### D-09.1 — A política de divergência não é decisão nova: é herança

`questions.md#pergunta-8` registrou *"a edição local vence e a sincronização
apenas avisa"* como **decisão de produto do Kairos**, com a ressalva de que o
comportamento do legado "não foi lido".

Foi lido agora, e **o legado já faz exatamente isso**. A docstring de
`tools/skills_sync.py:12-20` descreve a política letra por letra: *"If bundled
changed and user copy differs: user customized it → SKIP"* e *"DELETED by
user: respected, not re-added"*.

A resposta não muda; a **natureza** muda — de "decisão a tomar" para
"mecanismo existente a preservar". A diferença importa: reproduz-se algo
testado em vez de inventar.

### D-09.SYNC — Categorias do bundle preservam o nome instalado

**Referências:** `_reversa_sdd/skills/requirements.md`, organização e índice;
`_reversa_sdd/skills/design.md`, estado interno do manifesto; D-09.1–D-09.4.

O sync descobre `NOME/SKILL.md` e `CATEGORIA/NOME/SKILL.md`, instalando ambos
no formato plano `<home>/skills/NOME`. Não há precedência silenciosa para
colisões: nomes duplicados recusam o bundle. A captura por descritores sem
seguir links valida os arquivos antes de qualquer alteração no destino;
anexos são copiados e não executados. Hashes de origem continuam cobrindo os
nomes relativos e bytes de todos os arquivos, preservando o manifesto v2.

Uma skill local sem entrada no manifesto é trabalho do usuário e não pode
ser sobrescrita por um novo bundle. Edições, exclusões, migração v1 e opt-out
mantêm suas regras. Cópias preparadas e originais guardados permitem reverter
o lote em falhas observadas antes do commit do manifesto; não há garantia de
transação após término abrupto do processo ou contra escritores concorrentes.
O temporário do manifesto usa criação exclusiva e substituição atômica.

### D-09.2 — O caso do meio é o inteligente

A lógica de atualização tem três casos, e o segundo é o que faz o mecanismo
funcionar:

1. Bundled casa com o `origin_hash` → pula **sem ler** a cópia do usuário.
2. Bundled mudou **e** a cópia do usuário casa com o `origin_hash` → atualiza.
3. Bundled mudou **e** a cópia difere → preserva e avisa.

A comparação do caso 2 é contra o **hash de origem registrado**, não contra o
bundled atual. Comparar contra o atual não distinguiria nada — e há um teste
para o caso adversarial: o usuário edita para exatamente o conteúdo do próximo
bundled. Contra o atual pareceria "igual"; contra a origem, é edição, e é
preservada.

### D-09.3 — Manifesto v1 migra de forma conservadora

Entrada v1 (sem hash) vira hash vazio, e hash vazio cai no caso 3 —
preservação. Sem conhecer a origem, não há como afirmar que o usuário não
editou, e a suposição segura é que editou.

### D-09.4 — O hash cobre o diretório, não só o `SKILL.md`

Uma skill é um diretório: `SKILL.md` mais `references/`, `scripts/`,
`templates/`. Hashear só o `SKILL.md` deixaria a edição de um script passar
por "inalterada" e ser sobrescrita.

### D-09.5 — O limite de 60 caracteres é funcional

`SKILL_PROMPT_DESC_LIMIT = 60`. O índice de skills é carregado em **toda
sessão** e trunca a descrição; o que passa é cortado em silêncio e **a skill
nunca roteia**, porque o modelo decide carregá-la a partir da versão truncada.

Uma descrição de 80 caracteres não produz um índice feio: produz uma skill que
nunca é usada. A mensagem de erro diz isso, e diz quantos caracteres sobraram.

### D-09.6 — `author` nunca vem do ambiente

Nem de login, nem de git config. Skills são compartilhadas e publicadas, e um
nome vindo dali seria *"a privacy leak the user never opted into"*. Ausente é
ausente — o validador aceita `None` e recusa string vazia.

### D-09.7 — A quarentena é etapa obrigatória, não gatilho de suspeita

Download → quarentena → scan → instalação, sem caminho alternativo. Uma
quarentena condicional só protege contra o que a condição prevê.

Três defesas, cada uma cobrindo o que a outra não cobre:

- **Nome de arquivo dentro do bundle é entrada não confiável** — um
  `../../.bashrc` escaparia antes de qualquer scan, então a contenção acontece
  na **gravação**, não só na promoção.
- **Contenção por caminho resolvido** na promoção — sem `resolve()`, um `..`
  no meio passaria.
- **Symlink rejeitado duas vezes**, no scan e na promoção: entre os dois o
  conteúdo pode mudar. Um link para `~/.ssh/id_rsa` transformaria `skill_view`
  num leitor de arquivo arbitrário.

### D-09.8 — Skill protegida devolve o motivo, não some

`apply_automatic_transitions` devolvia só as transições; o linter apontou um
`try/except/continue` silencioso e tinha razão. Passou a devolver
`PruneResult` com `protected: {nome: motivo}`.

Uma skill que nunca é arquivada e ninguém sabe explicar por que vira mistério
operacional — e o relatório do passe existe exatamente para isso. Uma
protegida também não aborta a poda das demais.

### D-09.9 — A evidência prevalece sobre a declaração

`reconcile_classification` cruza o que o modelo **declarou** absorver com o
que as chamadas de ferramenta **provam**. Divergindo, a evidência vence:
declaração é intenção, chamada de ferramenta é fato.

Mas a divergência **não é descartada** — vai para `discrepancies`. Um modelo
que declara sistematicamente o que não faz é sinal de problema no prompt, e
apagar o sintoma esconderia isso.

### D-09.10 — Correções de spec: dois 🔴 e um 🟡

- **`skills/` vs `optional-skills/`** — são três diretórios: 82 bundled
  auto-semeadas, 117 oficiais não ativadas, e o runtime em `~/.kairos/skills/`.
- **Protocolo de sync** — manifesto v2 `nome:origin_hash`, com auto-migração
  de v1 e os três casos acima.
- **O 🟡 da pergunta 8** — corrigido para herança, ver D-09.1.

---

## Tarefa 10 — plugins

### D-10.1 — G-21 fechado por capacidade declarada, não por convenção

O alerta: o payload de `transform_api_error_classification` pode carregar
*"an unredacted provider error dump"*. No legado o controle existe apenas como
cláusula de docstring — *"callbacks must not log or forward them without
redaction"* — sem barreira técnica nenhuma. Uma convenção documentada protege
contra o descuido honesto e contra mais nada.

**Decisão:** redação é o **default**; receber o dump cru exige
`requires_raw_error: true` no manifesto. A autorização é **por plugin**, não
global — dá para listar quem a pediu, e um plugin curioso instalado ao lado de
um confiável continua vendo o campo redigido.

### D-10.2 — *Run-all*, não *stop-at-first*

`invoke_hook` executa **todos** os callbacks; uma resposta cedo nunca impede
os seguintes. Muitos hooks têm efeito colateral legítimo (telemetria, log), e
curto-circuitar entregaria comportamento que depende da **ordem de
instalação** — que o usuário não controla nem enxerga.

O desempate acontece depois, sobre os resultados, e o perdedor vai para
`skipped` com warning: dois plugins disputando a mesma classificação é
conflito de configuração, e silenciá-lo faria o usuário depurar por
adivinhação.

### D-10.3 — `kind` desconhecido não rejeita o plugin

Coage para `standalone` com warning. Rejeitar quebraria todo plugin escrito
contra uma versão futura com um `kind` novo, e a coerção degrada para o
comportamento **mais restrito**, não para o mais permissivo.

O contraste com `provides_hooks` é deliberado: hook inexistente **é** recusado,
porque um hook que nunca dispara deixa o plugin "instalado e sem fazer nada" —
falha silenciosa em vez de degradação anunciada.

### D-10.4 — Falha suave de requisito de ambiente

Plugin sem a variável vai para `disabled_missing_env` e **continua visível**,
dizendo o que falta. Não é erro de instalação: é configuração pendente, e
omitir o plugin faria o usuário procurar por que ele "não instalou".

### D-10.5 — O dado do plugin mora fora da árvore de instalação

`<kairos home>/plugin-data/<nome>/`, nunca dentro de `plugins/<nome>/`. Aquela
árvore é gerenciada pelo gerenciador: `remove` a apaga e `update` faz git-pull
dentro dela. Dado estacionado ali **morre com o código que o escreveu**, e o
usuário não tem como prever isso.

E `KAIROS_HOME` é resolvido **a cada chamada**: o perfil ativo pode mudar no
meio da vida do processo, e um caminho cacheado escreveria no perfil errado.

### D-10.6 — Aridade não discrimina plugin

Anti-padrão **Won't** de `architecture.md`. Callbacks com assinaturas
diferentes convivem no mesmo hook, e há teste para isso — o despacho passa
`**kwargs` e deixa o callback pegar o que quiser.

---

## Tarefa 11 — providers-gateway

### D-11.1 — `OMIT_TEMPERATURE` é sentinela porque `None` é valor legítimo

`temperature=None` é aceito por alguns provedores, então `if temperature is
None` não distinguiria "não definido" de "explicitamente nulo". E modelos de
raciocínio (`o1`, `o3`) **rejeitam** o parâmetro: a chave precisa **sumir do
corpo**, não ir com valor.

### D-11.2 — Precedência por camada, não por ordem de importação

Last-writer-wins **dentro** da camada; camada mais alta sempre vence. Sem a
ordem por camada, a precedência dependeria da ordem de importação — que muda
com o sistema de arquivos e é impossível de depurar.

### D-11.3 — O `User-Agent` não é telemetria

WAFs de provedor devolvem **403** para o User-Agent padrão do `urllib`. Sem o
header, o provedor parece fora do ar e o erro não diz nada sobre o motivo
real. Vai em toda requisição, montado por `build_request_kwargs`.

### D-11.4 — Os 7 eventos são congelados, e os nomes da spec anterior não existem

`architecture.md` já registrava que a lista antiga (`StreamDelta`,
`ToolCallComplete`, `TurnFinished`…) não corresponde a nada no repositório. Há
teste que reprova se algum daqueles nomes reaparecer.

Todos `frozen=True`: um evento mutável depois de emitido produz corrida entre
consumidor e produtor do stream.

### D-11.5 — `CapabilityDescriptor` declara em vez de sobrescrever

Substitui a herança cega de um `BasePlatformAdapter` com 131 métodos, que a
`architecture.md` marca como violação da Lei 2.

Acrescentei uma coerência que a spec não pedia: `supports_draft_streaming`
exige `supports_edit`. Prometer streaming progressivo sem saber editar produz
uma UI que nunca atualiza — falha silenciosa em vez de erro de configuração.

### D-11.6 — Falha permanente não tem cooldown

O circuit breaker distingue transitório de permanente. Não há espera que
conserte um canal deletado ou um usuário que bloqueou o bot — pôr esses casos
na escada faria o gateway tentar para sempre, cada tentativa consumindo uma
conexão do pool e um slot de rate limit de que a conversa **viva** ao lado
precisava.

E sucesso **zera** o contador: a escada mede falha consecutiva, não acumulada.

### D-11.7 — A obrigação só é quitada pelo adapter

Marcar entregue antes da confirmação seria fingir a entrega. O modo de falha
coberto: um cron job produz resposta, o processo morre antes do envio, e
ninguém percebe — porque não havia registro de que a entrega era devida.

Recuperação exige **prova de morte** (`pid` + `started_at`), a mesma convenção
do cron: o PID sozinho é reciclado pelo SO.

---

## Tarefa 12 — mcp

### D-12.1 — T-24 decidido: as ferramentas de aprovação NÃO são publicadas

O 🔴 pedia uma das duas: implementar IPC real com o gateway, ou não publicar.
**Decidi não publicar.**

O diagnóstico de G-28 já mostrava que `_pending_approvals` nunca é populado e
que `respond_to_approval` é *"best-effort without gateway IPC"*. Publicar
manteria uma ferramenta que devolve `{"resolved": true}` **sem efeito** — e o
projeto já estabeleceu a regra: *uma ferramenta que reporta sucesso sem efeito
é pior que uma ferramenta ausente*. O cliente acredita ter aprovado, e nada
aprovou.

A IPC real é escopo do gateway, não desta unit. `UNPUBLISHED_TOOLS` guarda os
dois nomes **com o motivo**, para que a ausência seja decisão registrada e não
esquecimento.

### D-12.2 — T-21: a ordem entre as duas camadas é o requisito

`MCP_HARD_RESULT_CAP_CHARS = 2_000_000`, **40× acima** do limiar de spillover.
A ordem é o que importa:

- resultado grande **normal** → chega **íntegro** ao spillover (disco + preview)
- enxurrada **patológica** → truncada aqui, com perda

Um teto no nível do spillover seria proteção correta no lugar errado. Há teste
comparando as duas constantes.

O corte é 40% cabeça / 60% cauda porque erro e conclusão vivem no fim da
saída: cortar só a cabeça descartaria justamente a parte que responde.

### D-12.3 — T-24b: a ausência de autenticação fica escrita, e condicionada

O servidor é stdio puro e a fronteira é o SO — quem spawna já tem os
privilégios do usuário, e um token protegeria contra nada, porque quem inicia
o processo pode lê-lo.

`AUTHENTICATION_RATIONALE` registra isso **e** a condição de revisão: se
houver transporte remoto, a decisão precisa ser revista **antes** de o
transporte existir. Há teste que reprova se essa cláusula sumir.

### D-12.4 — T-24c: a armadilha da correção óbvia

O bug (#13414) é o bridge despejar meses de histórico no cliente MCP ao subir.
A correção óbvia — baselinar por marca de tempo de início — **perde a primeira
mensagem de uma conversa nova**, porque a conversa não existia no start e
portanto não tem baseline. É exatamente o caso que mais importa.

Baseline **por sessão**, e sessão desconhecida entrega desde a primeira
mensagem. Há teste para os dois lados.

### D-12.5 — Validação de config nas duas pontas

Formas de abuso são recusadas **no salvamento e de novo no spawn**. Validar só
na gravação protegeria apenas o caminho que passa pela UI — e o `config.yaml`
é editável à mão.

O que se recusa: comando que é um shell (`sh`, `bash`, `powershell`) e
argumento com marcador de shell. Sem isso, uma entrada de config vira execução
de comando arbitrário com a inocência de um campo de texto.

### D-12.6 — Cache corrompido conta como cache ausente

Levantar ao ler um manifesto corrompido impediria o boot por causa de um
arquivo **descartável**. O cache existe para não acordar processos stdio a
cada montagem de prompt; sua ausência custa uma partida, não uma falha.

---

## Tarefa 13 — agent

### D-13.1 — A saída normal não recebe rótulo

`ExitReason` tem 12 valores, todos de saída **antecipada**. O caminho feliz —
resposta sem chamadas de ferramenta — sai com `exit_reason = None`.

É deliberado: o campo existe para explicar por que um turno terminou antes do
esperado. Rotular o caminho comum diluiria o sinal, e todo consumidor teria
que filtrar o rótulo "normal" antes de aprender qualquer coisa.

### D-13.2 — Dois limites independentes, porque se esgotam por motivos diferentes

`max_iterations` é teto absoluto de chamadas — protege contra laço infinito.
`IterationBudget` é consumível — protege contra custo. Um só não bastaria.

E o **estorno** existe porque nem toda iteração chega ao provedor: preflight
abortado ou compressão adiada gastariam orçamento sem gastar chamada, e o
turno morreria antes de fazer o trabalho.

O *grace call* dá uma última chance quando o orçamento esgota, e a flag é
consumida no início da iteração — de modo que o laço saia depois dela,
qualquer que seja o resultado.

### D-13.3 — A invariante de compactação, e por que ela existe

Com `compression.enabled: false`, **nenhum** gatilho automático dispara —
**inclusive os reativos**. Antes da correção (portada de
anomalyco/opencode#30749) o limiar proativo respeitava a configuração, mas um
erro de estouro do provedor ainda comprimia e **rotacionava a sessão em
silêncio**, por cima da escolha explícita do usuário.

A mensagem de recusa dá a saída — `/compress`, `/new`, modelo maior, menos
anexos — porque negar sem alternativa deixa o usuário travado.

Duas isenções, com razões opostas:

- **`/compress` forçado** não é limitado pela configuração: é ação do usuário.
- **Erro de teto de saída** não é estouro de entrada. A recuperação é um retry
  só de `max_tokens`, que não exige compressão nenhuma — e por isso dispara
  mesmo com a compressão desligada.

### D-13.4 — O cliente auxiliar é um roteador, não um modelo

Cinco consumidores compartilham uma cadeia única em vez de duplicar lógica de
fallback. As duas cadeias diferem numa ordem que parece detalhe e não é: na
visão, o **endpoint custom vem depois** do Anthropic, porque ali ele está
reservado a modelos locais (Qwen-VL, LLaVA, Pixtral); no texto, vem antes.

**Codex OAuth nunca entra nas cadeias de fallback.** A OpenAI protege o
endpoint atrás de uma allow-list de modelos não documentada e móvel — *"just
try Codex with a hardcoded model" rots on its own*. Ele entra só como provedor
principal ou por pedido explícito com modelo.

E a guarda `free_only` existe porque fallback silencioso para modelo pago é a
falha que mais surpreende: o usuário não pediu, não viu, e paga.

### D-13.5 — Micro-compactação é opt-in, e o motivo é regra de desenho

A passada **reescreve histórico já enviado**, quebrando o prefixo do
prompt-cache **a cada turno** em vez de numa fronteira episódica. É exatamente
o custo que `proactive_prune_min_reclaim_tokens` existe para amortizar.

`every_n_turns` é travado em ≥ 1 com mensagem explícita: zero significaria
reescrever o histórico continuamente.

### D-13.6 — Invariante 1 fechado

*"O prefixo de cache não muda mid-conversa (exceto compactação)"* passou de
`DEFERRED` para `DOMAIN`, imposto por `compaction_trigger` e
`should_micro_compact`. Restam **3** diferidos, todos de tarefas pendentes.

---

## Tarefa 14 — cron

### D-14.1 — O claim roda antes do efeito colateral, e o escopo é cirúrgico

`claim_dispatch` incrementa `repeat.completed` **antes** de o job rodar, e
persiste na hora. Se o tick morrer no meio — kill, OOM, segfault, hard-timeout
— o dispatch não é perdido: já foi debitado. É o que converte *at-least-once*
em *at-most-times*.

O escopo é deliberadamente estreito (ADR 008, #38758): só `kind == "once"` com
`repeat.times > 0`. Ampliá-lo tornaria **todo** job recorrente sujeito a perder
disparos por crash — trocaria um problema raro por um comum.

E o catch-up **consome uma unidade**: sem isso, um job `once` atrasado
disparia sem debitar nada e poderia disparar de novo.

### D-14.2 — Duplo portão contra registro contraditório

`is_job_runnable` exige `enabled` **e** ausência de marcador de pausa. Um
registro em que os dois discordam é dado corrompido, e a leitura segura é não
disparar — *"so a contradictory half-paused record never fires"*.

### D-14.3 — Job que reinicia o gateway é rejeitado na CRIAÇÃO

Um job assim mata o processo que o executa: a execução nunca alcança estado
terminal durável, é reconciliada como `unknown` no boot seguinte, e **dispara
de novo**. Laço de reinício disfarçado de automação (#30719).

Rejeitar na execução seria tarde — o job já estaria salvo, e o usuário
descobriria pelo sintoma. A mensagem de erro explica o laço, não só o veto.

### D-14.4 — Falha da fonte é erro, nunca mudança

O hash armazenado fica **intocado**. A consequência é o que importa: uma fonte
que cai e volta com a saída anterior **continua suprimindo**. Se o erro
atualizasse o hash, a volta ao normal pareceria mudança — alerta falso
exatamente quando o sistema observado se recuperou.

E o que é suprimido no caso `no_change` é a **execução inteira do agente**, sem
LLM e sem entrega. A spec anterior dizia que só a entrega era cancelada, o que
subestima em uma chamada de modelo por tick.

### D-14.5 — Comparação por bytes exatos, com a consequência assumida

Sem remoção de timestamp e sem normalização de espaços — normalizar seria
adivinhar o que o usuário considera ruído. A consequência é real e está no
docstring do legado: scripts precisam emitir saída estável, senão *todo tick
parecerá mudança*.

### D-14.6 — O diff injetado no prompt é limitado

Uma saída que mudou por inteiro produziria um diff do tamanho da saída, e o
prompt do agente é o recurso escasso nesse caminho.

### D-14.7 — `once` sem `repeat` recebe 1

Uma agenda de disparo único que repetisse para sempre é contradição — e o
default silencioso ("para sempre") é o mais perigoso dos dois.

---

## Tarefa 15 — hermes-cli

### D-15.1 — O fast path é leve, e a leveza é testada em subprocesso

`startup_fast.py` é importado antes da parede de imports pesados e usa só
`os`/`sys`. A guarda importa o módulo num **subprocesso limpo** e reprova se
qualquer módulo pesado aparecer em `sys.modules`.

Sem a guarda, a leveza se perde na primeira vez que alguém adiciona um import
"só para uma coisinha" — e ninguém percebe, porque nada quebra: só fica lento.

### D-15.2 — A linha de versão tem UMA implementação

O bug do legado vale reproduzir como lição: a impressão de versão foi
duplicada em cópias `*_fast()`, cada uma reimplementando resolução de raiz,
detecção de container e de perfil. As cópias divergiram — um commit mudou a
saída canônica e referenciou, dentro da função rápida, um símbolo que não
existe naquele caminho. `--version` passou a dar `NameError` no fast path
*"and nobody noticed"*.

Uma implementação única, importada pelos dois caminhos, torna a divergência
**estruturalmente impossível**.

### D-15.3 — O fast path sonda, o caminho lento decide

`container_mode_marker_exists()` faz um `stat` e nada mais. Quanto menos este
módulo souber do formato do arquivo, menos há para dessincronizar com o parse
autoritativo — e o erro é sempre **em direção ao caminho lento**.

### D-15.4 — A camada de origem é devolvida junto com o valor

`ConfigResolver.resolve` devolve `(valor, camada)`. É o que torna a
configuração depurável: *"por que este valor?"* tem resposta sem o usuário
adivinhar em qual dos cinco lugares olhar.

A precedência é um `IntEnum`, não a ordem implícita de um `if`: dá para
testá-la, e acrescentar camada vira mudança visível.

### D-15.5 — O lock de auth tem duas camadas porque cada uma cobre o que a outra não cobre

`flock` separa **processos**. Um `threading.local` separa **threads** — e é
necessário porque o flock do kernel **não** separa threads do mesmo processo:
as duas passariam pelo `LOCK_EX` e escreveriam por cima uma da outra.

Sem `fcntl` nem `msvcrt`, degrada para o lock só por thread: pior, mas melhor
que nenhum.

### D-15.6 — A herança de credencial é assimétrica de propósito

O `auth.json` do perfil é a autoridade; provedores não configurados nele
herdam do global em **somente leitura**; e toda escrita nova vai para o
perfil.

Sem a assimetria, configurar um provedor dentro de um perfil escreveria no
global e vazaria para os outros — que é exatamente o isolamento que o perfil
existe para dar.

### D-15.7 — A escrita de auth é transacional

`tmp` + `replace`, sob lock. Um `auth.json` meio escrito é **indistinguível de
um sem credencial**, e o sintoma aparece como falha de autenticação — não como
arquivo corrompido, que é o que o usuário procuraria.

---

## Tarefa 16 — ui-tui

### D-16.1 — Esta unit é TypeScript, e foi construída em TypeScript

Até aqui o Kairos era só Python. A TUI **não é** — e escrevê-la em Python
seria reimplementar outra coisa com o mesmo nome. As duas pontas foram
construídas:

- **Python** (`kairos_tui_host/`): o host de compute e o protocolo JSON-RPC —
  o backend com que a TUI conversa.
- **TypeScript** (`ui-tui/`): buffer circular e virtualização por altura
  medida, com **vitest** e `tsc --noEmit`.

E o CI ganhou um job próprio: a suíte de Python não cobre a TUI, e um bug de
virtualização não aparece em `pytest`. `scripts/ci.sh` roda o mesmo passo
localmente, pulando com aviso se `npm install` ainda não rodou.

### D-16.2 — Processo, não thread — e o porquê fica escrito

Uma thread não bastaria. Uma ferramenta em C que não solta o GIL, ou um laço
de CPU puro, monopoliza o interpretador — e a TUI, que precisa desenhar a
60 FPS, congela. O usuário vê a interface travar e **não tem como distinguir
isso de um travamento real do agente**.

Processo separado torna o congelamento do compute **observável e
interrompível** pela TUI, em vez de arrastá-la junto.

### D-16.3 — Sem heartbeat não é o mesmo que morto

`UNRESPONSIVE` é estado próprio. Um host ocupado num laço de CPU está **vivo e
travado**, e a resposta é diferente: morto se reinicia, travado se interrompe.
Colapsar os dois faria o supervisor reiniciar trabalho legítimo que só estava
demorando.

### D-16.4 — O supervisor desiste, e a janela zera o contador

Reiniciar em laço consome CPU e esconde o erro real numa enxurrada de logs
iguais. Mas a janela é o complemento necessário: um processo que roda bem por
horas e cai uma vez **não** é um processo que falha em laço, e sem a janela ele
acabaria marcado como tal depois de dias de uptime.

### D-16.5 — O registro deferido de handlers, e o motivo mecânico

`@method` apenas enfileira; `install(server)` reconstrói cada função com o
`globals()` do servidor via `types.FunctionType`.

É o que permitiu quebrar um `server.py` gigante em módulos **sem trocar o
modelo de escopo por globais**: os handlers continuam enxergando os globais do
servidor como antes de serem movidos. A alternativa — passar tudo por
argumento — exigiria reescrever os 156 handlers de uma vez.

`__defaults__`, `__kwdefaults__`, `__closure__`, `__doc__` e `__dict__` são
preservados: perder qualquer um mudaria o comportamento em silêncio. Há teste
para os defaults, para o `__doc__` e para os atributos que decoradores
acrescentam.

### D-16.6 — Buffer circular e virtualização são camadas distintas

O buffer limita quanto histórico **existe**; a virtualização limita quanto
está **montado** na árvore de fibers. Confundi-los resolve metade do problema
— foi o que o G-23 fez ao concluir que só o buffer existia.

### D-16.7 — As constantes de profiling têm teste de regressão

`OVERSCAN` 40→20 e `MAX_MOUNTED` 260→120 vieram de medição: ~23 mil nós Yoga
vivos em PageUp sustentado, renderer p99 = 106 ms. Um "ajuste" que as devolva
ao valor antigo reintroduz o problema, então há teste fixando os números **e**
a folga declarada (120 é mais de 4× a cobertura necessária de ~25 itens).

E há teste para as **duas garantias em tensão**: o span montado cobre o
viewport mesmo com itens minúsculos (senão a tela pisca), e nunca passa de
`MAX_MOUNTED` (senão o renderer perde o frame).

---

## Tarefa 17 — acp-adapter

### D-17.1 — T-15: o workspace vira piso (fecha G-16)

No legado o `cwd` só **alargava** a auto-aprovação, e sob `session` **qualquer**
caminho passava — cinco nomes de arquivo entre a política e o disco inteiro do
usuário. Agora nenhuma política auto-aprova fora do workspace.

Não é contenção dura, e a diferença importa: caminho externo **volta ao
diálogo**, não é recusado. Recusar quebraria monorepo com irmãos, edição em
`~/.config` e movimentação entre projetos — e o escape hatch necessário
reabriria exatamente o buraco.

Três detalhes que entraram no critério de pronto:

- A lista sensível vale **dos dois lados** da fronteira.
- Symlink é avaliado pelo caminho **resolvido**, com teste que planta um link
  apontando para fora.
- A exceção do diretório temporário virou **opção explícita, default falso**.
  No legado o `/tmp` passava como efeito colateral de `resolve()` seguir
  symlink no macOS — não como intenção.

### D-17.2 — T-16: `deny_always → never` (fecha G-22)

A simetria com `allow_always → always` passa a ser exata. Não foi preciso
criar subsistema: `approvals.deny` já existia desde a Tarefa 08; faltava a
**ligação**, que é o que a correção de G-22 apurou.

Opção desconhecida vinda do editor **nega** — fail-closed é a única leitura
segura de uma resposta que não se entende.

E sob `smart_denied` a lista encolhe: não se oferece "negar sempre" para algo
que o sistema já nega, porque a opção sugeriria que o usuário decide algo já
decidido.

### D-17.3 — A guarda é inexistente fora do ACP, não permissiva

O `ContextVar` só é ligado pelo ACP. CLI, gateway e cron passam por fora — e a
distinção importa ao auditar: para aquelas superfícies a guarda **não existe**,
o que é diferente de existir e permitir.

### D-17.4 — Invariantes 13 e 14 fechados

- **13** (caminhos sensíveis pedem aprovação mesmo sob política autônoma) →
  `should_auto_approve_edit`
- **14** (exceção no aprovador = negação) → `require_edit_approval`

O 14 tem teste próprio: um aprovador que quebra não pode virar um aprovador
que aceita. Resta **1** invariante diferido, o 12, da Tarefa 19.

### D-17.5 — A versão respondida é sempre a própria

Espelhar a versão do cliente seria prometer um protocolo que o agente não
implementa, e o editor usaria recursos inexistentes. O valor recebido serve
para log.

### D-17.6 — Adivinhar o MIME pela extensão não é conveniência

Editores omitem o MIME com frequência. Sem o palpite, um `.png` anexado viraria
texto binário no prompt — ruído caro em tokens e inútil para o modelo. E a
decodificação de texto é tolerante porque um byte inválido não pode derrubar o
turno: o usuário anexou o arquivo justamente para que o agente o olhasse.

---

## Tarefa 18 — web

### D-18.1 — O 401 é tratado seletivamente

Só um 401 com **código conhecido** derruba a sessão. Tratar todo 401 como
sessão expirada tira o usuário do ar por causa de um endpoint que exige escopo
maior — e ensina a reautenticar por reflexo, que é exatamente o hábito que um
phishing explora.

### D-18.2 — Jitter total no backoff de reconexão

Sem jitter, todas as abas abertas reconectam no **mesmo milissegundo** depois
de uma queda, e a rajada derruba o servidor no momento em que ele está
subindo. O jitter é total (0..exp), não parcial: escalona melhor sob muitas
abas.

### D-18.3 — `AutoField` ganhou mascaramento de segredo

A spec registra que o mascaramento **não foi localizado** no componente do
legado. Aqui é explícito: um campo de chave de API renderizado em texto claro
no dashboard é vazamento por compartilhamento de tela — e o dashboard é
exatamente a superfície que se mostra a outra pessoa.

Os tipos são os **reais** (`boolean`, `select`, `number`, `text`, `list`), não
os que a spec anterior listava. Tipo desconhecido cai em `text` em vez de
quebrar o formulário inteiro.

### D-18.4 — Slot desconhecido é rejeitado, não ignorado

Um widget registrado num slot inexistente nunca apareceria, e o autor do
plugin não teria como saber. É a pior forma de falha para quem está
escrevendo a extensão: nada acontece, e nada explica.

A ordem dos widgets é determinística — por `order`, desempate por nome do
plugin —, senão a aparência do dashboard dependeria da ordem de instalação.

### D-18.5 — A sanitização continua `Won't`, e a condição está registrada

Verificado na Tarefa 01 e mantido: não há *sink* de HTML nem renderizador de
Markdown. A sanitização vira **Must** no instante em que qualquer um dos dois
aparecer — é requisito acoplado à decisão de renderização, não item
independente de backlog.

### D-18.6 — Contraste do acento e do texto secundário no tema claro

O ciano `#06B6D4` de `brand/README.md` continua na marca. Para atingir o mínimo
WCAG AA de 4,5:1 em texto comum, a UI usa `--k-accent` de `#0E7490` em vez de
`#0891B2` (de 3,68:1 para 5,36:1 sobre branco). Pelo mesmo motivo, `--k-text-3`
passou de `#7C8DA6` para `#596B82` (5,45:1 sobre branco).

---

## Tarefa 19 — apps-desktop

### D-19.1 — G-17 fechado: a CSP entra

A verificação da lacuna tinha apurado dois desfechos opostos: o **bloqueio de
navegação existe** no legado e é robusto; a **CSP realmente não existe**.

A CSP entra agora, restritiva por padrão. A parte que mais importa é
`connect-src 'self'`: mesmo que algo consiga executar script no renderer,
**não consegue enviar nada para fora**. Junto vão `object-src 'none'`,
`frame-ancestors 'none'`, `base-uri 'none'` e `form-action 'none'` — um
formulário que posta para fora é exfiltração com aparência de UI.

O relaxamento para o HMR do Vite (`unsafe-eval`, origem e websocket do dev
server) é **explícito e condicionado a dev**. Há teste afirmando que produção
não tem `unsafe-eval`.

A defesa que o legado já tinha — `sandbox` + `contextIsolation` +
`webSecurity` + origem `file:` — é boa e foi mantida. Ela só não cobria o caso
em que conteúdo renderizado tenta buscar um script remoto: sem CSP, nada
impede a requisição de sair.

### D-19.2 — Negar navegação sem abrir externamente seria pior

Toda navegação externa é impedida **e** desviada para o browser do sistema.
Só negar faria links legítimos simplesmente não funcionarem, e o usuário não
teria como saber por quê.

### D-19.3 — Invariante 12 fechado, e os 15 estão impostos

*"Após qualquer swap, socket ativo + perfil ativo + átomos de conexão
concordam"* é imposto por `assertAtomsAgree`, com teste em vitest.

A falha que ele cobre é silenciosa e cara: um swap que atualiza dois dos três
átomos deixa o app **mostrando dados do perfil A enquanto escreve no perfil
B**, e nada na tela denuncia. Por isso `swapProfile` muda os três juntos —
atualizar em etapas é o que cria a janela de divergência.

Com este, **os 15 invariantes estão todos impostos**: nenhum diferido. O teste
que fixava o conjunto passou a afirmar conjunto vazio.

### D-19.4 — `Enforcement.HARNESS` cobre imposição fora do Python

O invariante 12 vive em TypeScript. O nível `HARNESS`, criado para o
invariante 11, serve aqui pelo mesmo motivo: a imposição existe e é testada,
só não em `kairos_domain`. Chamá-lo de `DOMAIN` mentiria sobre onde ele mora.

### D-19.5 — G-18 mantido: nada de temporizador de graça no desktop

A durabilidade de shutdown é do **backend**. Um número fixo no Electron seria
adivinhação sobre um processo que ele não controla. Se um prazo for necessário
no futuro, deve vir de sinal de prontidão do backend — e há uma constante
nomeada registrando a decisão, para que a próxima pessoa não a "conserte".

---

## Tarefa 20 — Integração das superfícies

### D-20.1 — O núcleo é biblioteca, e a verificação existe para que isso apareça

Não há "agent server". Cada superfície importa o núcleo no próprio processo, e
há **sete processos escrevendo no mesmo SQLite**.

Isso não é acidente a corrigir — é a forma do sistema, e é o que torna a
contenção de escrita (Tarefa 05, G-20) preocupação de primeira ordem em vez de
detalhe de persistência.

`assert_no_central_server` reprova quando há **um único** escritor. Não porque
um servidor central seja ilegal, mas porque seria mudança de arquitetura — e
precisa ser **decisão**, não deriva. A verificação faz a deriva aparecer.

### D-20.2 — As duas leis viraram asserções, não parágrafos

`architecture.md` chama as duas de *"the lens for reviewing any change"*.
Enquanto forem só prosa, valem na revisão de quem lembrou delas.

- **Lei 1** (`assert_prompt_cache_intact`): alterar contexto passado, trocar
  toolset ou reconstruir o system prompt mid-conversa **multiplica o custo do
  usuário**, e a compactação é a única exceção. A mensagem nomeia todas as
  violações de uma vez, para quem estiver depurando não descobrir uma por
  execução.
- **Lei 2** (`assert_narrow_waist`): ferramenta core nova cujo problema
  terminal+file ou uma skill já resolvem é recusada. *"Every model tool we add
  is sent on every API call"* — o custo é permanente e pago por cada usuário,
  em cada turno.

### D-20.3 — A tabela de perfis torna auditável o que era só uma frase

*"A guarda de aprovação é política do editor"* não é verificável solta.
`SURFACE_PROFILES` responde **quais** superfícies ligam o guard — e o teste
afirma que é exatamente uma, o ACP.

### D-20.4 — A verificação de ponta a ponta

Sete escritores concorrentes no mesmo `state.db`, e o teste afirma três coisas
distintas:

1. nenhuma exceção;
2. `PRAGMA integrity_check` = `ok` — integridade estrutural, não só contagem;
3. **cada superfície** teve todas as suas mensagens gravadas, não só o total.

O terceiro é o que pega perda parcial: um total correto pode esconder uma
superfície que gravou o dobro e outra que gravou nada.

---

## Tarefa 21 — evals

### D-21.1 — G-19 fechado: o gate existe E roda

A lacuna não era só a falta de um *gate*. Era mais grave: no legado o harness
**nunca roda em CI** — os 28 workflows não referenciam `evals/` de forma
nenhuma. Medir sem nunca medir é o mesmo que não medir.

Por isso o gate é **job próprio** no CI, e não uma linha dentro dos testes
gerais: uma queda de recall reprova o PR, e não se confunde com falha de
lógica no relatório.

### D-21.2 — Identificador perdido reprova independentemente do score

Duas condições de reprovação, e a segunda é a que importa. Um recall de 0,9
**com um SHA perdido** é pior que 0,8 sem nenhum: o agregado esconde
exatamente a falha mais cara da compactação.

É a mesma regra que a unit `agent` já aplica (regra 10 de compactação):
identificadores são indexados **mecanicamente**, não confiados ao sumarizador.
Aqui a consequência é que eles também são **verificados** mecanicamente, e
nunca vão ao juiz — a checagem de que um SHA aparece é determinística, e
delegá-la a um modelo introduziria ruído numa medida que não precisa dele.

### D-21.3 — Juiz indisponível não aprova por omissão

Exceção no juiz conta como **fato não preservado**. Um eval que passa porque o
modelo caiu é pior que eval nenhum: dá o número tranquilizador sem a medida.

### D-21.4 — Um falso positivo que o teste encontrou

A primeira versão da heurística sem juiz filtrava palavras por comprimento
(>3 caracteres) — e descartava exatamente os tokens que carregam **identidade**:
números e siglas. O efeito era que `item 3` e `item 7` ficavam
indistinguíveis, e o harness reportava **100% de recall com metade dos fatos
perdidos**.

Falso positivo num gate é pior que gate nenhum: aprova a compactação quebrada
com um número tranquilizador.

A correção separa as duas naturezas, porque elas falham de formas diferentes:

- **Identidade** (números, siglas) é **obrigatória** — qualquer uma ausente
  reprova de imediato. Um número que some *é* fato perdido.
- **Prosa** passa por fração (50%), porque paráfrase é reescrita legítima:
  *"optamos por SQLite com WAL"* sobrevive em *"decidimos usar SQLite no modo
  WAL"*.

Uma única razão de corte não conseguia atender aos dois casos — foi tentando
ajustá-la que a separação apareceu como a resposta certa.

---

## Superfície CLI e o executável

### D-CLI.1 — O buraco que nenhuma das 21 tarefas cobria

O `pyproject.toml` não declarava `[project.scripts]`, mas o container
referenciava `/opt/kairos/.venv/bin/kairos` em três lugares. A imagem
construía, os serviços s6 subiam, o `cont-init.d` rodava na ordem — e então
falhava com `No such file or directory`.

Foi por isso que a Tarefa 07 verificou o ciclo de vida com uma imagem-stub: o
binário real não existia. Agora existe, e os testes de integração passaram a
exercitá-lo de verdade dentro da imagem.

### D-CLI.2 — Correção de spec: são 48 comandos, não 50

`hermes_cli/main.py` estava marcado 🔴 *"árvore de comandos (50 comandos) —
não percorrida"*. Percorrida agora, o número não bate:
`hermes_cli/subcommands/` tem **44** módulos de comando (excluídos `__init__`
e `_shared`), e o despacho de topo acrescenta `run` e `tick`. Com `chat`
(alias) e `version`, são **48**.

O teste afirma 48 e explica de onde vem o número — uma contagem que ninguém
conferiu vira folclore na spec seguinte.

### D-CLI.3 — Registro declarativo, não 46 módulos

O legado partiu `main.py` em `subcommands/*.py` porque o arquivo virou um
god-file de 975 KB. A divisão resolveu um problema de **tamanho**, não de
desenho — e o Kairos não tem esse problema.

A árvore como dados dá três coisas que a divisão não dá: a superfície é
legível de uma vez, é testável sem construir o parser, e a contagem deixa de
ser folclore. Os subcomandos aninhados foram extraídos dos `add_parser("...")`
de cada módulo do legado, então a árvore é fiel.

### D-CLI.4 — Comando declarado sem implementação sai com código próprio

`ExitCode.NOT_IMPLEMENTED = 69`, distinto de `OK` e de `ERROR`.

É a mesma regra que o projeto aplicou em G-28 e em T-24: **reportar sucesso
sem efeito é pior que ausência**. Um script precisa distinguir "falhou" de
"ainda não existe", e sair com 0 faria acreditar que a operação aconteceu.

A mensagem ainda diz **qual unit já existe**, quando existe — `gateway` avisa
que `providers-gateway` está pronta e falta só a ligação. Isso transforma a
lista de pendências em algo acionável em vez de decorativo.

### D-CLI.5 — Um bug de colisão que só apareceu exercitando o CLI

`approvals test` tinha um positional chamado `command`, e o parser de topo usa
`dest="command"`. Argparse **sobrescreve**: `args.command` virava a linha
avaliada, e o despacho procurava um handler chamado `"rm -rf build"`.

O sintoma era enganoso — todo `approvals test` reportava "comando não
implementado", como se o handler faltasse. Renomeado para `cmdline`, com teste
que trava a distinção.

### D-CLI.6 — O `doctor` sai com erro quando acha problema

Um doctor que sempre sai 0 não serve nem para script nem para CI. Ele migra o
schema se preciso, verifica `foreign_keys`, `journal_mode`, `integrity_check`
e a contenção de escrita — e `gaveup_total` do orçamento `transcript`
diferente de zero vira achado, porque significa **turno destruído por banco
ocupado**.

### D-CLI.7 — `auth list` nunca imprime o segredo

É o comando que mais aparece em captura de tela e em log de suporte. Mostra o
provedor e a contagem de credenciais, nunca o valor — e há teste que planta um
`sk-NAO-VAZAR` e afirma que ele não sai.

### D-CLI.10 — `kairos verify` com efeito real e executor sem shell

O `verify` saiu da recusa honesta da D-CLI.9 para virar executor real
(receita detectada estaticamente ou por manifesto, fases bootstrap/build/test
e smoke de readiness de porta). Decisões deliberadas do port:

- **Manifesto em `.kairos/environment.json`** (não `.hermes/…`): namespace do
  próprio projeto; um reparo de receita é decisão do usuário no checkout
  verificado.
- **Sem executor de shell.** A proposta inicial portava o `shell=True` do
  legado (ferramenta de dev rodando comandos do próprio checkout). O gate de
  segurança do repo não cede: SEC-SRC-004 classifica o shell como HIGH e o
  teste de repositório exige zero achados severos — fail closed > portar 1:1.
  O executor usa `shlex.split` e **recusa barulhento** comandos com
  metacaracteres que não honra fielmente (`&&`, `;`, `|`, `<`, `>`, globs,
  `$`, backtick, `~`; `$`/backtick também em aspas duplas), marcando a fase
  com `unsupported` no JSON e explicando no relatório humano. Receitas com
  encadeamento viraram uma passada por comando.
- **Sem ledger de evidência** (`verification_evidence`): sem consumidor no
  Kairos — a evidência é o `--json` + exit code.
- **Sem `_merge_project_facts_commands`**: a camada de project facts não
  existe no Kairos; o detector cobre o mesmo terreno.
- **stdlib puro na detecção** (json/re/dataclasses/shlex), mesmo custo de
  boot que o resto da CLI.

### D-CLI.9 — Comandos sem efeito recusam em vez de fingir

Comandos que reportavam sucesso sem fazer nada eram bug proposital segundo a
regra do projeto ("sem efeito real é pior que ausência"). O recorte de 2026-09-20
apagou essas mentiras, usando apuração por consumidor real (grep em todo o
código, fora de `kairos_cli/`):

- **Estado fabricado → recusa 69** com mensagem que diz o que o efeito real
  exigiria: `verify` (exige o executor de receitas do legado — detectar a receita
  e rodar bootstrap/build/test + readiness; conferir dois arquivos não é
  verificação), `acp status` (sem servidor; `kairos_acp` só tem primitivas),
  `claw`/`gui` (`start` e `status`; subsistema não existe no build), `console
  start` (o efeito real é `console eval`), `update` (na imagem o deploy vem do
  pipeline; em dev, git), `hooks` (`hooks.json` não é lido; os hooks reais vivem
  em `kairos_plugins` e são registrados por plugins no runtime), `skin`
  (`ui.theme` sem consumidor), `prompt-size` (`prompt_size` sem consumidor),
  `pause` (`autonomy.json` sem consumidor), `pairing`/`peer` (`pairings.json`/
  `peers.json` sem consumidor). Nenhum comando saiu do registro nem perdeu
  handler; a recusa informada É o comportamento entregue.
- **`uninstall` fail-closed**: sem `--yes` não remove nada; dentro de container
  recusa mesmo com `--yes` (o home é volume da stack; desinstalação é decisão de
  operação). O efeito real permanece com `--yes`, fora de container.

A diferença contra o `main` para comando **sem handler** (mensagem genérica +
69) é esta: aqui o handler existe e a recusa carrega o diagnóstico específico.

### D-CLI.8 — O fast path é usado de verdade

`--version` responde **sem montar a árvore de argparse**, e há teste em
subprocesso afirmando que `argparse` não entra em `sys.modules`. A guarda de
leveza criada na Tarefa 15 só tem sentido se alguém de fato usar o módulo
antes dos imports pesados; este é esse uso.

### D-CLI.11 — O shell é um guard de TTY que delega, não um parser novo

`kairos` sem comando em terminal abre um menu de acolhimento; fora de
terminal (pipe, redireção, CI) continua sendo **ajuda + `ExitCode.USAGE`**
— o comportamento de script nunca muda por causa da interatividade, e o teste
`main([]) == USAGE` continua valendo. O shell **não reimplementa nada**: cada
opção vira o argv exato que o usuário digitaria (`run`/`chat`/`context`),
atravessando a mesma árvore declarativa e os mesmos handlers. A sessão do
shell (`KAIROS_SHELL_SESSION`, padrão `cli`) é a mesma do `chat` — o turno
executado dentro dele é o mesmo persistence story de qualquer outro.

### D-CLI.12 — `kairos context` é leitura honesta do estado, não um core paralelo

O comando não monta service graph nem toca providers: reporta o contorno do
ambiente (home, perfil, container, versão) e, se `state.db` existe, o total de
sessões e a mais recente (com a contagem de mensagens). Sem banco, responde
"nenhum turno persistido ainda" e **não cria** o banco para soar completo —
mesma regra do `insights`: ausência não vira zero bonito. Junto do lote, a
resolução de `KAIROS_HOME` foi unificada numa única fonte
(`startup_fast.resolve_kairos_home`, que faz `expanduser`); antes havia um
segundo cálculo dentro de `config.get_config_path`, que divergia no uso de `~`.

### D-T28.1 — E-mail entra só como canal de saída; IMAP não é portado

O bloqueio "T-28 — mail/email/lembretes por canais" é costura de três eixos no
`_reversa_sdd`: e-mail como plataforma de entrega, lembrete como agenda `once`
e entrega por canais via ledger durável. No `data-dictionary.md`, `email`
aparece em `_KNOWN_DELIVERY_PLATFORMS` — **plataforma de entrega**, e a spec é
silenciosa sobre fonte de entrada. O legado tinha um adapter SMTP que narrava
a entrega como se puxasse da caixa, e dependia de `EMAIL_HOME_ADDRESS` (env
var não documentada).

Decisões:

- O Kairos implementa **o canal de saída** (`EmailAdapter` em stdlib —
  `smtplib` + `EmailMessage`), nada de IMAP/POP3: especular protocolo que a
  spec não define seria dívida em vez de cobertura. O blueprint `important-mail`
  mantém texto honesto: "não há caixa de entrada acoplada; conecte uma e
  descreva o protocolo" (agenda) em vez de fingir que puxa.
- Sem env var: o alvo home é `address_default` na config não-secreta, e quem
  testa/envia por padrão resolve `email:{address_default}` — a superfície
  decide o alvo, o adapter nunca. `EMAIL_HOME_ADDRESS` não existe aqui.
- Usuário SMTP = `from_addr`; a senha SMTP mora no cofre
  (`smtp_password`), nunca em `messaging.json`.

### D-T28.2 — `verify()` conecta de verdade e nunca envia

`verify()` verifica o transporte, sem autenticar. Faz conexão e EHLO reais;
com `tls=True`, exige STARTTLS com certificado/nome válidos e repete EHLO
depois da negociação. Resposta EHLO negativa ou TLS recusado produz falha,
sem fallback para texto claro. O modo `tls=False` explicitamente configurado
continua disponível. A verificação reporta `never sent`; a superfície
`kairos email test` tem dois modos honestos: sem alvo, só verifica e imprime
"nada foi enviado"; com alvo (ou alvo home), envia um teste de verdade. O teste
de `slack/telegram/whatsapp test` segue o mesmo contrato — o trio também nunca
finge envio. A confirmação de autenticação e entrega permanece no envio de
teste. Conexões são fechadas também após falhas de negociação/autenticação;
falha no QUIT não transforma uma mensagem já aceita em envio a repetir.

### D-T28.3 — A recusa é um efeito: 69 com diagnóstico, não lembrete mudo

`kairos gateway send` e `kairos remind --deliver` são os primeiros usuários do
**enviador pontual** (`kairos_gateway.direct_send`): a obrigação nasce no
ledger **antes** do adapter, ACK confirma, falha transitória devolve à fila
para o gateway reentregar, falha permanente abandona com rastro. É a mesma
cadeia do painel (`POST /api/messaging/send`) — um único caminho de entrega,
não dois.

Plataforma pedida mas não entregável (desabilitada ou sem segredo no cofre)
é `ExitCode.NOT_IMPLEMENTED` (69) com o motivo, não um pedido que "foi pra
fila". Perguntar por um canal que não existe e seguir como se estivesse
agendado seria o "reportar sucesso sem fazer nada" que o projeto recusa.

### D-T28.4 — Lembrete é agenda `once` com formato do produto, não comando a mais

O `data-dictionary.md` fala de entradas `"30m"`, `"2h"`, `"2026-02-03T14:00"`
com `kind=once` + `run_at` ISO. O scheduler Kairos já executa `once`; faltava a
superfície que traduz o texto e cria o job: `kairos remind QUANDO MENSAGEM...`.
`parse_when` aceita `30m/2h/1d` (daqui a), ISO com fuso, ISO sem fuso e `HH:MM`
(todos na hora local do processo), recusa cron de cinco campos ("isso é
`kairos cron create --expr`") e recusa horário no passado — um lembrete que já
deveria ter tocado não nasce disparado.

### D-T28.5 — A prova do e-mail é o fio SMTP, não o mock

O teste do `EmailAdapter` sobe um **servidor SMTP mínimo em socket puro**
(`tests/smtp_sink.py`) em loopback: HELO/EHLO, AUTH PLAIN, MAIL FROM, RCPT TO,
DATA, QUIT. Um `send` que devolve `ok=True` teve o corpo recebido de verdade
pelo sink; `verify` deixa o sink sem mensagens; recusas (`RCPT → 550`,
`AUTH → 535`) caem nos ramos temporário/permanente do `SendResult`. O harness
do cron (`test_cron_delivery_local_harness.py`) ganhou o mesmo fio para a
cadeia completa: turno real → obrigação no ledger → `GatewayService` real → o
sink recebe o relatório. Nenhuma rede externa, nenhuma biblioteca mockada.

### D-MCP.11 — `kairos mcp serve` stdio puro, sem o pacote `mcp`

O legado (`mcp_serve.py`) sobrescrevia o `mcp.server.MCPServer` do pacote
`mcp`; no Kairos o pacote é **opcional** (o cliente é stdlib e a imagem não o
carrega). O servidor espelha o transporte do cliente (`kairos_mcp/runtime.py`):
JSON-RPC 2.0, uma mensagem por linha UTF-8, versão `2024-11-05`. Sem o pacote,
preservam-se a leveza da imagem e a simetria com o cliente — um servidor stdio
é uma tarefa de transporte, não de framework.

**`attachments_list` deixa de ser publicada.** No legado extraía blocos
não-textuais das mensagens; no Kairos nada persiste anexo — o inbound não
armazena mídia e `messages` guarda só conteúdo textual. Publicar seria reportar
sucesso sem efeito (sempre `0 anexos`); a ferramenta vai para
`UNPUBLISHED_TOOLS` com o motivo, mesmo padrão das `permissions_*`.

**`events_poll` é pull com cursor, sem long-poll.** `events_wait` do legado não
é portado: custaria um thread de espera no servidor stdio para um consumidor
que não o usa. `messages_send` envia agora via adapter e grava a obrigação no
ledger durável antes — o mesmo caminho do painel (`kairos_web/messaging_api.
py`) — e só reporta `delivered` com a confirmação do adapter. Autenticação
segue ausente e escrita (`AUTHENTICATION_RATIONALE`): transporte stdio,
fronteira = OS, e transporte remoto futuro exige revisar antes de existir.

---

### D-MCP.12 — argumentos de servidor MCP: a opção conta onde começa

O validador recusava qualquer argumento que contivesse `-c` ou `/c`, mesmo no
meio de um caminho. Isso barrava `meu-calendario/server.py`, `/opt/data/config`
e a opção `--config`. Agora `-c`, `/c`, `--call` e `--command` são recusados
quando **iniciam** a opção. Os marcadores de shell (`|`, `&&`, `;`, `$(`, crase)
continuam recusados em qualquer posição.

Duas escolhas conservadoras: argumento com espaço, aspas ou barra invertida
segue a regra antiga, porque `env -S` recebe uma linha inteira num argumento só;
e opções de um traço iniciadas por `-c` (`-config`, `-classpath`) continuam
recusadas, porque o Python aceita o código colado (`-cimport os`). Passaram a
ser recusadas formas que escapavam: `-Ic` e outros agrupamentos do Python e
`cmd.exe`.

### D-WEB.PESQUISA — a pesquisa inclui ler a página, e só na internet pública

A Assistente Central nunca enviava `web_search`, então o modelo respondia que não
tinha ferramenta de pesquisa. Agora a opção vem ligada nessa tela e pode ser
desligada. Com a pesquisa ligada, Chat e Assistente Central oferecem `web_search`
e `web_extract`: a busca só traz título e trecho, insuficiente para horários e
preços. As duas são de leitura e continuam sem pedir aprovação.

O modelo escolhe a URL depois de ler páginas não confiáveis. Por isso
`web_extract` recusa qualquer nome que resolva para fora da internet pública
(loopback, redes privadas, tailnet, metadados de nuvem), confere cada
redirecionamento e conecta no IP conferido.

## Tarefa 08 — Ferramentas core (extensão)

### D-08.1 — search_files, patch e web_extract entram no core sem ripgrep

**Divergência.** No legado, `search_files` (`n`) dependia de ripgrep externo; no
Kairos, os três são stdlib-only (re + difflib + httpx). Isso permite rodar em
qualquer imagem sem binário adicional e garante comportamento determinístico em
testes. O custo é performance em repositórios muito grandes — aceito no escopo
do core; otimização posterior via binário opcional pode ser adicionada sem
mudar a interface. `web_extract` faz extração básica (strip de scripts/styles
e normalização inline/block) sem minificador HTML; a fidelidade é suficiente
para responder perguntas; implantação futura pode usar `minify-html` sem
quebrar o contrato.

### D-08.2 — Fuzzy com âncora, não nove estratégias

**Divergência.** O legado usava nove estratégias de fuzzy (whitespace, indentação,
case, etc.). No Kairos, o fallback difuso é por `difflib` com rstrip em
linhas e âncora pela linha mais longa: se a janela inteira cobre o bloco
com ratio >= 0.75 e folga sobre o segundo melhor, aplica; caso contrário
recusa. Isso é deliberadamente mais conservador — evita substituição
ambígua — e evita dependências externas (rapidfuzz).

### D-08.3 — Lote SEARCH/REPLACE e terminal como alias de despacho

O modo `patch` suporta blocos `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE`
com arquivo opcional na linha do marcador. O batch multi-arquivo é aplicado
sequencialmente por arquivo (coerente com o princípio de escrita sequencial).
`terminal` (o nome da allowlist de sandbox) não é registrado: a ferramenta
de shell no Kairos continua sendo `bash` com o mesmo handler. Adicionar um
alias `terminal` a duplicaria no schema, violando o cinto estreito.

**Adotado na implementação:** a resolução do nome da allowlist para efeito de
sandbox é feita em tempo de despacho, sem expor dois nomes — `SANDBOX_ALIASES =
{"terminal": "bash"}` em `kairos_tools/registry.py`, resolvido apenas em
`ToolRegistry.dispatch` via `_resolve_alias`. O catálogo (inventory e
`get_definitions`) continua exibindo um único schema; quem fala com a sandbox
pelo nome da política funciona, e o gatilho de aprovação do Chat permanece o
`bash` real.

**O toolset `memory` (memória de longo prazo) acolhe a mesma lógica:** a
ferramenta é registrada no toolset próprio (`kairos_tools/memory.py`) e fica
**fora** do `CHAT_TOOLS` — o cinto estreito não a expõe ao modelo nem a submete
ao gate de aprovação por turno. O efeito real é o executável `kairos memory`
(`status` lê MEMORY.md/USER.md; `off` limpa o store em `$KAIROS_HOME/memories`),
o mesmo store file-backed usado pela ferramenta, com guardas fail-closed de
deriva/leitura herdadas do legado.

---

## Sandbox de execução por sessão — a fronteira verdadeira (P3)

### D-RT.1 — A allowlist de 7 da spec não é gate de execução do runtime

**Divergência.** `SANDBOX_ALLOWED_TOOLS` (web_search, web_extract, read_file,
write_file, search_files, patch, terminal) em `kairos_tools/policy.py` fica
como rastreabilidade da spec, sem consumidor de produção. O caminho de execução
isolada por sessão (`execution_kind=agent_runtime`) roda o Codex dentro do
container atestado; as ferramentas que o agente executa lá são as **nativas do
Codex** (command/exec e afins), regidas pela atestação do worker — não as
ferramentas do toolset. A allowlist real do caminho de modelo (turno comum) é
`CHAT_TOOLS`, sob o gate de aprovação por turno (`needs_tool_approval`).
Registrar 7 nomes como "execução no sandbox" seria reportar sucesso sem efeito.
`sandbox_allows()` permanece exportada como consulta de intenção para
superfícies futuras (delegated-exec), sem alegar bloqueio hoje.

### D-RT.2 — Aprovação no runtime é o on-request do Codex; Camada 1 é diagnóstico

A cadeia de 7 camadas (`kairos_tools/approval.py`) rege o caminho de modelo. No
caminho de agent runtime, a aprovação é o pedido `on-request` do próprio Codex
com reviewer humano — a fronteira é o container atestado. A Camada 1
(`CONTAINER_SKIP`, "backend isolado: o sandbox é a fronteira") só tinha
consumidor de teste; `kairos approvals test --isolated-backend` a torna
alcançável como diagnóstico honesto: avaliar como o comando seria tratado
dentro de um backend atestado. Não alega que o caminho de turno dispara a
camada — quem roda no runtime está sujeito ao container, não à cadeia.

### D-RT.3 — Limites `code_execution.*` na fronteira que o Kairos controla

**Divergência.** A spec lista `code_execution.*` (timeout 300 s, 50 chamadas,
50 KB stdout, 10 KB stderr). Implementado em `kairos_runtime/execution.py`,
**fail-closed**: config malformado levanta — no projeto, silêncio aqui seria
fingir que a fronteira tem limites que não tem. Aplicado a `DockerWorker.
execute`, a execução pontual que o Kairos injeta no sandbox atestado (o
executor experimental e avaliações offline). Os `command/exec` internos do
Codex não passam por esse executor; são regidos pela atestação do container
(memória/pids/cpu/no-new-privs). `max_tool_calls` (50) e `max_stderr_bytes`
(10 KB) ficam como contrato rastreável — não há despacho de ferramentas
contável no executor atual — e o teto único do fio (`outputBytesCap`) aplica
`max_stdout_bytes`.

O fechamento da fronteira de leitura distingue configuração ausente de
entrada presente inválida: diretório, FIFO, link quebrado e ciclo recusam.
Alias para arquivo regular permanece válido. A leitura valida o descritor
regular aberto sem bloquear em FIFO; os diagnósticos não reproduzem conteúdo
ou chaves arbitrárias da configuração. Evidências e escopo em
[triagem de arquivos](superpowers/reports/2026-10-31-fronteiras-arquivos.md).

A leitura regular é compartilhada também pelos loaders dos providers, da
composição do Chat e do host de runtime, incluindo o primeiro carregamento
antes da construção da sandbox. Neles, documento vazio/null conserva o
mapeamento vazio já aceito; entrada presente inválida recusa. O host publica
`unavailable` com `invalid_policy`, em vez de tratar link quebrado como runtime
desabilitado. Isso não torna atômicas as várias leituras de configuração nem
isola alterações concorrentes do mesmo UID.

### D-RT.4 — Turno comum: sandbox só para `bash`/`terminal`, sem fallback para o host

**Escopo deliberado** (lote P3, Opção 2, recorte com a usuária em 2026-09-28):
o turno comum passa a executar `bash`/`terminal` num worker Docker atestado
(`DockerWorker`) **somente quando** `config.yaml → chat.sandboxed_bash: true`.
Fronteira por construção: rede `none` (atestada), `Mounts == []` (política do
`WorkerPolicy`), `/workspace` **vazio por sessão** — o `InteractionEnvelope` do
turno comum não carrega projeto, e não há mount do host; o `bash` sandboxed
**não vê os arquivos do host** (o acesso a arquivos continua pelos tools de
arquivo aprovados, no host). `cwd` só dentro de `/workspace` (fora →
`invalid_arguments`, nunca chamada no host). Um worker ativo por conversa,
criado lazy, reutilizado entre turnos; worker falho (autofechado pelo
`execute` em erro) é descartado. Indisponibilidade (docker ausente, falha de
fábrica) é **erro nomeado `unavailable`** — nunca degradação para o host.
Aprovação por turno do `bash` inalterada (`MUTATING_TOOLS`). Os demais
`CHAT_TOOLS` (arquivos, web, git, calendar, `mcp__*`) permanecem no host.

---

## Plugins: o emissor de hooks (2026-10-02)

### D-PLUG.1 — `provides_hooks` é a única fonte do registro

O registro de callbacks sai de `plugin.yaml → provides_hooks` cruzado com as
funções de módulo de mesmo nome em `plugin.py`. Callback implementado e **não
declarado** não entra; callback declarado e **não implementado** não é erro — o
plugin só não escuta aquele hook, e o inventário diz isso explicitamente. O
caminho inverso (o plugin escrever `hooks.json`) é a D-CLI.9: arquivo que
ninguém lê é efeito fictício, agora sem volta.

### D-PLUG.2 — Este lote emite **observação**, não transformação

`EMITTED_HOOKS` tem seis nomes: `on_session_start`, `on_session_end`,
`pre_tool_call`, `post_tool_call`, `pre_llm_call`, `post_llm_call`. Os `transform_*`
e o portão `pre_verify` ficam de fora: mudar o que o modelo ou o usuário veem é
outra decisão, com política própria (injeção de conteúdo, cortar tool call,
bloquear execução). O motivo está marcado 🔴 **não mapeado** na spec
(`_reversa_sdd/plugins/design.md`) — emitir por dedução seria inventar o
contrato. `hooks list` reporta "hooks sem emissor" em vez de listar 37 nomes
como se funcionassem.

O `post_tool_call` leva `tool` e `is_error`, **não** o corpo do resultado: ele é
limitado a 32 KiB e já foi entregue ao modelo; copiá-lo para todo plugin em toda
chamada é imposto de latência para um dado cujo hook certo (transformação) não
existe ainda.

### D-PLUG.3 — Callbacks são síncronos e saem do event loop

`HookRegistry.invoke_hook` é síncrono por contrato, então o emissor despacha via
`asyncio.to_thread`: um plugin lento em `pre_tool_call` degrada a thread
auxiliar, não o loop do turno. A spec registra esse risco como aberto
(*"um plugin lento degrada todo turno sem sinal"*); mitigado, não resolvido.

### D-PLUG.4 — `plugins.disabled` é fail-closed; plugin ruim é visível

`plugins.disabled` no `config.yaml` desliga sem desinstalar. Parse
malformado (`"disabled: sim"`, lista com número, `plugins:` como lista) levanta
`ValueError` **antes** de qualquer leitura de disco: quem escreveu aquilo
acreditando que desligou não recebe um "nenhum plugin desabilitado" calado.
Composição e CLI leem a regra por `disabled_from_config`, para que o
interruptor não tenha duas gramáticas.

Do outro lado, o que é do plugin não derruba o host: manifesto inválido, módulo
que levanta, ativo sem `plugin.py` e `requires_env` ausente viram `error` /
`missing_env` **visíveis** no inventário, e os outros plugins seguem. Colisão
de nome entre bundled e usuário resolve por precedência (o bundled primeiro),
não por sobrescrita silenciosa; o nome do módulo importado leva um resumo do
caminho para que dois homônimos não se roubem o `sys.modules`.

### D-PLUG.5 — A CLI lê o registro; não há `hooks.json` para governar

`plugins list` mostra nome, versão, kind, estado, hooks declarados,
registrados, env faltando e erro. `hooks list` separa os quatro números que
antes apareciam misturados: declarados, com emissor, sem emissor, com callback
registrado — e marca cada callback `[emite]` ou `[SEM EMISSOR]`. `hooks use`
continua recusando com **69**: não existe arquivo que ele governaria, e o
caminho para desligar algo é `plugins.disabled` (D-T28.3).

### D-PLUG.6 — O hook não decide o desfecho do turno; quem cancela, cancela

A falha de um callback de `on_session_end` (inclusive um `CancelledError`
levantado dentro dele) vira **log**: o `turn_end` já foi emitido, e um observador
de terceiro que chega atrasado descreve o que aconteceu — não decide o que
acontece. Quem cancela o turno de fora continua cancelando: em
`run_persistent_cleanup` o `outcome.cancellation` é o cancelamento de **quem
aguarda** (o cleanup é shieldado), não a voz do plugin; engoli-lo quebraria
`wait_for`/TaskGroup na Cancellation externa.

O mesmo bloco define o `outcome` que o hook recebe, e ele distingue os três
desfechos: `turn_end`, `turn_error` e `interrompido`. O `GeneratorExit` do
fechamento normal do async generator **não** é falha de turno — tratá-lo como
`interrompido` mentiria justamente para o observador que existe para telemetria,
e o protocolo de `aclose` exige propagá-lo.

### D-PLUG.7 — A família `STREAM` observa em fila; o token não espera ninguém

`on_stream_start`, `on_stream_delta` e `on_stream_end` (RF-08) saem do caminho do
token por `enqueue`: síncrono, sem `await`, sem alocar quando não há quem escute,
com uma fila **bounded por callback e turno** e uma thread daemon exclusiva
consumindo essa fila. Essas threads não ocupam o executor padrão do core nem
impedem o shutdown de `asyncio.run` quando um callback bloqueia.
`HookEmitter.emit` recusa esses três com `UnknownHook` — quem
tentasse observá-los pelo caminho awaited receberia erro de programação em vez de
um callback de terceiro entre o token e o usuário.

Quatro consequências são contrato, não acidente de implementação:

- **Observar não vira intervir.** O callback recebe `callback(**item)`, e a dupla
  asterisco entrega um dict novo, dele: reescrever `payload["delta"]` muda só a
  cópia do plugin, e o texto do usuário já estava decidido antes do despacho.
  Nenhum `MappingProxyType` é necessário para isso, e nenhum levantaria
  `TypeError`: a garantia é não haver, no caminho do token, nada que o plugin
  alcance.
- **Fila cheia descarta o mais antigo e conta.** Quem observa perde o passado,
  nunca o presente nem o `on_stream_end`, e nunca segura o token. O descarte é
  logado esparso (primeiro, depois potências de dois): silencioso esconderia uma
  telemetria furada.
- **O dreno é do turno, com timeout.** O legado perde o que está em fila quando o
  processo morre. Aqui `aclose` esvazia a fila no `finally` do turno, pelo mesmo
  `run_persistent_cleanup` de D-PLUG.6, com teto de 2 s: callback que trava perde
  o worker com log e não segura o fim do turno. Cada turno recebe um
  despachante próprio a partir do registro compartilhado: fechar um turno não
  encerra as filas de outro turno ativo. A sentinela espera espaço na fila sem
  descartar uma observação adicional; essa espera também está dentro do timeout.
  O `turn_end` entra na fila após a limpeza do histórico, fechamento do gateway
  e liberação da posse do turno, e antes do dreno dos observadores. Assim uma
  falha operacional não aparece depois de um desfecho de sucesso.
  O timeout impede novos callbacks naquela fila; ele não interrompe à força um
  callback síncrono em execução. Uma thread bloqueada permanece daemon e não
  impede a saída do processo.
- **Ordem só existe dentro de um hook e turno.** Worker por (turno, hook, plugin) significa
  ordem na fila dele e **nenhuma ordem entre `start`, `delta` e `end`** — são
  threads distintas. Quem precisar de ordem usa o caminho awaited dos hooks de
  sessão; prometer ordem aqui seria um contrato que a concorrência não sustenta.

`on_interim_message` fica **sem emissor** e o relatório de hooks diz isso: não há
superfície de mensagem interina no Kairos (o legado emite para o TUI), e emitir
seria inventar superfície. Transformação de stream (RF-09/RF-11) segue fora deste
lote, como em D-PLUG.2.

---

## D-CLI.WS — workspace restrito para ferramentas do Chat na CLI

**Referências:** `_reversa_sdd/tools/requirements.md` (despacho comum e ponte
async), `_reversa_sdd/acp-adapter/requirements.md` (RF-12/RF-24b), D-03.2,
D-17.1 e D-17.3 deste documento.

O cwd do ACP é um piso de autoaprovação; uma edição externa pode ser autorizada
por diálogo. A CLI `run/chat --tools` agora usa uma fronteira mais restrita,
conforme o recorte de workspace autorizado: cwd inicial ou `--workspace`, sem
acesso a arquivos externos mesmo após aprovação. A raiz é informação do
transporte no envelope, não argumento do modelo nem parâmetro do provedor.

O turno mantém um descritor da raiz e um ContextVar próprio até terminar sua
limpeza. A ponte async para a thread do registro propaga esse contexto. As
operações nativas usam `dir_fd` e `O_NOFOLLOW`, recusam symlinks e arquivos com
múltiplos hard links, e truncam somente após verificar o descritor aberto.
Busca/listagem omitem links; patch em lote valida todos os destinos antes da
primeira escrita. Isso protege caminhos e a troca de links entre checagem e
abertura; não promete isolamento contra processos externos que movem inodes
já abertos ou alteram mounts do host.

MCP stdio, agenda configurada, Git no host e bash no host não comprovam contenção só por cwd ou
argumentos: ficam omitidos/recusados sob essa fronteira. Overrides de plugins
também são recusados. O bash Docker existente mantém seu workspace vazio
isolado. Código de plugins/hooks instalado no processo continua confiável;
a guarda não é uma sandbox de Python. Outros transportes e ACP preservam a
semântica anterior quando não fornecem workspace no envelope.

---

## D-CLI.AUTO — autorização explícita para scripts de um turno

**Referências:** `_reversa_sdd/tools/requirements.md` (RF-09/RF-10b),
`_reversa_sdd/hermes-cli/requirements.md`, D-CLI.WS e plano CLI/MCP de 2026-10-05.

A CLI usa `--allow-tool NOME`, repetível, para responder aos eventos de
aprovação do Chat com uma autorização explícita. Diferentemente do bypass
amplo do legado, a lista contém nomes exatos de ferramentas mutadoras e vale
somente para um turno com mensagem e workspace explícitos. Não é persistida
nem enviada ao modelo; não muda os schemas, o executor ou as demais guardas.
Sem a opção, JSON e pipe mantêm recusa imediata; ferramentas fora da lista
preservam a confirmação humana ou a recusa sem terminal.

A lista é congelada antes da composição do serviço. A decisão continua ligada
ao approval ID e à conversa do evento. Nomes desconhecidos, globs, MCP, Git,
agenda, aliases e sessões do Agent Runtime são recusados. Bash permanece
condicionado ao worker Docker existente; a autorização não o habilita no host.
A auditoria em stderr registra somente o nome autorizado, sem argumentos.

---

## D-CLI.SKILL.AUTHOR — autoria manual com journal SQLite recuperável

**Referências:** `_reversa_sdd/skills/requirements.md` RF-04–RF-08,
`_reversa_sdd/skills/tasks.md` T-03–T-06/T-08, domínio §2.3, D-09.1–D-09.7
e `2026-10-08-autoria-skills-design.md`.

O recorte manual usa `skills add --file`, `history` e `rollback`. O serviço
fixa `USER_FOREGROUND`/USER; conteúdo e contexto não escolhem origem e skills
legadas sem proveniência permanecem protegidas como USER. A criação valida
semver estrito sem endurecer a leitura legada, publica sem substituição e
preserva qualquer skill antiga e tombstone bundled.

**Divergência deliberada:** operações, eventos e conteúdo ficam no SQLite
canônico em vez de um ledger JSONL separado. Migração aditiva, backup e reparo
compartilham a infraestrutura existente; eventos e conteúdo são append-only.
Append-only não autentica dados contra o dono do banco que contorne as proteções.
Não existe transação única entre banco e filesystem: a evidência prepared
precede o movimento, committed exige observação da identidade e recuperação
recusa cópias idênticas com inodes diferentes. Nunca reconstruir arquivo atual
por suposição a partir do blob de um backup.

A CLI mantém descritores do home e banco vivos até encerrar a conexão, abre
SQLite pelo descritor do arquivo e revalida identidade antes de PRAGMAs ou
migração. Sem acesso seguro a esses descritores, recusa com 69. Preparações
abortadas próprias são retiradas por rename sem substituição para a área
privada preservada, em vez de unlink: a plataforma não oferece exclusão
condicional por inode, e uma troca na última janela não pode perder conteúdo.

Rollback retira o diretório inteiro para área privada, conservando evidência
e conteúdo. Edições posteriores recusam a retirada; edições concorrentes ao
movimento são devolvidas sem substituição, ou ambas as versões ficam preservadas
em conflito. O sync compartilha o lock de instalação sem mudar suas políticas
de autoria, exclusão, manifesto ou opt-out. Snapshots de catálogo e cache de
sessões anteriores permanecem intactos. Gestão autônoma, instalação do hub e
`/learn` não são entregues por este recorte.

## D-CLI.SKILL.REMOVE — remoção reversível de instalações comprovadas

Referências: `_reversa_sdd/skills/tasks.md` (T-05/T-06/T-08/T-09),
`skills/design.md`, D-10.5 e `2026-10-10-remocao-segura-design.md`.

`skills remove NOME --yes` recusa sem confirmação antes de abrir banco ou
criar lock. A retirada registra seu ID e um snapshot completo no SQLite,
incluindo binários, arquivos ocultos, diretórios vazios e permissões ordinárias.
`skills rollback ID` restaura uma remoção concluída no nome original sem
sobrescrever outra instalação. Histórico e pendências usam a timeline comum
com criações e seus rollbacks; snapshots anteriores continuam preservados.

A origem precisa ser comprovada por autoria vigente neste home e identidade
da instalação, ou pelo inventário completo do bundle instalado e manifesto v2.
Origem desconhecida/organizacional, bundled editada sem prova de autoria e
instalação de hub sem identificação anterior são recusadas. Isso não conclui
o guard organizacional geral do legado nem oferece opção para contorná-lo.

A sincronização lê exclusões persistentes sob o mesmo lock antes de copiar;
a exclusão bundled sobrevive à ausência e volta do nome no bundle, inclusive
após limpeza da entrada no manifesto. Apenas restore committed a encerra.
Preparações e conflitos de ambas as famílias bloqueiam seeding. A consulta
somente leitura não cria ou migra banco em homes antigos e recusa ledger
incompleto, corrompido ou incompatível. O marcador `.no-bundled-skills` mantém
seu significado e não é alterado pela remoção. Catálogos novos refletem a
instalação corrente; snapshots e páginas já cacheadas de sessões permanecem.

## D-CLI.SKILL — consumo explícito de skills como contexto do turno

O catálogo sob demanda começou com `--skills-catalog`, opt-in por turno único
da CLI, conforme `2026-10-08-catalogo-skills-design.md`. RF-09/RF-17 usam
snapshot imutável e cache verificado em tabelas canônicas SQLite, em vez de
`skills/index-cache/`, para compartilhar posse, migração, backup e reparo com
a sessão. O índice contém nomes/descrições; corpos chegam como resultados
da ferramenta nativa gated `skill_view`. Somente a instalação é fonte de
leitura. A capacidade termina com o turno e não amplia `read_file`, execução,
aprovação ou acesso ao workspace. Reinício conserva o snapshot e os arquivos
já lidos; divergência de um arquivo não cacheado exige nova sessão.

**Referências:** `_reversa_sdd/skills/requirements.md` (RF-05, RF-09 e RF-17),
`_reversa_sdd/adrs/009-proveniencia-de-skill.md`, D-09.1–D-09.7, D-CLI.WS,
D-CLI.AUTO e especificação `2026-10-07-cli-skills-design.md`.

O primeiro consumo de skills no Chat usa `--skill NOME`, explícito e repetível,
em uma mensagem única da CLI. O loader lê somente a instalação em `<home>/skills`,
sem seguir links, e captura snapshots imutáveis com hash do conteúdo. Mantém
as regras de leitura de frontmatter antigo, mas recusa coerções de tipos.
O parser estrito recusa aliases e limita profundidade a 64 níveis e composição
a 2.048 nós; limite de bytes sozinho não limita a expansão de YAML. Erros de
construção são traduzidos sem reproduzir valores do arquivo.

O serviço persiste a skill como contexto da mensagem user em `api_content`;
`content` conserva o pedido exibido e metadata registra nome, versão e hash.
Rodadas, retries e reinícios usam esse histórico, sem reabrir arquivos. Omitir
a seleção não apaga o contexto já enviado em mensagens anteriores.

Isso não muda schemas, aprovação, workspace, bash Docker ou credenciais.
Scripts e anexos não são carregados; não há autoria, curadoria ou alterações
de proveniência. No primeiro recorte, RF-09/RF-17 permaneceram parciais: índice
automático e leitura de referências sob demanda vieram depois. A seleção
explícita evita inserir todo o catálogo ou uma ferramenta nova no core.

### Índice automático na CLI — recorte de 25/10/2026

O [desenho aprovado](superpowers/specs/2026-10-25-indice-automatico-cli-design.md)
amplia o catálogo para `run` e `chat`, em mensagem única e no interativo. Sem
flag, ativa índice e `skill_view` quando modelo e instalação permitem;
`--skills-catalog` exige ativação e `--no-skills-catalog` a desliga sem I/O de
catálogo. O automático só tolera modelo sem tools confirmadas ou ausência
benigna/vazio genuíno; corrupção e estados inseguros continuam recusados.

A seleção é congelada uma vez sob posse do turno. O snapshot passa a existir
na primeira ativação positiva, sem persistência de vazio; permanece imutável
após reinício ou alternância de modos. Desligar não apaga conteúdo já lido no
histórico. Capacidade e orçamento fecham em cada turno; os avisos são únicos e
vão a stderr, inclusive em JSON. Schema, limites, autorização e proveniência
permanecem iguais. O booleano antigo do envelope conserva default desligado;
a intenção automática é exclusiva da CLI (ampliada para a Web em
D-CHAT.SKILLS). Runtime e gateways preservam seus contratos. O PR #119 concentra a implementação e seu aceite, sem merge
ou deploy implícitos.

---

## D-CLI.SKILL.PROVENANCE — identificação e adoção explícita de instalações

**Status em 24/10/2026:** identificação A1 e adoção/revogação A2 integradas
pelos PRs #102/#104. B1 e B2 também estão integradas e implantadas; seus
contratos estão nas entradas D-CLI.SKILL.ORG e D-CLI.SKILL.B2.
No checkpoint anterior ao merge de A2, o aceite local e os nove jobs de `5b84049` passaram
([CI](https://github.com/Patricia7sp/kairos/actions/runs/38485360298)).
Ajustes posteriores foram revalidados em seus próprios commits. As evidências
históricas desta entrada não atestam as implantações posteriores. Referência de design:
`docs/superpowers/specs/2026-10-10-proveniencia-skills-design.md`.
Referências herdadas: `_reversa_sdd/adrs/009-proveniencia-de-skill.md`,
Decisão e Alternativas; `skills/requirements.md` RF-04/RF-08;
`skills/tasks.md` T-04–T-06/T-27; domínio §2.3;
D-CLI.SKILL.AUTHOR e D-CLI.SKILL.REMOVE.

Separar autoria histórica, fonte da instalação e autoridade atual. Adoção
explícita concede administração local à instalação observada; não comprova
que o usuário escreveu seus arquivos anteriormente e não concede SEDIMENT.
Conteúdo, frontmatter, URL e rótulos de confiança não escolhem proprietário.
A autoridade de uma fonte exige prova do escritor e de sua origem: chamar
sync com uma raiz arbitrária não comprova BUNDLED, e declarar uma organização
na aquisição não comprova proteção organizacional autenticada.

A entrega foi fatiada: A1 introduziu identificação somente leitura; A2 acrescenta
adoção/revogação e sua linhagem. Publicações e continuidade de proteção por
política foram entregues posteriormente em B1/B2. A interface de identificação é:

```bash
kairos skills identify revisar-docs
kairos skills identify revisar-docs --json
```

O diagnóstico separa `historical_creation_origin`, `installation_source`
e `authorization_basis`, além de propriedade, IDs da instalação e das provas,
validade da identidade, proteção conhecida, pendências, `removivel` e motivos.
Uma origem desconhecida é um resultado válido, com autoridade `none` e
`removivel=false`: fallback USER protege legado da curadoria, mas não prova
autoria nem autoriza remoção. Edições internas não invalidam a prova da
raiz; uma raiz substituída, mesmo byte-idêntica, não renova essa prova.

A consulta não cria home, banco, lock, migração, registro ou sidecar; não
exibe conteúdo, hashes, home IDs, device/inode nem caminhos privados.
Ausência, conflito concorrente, ledger corrupto/incompatível ou impossibilidade
de atestar identidade são erros, sem JSON de sucesso. A resposta informa
`protection_coverage=namespace_and_recorded_only`: cobertura organizacional
limitada ao namespace e às proteções registradas, sem leitura de política
externa nem afirmação de guard organizacional completo. `removivel` é
diagnóstico condicionado ao instante observado e aos guards disponíveis;
remove continua revalidando, sem transação conjunta prometida entre banco
e árvore ou garantia de publicação derivada da consulta.

`identify` usa os nomes kebab-case aceitos pelo validador atual, antes de
qualquer I/O. `list` continua exibindo diretórios legados como
`Legacy_Skill`; consultá-los por `identify` é erro de uso (exit 2), com
explicação da restrição, sem renomear a instalação. `_org` também seria nome
inválido, sem implementar reconhecimento organizacional. Conteúdo legado sem
semver, em diretório com nome válido, continua consultável: essa liberdade
de conteúdo não amplia os nomes aceitos. Os demais códigos são
77 para veto conhecido, 69 para primitiva atestável indisponível e 1 para
ausência, conflito, corrupção ou falha.

**Status A1: implementado na fase A1.** Entrega no
[PR #102](https://github.com/Patricia7sp/kairos/pull/102), commit
[`33b6e7705aed7a6d847e55251dc8ba4d0e74ac41`](https://github.com/Patricia7sp/kairos/commit/33b6e7705aed7a6d847e55251dc8ba4d0e74ac41),
após revisão independente das tarefas e da branch, correções e re-revisões.
A validação local final passou com 3.746 testes e 6.239 subtestes, além de
28 testes e 26 subtestes da imagem real reconstruída, sem skip nessa etapa.
O gate Docker offline passou com 26 testes; o opt-in de AppArmor/seccomp do
host não foi executado. `runtime_live` permaneceu excluído sem credenciais.
Os nove jobs de verificação do
[CI do PR](https://github.com/Patricia7sp/kairos/actions/runs/38214100452)
passaram antes do squash-merge; o diff resultante foi conferido e é idêntico
ao conteúdo validado. Autoria histórica de uma instalação BUNDLED independente
permanece desconhecida após restore, mesmo havendo criação USER anterior
com o mesmo nome; o histórico anterior é preservado.

**Status A2: implementado nesta branch `feat/cli-skills-adoption`.** A interface
`skills adopt`/`skills unadopt` exige confirmação explícita; `--expect-adoption`
protege a revogação contra troca concorrente da adoção vigente. A/U alteram
somente autoridade e conservam arquivos, modos, snapshots e eventos anteriores.
O histórico global registra a validade observada em cada evento, sem reclassificar
o `adopt` após uma revogação.

A linhagem vincula a adoção fundadora à instalação observada; remoção e restore
preservam A/source, e o restore committed recebe uma nova identidade de instalação.
Restore derivado não ressuscita uma adoção revogada. A identidade da raiz e o
binding canônico do home são revalidados, inclusive após backup: nomes ou bytes
iguais não renovam autoridade. A exclusão associada a remoção adotada é mantida
separada do significado dos tombstones bundled antigos e só é encerrada pelo
restore committed vinculado. Não são criadas exclusões retroativas para remoções
anteriores.

O backup público conserva modos dos diretórios privados e arquiva uma cópia
SQLite consistente de `state.db`, sem seus sidecars ativos. Um checkpoint
concorrente não perde o ledger confirmado; banco inválido recusa sem resposta
de sucesso. Banco e arquivos não têm snapshot conjunto: divergência após
restauração continua recusada sem renovar identidade ou autoridade.

A correção da fronteira do backup, conforme os comentários
[#104 r4267112756](https://github.com/Patricia7sp/kairos/pull/104#discussion_r4267112756)
e [#104 r4267112766](https://github.com/Patricia7sp/kairos/pull/104#discussion_r4267112766),
recusa `state.db` não regular sem seguir links, com diagnóstico distinto de
banco ilegível. A entrada lógica é visitada mesmo se o banco surgir após a
enumeração; cada `state.db` arquivado vem da API SQLite `backup()`, incluindo
WAL confirmado, nunca do arquivo vivo. Criação antes do ponto único de
snapshot pode ser aceita; desaparecimento ou troca de identidade do banco
detectados pelas verificações, ou aparecimento observado após uma decisão
por ausência, recusam a operação.
Falhas removem o arquivo parcial desta execução sem imprimir sucesso; um
`--output` preexistente só é substituído depois de concluir o backup.
O destino não pode ser o banco ou seus sidecars. Após decidir pela ausência
do banco, mudança de namespace do home recusa conservadoramente a captura,
quando há alteração observável de mtime/ctime, inclusive se o banco é criado
e removido entre verificações; outras criações/remoções concorrentes também
podem exigir nova tentativa.
Timestamps não são contadores de eventos: granularidade e suporte do kernel
e filesystem podem ocultar mudanças transitórias no mesmo tick.

**Limite residual confirmado em 2026-10-16:** SQLite resolve o nome de
`/proc/self/fd/N` e abre seu próprio handle. O descritor observado não fixa
o que a conexão lê; uma troca ABA durante essa resolução, desfeita antes do
próximo check, pode arquivar conteúdo externo. As verificações recusam
divergências observadas, sem garantir confinamento contra quem escreve no
home. WAL/SHM/journal também são abertos por nome sem atestação própria;
checksums não comprovam sua origem. Hardlinks continuam aceitos, inclusive
com outros nomes fora do home. Fechar essas janelas exige outro vínculo
com os handles reais da conexão; varrer fds à procura do inode esperado
não basta, pois o descritor de observação já está aberto.

A captura do banco exige Linux com `/proc/self/fd` acessível, sem fallback
por caminho em outras plataformas. O archive publicado usa o modo no máximo
0600 de `mkstemp` (a umask pode restringir mais) e os metadados do novo arquivo;
substituir um `--output` anterior não preserva dono ou modo. Criar o temporário e publicar
por rename exige escrita no diretório pai. A exclusão do destino usa
`absolute()`: um arquivo anterior alcançado por alias com symlink pode ser
incluído no tar. Esses limites não são alegados como corrigidos pelo PR.
Contrato e limites na [spec de fronteira](superpowers/specs/2026-10-14-backup-state-db-fronteira-design.md).

O gate local da imagem real passou com 30 testes e 26 subtestes, sem skips
(`RealImageTests`, em 2026-10-13). O CI local completo passou com 3.831 testes e 6.309 subtestes, Ruff, shellcheck,
recall, lockfile e os três frontends (239 testes e TypeScript). O complemento
Docker offline passou com 26 testes; AppArmor/seccomp permaneceu sem opt-in.
A revisão independente final encontrou uma falha no backup público, corrigida
com testes RED→GREEN de checkpoint concorrente e banco inválido, seguidos
por nova suíte integral e reconstrução da imagem. Os nove jobs remotos do
commit `5b84049` passaram no [run 38485360298](https://github.com/Patricia7sp/kairos/actions/runs/38485360298),
com deploy pulado pela condição de PR. Esse checkpoint de `5b84049` antecede
o aceite posterior de merge/deploy e não o autoriza por si só.
Detalhes e limites em [aceite A2](superpowers/reports/2026-10-13-cli-skills-adoption.md). A2 não cria prova SEDIMENT nem estabelece política
organizacional geral. Os escopos B1/B2 foram entregues posteriormente, com
gates e evidências próprios nas respectivas entradas abaixo.

## D-CLI.SKILL.ORG — continuidade de proteção por política local

**Status em 24/10/2026: B1 integrada em `f9f9a6d` (PR #108); B2 integrada
e implantada em `da7c58c` (PR #114). A main atual `b7346ad` (PR #115)
tem CI, deploy e Quality Gate aprovados.** Spec B1 aprovada em 2026-10-14 e plano revisado pelo
usuário: `docs/superpowers/specs/2026-10-14-politica-organizacional-b1-design.md`
e `docs/superpowers/plans/2026-10-14-politica-organizacional-b1.md`.
Evidências e limites: [relatório B1](superpowers/reports/2026-10-14-politica-organizacional-b1.md).
Referências herdadas: `_reversa_sdd/skills/requirements.md:54`,
`skills/design.md:93` e §Fluxos alternativos (`:115`);
`permissions.md` §3.4; ADR 009, Consequências; D-CLI.SKILL.REMOVE.

A política local é decisão nova do Kairos. `KAIROS_SKILL_ORG_POLICY` seleciona
um JSON UTF-8 regular, absoluto, sem symlinks ou hardlinks e limitado a 1 MiB.
Ausência seleciona `none`; configuração inválida ou fonte inacessível recusa
antes do banco mutante. A sessão mantém descritores e revalida cadeia, montagem,
identidade e conteúdo antes dos efeitos. Componentes de home que surgem durante
a sessão passam a integrar a observação até seu encerramento.

O veto combina namespace reservado `skills/_org/`, binding corrente por
home/nome e proteção durável. Binding inativo também veta; adoção USER,
`--yes`, origem declarada e ausência posterior da fonte não afastam proteção
registrada. Não há `force` nem `unprotect`. CREATE e RESTORE autorizados por
seus próprios contratos preparam recibo no journal e concluem instalação e
eventos de proteção na mesma transação. Consulta, recusa e `identify` não gravam
observações. Proteção por nome sobrevive à substituição do inode e à revogação
USER, sem conceder autoria ou proveniência.

O schema v10 é aditivo e conserva as linhas canônicas A1/A2. Todos os escritores
participantes precisam ser compatíveis: clientes v8/v9 são recusados nas famílias
antigas e novas de banco v10, inclusive após reparo dos objetos derivados.
Leitores reconhecem homes antigos sem migrá-los; backup valida e conserva a
família de proteção. Restauração para outro home não transfere seus vínculos.

No uso direto da API com código B1, o chamador deve migrar explicitamente a
conexão para v10 antes de compor os serviços mutantes (#110). Mesmo em modo
`none`, `add` prepara recibo; código novo sobre banco v9 recusa com
“Schema antigo não registra recibo de proteção”. Essa recusa não é um fallback
para escritor legado. A CLI já executa a migração nessa ordem. Exemplo de
composição para um home existente, sem migração implícita no serviço:

```python
import os
from pathlib import Path

from kairos_domain.ownership import Actor
from kairos_skills.catalog import catalog_home_id
from kairos_skills.mutations import SkillMutationService
from kairos_skills.org_policy import observe_org_policy, org_policy_context
from kairos_state import connect
from kairos_state.migrations import migrate
from kairos_state.repositories.skill_mutations import SkillMutationRepository


def adicionar_skill(home: Path, arquivo: Path):
    with observe_org_policy(org_policy_context(os.environ), home) as policy:
        connection = connect(home / "state.db")
        try:
            migrate(connection)
            repository = SkillMutationRepository(connection, home_id=catalog_home_id(home))
            service = SkillMutationService(home, repository, policy=policy)
            return service.add(arquivo, actor=Actor.USER_FOREGROUND)
        finally:
            connection.close()
```

Selecionar e observar a política antes do banco mutante; mantê-la aberta na
migração e no serviço. Leitores de homes antigos continuam sem escrita nem
migração; clientes antigos seguem impedidos de escrever em v10.

Serviços e recuperações recebem sessão explícita, sem default `none`.
Recuperação não incorpora binding novo a publicação antiga sem recibo equivalente;
recibo preparado continua obrigatório mesmo se a política corrente retirar o
binding. Falha ou veto preserva pendência e versões. `identify` informa
`organization_policy`/`organization_recorded`, cobertura `policy_and_recorded`
ou `namespace_and_recorded_only` e a limitação de observação não persistida.
Diagnósticos não incluem fonte privada, conteúdo ou rótulos de organização.

Sync e promoção exigem guard nas APIs públicas e recusam alvo protegido,
inclusive ausente. B2 conserva esse veto; não prevê distribuição administrativa. Promoção também recusa operação pendente do nome sob
o lock comum, preservando destino e quarentena. Sync relata progresso parcial
com `blocked` e `failed`, sem listar o alvo vetado como copiado/atualizado; a CLI
retorna 77. Compensação e limpeza revalidam política e identidades; veto conserva
resíduos privados, inclusive após saída de contexto ou coleta de lixo.

A garantia é continuidade entre operações cooperativas. Não autentica uma
organização nem isola configuração, banco e código contra o mesmo UID.
`remove_file` tem contrato no guard, sem nova operação pública. `edit`, `patch`
e `write_file` in-place permanecem fora deste veto. B2 coordena
publicações permitidas e sua recuperação transacional, revalidando a proteção
nas fronteiras. B1 não torna um lote de sync atômico nem instala política em produção.

## D-CLI.SKILL.PROMOTE — promoção sem substituição destrutiva

Atualização em 24/10/2026: a restrição histórica abaixo foi sucedida por
[D-CLI.SKILL.B2](#d-cliskillb2--publicação-coordenada-e-autoridade-observada).
B2 já está integrada e implantada: substituição exige contexto, recibo e
intenção foreground sobre a árvore exata, com journal e recuperação. A
correção #111 permanece registrada como etapa anterior, sem `force`.

**Status: integrada à main em 22/10/2026 pelo
[PR #111](https://github.com/Patricia7sp/kairos/pull/111), `74fba82`, com
[CI e deploy verdes](https://github.com/Patricia7sp/kairos/actions/runs/39775355139)
e a stack healthy.** A revisão pós-merge do PR #108 apontou exclusão do destino
antes da tentativa de movimento.
A recusa de política ou indisponibilidade do rename podia deixar a instalação
anterior apagada. Na entrega #111, a exclusão foi retirada e a promoção usava
movimento sem substituição. Destino ocupado, inclusive em corrida, era conflito;
instalação e quarentena mantinham suas identidades e conteúdo. O fluxo não
oferecia `force`. Publicação inicial continuava real e mantinha os guards de B1.

Essa restrição histórica vigorou no fluxo legado entre #111 e B2: a API de
#111 não suportava substituir uma instalação. B2 passou a oferecer substituição
coordenada, com os contratos da seção própria; remover a instalação não é etapa
de atualização. Na publicação inicial de #111, recusa ou falha após rename
podia retornar erro com a árvore já no destino; não havia recuperação automática
nem garantia de quarentena ainda presente nessa fronteira. Sync mantinha seu
contrato próprio; #111 não oferecia journal/recuperação de publicação nem
atomicidade de lote. Esses limites são históricos daquele recorte; B2 acrescentou
journal e recuperação por item, sem prometer atomicidade de lote. Evidências de #111 no
[relatório da correção](superpowers/reports/2026-10-21-promocao-segura.md).

## D-09.GATES — matriz de ações prevalece sobre contagem textual

**Status: proposta de interpretação; não implementada nem aprovada.**
Referências: `_reversa_sdd/skills/requirements.md:53–54`,
`skills/design.md:86–95`, `permissions.md` §3.4 e
`skills/tasks.md` T-08 (`:62–65`). As fontes permanecem inalteradas.

`skills/design.md:93` e `skills/requirements.md:54` confirmam
`_org_mirror_write_guard` somente em `delete` e `remove_file`. A matriz
explícita limita `_validate_frontmatter(new_skill=True)` a `create`;
`_apply_skill_write_gate` cobre as seis mutações e
`_background_review_preflight` cobre as cinco mutações de uma skill existente.
Assim, `create` passa por dois portões e `delete` por três, preservando a
ordem dos portões aplicáveis.

A frase de `skills/design.md:95` e o critério de T-08 que contam quatro
portões para `delete` conflitam com essa matriz. Propõe-se usar a cobertura
explícita ação×portão como contrato e testar suas células quando forem
implementadas, sem acrescentar validação de nova criação à exclusão para
satisfazer a contagem textual. Guards novos de publicações ou de proteção
local devem ser registrados como decisões novas, não atribuídos à fonte.

## D-SEC.E13 — coletores de runtime e dependências sem cobertura presumida

Referências: plano-mestre da Fase 2, E1.3; spec de evolução v0.2 §8.3.

O plano propõe `Detector.run(snapshot, context) -> CheckResult`. Um detector
cobre mais de um check obrigatório e produz achados, então `run` devolve
`DetectorOutput` (checks + achados) e `run_detector` normaliza a saída:
exceção vira `failed/collection_error` sem mensagem; check omitido, duplicado
ou inventado vira `failed/invalid_result`. `AuditContext` tem só alvo, revisão
e origens de egress aprovadas (`https://host[:porta]`, ou `http` em loopback);
userinfo, caminho e query são recusados.

`runtime_config` usa a mesma `WorkerPolicy.validate` do runtime como veredito
de conformidade e acrescenta controles itemizados com severidade. Observação
ausente fica `unavailable`, campo ausente reduz a cobertura, e nome, rótulo ou
imagem não substituem a inspeção. A observação carrega o alvo inspecionado,
que precisa coincidir com o alvo do contexto e com o worker declarado. A saída
crua do `docker container inspect` (lista com um objeto) é desembrulhada.
Backend observado diferente do declarado, em qualquer sentido, gera
`SEC-RT-001`. O backend `local` não tem coletor, então o perfil fica
`unknown`. Os achados não reproduzem valores observados.

`run_detector` invalida todos os checks declarados quando a saída foge do
contrato: tipo errado, campos que não são tuplas, check omitido, duplicado ou
inventado.

`dependency_advisories` faz o inventário da cópia autorizada sem instalar e sem
rede. Só versões travadas por lockfile (`uv.lock`, `package-lock.json`) ou pin
exato em arquivos de requirements/constraints `.txt` são consultadas.

Regra de escopo do lock: o manifesto é travado pelo lock do próprio diretório
ou pelo lock da raiz de um workspace explícito que o declare como membro
(`[tool.uv.workspace] members`/`exclude`, `workspaces` do `package.json`, com
glob por segmento). Lock de ancestral sem essa declaração não trava o
subprojeto. Toda dependência declarada precisa aparecer no lock que a trava.
Em Python, isso vale para `project.dependencies`, `optional-dependencies`,
`dependency-groups`, `tool.uv.dev-dependencies` e as tabelas
`tool.poetry.*dependencies`. Em npm, vale para `dependencies`,
`devDependencies` e `optionalDependencies`; `peerDependencies` exigem lock,
mas ficam fora da correlação. Os códigos de cobertura são:

- `lock_missing`: manifesto com dependências sem lock que o trave;
- `lock_divergent`: dependência declarada ausente do lock;
- `unsupported_manifest`: manifesto conhecido que o perfil não analisa
  (`setup.py`, `Pipfile`, `poetry.lock`, `yarn.lock`, `go.mod`,
  `Cargo.toml` e outros) ou `pyproject.toml` com dependências dinâmicas.

`not_applicable` exige que não haja nenhum arquivo dessa lista conhecida.
Ecossistemas fora dela não são reconhecidos, e isso aparece no escopo do
relatório. Os nomes de manifesto são comparados sem diferenciar maiúsculas.
`requirements/*.in`, `[tool.pdm.dev-dependencies]` e `[tool.hatch.envs.*]`
(`dependencies`/`extra-dependencies`) também são reconhecidos. Em
`workspaces` do npm, um padrão com `!` exclui o diretório.

`setup.py` só conta como manifesto com evidência, e o arquivo nunca é
executado. Quando um `pyproject.toml` irmão traz `[project]` com dependências
estáticas, o `setup.py` é shim e não conta. Fora isso, conta se houver
`setup.cfg` ou `pyproject.toml` irmão, ou se o texto importar `setuptools` ou
`distutils`. Assim, scripts homônimos (o comando `kairos setup`, o OAuth do
Google Workspace) não derrubam a auditoria para `unknown`. O risco residual é
um `setup.py` de pacote sem nenhuma dessas evidências.

Versões PyPI são comparadas na forma canônica PEP 440, com implementação
própria e sem dependência nova. Uma versão com rótulo local
(`2.1.0+cpu`) consulta também a versão pública (`2.1.0`). Advisory que cita
o rótulo local exato continua exato. Alias npm consulta o pacote real
indicado pelo campo `name` do lock.

A consulta passa por `AdvisorySource`, cujo `egress` é obrigatório: `None`
para fonte local ou uma origem aprovada no contexto. Sem fonte, sem `egress`
ou com egress fora do contexto, o resultado é `not_configured`, e a fonte não
é chamada. Fonte fora do ar dá `source_unavailable`. Resposta fora do
contrato, pacote não consultado ou proveniência de outra fonte dão
`invalid_result`. Advisory repetido fica com a maior severidade.

O relatório sempre registra a proveniência da base consultada (id, versão,
data de geração e digest), mesmo sem achados. A base local
`kairos-advisories/1` exige `generated_at` e `database_version`, valida cada
entrada mesmo com `versions: []`, compara versões exatas e não interpreta
faixas. `generated_at` precisa ser uma data real e não futura; caso
contrário, o resultado é `invalid_result`. A idade máxima aceitável da base
fica para a decisão da operadora junto com a escolha da fonte.

Nenhum dos dois perfis está ligado à CLI, à Web ou ao cron. Eles só aparecem
quando um chamador fornece a observação ou o snapshot.

### Integração (E1.3-int)

`kairos_security/profiles.py` é a fonte única dos perfis que o `AuditService`
executa. Hoje ela tem só `snapshot_static`. O módulo não tem importações, para
que a partida da CLI não carregue modelos, auditor nem `kairos_tools`; o
`__init__` do pacote carrega os nomes públicos sob demanda.
`SERVICE_PROFILES` (`kairos_security/policy.py`) deriva dela. Serviço,
coletor, ponte e monitor desempacotam o conjunto, então anunciar um perfil sem
ligá-los falha na importação. Da fonte única derivam:

- a disponibilidade das propostas do monitor;
- o perfil aceito por `validate_security_monitor`;
- as opções de `--proposal` de `kairos cron audit-create`. A proposta
  `semanal-ampla` não aparece mais nas opções nem na ajuda.

A Web já recusava qualquer monitor de auditoria, que só nasce pelo
`audit-create`.

Os dois perfis seguem desligados, e isso é deliberado. Ligar qualquer um
exige decisões ainda abertas:

- **`runtime_config`.** O `AuditService` roda no broker. O acesso do broker ao
  Docker depende da topologia:
  - No `compose.yaml` base, o broker é confiável e administra os workers
    diretamente: tem o grupo do Docker (`group_add`) e monta
    `/var/run/docker.sock`.
  - Com o overlay `compose.worker-admin.yaml` (runtime Docker mediado), o
    `group_add` é zerado e o socket sai do broker. Só o administrador de
    workers, outro processo com outro UID, inspeciona containers.

  A ligação precisa valer na topologia mediada. Por isso o perfil não pode
  depender do socket do broker, e o canal do administrador é necessário. O
  protocolo dele (`ready`, `create`, `status`, `remove`) devolve somente o
  estado e o AppArmor. Uma recusa por política (`refused`) e uma falha de
  infraestrutura (`unavailable`) não trazem a inspeção. Ligar o perfil exige:
  1. **Canal privilegiado.** Acrescentar ao administrador uma operação de
     inspeção que devolva a observação sanitizada, com os campos da
     `WorkerPolicy`. A alternativa é aceitar como observação o atestado do
     `status`, que já roda `WorkerPolicy.validate`, a sonda de kernel e a
     versão do Codex. Nessa alternativa, uma divergência vira `unknown` em
     vez de achado com severidade.
  2. **Autoridade sobre o alvo.** Workers são por sessão e efêmeros. É preciso
     definir quem pode auditar qual worker e com qual grant; hoje a
     autoridade só conhece projeto, revisão e grant de leitura.
  3. **Registro.** O `AuditRun` é indexado por projeto, revisão e
     `scope_digest`, e o schema restringe `CHECK(profile = 'snapshot_static')`.
     Um alvo de runtime exige migração e um seletor próprio. Sem worker vivo,
     o perfil fica `unavailable`, nunca `not_applicable`.
- **`dependency_advisories`.** A consulta externa está bloqueada pela decisão
  sem egress. O inventário local poderia rodar sobre o mesmo snapshot do
  serviço, mas não foi ligado por dois motivos:
  1. Como perfil próprio, ele ficaria `unknown` em todo projeto com
     manifesto. O monitor alertaria a perda de cobertura a cada execução, e
     isso é ruído sem sinal novo.
  2. Como check dentro de `snapshot_static`, mudaria a cobertura obrigatória
     de um perfil já aceito, com regressão de `pass` para `unknown`. Também
     mudaria o vocabulário que `validate_audit_result`, `finding_refs`, a base
     do monitor e a projeção da prova de exceção validam.

  A ligação fica para quando a fonte de advisories for decidida.

Quando um perfil for ligado, ele entra em `kairos_security/profiles.py`, e os testes de
anúncio passam a exigir a proposta e o monitor correspondentes. A
compatibilidade com os resultados gravados (modo legado de
`validate_audit_result`, base do monitor e projeção da exceção) precisa ser
tratada nessa mesma mudança.

## D-CRON.STREAK — job que só falha para e diz por quê

O legado previa `SCHEDULED → ERROR` por `failure_streak` alto
(`kairos_domain/machines.py`), mas a transição nunca tinha sido ligada: um job
podia falhar indefinidamente sem aviso. O motivo público do turno passa a ser
gravado no histórico e no job. A pausa automática reaproveita `paused`, em vez de
criar um estado novo, e Retomar zera a contagem.

- Falha definitiva (`retryable=False`): pausa após 5 seguidas.
- Falha transitória: 20 seguidas **e** 24 horas, para que um limite diário do
  provedor não desligue um job frequente.
- Monitor de auditoria nunca é pausado assim: desligar vigilância é decisão de
  quem opera.

O aviso aparece em Automações e em Registros; não há envio ativo por canal.

## D-CHAT.MODELO — modelo indisponível é erro de turno, não exceção

Um modelo retirado do catálogo vira `turn_error` com `model_unavailable` em todas
as superfícies. O Kairos não escolhe substituto: a troca pode gerar cobrança.

## D-CHAT.IDENTIDADE — quem é o assistente, que dia é hoje e "Sobre mim"

Todo turno comum abre com uma mensagem de sistema: identidade, data no fuso de
quem conversa e, quando permitido, o texto de "Sobre mim". O texto é remontado a
cada turno, não congelado na sessão: a data não envelhece e desligar vale já na
próxima mensagem. Muda no máximo uma vez por dia ou quando a pessoa edita, então
o prefixo continua aproveitável pelo cache do provedor.

- Só a pessoa escreve o "Sobre mim". As ferramentas de arquivo recusam
  `about-me.json` e os segredos do home (`auth.json`, `credential-index.json`,
  `web-token`, `.env`) por caminho, link simbólico ou hard link, em leitura,
  escrita, busca e listagem. `bash` e servidores MCP não passam por essa barreira:
  neles o limite é a aprovação da chamada.
- Vai apenas às superfícies pessoais (Web, voz e CLI). Canais de mensagem e
  agendamentos recebem identidade e data, nunca o texto pessoal.
- Modelo gratuito exige uma escolha à parte, desligada por padrão. Preço
  desconhecido conta como gratuito, porque pode ser a camada gratuita da conta;
  OpenAI e Anthropic são exceção, por não terem uma na API. Modelo fora do catálogo
  não recebe o texto.
- A tela mostra as duas versões enviadas (modelos pagos e gratuitos), montadas pela
  mesma função do envio, sem supor qual modelo cada conversa usa.
- As respostas ficam no histórico: trocar de modelo ou compartilhar a conversa leva
  o que o modelo já tiver citado. A tela avisa.
- O Chat protegido mantém o contrato fechado e não recebe nada disto.

## D-CHAT.SKILLS — índice automático na Web e skills por categoria

Substitui o limite "a intenção automática é exclusiva da CLI". A Web pede o índice
quando o modelo aceita ferramentas e o botão "Usar skills" está ligado, que é o
padrão. Na Web o catálogo é complemento: indisponível, o turno segue sem ele e a
tela diz isso. A CLI continua recusando, porque lá existe `--no-skills-catalog`.

O leitor aceita `NOME`, `CATEGORIA/NOME` e `CATEGORIA/GRUPO/NOME`, os formatos que a
imagem e o editor da Web gravam. A instalação plana vence (só na leitura: o sync de
D-09.SYNC continua sem precedência silenciosa); o mesmo nome em duas
categorias é ambíguo e fica de fora, contado como omitido. `skills-disabled.json`
passa a valer para o catálogo, com o mesmo identificador da tela; ilegível, recusa
o catálogo em vez de religar o que foi desligado. O snapshot segue imutável por
conversa: ligar ou desligar vale para conversas novas.

Pendências conhecidas: o manifesto se repete por conversa, sem deduplicação por
digest; e acima de 256 skills o catálogo é recusado, o que na CLI exige
`--no-skills-catalog`.

## D-PROV.CONTAS — chave de API e contas de assinatura

- **Assinatura Claude: só pelo Claude Code oficial, e desligada até a pessoa ativar.**
  A Anthropic não permite que aplicativos de terceiros ofereçam o login do Claude.ai
  nem intermedeiem suas credenciais. Por isso o Kairos não tem tela de login, não lê
  o arquivo de credenciais e não recebe token: a pessoa entra no Claude Code pelo
  terminal, e o Kairos executa o programa sem alterá-lo. É uma área cinzenta que a
  Anthropic pode restringir sem aviso; quem ativa decide isso. A API com chave
  própria continua sendo o provedor `anthropic`.
- O Claude Code roda sem ferramentas, configurações, memória nem sessão gravada, com
  uma rodada por chamada e um ambiente que não herda chaves nem segredos do Kairos.
  As ferramentas do Kairos são descritas a ele por um servidor que recusa executar:
  quem executa, com as aprovações de sempre, é o Kairos.
- Cada mensagem vai com `client_composed`. Sem isso, um `@caminho` no texto, vindo até
  de um canal, faria o Claude Code abrir o arquivo. Versões que ignoram o campo
  (antes da 2.1.248) são recusadas.
- Ele só aceita mensagens da pessoa, então a conversa anterior vai como registro em
  JSON. O programa se identifica como ele mesmo; não imitamos outro cliente.
- `claude-account/` guarda o login do Claude Code: fica fora do backup e das
  ferramentas de arquivo. Um terminal aprovado pela pessoa ainda o alcança, como já
  acontece com o login do Codex.
- O consumo mostrado vem dos próprios programas (`/usage` do Claude Code e
  `account/rateLimits/read` do Codex). O primeiro é experimental e pode mudar. Para a
  conta ChatGPT do provedor `chatgpt` não há consulta oficial, só o link da OpenAI.
- Para o "Sobre mim", a assinatura Claude segue a regra da conta ChatGPT, abaixo.
- **ChatGPT** tem programa oficial para aplicativos de código aberto e locais
  (Sign in with ChatGPT). É um provedor separado do `openai` por chave, para que
  a troca de forma de cobrança seja sempre uma escolha visível.
- A OpenAI só devolve a autorização para `127.0.0.1`, e o Kairos costuma rodar em
  outra máquina: a pessoa cola o endereço de retorno. O código vale uma vez e só
  serve com o segredo PKCE, que não sai do servidor.
- Os tokens ficam no cofre. `chatgpt-account.json` guarda o registro da conta
  (identificador emitido, e-mail e identificador deste servidor), sem segredo.
- Uma conta por vez; trocar exige desconectar. "Desconectar" e `kairos logout`
  encerram também a sessão na OpenAI e avisam quando ela não confirma.
- O token de renovação é de uso único. Restaurar um backup antigo do perfil pode,
  portanto, exigir entrar de novo.
- O plano recusa temperatura e teto de saída; o Kairos não os envia.
- Para o "Sobre mim", o plano conta como modelo gratuito: contas pessoais do ChatGPT
  podem usar conversas para treino, então o envio depende da mesma permissão.
- A OpenAI recebe `store: false`: o histórico já é do Kairos.
- Na Anthropic, sistema e fim da conversa são marcados para cache. A escrita custa
  um pouco mais e a releitura, bem menos; as rodadas de ferramenta relêem ambos.
- Modelos descobertos pela API entram com ferramentas; famílias sem function
  calling confirmado ficam sem. Stream sem evento final é falha, não resposta.

## D-PROV.GASTOS — teto para modelos cobrados por uso

- O registro fica em `spend.db`, fora de `state.db`: apagar uma conversa não devolve
  o dinheiro, e voltar de versão não esbarra em migração. O backup o copia pelo SQLite.
- Toda chamada paga é registrada antes de sair e fechada com o valor depois. Se o
  registro não pode ser lido ou gravado, a chamada paga é recusada.
- Vale o valor que o provedor informou (OpenRouter); sem ele, o preço do catálogo vezes
  o consumo. Resposta interrompida entra por estimativa. Chamada recusada pelo provedor
  antes de produzir algo não conta.
- **Assinatura, modelo local e modelo gratuito não entram no teto.** Se um modelo dado
  como gratuito informar cobrança, ela é registrada.
- Provedor cobrado sem preço conhecido só é chamado depois de liberado em Ajustes, e o
  gasto dele aparece como chamada sem valor.
- Padrão: US$ 1 por dia e US$ 10 por mês, no fuso de quem salvou os limites (UTC até lá).
- O valor só é conhecido no fim da resposta: a última chamada, ou várias simultâneas,
  podem passar do teto. A trava exata é o limite da própria chave no provedor.
- Fora do alcance: o Chat protegido e os agentes de runtime (Codex), que não passam pelo
  serviço de interação do painel.

## Ainda em aberto

### Fonte de advisories de dependências

A escolha de um serviço externo (ex.: OSV), com origem, versão, licença,
semântica de faixas e egress, é decisão pendente da operadora. Até lá,
`dependency_advisories` só fica completo com uma base local aprovada. Sem ela,
o resultado é `unknown`.

### `messages.id` continua não sendo estável

`AUTOINCREMENT`, re-sequenciado pela compactação; os consumidores
re-resolvem por conteúdo. Foi **oferecido e não selecionado** na Tarefa 01:
corrigir exige id imutável (ex.: `message_uid` ULID + `seq` de ordenação) e
toca compressão, FTS, watermark, rewind e todos os consumidores — alcance
muito além do schema. Fica registrado como dívida herdada consciente, a ser
revisitada na Tarefa 05 (`hermes-state`) se ainda fizer sentido.


### Remoção de instalações de plugins

`kairos plugins remove NOME --yes` retira somente o filho imediato de
`plugins/`, sem importar módulos, ler manifesto ou carregar configuração.
`plugin-data/`, outros plugins e bundles permanecem preservados. Callbacks já
carregados exigem reinício dos processos; o comando não oferece hot reload.

A retirada usa lock e descritores, inventário limitado sem conteúdo e rename
sem substituição. As provas imutáveis em `.plugins-retired/ID/` precedem o
rename; só o resultado terminal durável comprova a remoção. Uma interrupção
com original íntegro ainda instalado permite registrar aborto. Resíduos,
conflitos e ausência sem resultado terminal recusam sucesso e não retomam
limpeza automaticamente. O stderr JSON inclui `retirado` e `residuo_id` para
inspeção de retirada parcial; não promete restaurar arquivos já apagados.

Criação segura de diretórios privados exige filesystem local atestável
(ext2/3/4, XFS, Btrfs ou tmpfs); overlay, FUSE e filesystems remotos são
recusados. Entradas especiais, links, hardlinks e outros mounts também
recusam a operação antes da exclusão.


## D-CLI.SKILL.B2 — publicação coordenada e autoridade observada

**Status em 24/10/2026: integrada e implantada pelo PR #114 (`da7c58c`),
com revisão independente e CI aprovados. O follow-up #115 (`b7346ad`)
entregou backup síncrono; CI, deploy e Quality Gate da main aprovados.**
Evidências e limites: [fechamento B2/backup](superpowers/reports/2026-10-24-fechamento-b2-backup.md).
[Spec](superpowers/specs/2026-10-21-publicacao-skills-b2-design.md),
[plano](superpowers/plans/2026-10-22-publicacao-skills-b2.md) e
[relatório](superpowers/reports/2026-10-22-publicacao-skills-b2.md).

Sync e promoção pessoal passam pelo mesmo coordenador, sessão de lock/banco e
política viva. Staging é cópia, inclusive entre devices; a versão anterior fica
no snapshot privado. PREPARED antecede movimentos; COMMITTED antecede as
confirmações independentes de manifesto e limpeza. Eventos de confirmação não
reinstalam a árvore nem ressuscitam adoção. O schema v11 é aditivo e só passou
a ser padrão em T7; clientes antigos são recusados após migração/reparo.

Aquisição verificada associa recibo à raiz e à árvore escaneada, sem conceder
autoria USER ou autoridade de remoção. Promoção exige intenção foreground
sobre a árvore exata para substituir. Bytes iguais em outro inode não renovam
autoridade. Pendências bloqueiam o nome nas quatro famílias. Fonte excluída
sem confirmação durável mantém limpeza pendente; não inferir autoria pela
ausência. Órfãos desconhecidos permanecem preservados.

Backup v11 segura o lock comum durante a captura autoritativa e atesta os
artefatos antes/depois. Home novo sem skills não precisa criar a pasta. Se um
bootstrap concorrente criar/migrar v11, a parcial é descartada e repetida sob
lock, sem aceitar troca de um banco previamente observado. Restore preserva
eventos e inventários, sem renovar identidades, adoções ou bindings; banco
isolado não é recuperação integral. Reparo recria derivados e não conclui
pendências. Fonte externa não entra implicitamente no arquivo.

O pacote tem fonte acima de 64 KiB: o preflight recusa o nome afetado e
permite publicar as demais, com resultado parcial explícito e status não zero.
Não ampliar limites nem declarar sync completo desse pacote como validado.
A validação local pós-revisão passou com 4064 testes e 6502 subtestes, além
de imagem32 sem skips e Docker offline26/1 skip. Inclui102 SIGKILLs, backup
e restore reais. O Quality Gate local anterior do Sonar teve erro; isso permanece evidência
histórica. O follow-up #115 resolveu S7493 e a análise da main `b7346ad`
aprovou o gate, com confiabilidade nova A.

## D-CLI.SKILL.LEARN — autoria por modelo com confirmação vinculada

MVP da CLI integrado pelo PR #121 em `f474368`, em 27/10/2026; CI,
deploy e conferência das fontes instaladas registrados no
[fechamento](superpowers/reports/2026-10-28-fechamento-learn-cli.md).

Referências: `skills/requirements.md` RF-01/RF-02/RF-04/RF-08 e
`skills/tasks.md` T-20–T-22; desenho
`docs/superpowers/specs/2026-10-26-learn-cli-design.md`, aprovado com correções.

O MVP reconhece `/learn <pedido>` somente na entrada CLI e ativa o loop normal
com `skill_create` exclusivo, sem preparar/injetar catálogo ou `skill_view`.
O prompt é montado no request transitório, nunca em `api_content`; retries
mantêm o mesmo contexto e o turno seguinte relê somente o pedido original.
Se o modelo pergunta, o turno encerra sem criação e novo `/learn` é necessário.

A proposta validada fica em memória, ligada a conversa/chamada/ID/hash. O
terminal mostra nome, descrição e texto completo com controles escapados;
somente `criar NOME` libera a publicação. Aprovações genéricas, `--allow-tool`,
JSON e pipe não autorizam. O primeiro COMMITTED revoga imediatamente a
capacidade; reserva exclusiva, recusa e finally impedem reutilização.

`SkillMutationService.add_text` compartilha a publicação manual: ator
USER_FOREGROUND, proveniência USER, política organizacional, lock, journal,
verificação de bytes/identidade e rollback. I/O roda em worker com contexto do
turno; cancelamento revoga a capacidade e drena o escritor antes de liberar
ownership. Guardas anteriores à publicação recusam perda de posse. Operação
já publicada segue o journal, sem promessa de desfazer efeitos retroativamente.
O JSON completo permanece limitado a 16 KiB; a entrada manual conserva 64 KiB.

Conversa ativa e pedido cobrem RF-02 parcialmente. Diretórios/URLs, edição,
curadoria, workflows e hub permanecem pendentes. Snapshots antigos não são
ampliados pela criação. Não se afirma proteção contra outro processo do mesmo
UID nem aceite externo com credenciais reais.

## D-E1.6.EVENTS — eventos de segurança em diário próprio, ao lado do operacional

Referência: plano-mestre da Fase 2, "Eventos e evidências" e E1.6.

O plano pede estender o diário operacional com campos versionados. O diário
existente (`logs/service-events.jsonl`) guarda só códigos e contadores fixos e
gira por tamanho, descartando sem aviso — incompatível com retenção por idade,
teto, aviso antes do descarte e hold de incidente. Os eventos de segurança
ficam por isso em `logs/security/`, com um segmento por dia UTC, reutilizando
as mesmas primitivas (diretório privado sem links, `flock`, `fsync`). O diário
operacional, seu formato e seus leitores (`kairos logs`, `/api/logs`)
permanecem inalterados; nenhum campo histórico é fabricado para registros
antigos.

`kairos_security/events.py` é o catálogo: cada tipo declara componente, ação,
correlação (`global`, `session`, `task`), decisão (`deny` ou
`not_applicable`), resultados, códigos de justificativa e revisões aplicáveis.
Não há campo de texto livre: justificativa é código do catálogo, alvo é
referência estrutural sem barras e ferramenta guarda `tool_call_id` e um digest
HMAC com chave local dos argumentos. Revisão não coletada é `unknown`
explícito; `not_applicable` só vem do tipo do evento. Evento vinculado sem
contexto de correlação não é gravado (`unbound`), e toda emissão devolve um
resultado explícito contado em `degradation_snapshot()`; nada levanta para o
chamador.

Complementos da mesma entrega:

- **Identificadores sem prosa.** `project_id`, sessão e tarefa aceitam só
  `[A-Za-z0-9_.:-]`; rótulos exibíveis com espaço viram `label-<digest>` por
  `project_ref`. Um rótulo livre cabia uma frase de raciocínio inteira.
- **Orçamento anônimo e agregação** (revisão independente). Negações
  disparáveis sem credencial (cookie, assinatura/token de canal, remetente,
  ingresso do Chat protegido) vão para arquivos `.anon` e não passam de 20% do
  teto; os resumos de supressão usam o restante da fatia anônima (até 25%).
  Os demais eventos usam o teto inteiro, então ao menos 75% fica reservado a
  eventos vinculados. Além disso há cota de 60 por minuto por
  tipo/motivo/alvo, medida pelo relógio do evento. O excedente vira
  `suppressed` e é agregado em `security_journal.suppressed` com `count`: o
  primeiro resumo sai logo, e sob supressão contínua no máximo um por hora
  por tipo/causa. Resumo que não cabe fica pendente em memória.
- **Folga só para retenção.** Apenas `retention.discard_scheduled`,
  `retention.discarded` e os eventos de hold podem usar a folga fixa de
  64 KiB acima do teto. Com o diário cheio sob inundação contínua, a retenção
  ainda grava o aviso, descarta no prazo e os eventos vinculados voltam a ser
  gravados (testado com relógio controlado).
- **Limites conhecidos.** A contagem pendente de supressão vive na memória do
  processo: há uma tentativa de gravá-la ao encerrar (`atexit`), mas um crash
  ou um diário sem espaço na saída perdem essa contagem. A degradação gravada
  em `degradation.json` acumula sem reset automático; `kairos security-events
  status --reset-degradation` zera e registra `security_journal.degradation_reset`.
  Linhas v1 gravadas antes da introdução de `count` (só em homes de
  desenvolvimento desta branch) não são lidas: apague `logs/security` nesses
  homes.
- **Agregação por operação.** Recusas do workspace dentro de uma chamada de
  ferramenta (`registry.dispatch` abre `denial_batch`) viram um evento por
  motivo com `count`; uma busca que encontra 300 links não é rajada.
- **Campos opcionais explícitos.** `tool_call_id` ausente é gravado como nulo
  (o chamador não correlacionou a chamada), não recusado. `arg_keys` só lista
  nomes declarados no schema da ferramenta; os demais entram em `arg_count`.
  Identificadores são validados pelo formato (e prefixo de credencial no
  início), não pela heurística de entropia, que recusava ids legítimos.
- **Falhas de armazenamento.** `config.yaml` inválido não silencia a emissão:
  grava com os padrões e registra `retention.config_invalid` uma vez por
  processo (a retenção continua recusando descartar). Linha final sem `\n`
  (gravação interrompida) vai para `quarantine-AAAAMMDD.partial` antes do
  próximo append; leitura estrita continua recusando diário inválido e a
  leitura tolerante isola linhas com limitação explícita. Exceção inesperada
  na emissão vira `failed`. Degradação não-`written` é acumulada em
  `degradation.json` e exposta por `kairos security-events status`.
- **Retenção.** Padrão de 30 dias, teto de 8 MiB, aviso mínimo de 24 h,
  configuráveis em `security_events`. Configuração inválida não descarta.
  Sem o evento de aviso gravado não há agendamento; o descarte apaga todos os
  arquivos do dia (eventos, `.anon` e quarentena).
  Pressão começa em 80% do teto e nunca toca o segmento do dia. No teto, a
  gravação é recusada (`storage_full`) em vez de sobrescrever. Hold de
  incidente bloqueia o descarte e zera o aviso anterior.
- **Investigação.** Só leitura, regras fixas, confiança máxima 0,8 e status
  sempre `hypothesis`. Diário ausente ou inválido é `unavailable`/`error` com
  limitação explícita, nunca resultado limpo.

## D-FS.FD1 — cadeia de diretórios com retenção híbrida e identidade com geração do inode

`open_directory` retinha um descritor por componente do caminho, e o orçamento
de descritores dependia da profundidade do home. Agora cada componente guarda a
identidade observada e a verificação refaz a caminhada da raiz com
`O_PATH|O_NOFOLLOW` (`PathLink`).

Sem o descritor retido, um ancestral apagado e recriado pode herdar o mesmo
número de inode (ext4 reusou o inode em 40 de 40 tentativas na revisão), e
`(dev, ino, montagem)` deixa de distingui-los. A regra é híbrida:

- **Componente com geração confiável**: tem handle de `name_to_handle_at`
  (`AT_HANDLE_FID`, com recuo para o handle simples em kernel sem o flag) e está
  num sistema de arquivos cujo handle carrega uma geração renovada a cada inode
  novo, verificado por `fstatfs`: ext2/3/4, xfs, btrfs e tmpfs. A identidade é
  `(dev, ino, montagem, handle)` e o descritor é fechado. A montagem vem do
  próprio `name_to_handle_at`, igual ao `mnt_id` do fdinfo (conferido em ext4,
  tmpfs e overlay), sem abrir /proc.
- **Componente sem geração confiável**: overlay, sistema de arquivos fora da
  lista ou sem handle. O descritor fica retido e o inode preso não pode ser
  reusado; a identidade é `(dev, ino, montagem do fdinfo)`. O overlay não está
  na lista porque, no kernel 7.0, devolve handle tipo 0x81 (`FILEID_INO64_GEN`)
  com geração zero: apagar e recriar o pai deu handle idêntico em 40 de 40. A
  decisão é pelo tipo do sistema de arquivos, não pelo tipo do handle.

Cadeias que atravessam os mesmos ancestrais sem geração dividem a retenção (um
descritor por inode distinto no processo, com contagem de referências). Custo
medido no sync bundled de 10 skills: pico de 55 descritores em ext4; 57 com dois
ancestrais em overlay (o caso do container, `/` e `/opt` acima de `/opt/data`);
70 com 15 componentes em overlay. Sem o compartilhamento, este último chegava a
248.

Erros de `name_to_handle_at` diferentes de "sem suporte" (`EOPNOTSUPP`,
`ENOSYS`) recusam (`inode_identity`). É decisão, não acidente: um filtro seccomp
que devolve `EPERM` para a syscall faz toda abertura de cadeia recusar. A
alternativa seria tratar `EPERM` como "sem suporte" e reter o componente, mas o
mesmo `EPERM` também vem de LSMs e de políticas que negam o acesso ao inode, e
rebaixar a identidade em silêncio nesses casos esconde o problema. Quem rodar
sob um perfil assim precisa liberar `name_to_handle_at`.

A chave da retenção compartilhada é `(dev, ino, handle bruto)`, com o handle
mesmo quando a geração não é confiável. Em FUSE que não garante números de inode
únicos, dois inodes distintos com o mesmo `(dev, ino)` só não se confundem se o
sistema de arquivos oferecer handles distintos; sem handle, a colisão continua
possível e um componente pode ser dado como preso pelo descritor de outro inode.
Esse risco é o mesmo que a identidade `(dev, ino)` já tem em todo o resto do
código nesses sistemas de arquivos, que não são suportados para o home.

Cada cadeia solta o que reteve uma única vez (`PathLink.close`, idempotente sob a
trava do conjunto retido); uma liberação repetida não toca a retenção de outras
cadeias.

## D-FS.FD2 — a prova de árvore carrega o handle com a geração do inode

A prova de uma árvore (`TreeEntry`) identificava cada entrada por `(dispositivo,
inode)`. Apagar e recriar a árvore no mesmo lugar, como faz uma restauração de
backup extraída sobre o home, reusa os números de inode em ext4, e uma
restauração preparada voltava a casar com a prova (o teste de adoção/backup
falhava 3/42). `TreeEntry.handle` guarda, em hex, o handle de
`name_to_handle_at` quando a geração é confiável (a mesma regra do D-FS.FD1).

- Handles divergentes provam inodes distintos. A falta de handle — prova gravada
  antes deste campo, ou sistema de arquivos sem geração confiável — recai em
  `(dispositivo, inode)`, como antes: provas antigas continuam válidas depois da
  atualização. A igualdade de `TreeEntry` usa essa regra e o hash usa só os
  campos de base.
- `same_inode` (descritor aberto contra entrada) e `_same_root` (raiz contra
  raiz) são os comparadores; captura, `retired_owned`, fallback de
  identificação, inventário de backup e observação de publicação e de fonte os
  usam. Com descritor aberto, uma prova que traz handle e um descritor que não
  tem não casam: só a prova antiga, sem handle, recai em `(dispositivo, inode)`.

**Forma persistida e versão.** A leitura das provas exige que o texto regravado
seja idêntico ao armazenado (manifestos de remoção, recibos e rascunhos de
publicação), então a chave nova não pode aparecer onde o código anterior não a
espera:

- **Ida:** `handle` só é gravado quando existe (`entry_dict`,
  `persisted_dict_factory`). Uma prova sem handle continua byte a byte igual à
  do código anterior, e os manifestos, recibos e rascunhos gravados antes da
  atualização continuam lidos.
- **Volta:** o schema global sobe para 20 (o 19 é das tarefas do #180), com uma migração sem DDL que só
  declara que as provas podem trazer `handle`. Escolhemos a versão porque é
  barata (nenhuma tabela muda) e dá ao código anterior a mesma recusa limpa que
  v8/v10 já têm: o `migrate` dele recusa "schema futuro", e o ledger de skills,
  a versão desconhecida, sem traceback e sem tocar no banco. A mão única ficaria
  pior: o código anterior quebraria em `TreeEntry(**entry)` no primeiro registro
  com handle.
- Abaixo de 20, os repositórios gravam o formato anterior mesmo com o handle em
  memória (`ledger_accepts_handles`). Isso cobre a sessão de publicação, que
  migra só até 11: um banco que ainda não está em 20 nunca recebe a chave nova,
  e o registro fica protegido só por `(dispositivo, inode)`.
- O `metadata.json` de remoção de plugins é gravado sempre na versão 1, sem
  handle. A remoção de plugins não passa pelo banco, então o schema 20 não a
  protege; uma versão 2 faria o código anterior recusar a remoção de *qualquer*
  plugin depois da reversão ("Formato da prova de remoção inválido"). O ganho de
  identidade ali não paga esse custo: a identidade com geração na remoção de
  plugins fica para o FD-3, com um esquema de reversão próprio. A leitura da
  versão 2 continua aceita, para homes em que uma versão intermediária desta
  mudança já a gravou.
- **Reversão é de mão única para o produto inteiro.** A migração 20 roda na
  primeira operação que chama `migrate` (início do serviço, `doctor`, qualquer
  escrita de skills), e depois dela o código anterior recusa o banco todo, não
  só o ledger de skills: o `migrate` dele responde "schema futuro não
  suportado". Voltar a uma versão anterior exige restaurar um backup feito antes
  da atualização.
- **Leitura confere a versão antes das provas.** No lado novo,
  `require_known_schema` recusa um ledger gravado por um Kairos mais novo em
  `database_connection` e na leitura do repositório, com mensagem própria e sem
  tocar no banco. O código anterior não tem essa checagem no caminho de leitura
  e não pode ser corrigido retroativamente: depois da reversão, `skills history`
  nele lê as provas, tropeça no formato e responde "Ledger de skills
  incoerente", ainda sem alterar o banco. As escritas dele recusam pela versão.
- Um backup gerado antes da atualização (schema 18) restaura e é migrado na
  primeira escrita, como qualquer banco anterior. Os testes usam o cliente real
  da base (`scripts/prepare-skill-v18-client.sh`, revisão `a453098`).

Inventário de `(st_dev, st_ino)` como identidade fora da prova:

- **Comparação com descritor aberto no mesmo instante** (o fd prende o inode,
  sem risco de reuso): `kairos_filesystem/descriptors.py`, `tree.py`,
  `mutation_io.py` (exceto o ponto da lista FD-3 abaixo), `publication_session.py`,
  `removal_state.py`,
  `kairos_cli/backup.py`, `kairos_state/audit_guard.py`,
  `kairos_tools/protected_chat_create.py`, `kairos_skills/org_policy.py`,
  `kairos_runtime/experimental/snapshot.py`,
  `kairos_runtime/docker_backend/worker_admin.py` (socket contra `lstat` do mesmo
  caminho).
- **Carimbos com `st_ctime_ns`** (o ctime de um inode recriado é o da criação, e
  não pode ser ajustado por quem recria): `kairos_state/repositories/skill_record_memo.py`,
  `kairos_mcp/admin.py`. Risco baixo: só uma recriação dentro do mesmo tique do
  relógio grosso do kernel repetiria o carimbo.
- **Bloqueio por identidade** (`kairos_filesystem/protected_workspaces.py`): um
  reuso bloqueia a entrada errada, nunca libera; falha fechada.
- **Identidade persistida em colunas próprias, comparada ao longo do tempo** —
  mesmo risco, tratada no FD-3 (seção D-FS.FD3, abaixo):
  instalação e adoção (`SkillAdoptionDraft.device/inode`, evidência de instalação
  em `kairos_state/repositories/skill_mutations.py` e `skill_adoptions.py`,
  `kairos_skills/adoptions.py`, `adoption_recovery.py`, `removal_origin.py:205`,
  `publication_contract.py:160`); identidade de diretório de uma criação
  (`kairos_skills/mutation_io.py`, que compara o diretório aberto com
  `identity.directory_dev`/`directory_ino` vindos do ledger); prova da remoção de
  plugins (`kairos_plugins/removal_records.py`, `metadata.json` mantido em v1 sem
  handle, ver acima); identidade de projeto do runtime
  (`kairos_runtime/policy.py`, `kairos_state/repositories/runtime.py`,
  `kairos_runtime/docker_backend/registry.py`); identidade de exportação
  autorizada (`kairos_tools/authorization.py`, que inclui boot e namespace de
  montagem e por isso só reusa dentro do mesmo boot); vínculo do coletor de
  auditoria (`kairos_tools/audit_store.py`).

## D-FS.FD3 — identidades (dev, ino) persistidas fora da prova de árvore

Triagem da lista que o D-FS.FD2 deixou pendente. O critério é o que um reuso de
inode causa em cada ponto e quanto custa corrigi-lo (formato, migração,
reversão).

**Corrigido: instalação e adoção.** A identidade da instalação projetada
(`InstallationProof`) era `(dev, ino)`. Trocar a árvore de uma skill no mesmo
lugar (`rm -rf skills/x && cp -r outra skills/x`) reusa o inode da raiz em ext4,
e a árvore nova herdava a instalação anterior: a origem da remoção dava a
proveniência gravada como comprovada e a readoção religava à linhagem antiga.

- `InstallationProof.root_handle` e `SkillAdoptionDraft.root_handle` vivem só
  em memória: vêm da prova do registro que estabeleceu a instalação (raiz da
  publicação, da restauração e do snapshot da adoção, que já carregam o handle
  desde o schema 20). Não são colunas, não entram em payload (a forma
  persistida descarta `root_handle`) nem na igualdade.
- O handle decide onde se grava algo novo: origem da remoção
  (`removal_origin`), raiz da adoção e validação antes de gravar a remoção.
  Comparações que já confrontam a captura inteira com o snapshot (verificação
  pós-adoção, recuperação da adoção) ganharam o handle pela igualdade de
  `TreeEntry` e não precisam de linha própria; a recuperação da autoridade de
  remoção compara dois registros e segue a decisão gravada.
- A projeção reproduz o histórico gravado: com o mesmo `(dev, ino)`, uma adoção
  só é raiz nova com prova de handle divergente, e um registro que já ligou à
  instalação corrente continua coerente. Ledgers decididos só por `(dev, ino)`
  continuam válidos depois da atualização.
- **Schema 21**, sem DDL: a main do FD-2 (schema 20) leria uma adoção de raiz
  nova sobre inode reusado como "Ledger de skills incoerente". Pela versão, ela
  recusa antes de ler ("versão mais nova"), sem tocar no banco. Como no
  schema 20, a reversão é de mão única para o produto inteiro. As escritas de
  adoção migram até a versão atual antes de gravar, então um banco abaixo de 21
  não recebe esse registro. Testes com o cliente real da main do FD-2
  (`scripts/prepare-skill-v20-client.sh`, revisão `08a4e98`).

**Limite: instalações estabelecidas antes do schema 20.** O handle da raiz vem
da prova do registro que estabeleceu a instalação. Uma instalação adotada,
publicada ou restaurada antes do schema 20 tem prova sem handle e continua
herdável por uma árvore recriada no mesmo inode, como antes do FD-3, até ser
restabelecida. Restabelecer é gravar um registro novo com prova da raiz atual:

- skill adotada: `kairos skills unadopt <nome> --yes` e `kairos skills adopt
  <nome> --yes`. A readoção liga à mesma instalação (mesmo `installation_id`) e
  passa a carregar o handle; testado com uma adoção gravada pelo cliente v18;
- skill legada nunca adotada: a primeira `kairos skills adopt`;
- skill publicada ou restaurada: a próxima publicação (sync ou promoção) ou a
  restauração de uma remoção gravam provas com handle.

**Cobertura no CI.** Os cenários de reuso só exercitam a correção onde o sistema
de arquivos reusa números de inode (ext2/3/4, xfs); em tmpfs e btrfs pulam com
motivo, e onde o FS reusa e o reuso não reproduz (5 homes, 10 s cada) o teste
falha em vez de pular. No runner `ubuntu-26.04` o `/tmp` é ext4, e os cenários
rodam no pytest principal. Para não depender disso, o job de testes também roda
`scripts/inode-reuse-tests.sh`, que aponta o `TMPDIR` para o disco do runner e
recusa um disco que não reusa inodes. A instalação restaurada é verificada por
asserção direta (o handle projetado é o da raiz restaurada), não por reuso: a
raiz restaurada nasce no staging, e a escolha de grupo do alocador do ext4 ali
variou com a ocupação do disco (no runner o reuso não reproduzia). Os testes de
overlay e bind mount do FD-1 (`unshare -Urm`) pulam no runner, que não permite
namespace de usuário sem privilégio; o stub de overlay cobre a regra.

**Corrigido: baixas do FD-2.** Versão não inteira em `schema_version` soltava
`ValueError` cru; agora `read_schema_version` levanta `DatabaseError` e a leitura
de skills recusa com `ledger_version` ("Versão do ledger inválida"). O backup
confere a versão antes de escolher o caminho e registra `stage=database`,
`check=ledger_version`.

**Documentado, sem mudança de código:**

- *Identidade de diretório de uma criação* (`SkillDirectoryIdentity`,
  `mutation_io.directory_owned`). O rollback e a recuperação comparam a entrada
  inteira — identidade do diretório **e** do `SKILL.md`, mais o conteúdo. Errar
  exige reusar os dois inodes com conteúdo idêntico, e o efeito seria retirar
  uma cópia idêntica à criação. Corrigir pediria outro formato persistido
  (`identity_json`, com igualdade tolerante a registros antigos) para um risco
  baixo.
- *Prova da remoção de plugins* (`metadata.json`, mantido em v1 sem handle). A
  prova só é lida na recuperação depois de uma queda, com a árvore na área
  privada 0700; no fluxo normal a captura em memória já tem o handle. Um esquema
  de reversão próprio seria possível (o leitor anterior não enumera o diretório
  da operação, então tolera um arquivo lateral), mas o custo de manter mais um
  formato não paga o ganho.
- *Identidade de projeto do runtime* (`kairos_runtime/policy.py`,
  `kairos_state/repositories/runtime.py`, `docker_backend/registry.py`). O reuso
  só acontece com o diretório apagado e recriado **no mesmo caminho canônico**,
  e a autoridade ali já é o caminho. Corrigir mexeria em colunas do runtime e do
  registro Docker, de outra frente.
- *Exportação autorizada* (`kairos_tools/authorization.py`) e *vínculo do
  coletor de auditoria* (`kairos_tools/audit_store.py`). A identidade de
  montagem e de boot ali é intencional e faz parte da fronteira de autoridade da
  E2; a decisão sobre persistência (AUTH-PERSIST) está pendente com a usuária.
  O reuso exige o mesmo boot e namespace de montagem (exportação) ou recriar
  lock e banco com o vínculo copiado (coletor), pelo próprio usuário.

## D-UI.MOSAICO — linguagem visual do painel

- A referência é o apple-bento-grid (MIT): peças próximas, uma cor por assunto e
  número em destaque. Só a linguagem foi adaptada; nenhum código foi copiado.
- Ficaram de fora as fontes do Google, os textos de 10 a 12 px, os cinzas de
  baixo contraste e as larguras fixas: o painel precisa ser legível, responsivo
  e não avisar terceiros quando é aberto.
- A Space Grotesk (SIL OFL 1.1) é servida pelo próprio Kairos, com a licença ao
  lado dos arquivos em `kairos_web/ui/fonts/`.
- Sem escolha gravada, `/api/models` devolve o modelo padrão vazio. Antes a tela
  anunciava um modelo que ninguém escolheu.
- **Markdown das respostas:** o texto vem de um modelo, que pode repetir conteúdo
  de páginas buscadas, e por isso é tratado como não confiável. HTML aparece
  escrito, imagens não são carregadas (uma URL de imagem pode levar dados da
  conversa para fora sem nenhum clique) e só `http`, `https` e `mailto` viram link.
- O markdown-it fica em `kairos_web/ui/js/vendor/`, porque a interface não tem
  etapa de build. Para atualizar: `npm install markdown-it` numa pasta vazia,
  `esbuild --bundle --format=esm --minify --target=es2022` sobre
  `export { default } from "markdown-it"`, e refazer o arquivo de licenças.
- O aviso de que a busca envia a consulta para fora aparece ao ligar a opção,
  antes do envio; desligada, ele não ocupa a tela.

### D-WEB.LOGIN — entrada por código no próprio Kairos, com o token como volta

**Local, em SQLite.** Usuários, códigos, sessões e histórico de acesso ficam em
`identity.db`, no home do Kairos. Não há Supabase nem outro serviço de identidade:
a decisão da pessoa dona é manter a infraestrutura local. O arquivo é separado de
`state.db` porque contém e-mail e não deve acompanhar exportação de conversas.

**O token continua valendo.** Sem canal de e-mail configurado ou sem pessoa
cadastrada (`kairos user create`), a tela oferece só o token. Ele também é o
caminho de volta quando o e-mail não chega, e o que CLI e integrações usam. A
implantação protegida do Assistente (`protected_deployment.py`) segue só com token.

**Uma pessoa ativa por home.** Conversas, memória e credenciais ainda não têm
dono. Um segundo usuário leria tudo do primeiro, então o cadastro o recusa até o
isolamento por pessoa existir.

**O reenvio invalida o código anterior do mesmo navegador, não os de outros.** Se
qualquer pedido invalidasse os demais, quem soubesse o e-mail impediria a pessoa de
entrar só repetindo pedidos. O teto de palpites vem de cinco tentativas por código e
vinte códigos por dia. Quem alcança o painel e sabe o e-mail ainda pode atrapalhar:
esgotar os vinte códigos ou ocupar o intervalo de 60 s entre pedidos. O token cobre
esses casos, inclusive com `identity.db` ilegível ou corrompido.

**O backup leva o login.** `kairos backup` copia `identity.db` pela API do SQLite,
como `state.db`, e deixa de fora os arquivos transitórios. Se o banco não puder ser
copiado inteiro, o backup é recusado e a mensagem diz qual arquivo falhou: um backup
que parecesse completo sem o login só revelaria o problema na restauração.

**Sessão encerrada derruba o socket aberto** no próximo turno do chat ou evento do
runtime. Um turno já em andamento termina, exceto em sessão vinculada a projeto: ali o
acesso é conferido a cada evento, e a resposta para na hora.

**Nos testes, o código é lido de um correio local** (`qa/correio.js`), pelo mesmo
SMTP da produção. Não existe código fixo nem desvio no servidor.

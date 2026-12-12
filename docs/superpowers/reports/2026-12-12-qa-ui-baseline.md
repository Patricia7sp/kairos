# Painel Kairos — auditoria de 12/12/2026

Base da UI: `c88caea17594526f0c6250478772d9883ea94ecf`. Worktree `feat/qa-playwright-ui`.

## Reprodução

Na raiz da worktree, com Python 3.11, Node 22.22.1 e npm:

```sh
uv venv --python 3.11
uv pip install -e ".[dev]"
npm install --prefix web
npm ci --prefix qa
npx --prefix qa playwright install chromium
npm test --prefix qa
npm run resumo --prefix qa
npm test --prefix web
npx --prefix web tsc --noEmit -p web
```

O Playwright 1.63.0 usa o Chromium 1243 (já instalado nesta máquina). Cada teste inicia
`kairos runtime serve` via socket local e, separadamente, `kairos_web.server:app`
pelo Uvicorn na porta 0 de `127.0.0.1`. Os processos compartilham `HOME` e
`KAIROS_HOME` temporários, sem credenciais herdadas. Manter `agent_runtime`
desabilitado nesse home evita o uso do Docker. Se ele for habilitado,
`DOCKER_HOST` não protege o host:
`kairos_runtime/docker_backend/worker_admin.py:524` usa `unix:///var/run/docker.sock`
fixo. `kairos token new` gera o token lido pelo formulário Entrar. A sessão exige
cookie HttpOnly. No fim, o teste encerra ambos os processos e remove o diretório.

O navegador percorre os links do menu, verifica `aria-current`, aguarda o conteúdo
e registra transições, texto de estado, console, rede, axe e geometria. O resumo
conta candidatos a corte, inclusive rolagens locais intencionais. A interseção
de caixas de controles é heurística; a largura do documento é o gate de overflow.
Erros de console, exceções, falhas de rede/HTTP e violações sérias ou críticas do
axe reprovam a execução. Em falhas, `uvicorn.log` reúne stdout e stderr do servidor.

Evidências locais ignoradas pelo Git: `qa/test-results/painel-auditoria-do-menu-<largura>px/<rota>.{png,json}`
e `trace.zip` em falhas. Os traces podem incluir a autenticação descartável.
Para separar a linha de base, use `npm test --prefix qa -- --output=test-results-base`
e `npm run resumo --prefix qa -- test-results-base`.

## Cobertura e linha de base

39 combinações: 390, 900 e 1400 px de largura por 900 px de altura, tema claro,
em Agendamentos, Visão geral, Chat, Skills, Sessões, Experiências, Agent Runtime,
Modelos, Provedores, Ferramentas, Integrações, Registros e Ajustes.
O primeiro levantamento completo teve saída 1: três auditorias reprovadas e
três fluxos de interação aprovados. O axe apontou 12 ocorrências críticas de
`label` e 374 sérias de `color-contrast`, somando nós nas três larguras.

| Severidade | Rota e largura | Evidência e tratamento |
|---|---|---|
| Crítica | Integrações, todas | `integracoes.json`: quatro checkboxes `data-cm-enabled` sem nome (Telegram, WhatsApp, Slack e Email). Nome acessível por canal e no interruptor equivalente da aba Webhooks. |
| Alta | Skills, 390 | `skills.json`: +3.175 px no documento; `.k-sk` com 3.549 px de conteúdo em 358 px. A faixa de categorias expandia a grade e a busca. A coluna agora pode encolher, com rolagem local das categorias e quebra de nomes longos. |
| Alta | Todas as rotas, sobretudo a navegação de 1400 | `chat.json`, `visao-geral.json`, `integracoes.json`: texto secundário a 3:1, botão a 3,68:1 e aviso a 4,46:1, abaixo de 4,5:1. Ajustados tokens claros e a prioridade da cor no alerta do cofre. |
| Média | Agendamentos, todas | “Usar” abria o formulário após a grade sem levar o foco ao campo. Foco no primeiro controle e retorno ao botão ao cancelar ou concluir a criação, mesmo após recarregar o catálogo. |
| Média | Integrações, 390 | `integracoes.png`: segundo exemplo de destino truncado no placeholder. A instrução para webhook agora fica fora do input. |
| Baixa | Agendamentos, Ajustes, Experiências, Modelos e Provedores, especialmente 390 | Cartões encostados, rótulos sem respiro, controles nativos destoantes e “1 configurados”. Espaçamento por tokens, campos padronizados e estado vazio de Experiências com próxima ação. |

### Bloqueado por propriedade de arquivo

- **Alta — Agent Runtime, todas.** Na primeira rodada, o harness subia só a Web, e
  `GET /api/runtime/status` e `/api/runtime/account` retornavam 503. O harness
  passou a subir também `kairos runtime serve` no mesmo home descartável, como o
  s6 faz no container. Sem `agent_runtime` habilitado, o host fica ocioso e
  responde ao status (D-AR.1). Com isso, `/api/runtime/status` responde sem erro.
  Ainda reprova `/api/runtime/account`: a conta é lida do App Server do Codex, que
  não sobe com o runtime desabilitado, e a tela Runtime consulta a conta mesmo
  depois de o status informar a capacidade desativada. O Chromium registra um erro
  de console por largura. Em `views/runtime.js` (ou em `runtime_api.py`),
  distinguir capacidade desativada de falha real e não consultar a conta quando o
  runtime está desabilitado. O harness continua reprovando esse caso de propósito:
  liberar o 503 esconderia o defeito.
- **Média — menu, 390 e 900.** `app.js` fecha a barra ao navegar, mas deixa o botão
  com `aria-expanded="true"`. Sincronizar o atributo, o nome do botão e o foco
  na abertura e no fechamento, inclusive por Escape. O CSS já impede que links
  fora da tela recebam Tab quando a barra está fechada.

## Verificação após as correções

Primeira rodada: UI `f47e85f`, harness `88ef6f7`. O primeiro lote removeu os achados axe e o
overflow, mas o Vitest detectou que a redação do contador mudou também no plural
(226/227). A correção preservou o plural e tratou o singular. Uma repetição
sob carga atingiu 5 s no skeleton de Skills a 900 px. A espera passou para
30 s e continua reprovando em caso de demora, sem interromper as demais rotas.

Na revisão (UI `58dc4dc`, harness `c5c3091`), o teste de criação do Vitest
verifica o foco no DOM após o POST simulado e a atualização do catálogo. O
Playwright mantém o fluxo real de cancelamento. A injeção de executáveis ausentes
para cada `spawn` produziu falhas de teste com `ENOENT` nos dois casos.

Uma execução paralela sob carga falhou no Chromium (`ERR_INSUFFICIENT_RESOURCES`).
A configuração agora usa um worker. Para a confirmação, usei `TMPDIR` em
`qa/test-results-tmp` na worktree e separei as evidências com
`--output=test-results-final`. O caminho temporário deve ser curto para caber
no limite do socket Unix do runtime.

| Comando | Saída | Resultado |
|---|---:|---|
| `npm test --prefix qa -- --output=test-results-final` | 1 | 3 fluxos aprovados; 3 auditorias reprovadas apenas por `/api/runtime/account` 503 em `#/runtime`; `/api/runtime/status` sem erro |
| `npm run resumo --prefix qa -- test-results-final` | 0 | Leu 39 combinações. Falha se não encontrar nenhuma; a aprovação dos achados cabe ao Playwright. |
| `npm run resumo --prefix qa -- node_modules` | 1 | Controle negativo: nenhuma combinação coletada |
| `npm test --prefix web` | 0 | 227/227 testes, 18 arquivos |
| `npx --prefix web tsc --noEmit -p web` | 0 | Sem diagnósticos |

As 39 telas têm PNG e JSON, sem violações sérias/críticas, overflow de página ou
interseções detectadas. Os únicos dois candidatos a corte são os contêineres
com `overflow-x: auto` de Skills e Modelos a 390 px. Os 26 JSON de 390/900 px
confirmam `menu.aberto=false` versus `menu.anunciado=true` após a navegação.

## Limites

O teste de teclado percorre links com Shift+Tab e Enter após posicionar o foco.
O fluxo abre e cancela uma automação, filtra ferramentas, verifica a consulta real
de Sessões e salva o limite de tokens em Ajustes, conferindo o valor após reload.
O ambiente vazio exercita skeletons, ausência de sessões, Chat sem provedor,
cofre indisponível e Runtime indisponível. Não há envio de mensagens, execução de
jobs, credenciais reais, Chat protegido, Runtime conectado nem teste com históricos
populados. As capturas mostram o viewport inicial; axe e geometria examinam o DOM.
Não há comparação pixel a pixel, leitor de tela, tema escuro ou outros motores.
A tabela de Modelos em 390 px (729 em 358 px) tem rolagem interna intencional.

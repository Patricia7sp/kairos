# Experiência do Kairos • primeiro incremento

Base de comparação `547cca7` • Chromium • 12 de dezembro de 2026 • [Plano de entrega](../../plans/2026-12-12-experiencia-kairos.md)

| Jornada | Antes | Agora |
| --- | --- | --- |
| Início | [Desktop](antes/visao-geral-1400px.png) · [celular](antes/visao-geral-390px.png) | [Desktop](depois/visao-geral-1400px.png) · [celular](depois/visao-geral-390px.png) |
| Chat | [Desktop](antes/chat-1400px.png) · [celular](antes/chat-390px.png) | [Desktop](depois/chat-1400px.png) · [celular](depois/chat-390px.png) |
| Histórico restaurado após troca | Caso de teste novo | [Desktop](depois/conversa-1400px.png) · [celular](depois/conversa-390px.png) |
| Seleção na conversa | Exigia abrir Modelos | [Desktop](depois/seletor-1400px.png) · [celular](depois/seletor-390px.png) |
| Autorização do microfone | Fluxo novo | [Celular](depois/consentimento-390px.png) |
| Assistente Central | Página nova | [Desktop](depois/voz-1400px.png) · [celular](depois/voz-390px.png) |

![Início do Kairos em desktop](depois/visao-geral-1400px.png)

As imagens são de instâncias temporárias. Os números do Início descrevem o perfil local de QA, sem conexão com produção. As mensagens de teste verificam qual modelo recebeu o turno e quantas solicitações anteriores chegaram ao transporte. Não medem a qualidade de nenhum LLM.

## Como usar na branch

1. Abra **Provedores**. No OpenRouter é possível atualizar o catálogo público antes de registrar uma chave. Para gerar, salve uma chave válida no cofre e teste a conexão.
2. Abra **Chat** e clique no nome do modelo. Sincronize o OpenRouter e filtre por **Gratuitos**. A estrela guarda o favorito no navegador. A troca explícita vale para a conversa. Para perfis e parâmetros avançados use o painel de contexto.
3. Escreva com Shift+Enter para quebras de linha e Enter para enviar. Com o campo vazio, seta para cima recupera a última pergunta. Esc interrompe o fluxo comum sem reenviar. Nenhuma interrupção anula custos já incorridos.
4. Atualize a página. Mensagens e modelo vêm da sessão no servidor. O texto ainda não enviado fica na aba. Para começar de outra forma, use **Nova conversa**. No menu da conversa é possível renomear, arquivar, compartilhar ou excluir. A biblioteca **Conversas** oferece histórico e exportação.
5. O ícone de microfone do cabeçalho abre **Assistente Central**. Experimente primeiro texto com um modelo gratuito. Para ditar, use **Falar**, escolha o idioma e autorize o reconhecimento. Revise e aceite a transcrição antes de enviar. A opção de leitura usa as vozes disponíveis no navegador. Encerrar a tela interrompe a interação por voz.

## Decisões visuais

A grade do [Apple Bento Grid](https://github.com/hubeiqiao/apple-bento-grid) inspirou a hierarquia do Início. O repositório oferece instruções para compor grades e tem licença MIT. O Kairos implementa os painéis em CSS Grid e usa sua marca local. O bloco maior leva à conversa ou à voz. Agenda e indicadores de atividade vêm em seguida. O menu violeta agrupa o que existe por uso. Sem entradas para telas futuras.

Foram consultados os [materiais da Apple](https://developer.apple.com/design/human-interface-guidelines/materials) e o [Impeccable](https://github.com/pbakaus/impeccable). A leitura e os controles têm superfícies sólidas. Os efeitos de profundidade se concentram no símbolo e no orbe. A interface respeita a preferência por movimento reduzido. O orbe indica estado, sem alegar que mede amplitude do áudio.

[React Spectrum](https://github.com/adobe/react-spectrum) (Apache 2.0) e [Radix Primitives](https://github.com/radix-ui/primitives) (MIT) foram avaliados como referências de componentes acessíveis. Ambos são mantidos para React. Introduzir uma segunda árvore de componentes nesta SPA de módulos nativos acrescentaria dependências e custo de integração. Mantivemos HTML semântico, diálogo nativo, ícones locais e tokens CSS compartilhados. Não foi instalado pacote visual externo nem feita uma medição comparativa de desempenho das bibliotecas.

## Provedores

O [OpenCode](https://opencode.ai/docs/providers/) e o [Zen](https://opencode.ai/docs/zen/) separam conexão, credenciais e escolha do modelo. Aqui o contrato existente entre registro, adaptador, cofre, catálogo, seleção e transporte continua sendo a base. A presença de um modelo no catálogo não comprova direito de uso ou cota. Esta etapa não adiciona login por assinatura.

| Serviço | Modalidade e evidência | Próxima verificação |
| --- | --- | --- |
| [OpenRouter](https://openrouter.ai/docs/api-reference/list-available-models) | Descoberta pública de texto, chave para validar conta e gerar. A consulta observou 466 modelos, 11 IDs com sufixo `:free` e o [roteador gratuito](https://openrouter.ai/docs/guides/routing/routers/free-models-router). A quantidade varia. | Conferir limites e política da conta em geração real. |
| [OpenAI](https://developers.openai.com/codex/auth/) | Adaptador de API. O login do Codex pertence ao fluxo oficialmente suportado para esse produto. | Tratar identidade e escopo do Codex separadamente de créditos de API. |
| [Anthropic](https://platform.claude.com/docs/en/agent-sdk/overview) | Chave de API. Nenhuma reutilização de sessão do Claude ou de tokens de assinatura. | Exigir mecanismo autorizado para acesso por conta de terceiros. |
| [Gemini](https://ai.google.dev/gemini-api/docs/api-key) | A tela aceita chave de API. A existência de OAuth no descritor não oferece um botão operacional de login. | Validar escopos, consentimento e renovação separadamente. |
| [GitHub Copilot](https://docs.github.com/en/copilot/how-tos/copilot-sdk/authenticate-copilot-sdk) e [OpenCode Zen](https://opencode.ai/docs/zen/) | O SDK e os endpoints oficiais são candidatos. Não há validação de assinatura externa nesta entrega. | Avaliar SDK, distribuição, consentimento, termos e contabilização por produto. |
| [Groq](https://console.groq.com/docs/openai), [DeepSeek](https://api-docs.deepseek.com/) e [Mistral](https://docs.mistral.ai/getting-started/quickstart) | Perfis de API já registrados no Kairos, além de xAI, Together e Perplexity. | Validar com cada conta, limites, streaming, ferramentas e preços por modalidade. |
| [Ollama](https://docs.ollama.com/api/tags), [LM Studio](https://lmstudio.ai/docs/developer/openai-compat) e endpoint personalizado | Há adaptador Ollama e perfil compatível com OpenAI. A listagem local não comprova capacidade de chat. | Validar capacidade declarada, URL vista do container, origem e autenticação. LM Studio ainda não validado no servidor Ubuntu. |

## Voz e dados

[SpeechRecognition](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition) pode depender de serviço remoto e varia por navegador. [SpeechSynthesis](https://developer.mozilla.org/en-US/docs/Web/API/SpeechSynthesis) depende das vozes instaladas ou fornecidas pelo sistema. A escolha evita incorporar serviço pago ou carregar pesos no servidor nesta etapa. Para comparar processamento local e externo, medir latência do primeiro áudio, memória, CPU, qualidade em pt-BR e en-US, tráfego e custo com o mesmo conjunto de falas e autorização. A página não implementa escuta permanente, palavra de ativação ou delegação automática.

## Evidências desta rodada

- A jornada do Playwright em 390, 900 e 1400 px passou com credencial de teste recusada, substituição, verificação, duas mensagens pelo chat, F5, troca de modelo, renomeação, criação de novo rascunho, recuperação, terceira resposta pelo Magneto, retorno e remoção da chave. A rodada do commit `4843e95` também verifica foco na confirmação e na transcrição e altura mínima de 44 px no botão Continuar.
- A auditoria incremental percorreu as 15 rotas nas três larguras. O primeiro resultado do celular expôs divergência no nome acessível do seletor. Depois da correção, os 45 relatórios não indicaram erros de rede ou console, sobreposição de controles, largura excedente na página ou violações críticas e graves do Axe. O detector de largura interna marcou a decoração do símbolo e as órbitas, além da rolagem interna prevista na tabela de modelos e nas categorias de skills.
- Os 228 testes Python selecionados abaixo e 4.811 subtestes passaram com o transporte final. Os testes de desconexão cobrem o intervalo antes do primeiro delta, inclusive com mensagens já recebidas na fila. O caso de interrupção no cliente não comprova estorno de cobranças nem persistência de todo fragmento no provedor.
- O Fable 5.2 pediu correções de visibilidade do consentimento e de preservação da resposta parcial. Confirmou os dois achados resolvidos na segunda revisão. A revisão do ajuste seguinte identificou um erro ao listar conversas indisponíveis. O teste com HTTP 503 reproduziu a exceção antes da correção. O teste final preserva o rascunho e confirma o bloqueio de envio nessa condição. O Fable 5.2 aprovou o ajuste final sem bloqueadores no código revisado. A jornada de 390 px passou novamente após a correção.
- Os resultados do CI e do Sonar devem ser conferidos no SHA mais recente do [PR 173](https://github.com/Patricia7sp/kairos/pull/173). Não houve geração paga, medição de áudio real ou validação da implantação da nova interface nesta rodada.

## Reprodução da validação

Use o ambiente Python 3.11 do projeto com dependências de desenvolvimento, os lockfiles de `web` e `qa` e o Chromium do Playwright. Na raiz da worktree execute

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -q tests/test_provider_gateway.py tests/test_openrouter*.py tests/test_web_chat*.py tests/test_web_protected_chat.py tests/test_web.py tests/test_spa_chat_contract.py tests/test_initial_chat_selection.py tests/test_chat_metadata_api.py tests/test_web_provider_api.py
npm run typecheck --prefix web
npm test --prefix web
npm test --prefix qa
```

O Playwright usa um perfil isolado, autenticação da Web, cofre de teste, broker e banco locais. Em `qa/chat.spec.js` o tráfego de modelos passa por `httpx.MockTransport`. Reconhecimento e leitura usam substitutos controlados no navegador. Em `qa/painel.spec.js` a auditoria usa o serviço normal e coleta Axe, screenshots, cortes, interseções, erros de rede e console. Repetir a auditoria por largura com `npm test --prefix qa -- painel.spec.js --project=390px`, alterando a largura para 900 ou 1400 conforme necessário. Testes integrados locais não substituem os gates de merge do repositório.

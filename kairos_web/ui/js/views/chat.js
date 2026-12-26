/* Chat central da SPA sobre o protocolo versionado do InteractionService. */

import { api } from "../api.js";
import { ChatClient, isProtectedChat } from "../chat-client.js";
import { createModelPicker, modelPrice } from "./chat-picker.js";
import { createChatHistory, openChatExport, sessionTitle, sessionsNavMarkup } from "./chat-history.js";
import {
  clearChatState, forgetSession, loadSearch, loadSelection, loadSkills, loadText, markPending, normalSession, pendingDelivery,
  rememberDraft, rememberSession, restoreRoute, storeSearch, storeSkills, storeText,
} from "./chat-state.js";
import { consumoResumido } from "./consumo.js";
import { avisoDeGastos } from "./gastos.js";
import { icons } from "../icons.js";
import { markdown } from "../markdown.js";
import { protectedModelsApi } from "../protected-models-api.js";
import { mergeSelectionParameters } from "../selection-parameters.js";

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

export function initialTurnState() {
  return { status: "idle", text: "", reasoning: "", tools: [], usage: null, cost: null, error: null };
}

/* Começos de conversa: preenchem a caixa e esperam a pessoa completar e enviar. */
const IDEAS = [
  ["violeta", icons.clock, "Planejar meu dia", "Organize meu dia. Minhas tarefas são: "],
  ["azul", icons.chat, "Escrever um texto", "Escreva um texto sobre "],
  ["ciano", icons.projects, "Resumir um conteúdo", "Resuma os pontos principais deste texto:\n\n"],
  ["verde", icons.explore, "Entender um assunto", "Explique de forma simples: "],
];
const ideasMarkup = `<div class="k-chat__inicio">
  <h2>Como posso ajudar?</h2>
  <div class="k-chat__ideias">${IDEAS.map(([color, icon, title], index) =>
    `<button type="button" class="k-card" data-cor="${color}" data-idea="${index}">${icon}${title}</button>`).join("")}</div>
</div>`;

const validCost = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
const dollars = (amount) => amount > 0 && amount < 0.00000001 ? "< US$ 0,00000001"
  : `US$ ${amount.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 8 })}`;
const costLabel = (cost) => {
  const actual = validCost(cost?.actual_usd);
  const amount = actual ? cost.actual_usd : cost?.estimated_usd;
  if (!validCost(amount)) return "Custo desconhecido";
  return `Custo ${actual ? "informado" : "estimado"}: ${dollars(amount)}`;
};

const routingLabel = (selection) => {
  if (selection.provider !== "openrouter") return "Não se aplica a este provedor.";
  const routing = selection.parameters?.routing || {};
  return `Coleta de dados: ${routing.data_collection === "allow" ? "permitida" : "negada"} · `
    + `Parâmetros obrigatórios: ${routing.require_parameters === false ? "não" : "sim"} · `
    + `Fallbacks: ${routing.allow_fallbacks === false ? "não" : "sim"}`
    + (routing.data_collection === "allow" ? "" : ". Exclui endpoints que coletam dados para treinamento.");
};

const newSelection = (route, models) => {
  const provider = route.provider || models.default_provider;
  const model = route.model || models.default_model;
  const draft = loadSelection(route.sessionId);
  const matches = draft?.provider === provider && draft?.model === model
    && (!route.profile || draft.profile === route.profile);
  const profileName = route.profile || (matches ? draft.profile : "");
  const profile = (models.profiles || []).find((item) => item.name === profileName
    && item.provider === provider && item.model === model);
  return {
    provider, model,
    parameters: mergeSelectionParameters(models.default_parameters, profile?.parameters, matches ? draft.parameters : null),
    ...(profile || (matches && draft.profile) ? { profile: matches && draft.profile ? draft.profile : profile.name } : {}),
  };
};

function protectedSummary(value) {
  return value?.version === 1 && value.action === "create_file"
    && ["project", "workspace", "destination", "template", "content"].every((key) =>
      typeof value[key] === "string" && value[key].length > 0 && value[key].length <= 512)
    && value.encoding === "UTF-8" && Number.isFinite(value.expires_at)
    && value.bytes === new TextEncoder().encode(value.content).length && value.bytes <= 512
    ? value : null;
}

export function reduceTurn(state, event) {
  if (!event || event.protocol !== 1) return state;
  if (event.type === "turn_start") {
    return { ...initialTurnState(), status: "streaming", selection: {
      provider: event.provider, model: event.model, reason: event.selection_reason,
    } };
  }
  if (event.type === "delta") return { ...state, text: state.text + String(event.text || "") };
  if (event.type === "reasoning_delta") {
    return { ...state, reasoning: state.reasoning + String(event.reasoning || event.text || "") };
  }
  if (event.type === "tool_call" && event.tool_call) {
    return { ...state, tools: [...state.tools, {
      id: event.tool_call.id, name: event.tool_call.name, status: "running",
    }] };
  }
  if (event.type === "tool_approval_request" && event.tool_call && event.approval_id) {
    const call = event.tool_call;
    const protectedMode = isProtectedChat(event.session_id);
    const approval = {
      id: call.id, name: call.name, status: "awaiting",
      approvalId: event.approval_id, arguments: protectedMode ? "" : String(call.arguments ?? ""),
      ...(protectedMode ? { protectedMode, summary: protectedSummary(event.approval_summary) } : {}),
    };
    const running = state.tools.some((tool) => tool.id === call.id
      && (tool.status === "running" || tool.status === "awaiting"));
    return { ...state, tools: running
      ? state.tools.map((tool) => tool.id === call.id
          && (tool.status === "running" || tool.status === "awaiting") ? approval : tool)
      : [...state.tools, approval] };
  }
  if (event.type === "tool_result" && event.tool_result) {
    return { ...state, tools: state.tools.map((tool) =>
      tool.id === event.tool_result.tool_call_id
        && (tool.status === "running" || tool.status === "awaiting")
        ? { ...tool, status: event.tool_result.is_error ? "error" : "done",
          content: String(event.tool_result.content ?? "") } : tool) };
  }
  if (event.type === "usage") return { ...state, usage: event.usage || null, cost: event.cost || null };
  if (event.type === "turn_error") {
    return { ...state, status: "error", error: event.error || event.error_kind || "Falha no turno." };
  }
  if (event.type === "turn_end") return { ...state, status: "done", finishReason: event.finish_reason };
  return state;
}

const selectedProvider = (providers, selection) => providers.find((provider) =>
  (provider.id || provider.provider) === selection.provider);

export function newConversationId(cryptoImpl = globalThis.crypto) {
  if (typeof cryptoImpl?.randomUUID === "function") return cryptoImpl.randomUUID();
  if (typeof cryptoImpl?.getRandomValues !== "function") {
    throw new Error("O navegador não oferece geração segura de identificadores.");
  }
  const bytes = cryptoImpl.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function chatShellMarkup({
  providers = [], sessions = [], models = [], selection = {}, connected = false, protectedMode = false,
}) {
  const selected = models.find((model) =>
    model.provider === selection.provider && model.id === selection.model);
  const provider = selectedProvider(providers, selection);
  const disabled = !connected || (!protectedMode && provider?.configured !== true);
  return `<div class="k-chat${protectedMode ? " k-chat--protected" : ""}" data-chat>
    <aside class="k-chat__sessions" id="chat-history" aria-label="Conversas"${protectedMode ? " hidden" : ""}>
      <div class="k-chat__history-head"><h2>Conversas</h2>
        <button class="k-btn k-btn--ghost" type="button" aria-label="Fechar histórico" data-history-close>${icons.close}</button>
      </div>
      <button class="k-btn k-btn--primary" type="button" data-new-chat><span aria-hidden="true">＋</span> Nova conversa</button>
      <label class="k-chat__filter">${icons.search}
        <input class="k-input" type="search" data-session-search placeholder="Buscar conversas" aria-label="Buscar conversas">
      </label>
      <div class="k-chat__organization">
        <select class="k-select" data-session-folder aria-label="Filtrar por pasta"></select>
        <button class="k-btn" type="button" data-session-favorites aria-label="Somente favoritas"
          title="Somente favoritas" aria-pressed="false">${icons.star}</button>
      </div>
      <small role="status" data-history-notice></small>
      <div class="k-chat__scroll">
        <div data-chat-drafts></div>
        <nav data-session-list aria-label="Histórico">${sessionsNavMarkup(sessions)}</nav>
        <button type="button" class="k-btn k-btn--ghost" data-session-more hidden>Carregar mais</button>
      </div>
    </aside>
    <section class="k-chat__conversation" aria-label="Conversa">
      ${protectedMode ? "" : `<header class="k-chat__bar">
        <button type="button" class="k-btn k-btn--ghost" data-history-open aria-controls="chat-history"
          aria-expanded="false" aria-label="Abrir histórico">${icons.sessions}</button>
        <h1 data-chat-title>Nova conversa</h1>
        <a class="k-btn" data-change-model role="button" href="#/modelos" aria-haspopup="dialog">
          <span class="k-sr">Trocar modelo</span>
          ${icons.models}<span data-model-label></span><span aria-hidden="true">▾</span>
        </a>
        <button type="button" class="k-btn k-btn--ghost" data-context-toggle
          aria-label="Consumo da conversa e contexto do modelo" aria-expanded="false"
          aria-controls="chat-context">${icons.activity}Consumo</button>
      </header>`}
      <div class="k-chat__messages" data-chat-messages aria-live="polite"></div>
      ${protectedMode ? "" : ideasMarkup}
      <div class="k-chat__blocked" role="status" data-chat-readiness>${protectedMode
        ? "O servidor define o modelo desta conversa."
        : provider?.configured === true
        ? "Aguardando conexão do Chat."
        : `O provider ${esc(selection.provider || "selecionado")} não está configurado.
          <a href="#/provedores">Configurar um provedor</a>`}</div>
      <form class="k-chat__composer" data-chat-form>
        <label class="k-sr" for="chat-message">Mensagem</label>
        <textarea ${disabled ? "disabled" : ""} id="chat-message" name="content" rows="${protectedMode ? 3 : 1}"
          autocomplete="off" placeholder="Escreva uma mensagem"></textarea>
        <button class="k-btn k-btn--primary" ${disabled ? "disabled" : ""} type="submit" data-send>Enviar</button>
        ${protectedMode ? "" : `<button class="k-btn" type="button" hidden data-chat-stop>Interromper <kbd>Esc</kbd></button>
          <small class="k-chat__hint"><span>Teclado físico: Enter envia · Shift + Enter quebra a linha · ↑ recupera a última mensagem</span>
            <button class="k-btn k-btn--ghost" type="button" data-newline>Inserir quebra de linha</button></small>
          <small class="k-chat__delivery" data-chatgpt-plan hidden>Usando seu plano do ChatGPT ·
            <a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener noreferrer">Gerenciar uso</a></small>
          <small class="k-chat__delivery" data-claude-plan hidden>Usando sua assinatura do Claude<span data-claude-plan-usage></span></small>
          <small class="k-chat__delivery" role="status" data-delivery-warning hidden>Entrega incerta. Confira o histórico antes de reenviar a mensagem.</small>`}
        ${protectedMode ? `<button class="k-btn k-btn--ghost" ${disabled ? "disabled" : ""}
          type="submit" data-protected-create>Solicitar criação de arquivo</button>` : ""}
        <div class="k-chat__search"${protectedMode ? " hidden" : ""}>
          <label><input type="checkbox" name="web_search" ${disabled ? "disabled" : ""}
            aria-describedby="chat-search-notice"> Buscar na web</label>
                    <label><input type="checkbox" name="skills" ${disabled ? "disabled" : ""}
            aria-describedby="chat-skills-notice"> Usar skills</label>
          <small id="chat-search-notice">A busca envia a consulta a um buscador externo.
            Escolha lembrada por conversa neste navegador, nesta aba.</small>
          <small id="chat-skills-notice">Skills consomem mais tokens por mensagem. Vale para todas as conversas.</small>
        </div>
      </form>
      <p class="k-chat__live" aria-live="polite" data-chat-status></p>
      ${protectedMode ? "" : '<p class="k-chat__live" role="status" data-spending-notice hidden></p>'}
    </section>
    <aside class="k-chat__context" id="chat-context" aria-label="Contexto do modelo" tabindex="-1" hidden>
      ${protectedMode ? "" : `<section class="k-chat__usage" data-conversation-usage>
        <h2>Consumo da conversa</h2>
        <div data-usage-values aria-live="polite" aria-atomic="true"></div>
      </section>`}
      <h2>Contexto</h2>
      <dl><dt>Provedor</dt><dd data-context-provider>${esc(selection.provider || "—")}</dd>
        <dt>Modelo</dt><dd data-context-model>${esc(selected?.name || selection.model || "—")}</dd>
        <dt>Preço de catálogo</dt><dd data-context-price>${modelPrice(selected, provider)}</dd>
        <dt>Capacidades</dt><dd data-context-capabilities>${selected?.capabilities?.tools ? "Ferramentas" : "Chat"}</dd>
        <dt>Skills no último turno</dt><dd data-context-skills>—</dd>
        <dt>Último turno</dt><dd data-context-cost>Nenhum turno nesta conversa.</dd>
        <dt>Perfil do próximo turno</dt><dd data-context-profile>${esc(selection.profile || "Sem perfil")}</dd>
        <dt>Roteamento do próximo turno</dt><dd data-context-routing>${esc(routingLabel(selection))}</dd></dl>
      ${protectedMode ? "" : '<a href="#/modelos" data-advanced-model>Perfis e parâmetros avançados</a>'}
    </aside>
  </div>`;
}

const searchResultMarkup = (content) => {
  let result;
  try { result = JSON.parse(content); } catch { /* Legacy and malformed output remains plain text. */ }
  if (typeof result?.error === "string") return `<p>${esc(result.error)}</p>`;
  if (!Array.isArray(result?.results) || !result.results.every((item) => item
      && [item.title, item.url, item.snippet].every((value) => typeof value === "string"))) {
    return `<pre>${esc(content)}</pre>`;
  }
  const query = typeof result.query === "string" ? `<p>Consulta: ${esc(result.query)}</p>` : "";
  if (!result.results.length) return `${query}<p>Nenhum resultado encontrado.</p>`;
  return `${query}<ol>${result.results.map((item) => {
    let url;
    try {
      const candidate = new URL(item.url);
      if (["http:", "https:"].includes(candidate.protocol)) url = candidate.href;
    } catch { /* Unsupported links are displayed as text. */ }
    return `<li>${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>`
      : `<strong>${esc(item.title)}</strong>`}<small>${esc(item.url)}</small><p>${esc(item.snippet)}</p></li>`;
  }).join("")}</ol>`;
};

const genericResultMarkup = (content) => {
  if (content == null) return "";
  if (typeof content !== "string") return `<pre>${esc(String(content))}</pre>`;
  let parsed;
  try { parsed = JSON.parse(content); } catch { /* Plain text stays as-is. */ }
  if (typeof parsed?.error === "string") return `<p>${esc(parsed.error)}</p>`;
  return `<pre>${esc(content)}</pre>`;
};

const toolLabel = (name) => ({ web_search: "Busca web", skill_view: "Consulta de skill" })[name] || name || "Ferramenta";

const skillResultMarkup = (content) => {
  let page;
  try { page = JSON.parse(content); } catch { /* Saída antiga ou malformada segue como texto. */ }
  if (typeof page?.name !== "string" || typeof page.text !== "string") return genericResultMarkup(content);
  return `<p><strong>${esc(page.name)}</strong>${page.reference ? ` · ${esc(page.reference)}` : ""}</p><pre>${esc(page.text)}</pre>`;
};

const approvalMarkup = (tool) => {
  const args = tool.arguments
    ? `<pre class="k-chat-tool__args">${esc(tool.arguments)}</pre>` : "";
  const pending = tool.status === "running"
    ? '<p class="k-chat-tool__pending">Aguardando execução…</p>'
    : `<div class="k-chat-tool__actions">
        ${!tool.protectedMode || tool.summary ? '<button type="button" class="k-btn k-btn--primary" data-approval="allow">Permitir</button>' : ""}
        <button type="button" class="k-btn" data-approval="deny">Recusar</button>
      </div>`;
  if (tool.protectedMode) {
    const summary = tool.summary;
    const detail = summary ? `<p><strong>Criar arquivo sem sobrescrever</strong> · ${esc(summary.project)} / ${esc(summary.workspace)} / <code>${esc(summary.destination)}</code></p>
      <p>${esc(summary.template)} · ${summary.bytes} bytes · UTF-8 · expira ${esc(quandoRelogio(summary.expires_at))}</p>
      <pre class="k-chat-tool__args"><code>${esc(summary.content)}</code></pre>
      ${summary.content.endsWith("\n") ? "<small>Termina com quebra de linha.</small>" : ""}`
      : '<p>Resumo protegido indisponível ou incompatível. Só é possível recusar.</p>';
    return `<div class="k-chat-tool__approval" data-approval-id="${esc(tool.approvalId)}" data-tool="${esc(tool.id)}">${detail}${pending}</div>`;
  }
  return `<div class="k-chat-tool__approval" data-approval-id="${esc(tool.approvalId)}" data-tool="${esc(tool.id)}">
    <p><strong>Execução requer sua aprovação.</strong> A ferramenta <code>${esc(tool.name || "desconhecida")}</code>
      pode alterar arquivos ou o ambiente.</p>${args}${pending}</div>`;
};

const toolResultMarkup = (tool) => tool.name === "web_search"
  ? searchResultMarkup(tool.content)
  : tool.name === "skill_view" ? skillResultMarkup(tool.content) : genericResultMarkup(tool.content);

const toolStateLabel = (tool) => tool.status === "running"
  ? tool.approvalId ? "Aguardando execução…" : tool.name === "web_search" ? "Buscando…" : "Executando…"
  : tool.status === "awaiting" ? "Requer aprovação"
  : tool.status === "error" ? (tool.decision === "deny" ? "Recusada" : "Falha")
  : "Concluída";

const toolMarkup = (tool) => tool.status === "awaiting" || tool.status === "running" && tool.approvalId
  ? `<section class="k-chat-tool k-chat-tool--approval"><header>${esc(toolLabel(tool.name))} · ${toolStateLabel(tool)}</header>${approvalMarkup(tool)}</section>`
  : `<details class="k-chat-tool" ${tool.content == null || tool.name === "skill_view" && tool.status === "done" ? "" : "open"}>
  <summary>${esc(toolLabel(tool.name))} · ${toolStateLabel(tool)}</summary>
  ${toolResultMarkup(tool)}</details>`;

const responseModel = (selection) => {
  if (!selection?.model) return "";
  return `<small data-turn-model>${esc([selection.provider, selection.model].filter(Boolean).join(" · "))}</small>`;
};

const count = (value) => Number.isSafeInteger(value) && value >= 0;
const number = (value) => value.toLocaleString("pt-BR");

function conversationUsageMarkup(usage) {
  if (!usage || ![usage.tokens, usage.input_tokens, usage.output_tokens, usage.requests].every(count)) {
    return "Consumo indisponível.";
  }
  const actual = validCost(usage.actual_cost_usd);
  const estimated = validCost(usage.estimated_cost_usd);
  const complete = usage.cost_totals_complete === true && usage.unknown_cost_routes === 0;
  let notice = "";
  if (!actual && !estimated) notice = "<p>Custo desconhecido.</p>";
  else if (!complete) notice = "<p>Custo parcial. Apenas os valores conhecidos estão incluídos.</p>";
  return `<dl>
    <div data-cor="violeta"><dt>Tokens registrados</dt><dd>${number(usage.tokens)}</dd></div>
    <div><dt>Entrada</dt><dd data-usage-input>${number(usage.input_tokens)}</dd></div>
    <div><dt>Saída</dt><dd data-usage-output>${number(usage.output_tokens)}</dd></div>
    <div><dt>Chamadas</dt><dd>${number(usage.requests)}</dd></div>
    ${actual ? `<div><dt>Custo informado</dt><dd>${esc(dollars(usage.actual_cost_usd))}</dd></div>` : ""}
    ${estimated ? `<div><dt>Custo estimado</dt><dd>${esc(dollars(usage.estimated_cost_usd))}</dd></div>` : ""}
  </dl>${notice}`;
}

const usageMarkup = (usage) => {
  const parts = [];
  if (count(usage?.input_tokens)) parts.push(`${number(usage.input_tokens)} de entrada`);
  if (count(usage?.output_tokens)) parts.push(`${number(usage.output_tokens)} de saída`);
  const label = parts.length ? `Tokens · ${parts.join(" · ")}`
    : count(usage?.total_tokens) ? `${number(usage.total_tokens)} tokens` : "";
  return label ? `<small data-turn-usage>${label}</small>` : "";
};

const messageMarkup = (message) => message.role === "tool"
  ? `<article class="k-chat-message k-chat-message--tool">${toolMarkup({
    name: message.tool_name, content: message.content,
    status: message.is_error === true ? "error" : "done",
  })}</article>`
  : `<article class="k-chat-message k-chat-message--${esc(message.role)}">
  <header>${message.role === "user" ? "Você" : "Kairos"}</header>${message.role === "assistant"
    ? `<div class="k-md">${markdown(message.content)}</div>` : `<p>${esc(message.content)}</p>`}
  ${message.role === "assistant" && message.is_interrupted === true
    ? '<p class="k-error" role="status">Resposta interrompida.</p>' : ""}
  ${message.role === "assistant" ? `${responseModel(message)}${usageMarkup(message.usage)}
    <small data-turn-cost>${esc(costLabel(message.cost))}</small>` : ""}</article>`;

export const turnMarkup = (turn) => `<article class="k-chat-message k-chat-message--assistant"${turn.status === "streaming" ? " data-active-turn" : ""}>
  <header>Kairos</header><div class="k-md">${markdown(turn.text)}</div>${turn.status === "streaming" ? '<span class="k-chat__cursor" aria-hidden="true"></span>' : ""}
  ${responseModel(turn.selection)}
  ${turn.reasoning ? `<details><summary>Raciocínio</summary><p>${esc(turn.reasoning)}</p></details>` : ""}
  ${turn.tools.map(toolMarkup).join("")}
  ${turn.error ? `<div class="k-error" role="alert">${esc(turn.error)}</div>` : ""}
  ${usageMarkup(turn.usage)}
  <small data-turn-cost>${esc(costLabel(turn.cost))}</small>
  </article>`;

const parsedChatRoute = () => {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  return {
    wantsNew: params.get("new") === "1",
    sessionId: params.get("session") || "",
    provider: params.get("provider") || "",
    model: params.get("model") || "",
    profile: params.get("profile") || "",
  };
};

const replaceHash = (hash) => history.replaceState(history.state, "", hash);

const draftHash = (sessionId, selection) => {
  const params = new URLSearchParams({
    provider: selection.provider,
    model: selection.model,
    new: "1",
    session: sessionId,
  });
  if (selection.profile) params.set("profile", selection.profile);
  return `#/chat?${params}`;
};

const modelsHash = (sessionId, selection, persisted) => {
  const params = persisted
    ? new URLSearchParams({ session: sessionId })
    : new URLSearchParams({
      provider: selection.provider, model: selection.model, new: "1", session: sessionId,
    });
  if (!persisted && selection.profile) params.set("profile", selection.profile);
  return `#/modelos?${params}`;
};

export async function chatView(root, _route, { signal, protectedModels = false } = {}) {
  let disposed = false;
  let client = null;
  let frame = null;
  let activeTurnNode = null;
  let generation = 0;
  let probeGeneration = 0;
  let refreshProtectedSelection;
  let historyPanel;
  let historyDialog;
  const pinning = new Set();
  let handleEscape;
  const dispose = () => {
    if (disposed) return;
    disposed = true;
    generation += 1;
    probeGeneration += 1;
    if (frame != null) cancelAnimationFrame(frame);
    frame = null;
    historyDialog?.close();
    historyPanel?.dispose();
    if (handleEscape) document.removeEventListener("keydown", handleEscape);
    if (refreshProtectedSelection) removeEventListener("focus", refreshProtectedSelection);
    client?.close();
  };
  signal?.addEventListener("abort", dispose, { once: true });
  if (signal?.aborted) {
    dispose();
    return dispose;
  }

  const requestedRoute = parsedChatRoute();
  const protectedMode = isProtectedChat(requestedRoute.sessionId);
  root.innerHTML = `<div class="k-page-head"${protectedMode ? "" : " hidden"}><h1>Chat protegido</h1>
    ${protectedMode && protectedModels ? `<p><span data-next-protected-model></span>
      <a class="k-btn k-btn--ghost" href="#/modelos" data-protected-model-link>Trocar modelo</a></p>` : ""}
    </div>
    <div data-chat-load><div class="k-skeleton" style="height:60vh"></div></div>`;
  const nextModel = root.querySelector("[data-next-protected-model]");
  if (nextModel) {
    let latestRequest = 0;
    refreshProtectedSelection = async () => {
      const request = ++latestRequest;
      try {
        const { selected } = await protectedModelsApi.list({ refresh: false, signal });
        if (disposed || request !== latestRequest) return;
        nextModel.textContent = `Modelo selecionado · ${selected.provider} · ${selected.model}`
          + (selected.available ? "" : " · indisponível");
      } catch {
        if (!disposed && request === latestRequest) {
          nextModel.textContent = "Seleção de modelo indisponível.";
        }
      }
    };
    addEventListener("focus", refreshProtectedSelection);
    void refreshProtectedSelection();
  }
  const load = root.querySelector("[data-chat-load]");
  const [providerPayload, modelPayload, sessionPayload] = protectedMode
    ? [{}, {}, {}]
    : await Promise.all([api.provedores(), api.modelos(), api.sessoes({ status: "abertas", chat: true, limit: 50 })]);
  if (disposed || signal?.aborted) return dispose;
  const route = protectedMode ? { sessionId: requestedRoute.sessionId } : restoreRoute(requestedRoute, sessionPayload);
  let selection = protectedMode ? {} : newSelection(route.wantsNew ? route : {}, modelPayload);
  load.innerHTML = chatShellMarkup({
    providers: providerPayload.providers || [], sessions: sessionPayload.sessions || [],
    models: modelPayload.models || [], selection, protectedMode,
  });
  const chat = load.querySelector("[data-chat]");
  const messages = chat.querySelector("[data-chat-messages]");
  const form = chat.querySelector("[data-chat-form]");
  const createButton = form.querySelector("[data-protected-create]");
  const status = chat.querySelector("[data-chat-status]");
  const readiness = chat.querySelector("[data-chat-readiness]");
  const changeModel = chat.querySelector("[data-change-model]");
  const protectedModelLinks = protectedMode && protectedModels
    ? document.querySelectorAll("[data-protected-model-link], [data-rota=modelos]") : [];
  signal?.addEventListener("abort", () => {
    for (const link of protectedModelLinks) link.removeAttribute("target");
  }, { once: true });
  const input = form.elements.content;
  const title = chat.querySelector("[data-chat-title]");
  const usageValues = chat.querySelector("[data-usage-values]");
  const spendingNotice = chat.querySelector("[data-spending-notice]");
  const delivery = form.querySelector("[data-delivery-warning]");
  const newline = form.querySelector("[data-newline]");
  const stopButton = form.querySelector("[data-chat-stop]");
  let sessionId = route.sessionId || newConversationId();
  let persisted = !route.wantsNew;
  let savingModel = false;
  let lastMessage = "";
  const resize = () => {
    if (protectedMode) return;
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight + 2}px`;
  };
  const setInput = (value) => {
    input.value = value;
    if (delivery) delivery.hidden = !value || !pendingDelivery(sessionId);
    resize();
  };
  const saveInput = () => {
    if (!protectedMode && !storeText(sessionId, input.value)) {
      status.textContent = "O navegador não pôde guardar o rascunho nesta aba.";
    }
  };
  let webSearch = !protectedMode && loadSearch(sessionId);
  const searchControl = form.elements.web_search;
  const skillsControl = form.elements.skills;
  let useSkills = !protectedMode && loadSkills();
  let turn = initialTurnState();
  let socketConnected = false;
  let ready = false;
  let busy = false;
  let sessionLoading = false;
  let pendingAdmission = null;
  let activeStream = null;
  let hasActiveSelection = !persisted;
  let blockingLoadError = false;
  let usageRequest = 0;

  const refreshSpending = async () => {
    const texto = await api.gastos().then(avisoDeGastos, () => "");
    if (disposed) return;
    spendingNotice.textContent = texto;
    spendingNotice.hidden = !texto;
  };

  /* O percentual muda devagar: uma consulta por minuto basta. */
  let consumoLidoEm = 0;
  async function mostrarConsumo() {
    if (selection.provider !== "claude" || Date.now() - consumoLidoEm < 60_000) return;
    consumoLidoEm = Date.now();
    const texto = await api.consumoClaude().then(({ windows }) => consumoResumido(windows), () => "");
    if (!disposed) chat.querySelector("[data-claude-plan-usage]").textContent = texto && ` · ${texto}`;
  }

  const refreshUsage = async () => {
    if (protectedMode || !activeStream || pendingAdmission) return;
    const { sessionId: id, generation: currentGeneration } = activeStream;
    const request = ++usageRequest;
    usageValues.textContent = "Atualizando consumo…";
    void refreshSpending();
    void mostrarConsumo();
    let detail;
    try {
      detail = await api.sessao(id);
    } catch {
      detail = null;
    }
    if (disposed || generation !== currentGeneration || request !== usageRequest) return;
    usageValues.innerHTML = conversationUsageMarkup(normalSession(detail) && detail.id === id
      ? detail.conversation_usage : null);
  };

  const updateNavigation = () => {
    if (!protectedMode) {
      changeModel.href = modelsHash(sessionId, selection, persisted);
      chat.querySelector("[data-advanced-model]").href = changeModel.href;
      changeModel.setAttribute("aria-disabled", String(busy || sessionLoading || savingModel || blockingLoadError));
      stopButton.hidden = !busy;
      form.querySelector("[data-send]").hidden = busy;
    }
    for (const link of protectedModelLinks) {
      link.target = busy ? "_blank" : "_self";
      link.rel = "noopener";
    }
    for (const button of chat.querySelectorAll("[data-session-id], [data-new-chat], [data-menu-action], [data-draft-id]")) {
      button.disabled = busy || savingModel || (sessionLoading && ["export", "organize"].includes(button.dataset.menuAction))
        || (pinning.size > 0 && pinning.has(button.closest("[data-session-menu]")?.dataset.sessionMenu));
    }
    chat.querySelectorAll("[data-session-menu] > summary").forEach((summary) => {
      summary.setAttribute("aria-disabled", String(busy));
    });
  };
  const updateComposer = () => {
    const disabled = !socketConnected || !ready || busy || sessionLoading || blockingLoadError || savingModel;
    form.elements.content.disabled = disabled;
    if (newline) newline.disabled = disabled;
    searchControl.disabled = protectedMode || disabled;
    searchControl.checked = webSearch;
    skillsControl.disabled = protectedMode || disabled;
    skillsControl.checked = useSkills;
    for (const button of form.querySelectorAll('button[type="submit"]')) button.disabled = disabled;
    updateNavigation();
    readiness.dataset.ready = String(ready);
  };
  if (!protectedMode) {
    historyPanel = createChatHistory(chat, sessionPayload, {
      currentId: () => sessionId, disposed: () => disposed,
      onUpdate: (active) => {
        if (active) title.textContent = sessionTitle(active);
        updateNavigation();
      },
    });
  }
  const showReadiness = (message, { retry = false, onRetry = null } = {}) => {
    readiness.replaceChildren();
    readiness.append(document.createTextNode(message));
    if (retry) {
      const button = document.createElement("button");
      button.className = "k-btn k-btn--ghost";
      button.type = "button";
      button.dataset.chatRetry = "";
      button.textContent = "Tentar novamente";
      readiness.append(" ", button);
      button.addEventListener("click", () => void (onRetry || probeSelectedProvider)());
    }
  };

  const renderTurn = (expectedGeneration = generation) => {
    frame = null;
    if (disposed || expectedGeneration !== generation) return;
    const template = document.createElement("template");
    template.innerHTML = turnMarkup(turn).trim();
    const rendered = template.content.firstElementChild;
    if (!activeTurnNode?.isConnected) {
      messages.append(rendered);
      activeTurnNode = rendered;
    } else {
      activeTurnNode.className = rendered.className;
      if (rendered.hasAttribute("data-active-turn")) activeTurnNode.setAttribute("data-active-turn", "");
      else activeTurnNode.removeAttribute("data-active-turn");
      activeTurnNode.innerHTML = rendered.innerHTML;
    }
    messages.scrollTop = messages.scrollHeight;
    chat.querySelector("[data-context-cost]").textContent = costLabel(turn.cost);
  };
  const scheduleTurn = () => {
    if (!disposed && frame == null) {
      const expectedGeneration = generation;
      frame = requestAnimationFrame(() => renderTurn(expectedGeneration));
    }
  };
  const flushTurn = () => {
    if (frame != null) cancelAnimationFrame(frame);
    frame = null;
    renderTurn(generation);
  };
  const resetTurnRendering = () => {
    if (frame != null) cancelAnimationFrame(frame);
    frame = null;
    turn = initialTurnState();
    activeTurnNode = null;
  };
  const restorePendingDraft = (uncertain = false) => {
    if (!pendingAdmission) return;
    const pending = pendingAdmission;
    pendingAdmission = null;
    if (pending.sessionId !== sessionId || pending.generation !== generation) return;
    pending.userNode?.remove();
    markPending(sessionId, uncertain);
    setInput(pending.content);
    delivery.hidden = !uncertain;
    saveInput();
  };
  const consultProtected = async (session, approval, currentGeneration) => {
    try {
      const { state } = await api.statusFerramentaProtegida(session, approval);
      if (disposed || sessionId !== session || generation !== currentGeneration) return;
      const label = {
        pending: "Decisão não confirmada", allowed: "Decisão gravada", claimed: "Execução admitida",
        denied: "Recusada", expired: "Expirada", interrupted_not_executed: "Interrompida sem execução",
        not_executed: "Arquivo não criado", succeeded: "Arquivo criado", effect_unknown: "Efeito incerto",
      }[state];
      status.textContent = `${label || "Estado indisponível"}. Nenhum pedido foi reenviado.`;
    } catch {
      if (!disposed && sessionId === session && generation === currentGeneration) {
        status.textContent = "Estado indisponível. Nenhum pedido foi reenviado.";
      }
    }
  };
  const showSkills = (event) => {
    const target = chat.querySelector("[data-context-skills]");
    if (event?.type === "skill_catalog_ready" && count(event.available)) {
      target.textContent = `${number(event.available)} disponíveis`
        + (event.omitted ? ` · ${number(event.omitted)} não puderam ser lidas` : "");
    } else {
      target.textContent = {
        empty: "Nenhuma skill ligada.",
        model_tools_unavailable: "Este modelo não usa ferramentas.",
        unavailable: "Não foi possível carregar; a resposta seguiu sem elas.",
      }[event?.reason] || "Não usadas.";
    }
  };
  client = new ChatClient({
    onOpen: () => {
      if (disposed) return;
      socketConnected = true;
      updateComposer();
      if (!blockingLoadError) status.textContent = protectedMode ? "Conectado." : "Chat conectado ao servidor.";
    },
    onAuthLost: () => {
      if (disposed) return;
      if (!protectedMode) clearChatState();
      location.reload();
    },
    onClose: ({ reconnectable }) => {
      if (disposed) return;
      socketConnected = false;
      void refreshUsage();
      restorePendingDraft(true);
      activeStream = null;
      busy = false;
      updateComposer();
      status.textContent = reconnectable ? "Conexão interrompida; reabra o Chat." : "Conexão encerrada.";
      const pending = turn.tools.find((tool) => tool.protectedMode && ["awaiting", "running"].includes(tool.status));
      if (pending) {
        turn = { ...turn, tools: turn.tools.map((tool) => tool === pending ? { ...tool, status: "running" } : tool) };
        scheduleTurn();
        void consultProtected(sessionId, pending.approvalId, generation);
      }
    },
    onEvent: (event) => {
      if (disposed) return;
      if (event.session_id && (event.session_id !== activeStream?.sessionId
          || activeStream.generation !== generation)) return;
      if (event.type === "turn_start" && pendingAdmission
          && event.session_id === pendingAdmission.sessionId
          && pendingAdmission.generation === generation) {
        lastMessage = pendingAdmission.content.trim();
        pendingAdmission = null;
        markPending(sessionId, false);
        storeText(sessionId, "");
        if (!persisted) {
          persisted = true;
          rememberSession(sessionId);
          replaceHash(`#/chat?session=${encodeURIComponent(sessionId)}`);
          title.textContent = "Conversa";
          updateNavigation();
          void historyPanel.reload();
        }
      }
      if (event.type === "turn_start") showSkills(null);
      if (event.type === "skill_catalog_ready" || event.type === "skill_catalog_skipped") {
        showSkills(event);
        return;
      }
      turn = reduceTurn(turn, event);
      status.textContent = turn.status === "streaming" ? "Kairos está respondendo…"
        : turn.status !== "error" ? ""
          : turn.text || turn.tools.length ? "A resposta parcial foi preservada." : "Nada foi respondido.";
      if (turn.status === "done" || turn.status === "error") {
        flushTurn();
        void refreshUsage();
        if (turn.status === "error") restorePendingDraft();
        busy = false;
        activeStream = null;
        updateComposer();
        if (!protectedMode && document.activeElement === document.body) input.focus({ preventScroll: true });
        void refreshProtectedSelection?.();
      } else {
        scheduleTurn();
      }
    },
  });
  let socketScope = null;
  const connectSession = async () => {
    const protectedMode = isProtectedChat(sessionId);
    const scope = protectedMode ? sessionId : "legacy";
    if (scope === socketScope) return;
    socketScope = scope;
    socketConnected = false;
    client.close();
    updateComposer();
    try {
      if (protectedMode) client.connect({ protectedMode });
      else {
        const ticket = await api.wsTicket();
        if (!disposed && !signal?.aborted && socketScope === scope && !isProtectedChat(sessionId)) {
          client.connect({ token: ticket.ticket });
        }
      }
    } catch (error) {
      if (!disposed && socketScope === scope) status.textContent = error.message || "Conexão indisponível.";
    }
  };

  const syncSelection = () => {
    if (protectedMode) return;
    chat.querySelector("[data-context-provider]").textContent = selection.provider || "—";
    chat.querySelector("[data-chatgpt-plan]").hidden = selection.provider !== "chatgpt";
    chat.querySelector("[data-claude-plan]").hidden = selection.provider !== "claude";
    void mostrarConsumo();
    const selected = (modelPayload.models || []).find((model) =>
      model.provider === selection.provider && model.id === selection.model);
    chat.querySelector("[data-context-model]").textContent = selected?.name || selection.model || "—";
    chat.querySelector("[data-model-label]").textContent = selected?.name || selection.model || "Escolher modelo";
    changeModel.title = [selection.provider, selection.model].filter(Boolean).join(" · ");
    chat.querySelector("[data-context-price]").textContent = modelPrice(selected,
      selectedProvider(providerPayload.providers || [], selection));
    chat.querySelector("[data-context-capabilities]").textContent = selected?.capabilities?.tools
      ? "Ferramentas" : "Chat";
    chat.querySelector("[data-context-routing]").textContent = routingLabel(selection);
    chat.querySelector("[data-context-profile]").textContent = selection.profile || "Sem perfil";
    updateNavigation();
  };

  const probeSelectedProvider = async () => {
    const currentProbe = ++probeGeneration;
    const provider = selectedProvider(providerPayload.providers || [], selection);
    ready = false;
    if (!provider || provider.configured !== true) {
      showReadiness(`O provedor ${selection.provider || "selecionado"} não está configurado. `);
      const configure = document.createElement("a");
      configure.href = "#/provedores";
      configure.textContent = "Configurar um provedor";
      readiness.append(configure);
      updateComposer();
      return;
    }
    if (provider.requires_credential) {
      ready = true;
      showReadiness("Credencial configurada; a conexão será verificada ao enviar.");
      updateComposer();
      return;
    }
    showReadiness(`Testando conexão com ${provider.name || provider.id}…`);
    updateComposer();
    try {
      const result = await api.testarProvedor(provider.id || provider.provider);
      if (disposed || signal?.aborted || currentProbe !== probeGeneration) return;
      ready = result.connected === true;
      showReadiness(result.message || (ready ? `${provider.name || provider.id} conectado.`
        : `${provider.name || provider.id} indisponível.`), { retry: !ready });
    } catch (error) {
      if (disposed || signal?.aborted || currentProbe !== probeGeneration) return;
      ready = false;
      showReadiness(error.message || "Falha ao testar a conexão.", { retry: true });
    }
    updateComposer();
  };

  const loadSession = async (id, automatic = false) => {
    if (disposed || busy || savingModel || protectedMode || isProtectedChat(id)) return;
    historyDialog?.close();
    const currentGeneration = ++generation;
    const canRestoreActiveSelection = hasActiveSelection;
    const unavailable = new Error("Essa conversa não está disponível no chat.");
    resetTurnRendering();
    activeStream = null;
    probeGeneration += 1;
    sessionLoading = true;
    usageValues.textContent = "Carregando consumo…";
    ready = false;
    updateComposer();
    try {
      const [detail, payload] = await Promise.all([api.sessao(id), api.mensagens(id)]);
      if (disposed || signal?.aborted || currentGeneration !== generation) return;
      if (!normalSession(detail) || detail.id !== id || (payload.session_id && payload.session_id !== id)
          || payload.execution_kind === "agent_runtime") {
        throw unavailable;
      }
      sessionId = id;
      usageValues.innerHTML = conversationUsageMarkup(detail.conversation_usage);
      title.textContent = sessionTitle(detail);
      rememberSession(id);
      historyPanel.markCurrent();
      webSearch = loadSearch(sessionId);
      persisted = true;
      selection = detail.selection || { provider: "", model: "", parameters: {} };
      const profile = (modelPayload.profiles || []).find((item) => item.name === selection.profile
        && item.provider === selection.provider && item.model === selection.model);
      selection = { ...selection, parameters: mergeSelectionParameters(
        modelPayload.default_parameters, profile?.parameters, selection.parameters,
      ) };
      hasActiveSelection = Boolean(selection.provider && selection.model);
      blockingLoadError = false;
      messages.innerHTML = (payload.messages || []).map(messageMarkup).join("");
      const recent = [...(payload.messages || [])].reverse();
      const latestAssistant = recent.find((message) => message.role === "assistant");
      lastMessage = recent.find((message) => message.role === "user")?.content || "";
      setInput(loadText(sessionId));
      messages.scrollTop = messages.scrollHeight;
      chat.querySelector("[data-context-cost]").textContent = latestAssistant
        ? costLabel(latestAssistant.turn_cost ?? latestAssistant.cost) : "Nenhum turno nesta conversa.";
      activeTurnNode = null;
      replaceHash(`#/chat?session=${encodeURIComponent(id)}`);
      syncSelection();
      await probeSelectedProvider();
      if (disposed || signal?.aborted || currentGeneration !== generation) return;
      sessionLoading = false;
      status.textContent = socketConnected ? "Chat conectado ao servidor." : "";
      updateComposer();
      if (socketScope !== null) void connectSession();
    } catch (error) {
      if (disposed || signal?.aborted || currentGeneration !== generation) return;
      sessionLoading = false;
      if (automatic && (error === unavailable || error.status === 404)) {
        forgetSession(id);
        const fallback = sessionPayload.sessions?.find((item) => item.id !== id && normalSession(item));
        if (fallback) return loadSession(fallback.id);
        startNewConversation();
        return;
      }
      status.textContent = error.message || "Falha ao carregar a conversa.";
      usageValues.textContent = "Consumo indisponível.";
      if (canRestoreActiveSelection) {
        blockingLoadError = false;
        await probeSelectedProvider();
      } else {
        blockingLoadError = true;
        ready = false;
        showReadiness(status.textContent, { retry: true, onRetry: () => loadSession(id, automatic) });
        updateComposer();
      }
    }
  };

  const showDraft = () => {
    rememberDraft(sessionId, selection);
    replaceHash(draftHash(sessionId, selection));
    title.textContent = "Nova conversa";
    lastMessage = "";
    setInput(loadText(sessionId));
    messages.replaceChildren();
    usageValues.textContent = "Nenhum consumo registrado.";
    chat.querySelector("[data-context-cost]").textContent = "Nenhum turno nesta conversa.";
    historyPanel.markCurrent();
    syncSelection();
  };

  const startNewConversation = (id = newConversationId()) => {
    if (protectedMode || busy || disposed || savingModel || isProtectedChat(id)) return;
    historyDialog?.close();
    generation += 1;
    probeGeneration += 1;
    sessionLoading = false;
    resetTurnRendering();
    activeStream = null;
    sessionId = id;
    webSearch = loadSearch(id);
    persisted = false;
    hasActiveSelection = true;
    blockingLoadError = false;
    status.textContent = socketConnected ? "Chat conectado ao servidor." : "";
    selection = newSelection({ ...loadSelection(id), sessionId: id }, modelPayload);
    showDraft();
    void probeSelectedProvider();
    if (socketScope !== null) void connectSession();
    form.elements.content.focus();
  };

  const toggleSessionPin = async (id) => {
    pinning.add(id);
    updateNavigation();
    try {
      await historyPanel.togglePin(id);
    } finally {
      pinning.delete(id);
      if (!disposed) updateNavigation();
    }
  };

  const handleSessionMenu = async (id, action) => {
    if (busy || savingModel || protectedMode || disposed || pinning.has(id)) return;
    try {
      switch (action) {
        case "pin":
          await toggleSessionPin(id);
          return;
        case "rename": {
          const atual = historyPanel.find(id);
          const resposta = prompt("Renomear conversa:", atual?.title || "");
          if (resposta === null) return;
          const nome = resposta.trim().slice(0, 120);
          await api.renomearSessao(id, nome || null);
          break;
        }
        case "archive":
          await api.atualizarSessao(id, { archived: true });
          break;
        case "organize":
        case "export": {
          const session = historyPanel.find(id);
          if (!sessionLoading && normalSession(session) && !historyDialog?.open) {
            historyDialog = action === "organize"
              ? historyPanel.organize(session) : openChatExport(chat, session);
          }
          return;
        }
        case "share":
          await abrirDialogoCompartilhamento(id);
          break;
        case "delete": {
          const confirma = confirm("Excluir esta conversa? As mensagens serão apagadas e esta ação não pode ser desfeita.");
          if (!confirma) return;
          await api.excluirSessao(id);
          break;
        }
        default:
          return;
      }
      if (disposed) return;
      if (action === "archive" || action === "delete") {
        forgetSession(id);
        if (sessionId === id) startNewConversation();
      }
      if (action !== "share") await historyPanel.reload();
    } catch (error) {
      status.textContent = error.message || "Falha ao atualizar a conversa.";
    }
    updateComposer();
  };

  if (isProtectedChat(sessionId)) {
    ready = true;
    updateComposer();
  } else if (persisted) {
    await loadSession(sessionId, route.automatic);
    if (disposed || signal?.aborted) return dispose;
  } else {
    showDraft();
    await probeSelectedProvider();
    if (disposed || signal?.aborted) return dispose;
  }

  await connectSession();
  if (disposed || signal?.aborted) return dispose;

  const toggleHistory = (open) => {
    chat.dataset.historyOpen = String(open);
    chat.querySelector("[data-history-open]").setAttribute("aria-expanded", String(open));
    if (open) chat.querySelector("[data-session-search]").focus();
  };
  chat.querySelector("[data-session-list]").addEventListener("click", (event) => {
    if (busy || protectedMode || savingModel) return;
    const itemMenu = event.target.closest("[data-menu-action]");
    if (itemMenu) {
      const linha = itemMenu.closest("[data-session-menu]");
      event.preventDefault();
      if (["pin", "export", "organize"].includes(itemMenu.dataset.menuAction)) linha.querySelector("summary").focus();
      void handleSessionMenu(linha.dataset.sessionMenu, itemMenu.dataset.menuAction);
      return;
    }
    const button = event.target.closest("[data-session-id]");
    if (button) {
      toggleHistory(false);
      void loadSession(button.dataset.sessionId);
    }
  });
  messages.addEventListener("click", (event) => {
    const button = event.target.closest("[data-approval]");
    if (!button) return;
    const card = button.closest("[data-approval-id]");
    const approvalId = card?.dataset.approvalId;
    const toolId = card?.dataset.tool;
    const decision = button.dataset.approval;
    if (!approvalId || !toolId || !["allow", "deny"].includes(decision)) return;
    const requested = turn.tools.find((tool) => tool.id === toolId && tool.approvalId === approvalId && tool.status === "awaiting");
    if (!requested || (requested.protectedMode && (decision === "allow" && !requested.summary || !socketConnected))) return;
    const currentSession = sessionId;
    const currentGeneration = generation;
    turn = { ...turn, tools: turn.tools.map((tool) =>
      tool.id === toolId && tool.status === "awaiting"
        ? { ...tool, status: "running", decision,
          approvalId, arguments: tool.arguments } : tool) };
    scheduleTurn();
    api.decidirFerramentaChat(currentSession, approvalId, decision, { cookieOnly: requested.protectedMode === true })
      .catch((error) => {
        if (requested.protectedMode) void consultProtected(currentSession, approvalId, currentGeneration);
        else status.textContent = error.message || "Falha ao confirmar a ferramenta.";
      });
  });
  if (!protectedMode) {
    const context = chat.querySelector("[data-context-toggle]");
    const panel = chat.querySelector("[id=chat-context]");
    const toggleContext = (open) => {
      context.setAttribute("aria-expanded", String(open));
      panel.hidden = !open;
      if (open) {
        panel.scrollTop = 0;
        panel.focus({ preventScroll: true });
      }
    };
    context.addEventListener("click", () => toggleContext(panel.hidden));
    chat.addEventListener("click", (event) => {
      if (!context.contains(event.target) && !panel.contains(event.target)) toggleContext(false);
    });
    chat.querySelector("[data-history-open]").addEventListener("click", () => toggleHistory(true));
    chat.querySelector("[data-history-close]").addEventListener("click", () => {
      toggleHistory(false);
      chat.querySelector("[data-history-open]").focus();
    });
    chat.querySelector("[data-new-chat]").addEventListener("click", () => {
      toggleHistory(false);
      startNewConversation();
    });
    chat.querySelector(".k-chat__ideias").addEventListener("click", (event) => {
      const idea = event.target.closest("[data-idea]");
      const field = form.elements.content;
      if (!idea || field.disabled || field.value) return;
      field.value = IDEAS[idea.dataset.idea][3];
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.focus();
    });
    chat.querySelector("[data-chat-drafts]").addEventListener("click", (event) => {
      const button = event.target.closest("[data-draft-id]");
      if (!button) return;
      toggleHistory(false);
      startNewConversation(button.dataset.draftId);
    });

    const openPicker = createModelPicker(chat, {
      catalog: modelPayload, providers: providerPayload.providers || [],
      selected: () => selection, disposed: () => disposed,
      refresh: (payload) => {
        modelPayload.models = payload.models;
        syncSelection();
      },
      choose: async (model) => {
        if (disposed || busy || savingModel || blockingLoadError || sessionLoading) return;
        const parameters = mergeSelectionParameters(modelPayload.default_parameters, selection.parameters);
        if (model.provider === "openrouter") {
          parameters.routing = {
            data_collection: "deny", require_parameters: true, allow_fallbacks: true,
            ...parameters.routing,
          };
        } else delete parameters.routing;
        const next = { provider: model.provider, model: model.id, parameters };
        savingModel = true;
        updateComposer();
        try {
          if (persisted) {
            const result = await api.selecionarModelo({
              ...next, scope: "conversation", session_id: sessionId, profile: "",
            });
            if (disposed) return;
            if (result?.status !== "updated" || result.selection?.provider !== next.provider
                || result.selection?.model !== next.model || result.selection?.scope !== "conversation") {
              throw new Error("O servidor não confirmou a troca de modelo.");
            }
          } else {
            if (!rememberDraft(sessionId, next)) {
              throw new Error("O navegador não pôde preservar a seleção do rascunho.");
            }
            replaceHash(draftHash(sessionId, next));
          }
          selection = next;
          hasActiveSelection = true;
          syncSelection();
          await probeSelectedProvider();
        } finally {
          savingModel = false;
          if (!disposed) updateComposer();
        }
      },
    });
    changeModel.addEventListener("keydown", (event) => {
      if (event.key !== " ") return;
      event.preventDefault();
      if (!event.repeat) changeModel.click();
    });
    changeModel.addEventListener("click", (event) => {
      event.preventDefault();
      if (changeModel.getAttribute("aria-disabled") !== "true") openPicker();
    });

    const interrupt = () => {
      if (!busy || disposed) return;
      client.close();
      void refreshUsage();
      socketScope = null;
      socketConnected = false;
      if (pendingAdmission) {
        restorePendingDraft(true);
      } else {
        turn = { ...turn, status: "error", error: "Transmissão interrompida.",
          tools: turn.tools.filter((tool) => !["running", "awaiting"].includes(tool.status)) };
        flushTurn();
      }
      busy = false;
      activeStream = null;
      status.textContent = "Transmissão interrompida. Reconectando…";
      void connectSession();
    };
    stopButton.addEventListener("click", interrupt);
    handleEscape = (event) => {
      if (event.target !== document.body && !chat.contains(event.target)) return;
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || event.repeat) return;
      if (disposed || document.querySelector('[data-sidebar][data-open="true"], dialog[open]')) return;
      if (chat.dataset.historyOpen === "true") toggleHistory(false);
      else if (!panel.hidden) {
        toggleContext(false);
        context.focus({ preventScroll: true });
      } else interrupt();
    };
    document.addEventListener("keydown", handleEscape);
    input.addEventListener("input", () => {
      if (!delivery.hidden) {
        markPending(sessionId, false);
        delivery.hidden = true;
      }
      resize();
      saveInput();
    });
    newline.addEventListener("click", () => {
      input.setRangeText("\n", input.selectionStart, input.selectionEnd, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    });
    input.addEventListener("keydown", (event) => {
      if (event.isComposing || event.keyCode === 229 || event.shiftKey || event.ctrlKey || event.metaKey
          || event.altKey || input.disabled || event.defaultPrevented) return;
      if (event.key === "Enter") {
        const touch = navigator.maxTouchPoints > 0 || globalThis.matchMedia?.("(pointer: coarse)").matches;
        if (touch && (!event.code || event.code === "Unidentified")) return;
        event.preventDefault();
        if (!event.repeat) form.requestSubmit();
      } else if (event.key === "ArrowUp" && !input.value && lastMessage) {
        event.preventDefault();
        setInput(lastMessage);
        saveInput();
      }
    });
  }
  searchControl.addEventListener("change", () => {
    if (searchControl.disabled) {
      searchControl.checked = webSearch;
      return;
    }
    webSearch = searchControl.checked;
    storeSearch(sessionId, webSearch);
  });
  skillsControl.addEventListener("change", () => {
    if (skillsControl.disabled) {
      skillsControl.checked = useSkills;
      return;
    }
    useSkills = skillsControl.checked;
    if (!storeSkills(useSkills)) status.textContent = "O navegador não pôde guardar essa escolha.";
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (disposed || input.disabled || busy || !socketConnected || !ready) return;
    const content = form.elements.content.value.trim();
    if (!content) return;
    busy = true;
    updateComposer();
    messages.insertAdjacentHTML("beforeend", messageMarkup({ role: "user", content }));
    const userNode = messages.lastElementChild;
    messages.scrollTop = messages.scrollHeight;
    if (!protectedMode) {
      pendingAdmission = { sessionId, content: input.value, userNode, generation };
      saveInput();
      markPending(sessionId, true);
      stopButton.focus({ preventScroll: true });
    }
    setInput("");
    turn = initialTurnState();
    activeTurnNode = null;
    activeStream = { sessionId, generation };
    const selectedModel = (modelPayload.models || []).find((model) =>
      model.provider === selection.provider && model.id === selection.model);
    const toolsEnabled = selectedModel?.capabilities?.tools === true;
    try {
      client.sendMessage(isProtectedChat(sessionId) ? {
        sessionId, content, tools: Boolean(createButton && event.submitter === createButton),
      } : {
        sessionId, content, provider: selection.provider, model: selection.model,
        webSearch, tools: toolsEnabled, skills: useSkills && toolsEnabled,
        profile: selection.profile,
        parameters: Object.keys(selection.parameters || {}).length ? selection.parameters : undefined,
      });
    } catch (error) {
      restorePendingDraft();
      activeStream = null;
      busy = false;
      status.textContent = error.message || "Falha ao enviar a mensagem.";
      updateComposer();
    }
  });
  updateComposer();
  return dispose;
}

const quandoRelogio = (value) => {
  if (!value) return "—";
  const data = new Date(value < 1e12 ? value * 1000 : value);
  return Number.isNaN(data.getTime())
    ? String(value)
    : data.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
};

async function abrirDialogoCompartilhamento(id) {
  const dlg = document.createElement("dialog");
  dlg.className = "k-dialog";
  dlg.innerHTML = `
    <form method="dialog" class="k-dialog__head">
      <div>
        <h3>Compartilhar conversa</h3>
        <span class="k-dialog__cat"><code>${esc(id)}</code></span>
      </div>
      <button class="k-btn k-btn--ghost" aria-label="Fechar">${icons.close}</button>
    </form>
    <div class="k-dialog__body">
      <p class="k-det__desc">Um link de leitura permite ver a transcrição sem token de
        sessão. Qualquer pessoa com o link acessa — revogue quando terminar.</p>
      <form data-share-create class="k-field">
        <label class="k-label" for="share-expiry">Expiração</label>
        <select id="share-expiry" data-share-expiry class="k-select">
          <option value="86400">1 dia</option>
          <option value="604800" selected>7 dias</option>
          <option value="2592000">30 dias</option>
          <option value="31536000">1 ano</option>
          <option value="0">Sem expiração</option>
        </select>
        <button class="k-btn k-btn--primary" type="submit" data-share-criar>Criar link</button>
      </form>
      <div data-share-resultado aria-live="polite" class="k-share__resultado"></div>
      <h4>Links desta conversa</h4>
      <div data-share-lista><div class="k-skeleton" style="height:80px"></div></div>
    </div>`;
  document.body.append(dlg);
  dlg.showModal();
  dlg.addEventListener("close", () => dlg.remove());

  const resultado = dlg.querySelector("[data-share-resultado]");
  const lista = dlg.querySelector("[data-share-lista]");

  const recarregarLista = async () => {
    if (!dlg.isConnected) return;
    try {
      const { shares = [] } = await api.compartilhamentosSessao(id);
      if (!dlg.isConnected) return;
      if (!shares.length) {
        lista.innerHTML = "<p class='k-ses__vazio'>Nenhum link criado ainda.</p>";
        return;
      }
      lista.innerHTML = `<ul class="k-share__lista">${shares.map((s) => `
        <li>
          <span class="k-share__meta">
            Criado em ${esc(quandoRelogio(s.created_at))}
            ${s.expires_at ? ` · expira ${esc(quandoRelogio(s.expires_at))}` : ""}
            <span class="k-badge ${s.active ? "k-badge--ok" : ""}">
              ${s.active ? "ativo" : s.revoked_at ? "revogado" : "expirado"}
            </span>
          </span>
          ${s.active ? `<button type="button" class="k-btn k-btn--ghost"
            data-revogar="${esc(String(s.id))}">Revogar</button>` : ""}
        </li>`).join("")}</ul>`;
      lista.querySelectorAll("[data-revogar]").forEach((botao) => {
        botao.addEventListener("click", async () => {
          botao.disabled = true;
          try {
            await api.revogarCompartilhamento(id, botao.dataset.revogar);
            await recarregarLista();
          } catch (e) {
            botao.disabled = false;
            lista.insertAdjacentHTML("afterbegin",
              `<p class="k-error">Falha ao revogar: ${esc(e.message)}</p>`);
          }
        });
      });
    } catch (e) {
      if (dlg.isConnected) lista.innerHTML = `<p class="k-error">${esc(e.message)}</p>`;
    }
  };

  dlg.querySelector("[data-share-create]").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const botao = dlg.querySelector("[data-share-criar]");
    botao.disabled = true;
    const segundos = Number(dlg.querySelector("[data-share-expiry]").value);
    const opcoes = segundos > 0 ? { expires_at: Date.now() / 1000 + segundos } : {};
    try {
      const { share } = await api.compartilharSessao(id, opcoes);
      if (!dlg.isConnected) return;
      const campo = document.createElement("input");
      campo.className = "k-input";
      campo.readOnly = true;
      campo.value = share.url;
      campo.setAttribute("aria-label", "Link de leitura da conversa");
      const copiar = document.createElement("button");
      copiar.type = "button";
      copiar.className = "k-btn k-btn--ghost";
      copiar.textContent = "Copiar";
      copiar.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(share.url);
          copiar.textContent = "Copiado";
        } catch {
          campo.select();
        }
      });
      resultado.replaceChildren(
        Object.assign(document.createElement("p"), {
          textContent: "Link criado — leitura apenas, sem token de sessão.",
        }),
        campo,
        copiar,
      );
      await recarregarLista();
    } catch (e) {
      resultado.innerHTML = `<p class="k-error">Falha ao criar o link: ${esc(e.message)}</p>`;
    } finally {
      botao.disabled = false;
    }
  });

  void recarregarLista();
}

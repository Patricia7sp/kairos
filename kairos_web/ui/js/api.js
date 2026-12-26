/* Camada de acesso à API.
 *
 * Todo request passa por aqui por um motivo: o servidor responde 404 em JSON
 * para rota inexistente, e boa parte da API ainda não existe. Tratar isso em
 * cada view produziria telas em branco outra vez — que foi exatamente o
 * defeito que este projeto acabou de corrigir.
 */

const HEADER = "X-Kairos-Session-Token";

export function sessionToken() {
  return window.__KAIROS_SESSION_TOKEN__ || "";
}

export class ApiError extends Error {
  constructor(message, { status, path, body } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.path = path;
    this.body = body;
  }
  /** Rota que o servidor ainda não implementa — distinta de uma falha real. */
  get naoImplementado() {
    return this.status === 404 && this.body?.error === "not_found";
  }
}

export async function request(path, { method = "GET", body, signal, cookieOnly = false } = {}) {
  let res;
  try {
    res = await fetch(path, {
      method,
      ...(signal ? { signal } : {}),
      // O cookie de sessão é httpOnly e o navegador o envia sozinho em
      // same-origin. O header só entra se alguém injetou um token na página —
      // o caso da interface herdada, não o desta.
      credentials: "same-origin",
      headers: {
        ...(!cookieOnly && sessionToken() ? { [HEADER]: sessionToken() } : {}),
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (causa) {
    throw new ApiError("Sem resposta do servidor.", { path, body: { causa: String(causa) } });
  }

  const texto = await res.text();
  let dados = null;
  try {
    dados = texto ? JSON.parse(texto) : null;
  } catch {
    // HTML numa rota de API significa que ela caiu no catch-all da SPA.
    throw new ApiError("O servidor respondeu algo que não é JSON.", {
      status: res.status,
      path,
      body: { trecho: texto.slice(0, 120) },
    });
  }

  if (!res.ok) {
    throw new ApiError(dados?.error || `HTTP ${res.status}`, {
      status: res.status,
      path,
      body: dados,
    });
  }
  return dados;
}

export const api = {
  agendamentos: () => request("/api/cron/jobs"),
  statusAgendamentos: () => request("/api/cron/status"),
  criarAgendamento: (body) => request("/api/cron/jobs", {method:"POST", body}),
  pausarAgendamento: (id, paused) => request(`/api/cron/jobs/${encodeURIComponent(id)}`, {method:"PATCH", body:{paused}}),
  excluirAgendamento: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}`, {method:"DELETE"}),
  historicoAgendamento: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}/history`),
  monitorAgendamento: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}/monitor`),
  definirMonitor: (id, script) => request(`/api/cron/jobs/${encodeURIComponent(id)}/monitor`, {method:"PUT", body:{script}}),
  removerMonitor: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}/monitor`, {method:"DELETE"}),
  rodarMonitor: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}/monitor/run`, {method:"POST"}),
  blocoNotas: (id) => request(`/api/cron/jobs/${encodeURIComponent(id)}/notepad`),
  definirNota: (id, key, value) => request(`/api/cron/jobs/${encodeURIComponent(id)}/notepad/${encodeURIComponent(key)}`, {method:"PUT", body:{value}}),
  removerNota: (id, key) => request(`/api/cron/jobs/${encodeURIComponent(id)}/notepad/${encodeURIComponent(key)}`, {method:"DELETE"}),
  blueprints: () => request("/api/cron/blueprints"),
  criarBlueprint: (key, values) => request(`/api/cron/blueprints/${encodeURIComponent(key)}/jobs`, {method:"POST", body:{values}}),
  alvosEntrega: () => request("/api/cron/delivery-targets"),
  mensageriaStatus: () => request("/api/messaging"),
  salvarMensageria: (platform, config) => request(`/api/messaging/${encodeURIComponent(platform)}`, {
    method: "PUT", body: { config },
  }),
  salvarCredencialMensageria: (platform, secret) =>
    request(`/api/messaging/${encodeURIComponent(platform)}/credential`, {
      method: "POST", body: { secret },
    }),
  removerCredencialMensageria: (platform) =>
    request(`/api/messaging/${encodeURIComponent(platform)}/credential`, { method: "DELETE" }),
  testarMensageria: (platform, target) =>
    request(`/api/messaging/${encodeURIComponent(platform)}/test`, {
      method: "POST", body: { ...(target ? { target } : {}) },
    }),
  enviarMensagem: (target, text) => request("/api/messaging/send", {
    method: "POST", body: { target, text },
  }),
  endpointsWebhook: () => request("/api/messaging/webhook/endpoints"),
  criarEndpointWebhook: (name, url) => request("/api/messaging/webhook/endpoints", {
    method: "POST", body: { name, url },
  }),
  removerEndpointWebhook: (name) => request(`/api/messaging/webhook/endpoints/${encodeURIComponent(name)}`, { method: "DELETE" }),
  experiencias: (filtros = {}) => {
    const params = new URLSearchParams();
    if (filtros.status) params.set("status", filtros.status);
    if (filtros.scope) params.set("scope", filtros.scope);
    if (filtros.includeAll) params.set("include_all", "true");
    const sufixo = params.toString();
    return request(`/api/experiences${sufixo ? "?" + sufixo : ""}`);
  },
  criarExperiencia: (body) => request("/api/experiences", { method: "POST", body }),
  confirmarExperiencia: (id) => request(`/api/experiences/${encodeURIComponent(id)}/confirm`, { method: "POST" }),
  invalidarExperiencia: (id) => request(`/api/experiences/${encodeURIComponent(id)}/invalidate`, { method: "POST" }),
  removerExperiencia: (id) => request(`/api/experiences/${encodeURIComponent(id)}`, { method: "DELETE" }),
  registrarResultadoExperiencia: (id, success) => request(`/api/experiences/${encodeURIComponent(id)}/record`, {
    method: "POST", body: { success },
  }),
  quemSou: () => request("/api/auth/me"),
  pedirCodigo: (email, previous = "") => request("/api/auth/code", { method: "POST", body: { email, previous } }),
  entrarComCodigo: (challenge, code) => request("/api/auth/verify", { method: "POST", body: { challenge, code } }),
  acessos: () => request("/api/auth/sessions"),
  encerrarAcesso: (sessionId = null) => request("/api/auth/sessions/revoke", {
    method: "POST", body: { session_id: sessionId },
  }),
  logout:  () => request("/api/auth/logout", { method: "POST" }),

  health:      () => request("/api/health"),
  logs: ({ limit = 50, service, level, signal } = {}) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (service) params.set("service", service);
    if (level) params.set("level", level);
    return request(`/api/logs?${params}`, { signal });
  },
  status:      () => request("/api/status"),
  ajustes:     () => request("/api/settings"),
  sobreMim: (timeZone) => request(`/api/about-me?${new URLSearchParams({ time_zone: timeZone })}`),
  salvarSobreMim: (about, timeZone) => request(`/api/about-me?${new URLSearchParams({ time_zone: timeZone })}`, {
    method: "PUT", body: about,
  }),
  gastos: () => request("/api/spending"),
  salvarGastos: (politica) => request("/api/spending", { method: "PUT", body: politica }),
  salvarAjustes: (generation) => request("/api/settings", { method: "PUT", body: { generation } }),
  config:      () => request("/api/config"),
  salvarConfig: (config) => request("/api/config", { method: "PUT", body: { config } }),

  skills:        () => request("/api/skills"),
  skillConteudo: (name) => request(`/api/skills/content?name=${encodeURIComponent(name)}`),
  salvarSkill:   (name, content) => request("/api/skills/content", { method: "PUT", body: { name, content } }),
  alternarSkill: (name, enabled) => request("/api/skills/toggle", { method: "PUT", body: { name, enabled } }),

  sessoes:   (filtros = {}) => {
    const params = new URLSearchParams();
    if (filtros.q) params.set("q", filtros.q);
    if (filtros.status && filtros.status !== "todas") params.set("status", filtros.status);
    if (filtros.tag) params.set("tag", filtros.tag);
    if (filtros.chat) params.set("chat", "true");
    if (filtros.folder != null) params.set("folder", filtros.folder);
    if (filtros.favorite) params.set("favorite", "true");
    if (filtros.offset) params.set("offset", String(filtros.offset));
    if (filtros.limit) params.set("limit", String(filtros.limit));
    const sufixo = params.toString();
    return request(`/api/sessions${sufixo ? "?" + sufixo : ""}`);
  },
  sessao:    (id, signal) => request(`/api/sessions/${encodeURIComponent(id)}`, { signal }),
  mensagens: (id, signal) => request(`/api/sessions/${encodeURIComponent(id)}/messages`, { signal }),
  atualizarSessao: (id, campos) => request(`/api/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: campos }),
  renomearSessao: (id, displayName) => request(`/api/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: { display_name: displayName } }),
  excluirSessao: (id) => request(`/api/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }),
  compartilharSessao: (id, opts = {}) => request(`/api/sessions/${encodeURIComponent(id)}/shares`, {
    method: "POST", body: { ...(opts.expires_at ? { expires_at: opts.expires_at } : {}) },
  }),
  compartilhamentosSessao: (id) => request(`/api/sessions/${encodeURIComponent(id)}/shares`),
  revogarCompartilhamento: (id, shareId) => request(`/api/sessions/${encodeURIComponent(id)}/shares/${encodeURIComponent(String(shareId))}`, { method: "DELETE" }),
  decidirFerramentaChat: (sessionId, approvalId, decision, { cookieOnly = false } = {}) =>
    request(`/api/chat/sessions/${encodeURIComponent(sessionId)}/tool-approvals/${encodeURIComponent(approvalId)}`, {
      method: "POST", body: { decision }, cookieOnly,
    }),
  statusFerramentaProtegida: (sessionId, approvalId) =>
    request(`/api/chat/sessions/${encodeURIComponent(sessionId)}/tool-approvals/${encodeURIComponent(approvalId)}/status`, {
      method: "POST", body: {}, cookieOnly: true,
    }),
  modelos:   (filtros = {}) => {
    const params = new URLSearchParams();
    if (filtros.provider) params.set("provider", filtros.provider);
    if (filtros.freeOnly) params.set("free_only", "true");
    if (filtros.includePreview) params.set("include_preview", "true");
    const sufixo = params.toString();
    return request(`/api/models${sufixo ? "?" + sufixo : ""}`);
  },
  atualizarCatalogo: (provider) => request("/api/models/refresh", {
    method: "POST", body: { provider },
  }),
  selecionarModelo: (selection) => request("/api/models/selection", {
    method: "POST", body: selection,
  }),
  provedores:() => request("/api/providers"),
  configuracaoProvedor: (provider) =>
    request(`/api/providers/${encodeURIComponent(provider)}/settings`),
  salvarConfiguracaoProvedor: (provider, settings, confirmCredentialTransfer = false) =>
    request(`/api/providers/${encodeURIComponent(provider)}/settings`, {
      method: "PUT", body: { settings, confirm_credential_transfer: confirmCredentialTransfer },
    }),
  salvarCredencial: (provider, secret, authMethod = "api_key") =>
    request(`/api/providers/${encodeURIComponent(provider)}/credentials`, {
      method: "POST", body: { secret, auth_method: authMethod },
    }),
  removerCredencial: (provider) =>
    request(`/api/providers/${encodeURIComponent(provider)}/credentials`, { method: "DELETE" }),
  contaChatGPT: () => request("/api/providers/chatgpt/account"),
  entrarChatGPT: (newAccount = false) => request("/api/providers/chatgpt/account/login", {
    method: "POST", body: { new_account: newAccount },
  }),
  concluirChatGPT: (address) => request("/api/providers/chatgpt/account/complete", {
    method: "POST", body: { address },
  }),
  sairChatGPT: () => request("/api/providers/chatgpt/account", { method: "DELETE" }),
  contaClaude: () => request("/api/providers/claude/account"),
  ativarClaude: () => request("/api/providers/claude/account/enable", { method: "POST" }),
  consumoClaude: () => request("/api/providers/claude/account/usage"),
  testarProvedor: (provider) =>
    request(`/api/providers/${encodeURIComponent(provider)}/test`, { method: "POST" }),
  wsTicket: () => request("/api/auth/ws-ticket", { method: "POST" }),
  assistantProjects: ({ signal } = {}) => request("/api/assistant/projects", { signal, cookieOnly: true }),
  assistantRevisions: (projectId, { signal } = {}) => request(
    `/api/assistant/projects/${encodeURIComponent(projectId)}/revisions`, { signal, cookieOnly: true },
  ),
  assistantOverview: (projectId, { day, timeZone, cursor, signal } = {}) => {
    const query = new URLSearchParams({ time_zone: timeZone || "UTC" });
    if (day) query.set("day", day);
    if (cursor) query.set("cursor", cursor);
    return request(`/api/assistant/projects/${encodeURIComponent(projectId)}/overview?${query}`, { signal, cookieOnly: true });
  },
  runtimeChanges: (sessionId) => request(`/api/runtime/sessions/${encodeURIComponent(sessionId)}/changes`),
  runtimeStatus:  () => request("/api/runtime/status"),
  runtimeAccount: () => request("/api/runtime/account"),
  runtimeUsage: () => request("/api/runtime/account/usage"),
  runtimeLogin: (method, apiKey) => request("/api/runtime/login", {
    method: "POST", body: { method, ...(apiKey ? { api_key: apiKey } : {}) },
  }),
  runtimeLoginCancel: (loginId) => request("/api/runtime/login/cancel", {
    method: "POST", body: { login_id: loginId },
  }),
  runtimeLogout: () => request("/api/runtime/logout", { method: "POST" }),
  runtimeCreate: (session) => request("/api/runtime/sessions", {
    method: "POST", body: session,
  }),
  runtimeTurn: (sessionId, turn) => request(`/api/runtime/sessions/${encodeURIComponent(sessionId)}/turns`,
    { method: "POST", body: turn },
  ),
  runtimeEnd: (sessionId) => request(`/api/runtime/sessions/${encodeURIComponent(sessionId)}/end`,
    { method: "POST" },
  ),
  runtimeCancel: (sessionId, turnId) => request(`/api/runtime/sessions/${encodeURIComponent(sessionId)}/cancel`,
    { method: "POST", body: { turn_id: turnId } },
  ),
  runtimeApprove: (sessionId, approvalId, decision) => request(`/api/runtime/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}`,
    { method: "POST", body: { decision } },
  ),
  toolsets:  () => request("/api/tools/toolsets"),
  uso:       () => request("/api/analytics/usage"),
};

/* Início: os atalhos ficam disponíveis mesmo enquanto chegam os dados. */

import { api, ApiError } from "../api.js";
import { isProtectedChat } from "../chat-client.js";
import { icons } from "../icons.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const seta = `<svg class="k-home__seta" viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 19 19 5M6 5h13v13"/></svg>`;

function proximaTarefa(jobs) {
  let proxima = null;
  for (const job of jobs) {
    const limite = job.schedule?.kind === "once" ? 1 : job.repeat?.times;
    if (job.paused || !job.enabled || !job.next_run_at) continue;
    if (limite != null && (job.repeat?.completed ?? 0) >= limite) continue;
    const hora = new Date(job.next_run_at);
    if (Number.isFinite(hora.getTime()) && (!proxima || hora < proxima.hora)) {
      proxima = { nome: job.name, hora };
    }
  }
  return proxima;
}

function agenda(dados, erro) {
  const jobs = dados?.jobs;
  const tarefa = Array.isArray(jobs) && proximaTarefa(jobs);
  let resumo = `<strong>${erro}</strong>`;
  let acao = "Ver agendamentos";
  if (tarefa) {
    const quando = tarefa.hora.toLocaleString("pt-BR", { dateStyle: "medium", timeStyle: "short" });
    resumo = `<strong>${esc(tarefa.nome)}</strong>
      <time datetime="${tarefa.hora.toISOString()}">${quando}</time>`;
  } else if (Array.isArray(jobs)) {
    resumo = "<strong>Nenhuma tarefa programada</strong>";
    acao = "Criar agendamento";
  }
  return `<a class="k-card k-home__agenda" data-cor="violeta" href="#/agendamentos">
    <h2>${icons.clock} Próxima execução</h2>
    <div>${resumo}</div>
    <span>${acao} ${seta}</span>
  </a>`;
}

function continuar(sessoes) {
  const abertas = sessoes.filter(s => s?.status === "aberta" && !s.ended_at && !s.archived && !s.hidden
    && ["model", "agent_runtime"].includes(s.execution_kind)
    && typeof s.id === "string" && s.id && !isProtectedChat(s.id)).slice(0, 3);
  if (!abertas.length) return "";
  return `<h2>Continuar de onde parou</h2>
    <div>${abertas.map(s => {
      const runtime = s.execution_kind === "agent_runtime";
      const rota = runtime ? "runtime" : "chat";
      const titulo = s.title || (runtime ? "Sessão do runtime" : "Conversa sem título");
      return `<a class="k-card" href="#/${rota}?session=${encodeURIComponent(s.id)}">
        ${runtime ? icons.tools : icons.chat}<span>${esc(titulo)}</span>
        <small>${runtime ? "Agent Runtime" : "Chat"}</small>${seta}</a>`;
    }).join("")}</div>`;
}

function indicador(rota, icone, titulo, valor, detalhe, cor, estado = "") {
  return `<a class="k-card k-home__stat" href="#/${rota}" data-cor="${cor}" data-estado="${estado}">
    <span class="k-stat__label">${icone}${titulo}${seta}</span>
    <span class="k-stat__value">${esc(valor)}</span>
    <span class="k-stat__hint">${esc(detalhe)}</span>
  </a>`;
}

function servico(d, erro) {
  const ok = d?.status === "ok";
  return indicador("registros", icons.providers, "Serviço", ok ? "no ar" : d?.status || "indisponível",
    d?.status ? `versão ${d.version || "—"}` : erro, ok ? "verde" : "alerta", ok ? "ok" : "alerta");
}

function skills(d, erro) {
  const lista = d?.skills;
  if (!Array.isArray(lista)) return indicador("skills", icons.skills, "Skills ativas", "—", erro, "violeta");
  const ativas = lista.filter(s => s.enabled).length;
  const suas = lista.filter(s => s.source === "user").length;
  return indicador("skills", icons.skills, "Skills ativas", `${ativas}/${lista.length}`,
    suas ? `${suas} ${suas === 1 ? "pessoal" : "pessoais"}` : "Nenhuma pessoal", "violeta");
}

function sessoes(d, erro) {
  return indicador("sessoes", icons.sessions, "Conversas", d?.total ?? "—",
    d?.total == null ? erro : "Ver histórico", "azul");
}

function modelos(d, erro) {
  const total = Array.isArray(d?.models) ? d.models.length : null;
  return indicador("modelos", icons.models, "Modelos", total ?? "—",
    total === null ? erro : d.default_model ? `padrão: ${d.default_model}` : "Escolha um modelo padrão", "ciano");
}

export async function dashboardView(raiz, _rota, { signal } = {}) {
  if (signal?.aborted) return;
  const fontes = [
    [api.agendamentos, agenda],
    [api.sessoes, sessoes],
    [api.skills, skills],
    [api.modelos, modelos],
    [api.health, servico],
  ];
  raiz.innerHTML = `
    <div class="k-home">
      <div class="k-home__cab">
        <div><p data-dia></p><h1>Visão geral</h1></div>
        <button class="k-btn" type="button" data-atualizar>${icons.refresh} Atualizar</button>
      </div>
      <p class="k-sr" role="status"></p>
      <div class="k-home__grade" data-stats>
        <section class="k-home__central">
          <div class="k-home__talaria" aria-hidden="true"></div>
          <div class="k-home__destaque">
            <p>Assistente Central</p>
            <h2>Como posso ajudar?</h2>
          </div>
          <div class="k-actions">
            <a class="k-btn k-btn--primary" href="#/voz">${icons.mic} Falar por voz</a>
            <a class="k-btn" href="#/chat?new=1">${icons.chat} Nova conversa</a>
          </div>
        </section>
        ${fontes.map(() => "<div data-indicador></div>").join("")}
      </div>
      <section class="k-home__retomar"></section>
    </div>`;

  const atualizar = raiz.querySelector("[data-atualizar]");
  const aviso = raiz.querySelector('[role="status"]');
  const dia = raiz.querySelector("[data-dia]");
  const blocos = raiz.querySelectorAll("[data-indicador]");
  const retomar = raiz.querySelector(".k-home__retomar");

  async function carregar() {
    if (atualizar.getAttribute("aria-disabled") === "true") return;
    atualizar.setAttribute("aria-disabled", "true");
    aviso.textContent = "Atualizando painel…";
    dia.textContent = new Date().toLocaleDateString("pt-BR", { dateStyle: "full" });
    retomar.replaceChildren();
    await Promise.all(fontes.map(async ([consultar, renderizar], i) => {
      const bloco = blocos[i];
      bloco.innerHTML = '<div class="k-skeleton" aria-hidden="true"></div>';
      let dados;
      let erro = "Dados indisponíveis";
      try {
        dados = await consultar();
      } catch (e) {
        if (!(e instanceof ApiError)) throw e;
        if (e.status === 403) erro = "Sem permissão";
        else if (e.status) erro = `Falha na consulta (HTTP ${e.status})`;
        else erro = "Sem resposta do servidor";
      }
      if (signal?.aborted) return;
      bloco.innerHTML = renderizar(dados, erro);
      if (consultar === api.sessoes && Array.isArray(dados?.sessions)) {
        retomar.innerHTML = continuar(dados.sessions);
      }
    }));
    if (!signal?.aborted) {
      atualizar.removeAttribute("aria-disabled");
      aviso.textContent = "Consulta concluída.";
    }
  }

  atualizar.addEventListener("click", carregar, { signal });
  await carregar();
}

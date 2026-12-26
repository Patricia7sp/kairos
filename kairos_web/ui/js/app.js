/* Shell do Kairos: navegação, rota e tema.
 *
 * Sem framework, sem build. São ~200 linhas de DOM que o navegador executa
 * direto — não porque frameworks sejam ruins, mas porque um passo de build a
 * mais é um passo que pode ficar dessincronizado do que está servido, e este
 * projeto já pagou esse preço com o dist herdado.
 */

import { icons } from "./icons.js";
import { aplicarTema, temaAtual, toast } from "./ui.js";
import { dashboardView } from "./views/dashboard.js";
import { assistantView } from "./views/assistant.js";
import { vozView } from "./views/voz.js";
import { clearChatState } from "./views/chat-state.js";
import { chatView } from "./views/chat.js";
import { skillsView } from "./views/skills.js";
import { sessoesView } from "./views/sessoes.js";
import { ferramentasView } from "./views/ferramentas.js";
import { experienciasView } from "./views/experiencias.js";
import { integracoesView } from "./views/integracoes.js";
import { modelosView } from "./views/modelos.js";
import { protectedModelsView } from "./views/modelos-protegidos.js";
import { provedoresView } from "./views/provedores.js";
import { cronView } from "./views/cron.js";
import { ajustesView } from "./views/ajustes.js";
import { sobreMimView } from "./views/sobre-mim.js";
import { loginView } from "./views/login.js";
import { runtimeView } from "./views/runtime.js";
import { logsView } from "./views/logs.js";
import { api } from "./api.js";
import { isProtectedChat } from "./chat-client.js";

const ROTAS = [
  { id: "visao-geral", titulo: "Início", icone: "dashboard", grupo: "Meu espaço", view: dashboardView },
  { id: "chat", titulo: "Chat", icone: "chat", grupo: "Meu espaço", view: chatView },
  { id: "voz", titulo: "Assistente Central", icone: "mic", grupo: "Meu espaço", view: vozView },
  { id: "sessoes", titulo: "Conversas", icone: "sessions", grupo: "Meu espaço", view: sessoesView },
  { id: "sobre-mim", titulo: "Sobre mim", icone: "user", grupo: "Meu espaço", view: sobreMimView },
  { id: "assistente", titulo: "Projetos e tarefas", icone: "projects", grupo: "Trabalho", view: assistantView },
  { id: "agendamentos", titulo: "Automações", icone: "clock", grupo: "Trabalho", view: cronView },
  { id: "runtime", titulo: "Agent Runtime", icone: "terminal", grupo: "Trabalho", view: runtimeView },
  { id: "experiencias", titulo: "Experiências", icone: "explore", grupo: "Trabalho", view: experienciasView },
  { id: "modelos", titulo: "Modelos", icone: "models", grupo: "Recursos", view: modelosView },
  { id: "provedores", titulo: "Provedores", icone: "providers", grupo: "Recursos", view: provedoresView },
  { id: "skills", titulo: "Skills", icone: "skills", grupo: "Recursos", view: skillsView },
  { id: "ferramentas", titulo: "Ferramentas", icone: "tools", grupo: "Recursos", view: ferramentasView },
  { id: "integracoes", titulo: "Integrações", icone: "plug", grupo: "Recursos", view: integracoesView },
  { id: "registros", titulo: "Registros", icone: "activity", grupo: "Sistema", view: logsView },
  { id: "ajustes", titulo: "Ajustes", icone: "config", grupo: "Sistema", view: ajustesView },
];

const PADRAO = "visao-geral";
const rotaPorId = (id) => ROTAS.find((r) => r.id === id);
let viewCleanup = null;
let viewAbort = null;
let protectedSession = "";
let protectedModels = false;
const protectedHash = () => `#/chat?session=${encodeURIComponent(protectedSession)}`;

function disposeView() {
  viewAbort?.abort();
  viewAbort = null;
  if (typeof viewCleanup === "function") viewCleanup();
  viewCleanup = null;
}

function montarNav() {
  if (protectedSession) {
    return `<a class="k-nav__item" href="${protectedHash()}" data-rota="chat">${icons.sessions}<span>Chat protegido</span></a>
      ${protectedModels ? `<a class="k-nav__item" href="#/modelos" data-rota="modelos">${icons.models}<span>Modelos</span></a>` : ""}`;
  }
  const grupos = [];
  for (const r of ROTAS) {
    let g = grupos.find((x) => x.nome === r.grupo);
    if (!g) grupos.push((g = { nome: r.grupo, itens: [] }));
    g.itens.push(r);
  }
  return grupos
    .map(
      (g) => `<div class="k-nav__group">${g.nome}</div>` +
        g.itens
          .map(
            (r) => `<a class="k-nav__item" href="#/${r.id}" data-rota="${r.id}">
                      ${icons[r.icone]}<span>${r.titulo}</span></a>`
          )
          .join("")
    )
    .join("");
}

function montarShell() {
  document.body.innerHTML = `
    <a class="k-skip" href="#conteudo">Ir para o conteúdo</a>
    <div class="k-app">
      <aside class="k-sidebar" id="menu-principal" data-sidebar>
        <div class="k-sidebar__brand">
          <img src="/ui/kairos-symbol-claro.svg" alt="">
          <strong>Kairos</strong>
        </div>
        <nav class="k-nav" aria-label="Principal">${montarNav()}</nav>
        <div class="k-sidebar__foot">
          <button class="k-btn k-btn--ghost" data-tema style="width:100%">
            <span data-tema-icone></span><span data-tema-texto></span>
          </button>
          <button class="k-btn k-btn--ghost" data-sair style="width:100%">
            ${icons.logout}<span>Sair</span>
          </button>
        </div>
      </aside>
      <div>
        <header class="k-header">
          <button class="k-btn k-btn--ghost k-menu-toggle" data-menu aria-label="Abrir menu"
                  aria-expanded="false" aria-controls="menu-principal">${icons.menu}</button>
          <strong data-titulo></strong>
          ${protectedSession ? "" : `<a class="k-btn k-btn--ghost" href="#/voz" aria-label="Abrir Assistente Central" title="Assistente Central">${icons.mic}</a>`}
          <span class="k-badge" data-saude>verificando…</span>
        </header>
        <main class="k-main" id="conteudo" tabindex="-1"></main>
      </div>
    </div>`;
}

function alternarTema() {
  const ordem = ["auto", "light", "dark"];
  const proximo = ordem[(ordem.indexOf(temaAtual()) + 1) % ordem.length];
  aplicarTema(proximo);
  pintarBotaoTema();
}

function pintarBotaoTema() {
  const t = temaAtual();
  document.querySelector("[data-tema-icone]").innerHTML = t === "dark" ? icons.moon : icons.sun;
  document.querySelector("[data-tema-texto]").textContent =
    { auto: "Tema do sistema", light: "Tema claro", dark: "Tema escuro" }[t];
}

function atualizarMenu(aberto, focoAoFechar) {
  const barra = document.querySelector("[data-sidebar]");
  const botao = document.querySelector("[data-menu]");
  barra.dataset.open = String(aberto);
  botao.setAttribute("aria-expanded", String(aberto));
  botao.setAttribute("aria-label", aberto ? "Fechar menu" : "Abrir menu");
  if (aberto) {
    const destino = barra.querySelector('[aria-current="page"]') || barra.querySelector("a") || botao;
    destino.focus();
  } else if (focoAoFechar) {
    focoAoFechar.focus({ preventScroll: true });
  }
}

function ajustarMenuAoRedimensionar() {
  const barra = document.querySelector("[data-sidebar]");
  if (window.innerWidth > 900) {
    if (barra.dataset.open === "true") atualizarMenu(false);
  } else if (barra.dataset.open !== "true" && barra.contains(document.activeElement)) {
    document.querySelector("[data-menu]").focus();
  }
}

async function navegar() {
  disposeView();
  const controller = new AbortController();
  viewAbort = controller;
  const protectedModelsRoute = protectedSession && protectedModels && location.hash === "#/modelos";
  if (protectedSession && !protectedModelsRoute && location.hash !== protectedHash()) {
    history.replaceState(history.state, "", protectedHash());
  }
  const id = (location.hash.replace(/^#\/?/, "") || PADRAO).split("?")[0];
  const rota = rotaPorId(id) || rotaPorId(PADRAO);

  for (const a of document.querySelectorAll("[data-rota]")) {
    // aria-current é o que anuncia a página atual a um leitor de tela; a cor
    // sozinha não diz nada a quem não a vê.
    if (a.dataset.rota === rota.id) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  document.querySelector("[data-titulo]").textContent = rota.titulo;
  document.title = `${rota.titulo} · Kairos`;
  const main = document.querySelector("#conteudo");
  main.innerHTML = "";
  atualizarMenu(false, main);
  try {
    const view = protectedModelsRoute ? protectedModelsView : rota.view;
    const cleanup = await view(main, rota, { signal: controller.signal, protectedModels });
    if (controller.signal.aborted) {
      if (typeof cleanup === "function") cleanup();
      return;
    }
    viewCleanup = typeof cleanup === "function" ? cleanup : null;
  } catch (e) {
    if (controller.signal.aborted) return;
    main.innerHTML = `<div class="k-error" role="alert"><h3>Esta tela falhou ao montar</h3><p></p></div>`;
    main.querySelector(".k-error p").textContent = String(e.message || e);
  }
}

async function pintarSaude() {
  const alvo = document.querySelector("[data-saude]");
  try {
    const { status, version } = await api.health();
    alvo.className = "k-badge k-badge--ok";
    alvo.textContent = `${status} · v${version}`;
  } catch {
    alvo.className = "k-badge k-badge--danger";
    alvo.textContent = "sem resposta";
  }
}

async function sair() {
  disposeView();
  removeEventListener("resize", ajustarMenuAoRedimensionar);
  removeEventListener("hashchange", navegar);
  const encerrada = await api.logout().then(() => true, () => false);
  // Mesmo se o servidor não responder, a sessão desta aba acabou: manter a
  // interface montada daria a impressão de continuar autenticado.
  montarLogin(await api.quemSou().then((s) => s.code_login === true, () => false));
  if (!encerrada) {
    toast("O servidor não confirmou a saída. Entre de novo e encerre este aparelho em Ajustes.", "erro");
  }
}

function montarApp() {
  aplicarTema(temaAtual());
  montarShell();
  pintarBotaoTema();
  document.querySelector("[data-tema]").addEventListener("click", alternarTema);
  document.querySelector("[data-sair]").addEventListener("click", sair);
  const barra = document.querySelector("[data-sidebar]");
  const menu = document.querySelector("[data-menu]");
  menu.addEventListener("click", () => {
    atualizarMenu(barra.dataset.open !== "true", menu);
  });
  document.querySelector(".k-app").addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || ev.defaultPrevented || barra.dataset.open !== "true") return;
    ev.preventDefault();
    atualizarMenu(false, menu);
  });
  barra.addEventListener("click", (ev) => {
    if (barra.dataset.open === "true" && ev.target.closest("[data-rota]")?.hash === location.hash) {
      atualizarMenu(false, document.querySelector("#conteudo"));
    }
  });
  addEventListener("resize", ajustarMenuAoRedimensionar);
  addEventListener("hashchange", navegar);
  navegar();
  pintarSaude();
}

function montarLogin(codigo = false) {
  clearChatState();
  aplicarTema(temaAtual());
  document.title = "Entrar · Kairos";
  loginView({ aoEntrar: iniciar, codigo });
}

export async function iniciar() {
  let autenticado = false;
  let codigo = false;
  try {
    const session = await api.quemSou();
    codigo = session.code_login === true;
    autenticado = session.authenticated === true;
    protectedSession = autenticado && isProtectedChat(session.protected_session)
      ? session.protected_session : "";
    protectedModels = Boolean(protectedSession && session.protected_models === true);
  } catch {
    autenticado = false; // sem resposta: a tela de login é o destino seguro
    protectedSession = "";
    protectedModels = false;
  }
  if (protectedSession) clearChatState();
  if (autenticado) montarApp();
  else montarLogin(codigo);
}

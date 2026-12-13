import { icons } from "../icons.js";
import { api } from "../api.js";
import { exportarMarkdown, exportarSessao } from "./session-export.js";
import { normalSession, otherDrafts, loadSelection } from "./chat-state.js";

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);

const shortDate = (session) => session.started_at
  ? new Date(session.started_at * 1000).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" })
  : "";
export const sessionTitle = (session) => session.title || shortDate(session) || "Sem título";

export const sessionsNavMarkup = (sessions) => `${sessions.filter(normalSession).map((session) =>
  `<div class="k-chat__session-row">
    <button class="k-chat__session" type="button" data-session-id="${esc(session.id)}"
      data-pinned="${session.pinned === true}" aria-label="Abrir conversa ${esc(sessionTitle(session))}${session.pinned ? ", fixada" : ""}">
      <strong>${session.pinned ? icons.pin : ""}${esc(sessionTitle(session))}</strong>
      <small>${esc([session.model, session.title && shortDate(session)].filter(Boolean).join(" · "))}</small></button>
    <details class="k-chat__session-menu" data-session-menu="${esc(session.id)}">
      <summary aria-label="Opções da conversa ${esc(sessionTitle(session))}">⋯</summary>
      <ul role="menu" aria-label="Ações da conversa">
        <li><button type="button" role="menuitem" data-menu-action="rename">Renomear</button></li>
        <li><button type="button" role="menuitem" data-menu-action="pin">${session.pinned ? "Desafixar" : "Fixar"}</button></li>
        <li><button type="button" role="menuitem" data-menu-action="share">Compartilhar</button></li>
        <li><button type="button" role="menuitem" data-menu-action="export" aria-haspopup="dialog">Exportar…</button></li>
        <li><button type="button" role="menuitem" data-menu-action="archive">Arquivar</button></li>
        <li><button type="button" role="menuitem" data-menu-action="delete" class="k-chat__menu--perigo">Excluir</button></li>
      </ul>
    </details>
  </div>`
).join("") || "<p>Nenhuma conversa ainda.</p>"}`;

export function openChatExport(chat, session) {
  const { id } = session;
  const controller = new AbortController();
  const dialog = document.createElement("dialog");
  dialog.className = "k-dialog k-chat-export";
  dialog.setAttribute("aria-labelledby", "chat-export-title");
  dialog.setAttribute("aria-describedby", "chat-export-session");
  dialog.innerHTML = `
    <header class="k-dialog__head"><h2 id="chat-export-title">Exportar conversa</h2></header>
    <div class="k-dialog__body k-field">
      <p id="chat-export-session">${esc(sessionTitle(session))}</p>
      <button type="button" class="k-btn" data-exportar-markdown>Exportar Markdown</button>
      <button type="button" class="k-btn" data-exportar-sessao>Exportar JSON</button>
      <div role="status"></div>
      <button type="button" class="k-btn k-btn--ghost" data-export-cancel>Cancelar</button>
    </div>`;
  const status = dialog.querySelector("[role=status]");
  const formats = dialog.querySelectorAll("[data-exportar-markdown], [data-exportar-sessao]");
  const active = () => dialog.open && dialog.isConnected && !controller.signal.aborted;

  async function download(exportar) {
    for (const button of formats) button.disabled = true;
    status.textContent = "Preparando arquivo…";
    try {
      const [detail, payload] = await Promise.all([
        api.sessao(id, controller.signal), api.mensagens(id, controller.signal),
      ]);
      if (!active()) return;
      if (detail?.id !== id || !normalSession(detail) || detail.execution_kind !== "model"
          || payload?.session_id !== id || payload.execution_kind !== "model" || !Array.isArray(payload.messages)) {
        throw new Error("O servidor não confirmou os dados da conversa.");
      }
      exportar(detail, payload.messages);
      dialog.close();
    } catch (error) {
      if (!active()) return;
      status.textContent = `Não foi possível exportar a conversa. ${error.message}`;
      for (const button of formats) button.disabled = false;
    }
  }

  dialog.querySelector("[data-exportar-markdown]").addEventListener("click", () => download(exportarMarkdown));
  dialog.querySelector("[data-exportar-sessao]").addEventListener("click", () => download(exportarSessao));
  dialog.querySelector("[data-export-cancel]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    controller.abort();
    dialog.remove();
  }, { once: true });
  chat.append(dialog);
  dialog.showModal();
  return dialog;
}

export function createChatHistory(chat, page, { currentId, onUpdate, disposed }) {
  const search = chat.querySelector("[data-session-search]");
  const nav = chat.querySelector("[data-session-list]");
  const drafts = chat.querySelector("[data-chat-drafts]");
  const more = chat.querySelector("[data-session-more]");
  const notice = chat.querySelector("[data-history-notice]");
  let timer;
  let request = 0;
  let sessions = page.sessions || [];
  more.hidden = !page.has_more;

  function markCurrent() {
    for (const button of nav.querySelectorAll("[data-session-id]")) {
      button.setAttribute("aria-current", String(button.dataset.sessionId === currentId()));
    }
    drafts.innerHTML = search.value ? "" : otherDrafts(currentId()).map((id) =>
      `<button type="button" class="k-chat__session" data-draft-id="${esc(id)}">
        <strong>Rascunho</strong><small>${esc(loadSelection(id).model)}</small></button>`).join("");
  }

  function render() {
    const focused = document.activeElement?.closest("[data-session-menu]");
    const focusId = nav.contains(focused) ? focused.dataset.sessionMenu : null;
    nav.innerHTML = sessionsNavMarkup(sessions);
    if (search.value.trim() && !nav.querySelector("[data-session-id]")) nav.textContent = "Nenhuma conversa encontrada.";
    markCurrent();
    onUpdate(sessions.filter(normalSession).find((item) => item.id === currentId()));
    if (focusId) {
      const menu = [...nav.querySelectorAll("[data-session-menu]")].find((item) => item.dataset.sessionMenu === focusId);
      (menu?.querySelector("summary") || search).focus();
    }
  }

  async function reload(append = false) {
    clearTimeout(timer);
    const current = ++request;
    const q = search.value.trim();
    more.disabled = true;
    notice.textContent = "Buscando conversas…";
    try {
      const fresh = await api.sessoes({ status: "abertas", q, limit: 50, offset: append ? sessions.length : 0 });
      if (disposed() || current !== request) return;
      if (!Array.isArray(fresh?.sessions)) throw new Error("Falha ao listar conversas.");
      sessions = append ? sessions.concat(fresh.sessions) : fresh.sessions;
      more.hidden = !fresh.has_more;
      notice.textContent = "";
      render();
    } catch (error) {
      if (disposed() || current !== request) return;
      notice.textContent = error.message || "Falha ao listar conversas.";
    } finally {
      if (current === request) more.disabled = false;
    }
  }

  async function togglePin(id) {
    const session = sessions.find((item) => item.id === id && normalSession(item));
    if (!session) return;
    const pinned = !session.pinned;
    notice.textContent = pinned ? "Fixando conversa…" : "Desafixando conversa…";
    try {
      const updated = await api.atualizarSessao(id, { pinned });
      if (updated?.id !== id || updated.pinned !== pinned) throw new Error("O servidor não confirmou a alteração.");
    } catch (error) {
      if (!disposed()) {
        const action = pinned ? "fixar" : "desafixar";
        notice.textContent = `Não foi possível ${action} a conversa. ${error.message}`;
      }
      return;
    }
    if (disposed()) return;
    // Só reaplica a confirmação se nenhuma consulta mais recente substituiu a lista.
    const confirmed = sessions.map((item) => item.id === id ? { ...item, pinned } : item);
    sessions = confirmed;
    await reload();
    if (!disposed() && sessions === confirmed) render();
  }

  search.addEventListener("input", () => {
    request += 1;
    clearTimeout(timer);
    more.disabled = true;
    timer = setTimeout(reload, 220);
  });
  more.addEventListener("click", () => void reload(true));
  nav.addEventListener("click", (event) => {
    for (const menu of nav.querySelectorAll("details[open]")) {
      if (!menu.contains(event.target) || event.target.closest("[data-menu-action]")) menu.open = false;
    }
  });
  return {
    markCurrent, reload, togglePin,
    find: (id) => sessions.find((item) => item.id === id),
    dispose: () => clearTimeout(timer),
  };
}

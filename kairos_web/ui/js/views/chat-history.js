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
      data-pinned="${session.pinned === true}">
      <span class="k-sr">Abrir conversa${session.pinned ? " fixada" : ""}${session.favorite ? " favorita" : ""} </span><strong>${session.pinned ? icons.pin : ""}${session.favorite ? icons.star : ""}${esc(sessionTitle(session))}</strong>
      <small>${esc([session.folder, session.model, session.title && shortDate(session)].filter(Boolean).join(" · "))}</small></button>
    <details class="k-chat__session-menu" data-session-menu="${esc(session.id)}">
      <summary aria-label="Opções da conversa ${esc(sessionTitle(session))}">⋯</summary>
      <ul role="menu" aria-label="Ações da conversa">
        <li><button type="button" role="menuitem" data-menu-action="rename">Renomear</button></li>
        <li><button type="button" role="menuitem" data-menu-action="pin">${session.pinned ? "Desafixar" : "Fixar"}</button></li>
        <li><button type="button" role="menuitem" data-menu-action="organize" aria-haspopup="dialog">Organizar…</button></li>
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

function openOrganization(chat, session, folders, onSaved) {
  const dialog = document.createElement("dialog");
  dialog.className = "k-dialog k-chat-organize";
  dialog.setAttribute("aria-labelledby", "organize-title");
  dialog.setAttribute("aria-describedby", "organize-session");
  dialog.innerHTML = `
    <header class="k-dialog__head"><h2 id="organize-title">Organizar conversa</h2></header>
    <form class="k-dialog__body k-field">
      <strong id="organize-session">${esc(sessionTitle(session))}</strong>
      <label class="k-field">Pasta
        <input class="k-input" type="text" name="folder" list="chat-folders" maxlength="60"
          placeholder="Sem pasta" aria-describedby="folder-help" autocomplete="off" autofocus>
      </label>
      <datalist id="chat-folders"></datalist>
      <small id="folder-help">Escolha uma pasta ou digite um novo nome. Apague o nome para retirar a conversa da pasta.</small>
      <label><input type="checkbox" name="favorite"> Favorita</label>
      <div role="status"></div>
      <footer class="k-dialog__foot">
        <button type="button" class="k-btn k-btn--ghost" data-organize-cancel>Cancelar</button>
        <button type="submit" class="k-btn k-btn--primary">Salvar</button>
      </footer>
    </form>`;
  const form = dialog.querySelector("form");
  const { folder, favorite } = form.elements;
  folder.value = session.folder || "";
  favorite.checked = Boolean(session.favorite);
  dialog.querySelector("datalist").append(...folders.map(name => new Option(name, name)));
  const status = dialog.querySelector("[role=status]");
  const cancel = dialog.querySelector("[data-organize-cancel]");
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (cancel.disabled) event.preventDefault(); });
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (cancel.disabled) return;
    const changes = {};
    if (folder.value.trim() !== (session.folder || "")) changes.folder = folder.value.trim();
    if (favorite.checked !== Boolean(session.favorite)) changes.favorite = favorite.checked;
    if (!Object.keys(changes).length) return dialog.close();
    for (const control of form.elements) control.disabled = true;
    status.textContent = "Salvando…";
    let updated;
    try {
      updated = await api.atualizarSessao(session.id, changes);
      if (!dialog.open) return;
      if (updated?.id !== session.id || !normalSession(updated)
          || typeof updated.folder !== "string" || typeof updated.favorite !== "boolean"
          || Object.entries(changes).some(([key, value]) => updated[key] !== value)) {
        throw new Error("O servidor não confirmou a alteração.");
      }
    } catch (error) {
      if (!dialog.open) return;
      status.textContent = `Não foi possível organizar a conversa. ${error.message}`;
      for (const control of form.elements) control.disabled = false;
      return;
    }
    dialog.close();
    await onSaved(session.id, { folder: updated.folder, favorite: updated.favorite });
  });
  chat.append(dialog);
  dialog.showModal();
  return dialog;
}

export function createChatHistory(chat, page, { currentId, onUpdate, disposed }) {
  const search = chat.querySelector("[data-session-search]");
  const folder = chat.querySelector("[data-session-folder]");
  const favorites = chat.querySelector("[data-session-favorites]");
  const nav = chat.querySelector("[data-session-list]");
  const drafts = chat.querySelector("[data-chat-drafts]");
  const more = chat.querySelector("[data-session-more]");
  const notice = chat.querySelector("[data-history-notice]");
  let timer;
  let request = 0;
  let sessions = page.sessions || [];
  let folders = page.folders || [];
  more.hidden = !page.has_more;
  const selectedFolder = () => folder.selectedIndex === 0 ? null : folder.value;
  const onlyFavorites = () => favorites.getAttribute("aria-pressed") === "true";
  const filtered = () => search.value.trim() || selectedFolder() !== null || onlyFavorites();

  let applied = { folder: null, favorite: false, q: "" };

  function renderFolders(selected) {
    const names = new Set(folders);
    // Retém a seleção mesmo depois de mover a última conversa da pasta.
    if (selected) names.add(selected);
    folder.replaceChildren(new Option("Todas as pastas", ""), new Option("Sem pasta", ""),
      ...Array.from(names, name => new Option(name, name)));
    if (selected === "") folder.selectedIndex = 1;
    else if (selected) folder.value = selected;
  }
  renderFolders(null);

  function markCurrent() {
    for (const button of nav.querySelectorAll("[data-session-id]")) {
      button.setAttribute("aria-current", String(button.dataset.sessionId === currentId()));
    }
    drafts.innerHTML = filtered() ? "" : otherDrafts(currentId()).map((id) =>
      `<button type="button" class="k-chat__session" data-draft-id="${esc(id)}">
        <strong>Rascunho</strong><small>${esc(loadSelection(id).model)}</small></button>`).join("");
  }

  function render() {
    const focused = document.activeElement?.closest("[data-session-menu]");
    const focusId = nav.contains(focused) ? focused.dataset.sessionMenu : null;
    nav.innerHTML = sessionsNavMarkup(sessions);
    if (filtered() && !nav.querySelector("[data-session-id]")) nav.textContent = "Nenhuma conversa encontrada.";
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
    const query = { folder: selectedFolder(), favorite: onlyFavorites(), q: search.value.trim() };
    more.disabled = true;
    notice.textContent = "Buscando conversas…";
    try {
      const fresh = await api.sessoes({
        status: "abertas", chat: true, ...query, limit: 50, offset: append ? sessions.length : 0,
      });
      if (disposed() || current !== request) return;
      if (!Array.isArray(fresh?.sessions)) throw new Error("Falha ao listar conversas.");
      sessions = append ? sessions.concat(fresh.sessions) : fresh.sessions;
      folders = fresh.folders || [];
      applied = query;
      renderFolders(applied.folder);
      more.hidden = !fresh.has_more;
      notice.textContent = "";
      render();
    } catch (error) {
      if (disposed() || current !== request) return;
      renderFolders(applied.folder);
      favorites.setAttribute("aria-pressed", String(applied.favorite));
      if (query.q !== applied.q) more.hidden = true;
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
    await applyConfirmation(id, { pinned });
  }

  async function applyConfirmation(id, changes) {
    if (disposed()) return;
    const confirmed = sessions.map(item => item.id === id ? { ...item, ...changes } : item)
      .filter(item => (applied.folder === null || (item.folder || "") === applied.folder)
        && (!applied.favorite || item.favorite));
    sessions = confirmed;
    await reload();
    if (!disposed() && sessions === confirmed) {
      if (changes.folder && !folders.includes(changes.folder)) folders = [...folders, changes.folder];
      renderFolders(selectedFolder());
      render();
    }
  }

  folder.addEventListener("change", () => void reload());
  favorites.addEventListener("click", () => {
    favorites.setAttribute("aria-pressed", String(!onlyFavorites()));
    void reload();
  });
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
    organize: session => openOrganization(chat, session, folders, applyConfirmation),
    find: (id) => sessions.find((item) => item.id === id),
    dispose: () => clearTimeout(timer),
  };
}

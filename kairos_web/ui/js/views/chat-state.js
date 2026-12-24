/* Só identificadores e favoritos sobrevivem ao fechamento do navegador.
 * O texto, a seleção do rascunho e a permissão de busca pertencem à aba. */
import { isProtectedChat } from "../chat-client.js";

const lastSession = "kairos.chat.last-session";
const currentDraft = "kairos.chat.current-draft";
const favoritesKey = "kairos.chat.favorites";
const skillsOffKey = "kairos.chat.skills-off";
const selectionKey = (id) => `kairos.chat.draft.${id}`;
const pendingKey = (id) => `kairos.chat.pending.${id}`;
const textKey = (id) => `kairos.chat.text.${id}`;
const searchKey = (id) => `kairos.chat.web-search.${id}`;

function read(key, persistent = false) {
  try { return (persistent ? localStorage : sessionStorage).getItem(key); }
  catch { return null; }
}

function write(key, value, persistent = false) {
  try {
    const storage = persistent ? localStorage : sessionStorage;
    if (value) storage.setItem(key, value);
    else storage.removeItem(key);
    return true;
  } catch { return false; }
}

const parse = (value) => {
  try { return JSON.parse(value); } catch { return null; }
};

export const loadFavorites = () => {
  const saved = parse(read(favoritesKey, true));
  return new Set(Array.isArray(saved) ? saved.filter((key) => typeof key === "string") : []);
};
export const saveFavorites = (keys) => write(favoritesKey, JSON.stringify([...keys]), true);

export const pendingDelivery = (id) => read(pendingKey(id)) === "true";
export const markPending = (id, pending) => write(pendingKey(id), pending && "true");
export const loadText = (id) => read(textKey(id)) || "";
export const storeText = (id, value) => write(textKey(id), value);
export const loadSearch = (id) => read(searchKey(id)) === "true";
export const storeSearch = (id, enabled) => write(searchKey(id), enabled && "true");
// Vale para todas as conversas deste navegador; ligadas até a pessoa desligar.
export const loadSkills = () => read(skillsOffKey, true) !== "true";
export const storeSkills = (enabled) => write(skillsOffKey, !enabled && "true", true);
export const loadSelection = (id) => id ? parse(read(selectionKey(id))) : null;

export function rememberDraft(id, selection) {
  return write(selectionKey(id), JSON.stringify(selection)) && write(currentDraft, id);
}

export function rememberSession(id) {
  if (!id || isProtectedChat(id)) return;
  write(currentDraft, null);
  write(selectionKey(id), null);
  write(lastSession, id, true);
}

export function forgetSession(id) {
  if (read(lastSession, true) === id) write(lastSession, null, true);
  if (read(currentDraft) === id) write(currentDraft, null);
  for (const key of [selectionKey, textKey, searchKey, pendingKey]) write(key(id), null);
}

export function clearChatState() {
  write(lastSession, null, true);
  write(favoritesKey, null, true);
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith("kairos.chat.")) sessionStorage.removeItem(key);
    }
  } catch { /* O navegador bloqueou o armazenamento da aba. */ }
}

export const normalSession = (item) => Boolean(item?.id) && !isProtectedChat(item.id)
  && (!item.execution_kind || item.execution_kind === "model") && !item.hidden
  && !item.archived && !item.ended_at;

export function restoreRoute(route, page) {
  const sessions = (page.sessions || []).filter(normalSession);
  const listed = (id) => sessions.some((item) => item.id === id);
  // Uma atualização pode ocorrer entre a admissão no servidor e a chegada de turn_start.
  if (route.wantsNew && route.sessionId && listed(route.sessionId)) return { sessionId: route.sessionId };
  if (route.sessionId || route.wantsNew) return route;
  const draft = read(currentDraft);
  if (draft && !isProtectedChat(draft)) {
    if (listed(draft)) return { sessionId: draft };
    const saved = loadSelection(draft);
    if (typeof saved?.provider === "string" && typeof saved.model === "string") {
      return { sessionId: draft, wantsNew: true, provider: saved.provider, model: saved.model };
    }
  }
  const last = read(lastSession, true);
  if (last && !isProtectedChat(last) && (listed(last) || page.has_more)) {
    return { sessionId: last, automatic: true };
  }
  if (last) write(lastSession, null, true);
  return sessions.length ? { sessionId: sessions[0].id } : { wantsNew: true };
}

export function otherDrafts(activeId) {
  const prefix = "kairos.chat.draft.";
  try {
    return Object.keys(sessionStorage)
      .filter((key) => key.startsWith(prefix))
      .map((key) => key.slice(prefix.length))
      .filter((id) => id !== activeId && !isProtectedChat(id) && loadText(id) && loadSelection(id)?.model);
  } catch { return []; }
}

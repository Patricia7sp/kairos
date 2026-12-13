import { api } from "../api.js";
import { icons } from "../icons.js";
import { loadFavorites, saveFavorites } from "./chat-state.js";

const keyOf = (model) => `${model.provider}/${model.id}`;
const matches = (model, selection) => model.provider === selection.provider && model.id === selection.model;

const hasPrice = (model) => Object.values(model?.pricing || {}).some((price) => Number(price) > 0);

export function modelPrice(model, provider) {
  if (model?.provider === "ollama") return "Local · Ollama";
  if (hasPrice(model)) return "Pago · por uso";
  if (!model?.is_free) return "Preço não informado";
  return provider?.requires_credential ? "Gratuito · requer chave" : "Gratuito";
}

export function createModelPicker(chat, { catalog, providers, selected, choose, refresh, disposed }) {
  const dialog = document.createElement("dialog");
  dialog.className = "k-chat-picker";
  dialog.setAttribute("aria-labelledby", "chat-model-title");
  dialog.innerHTML = `
    <header><h2 id="chat-model-title">Escolher modelo</h2>
      <button class="k-btn k-btn--ghost" data-picker-close aria-label="Fechar">${icons.close}</button></header>
    <p>A escolha vale para esta conversa.</p>
    <fieldset>
      <input class="k-input" type="search" aria-label="Buscar modelo" placeholder="Buscar por nome ou ID" data-model-search autofocus>
      <button class="k-btn" data-model-discover-free aria-labelledby="chat-free-title" aria-describedby="chat-free-hint">
        ${icons.explore}
        <span><strong id="chat-free-title">Buscar gratuitos do OpenRouter</strong>
          <small id="chat-free-hint" data-model-free-hint>A busca é pública. Esses modelos exigem uma chave do OpenRouter.</small></span>
      </button>
      <select class="k-select" aria-label="Provedor" data-model-provider>
        <option value="">Todos os provedores</option>
      </select>
      <select class="k-select" aria-label="Tipo de modelo" data-model-type>
        <option value="">Todos os tipos</option>
        <option value="free">Gratuitos</option><option value="paid">Pagos</option>
        <option value="local">Locais · Ollama</option><option value="tools">Ferramentas</option>
        <option value="vision">Visão</option><option value="reasoning">Raciocínio</option>
      </select>
      <div class="k-chat-picker__actions">
        <label><input type="checkbox" data-model-favorites> Só favoritos</label>
        <button class="k-btn k-btn--ghost" data-model-refresh>${icons.refresh}<span></span></button>
      </div>
      <div class="k-chat-picker__summary">
        <strong data-model-count aria-live="polite" aria-atomic="true"></strong>
        <div role="status"></div>
      </div>
      <div class="k-chat-picker__list" data-model-list></div>
    </fieldset>`;
  chat.append(dialog);

  const query = dialog.querySelector("[data-model-search]");
  const type = dialog.querySelector("[data-model-type]");
  const provider = dialog.querySelector("[data-model-provider]");
  const favoriteOnly = dialog.querySelector("[data-model-favorites]");
  const list = dialog.querySelector("[data-model-list]");
  const count = dialog.querySelector("[data-model-count]");
  const discover = dialog.querySelector("[data-model-discover-free]");
  const status = dialog.querySelector("[role=status]");
  const fields = dialog.querySelector("fieldset");
  const sync = dialog.querySelector("[data-model-refresh]");
  const byId = new Map(providers.map((item) => [item.id || item.provider, item]));
  const names = new Map(providers.map((item) => [item.id || item.provider, item.name || item.id || item.provider]));
  for (const model of catalog.models || []) {
    if (!names.has(model.provider)) names.set(model.provider, model.provider);
  }
  for (const [id, name] of names) {
    const label = byId.get(id)?.requires_credential ? `${name} · requer chave` : name;
    provider.add(new Option(label, id));
  }
  discover.hidden = !names.has("openrouter");
  const favorites = loadFavorites();
  const refreshTarget = () => provider.value || (names.has("openrouter") ? "openrouter" : selected().provider);

  function render() {
    const term = query.value.trim().toLocaleLowerCase("pt-BR");
    const current = selected();
    const target = refreshTarget();
    sync.querySelector("span").textContent = `Sincronizar ${names.get(target) || target || "catálogo"}`;
    sync.disabled = !target;
    const rows = (catalog.models || []).filter((model) => {
      if (model.capabilities?.chat !== true || ["deprecated", "preview"].includes(model.stability)) return false;
      if (provider.value && provider.value !== model.provider) return false;
      if (favoriteOnly.checked && !favorites.has(keyOf(model))) return false;
      if (type.value === "free" && (!model.is_free || hasPrice(model))) return false;
      if (type.value === "paid" && !hasPrice(model)) return false;
      if (type.value === "local" && model.provider !== "ollama") return false;
      if (["tools", "vision", "reasoning"].includes(type.value) && !model.capabilities?.[type.value]) return false;
      return `${model.name} ${keyOf(model)}`.toLocaleLowerCase("pt-BR").includes(term);
    });
    const priority = (model) => matches(model, current) ? 2 : Number(favorites.has(keyOf(model)));
    rows.sort((a, b) => priority(b) - priority(a));
    list.replaceChildren();
    count.textContent = rows.length === 1 ? "1 modelo" : `${rows.length.toLocaleString("pt-BR")} modelos`;
    if (!rows.length) {
      const freeOnly = provider.value === "openrouter" && type.value === "free" && !term && !favoriteOnly.checked;
      list.textContent = freeOnly ? "Nenhum modelo gratuito do OpenRouter neste catálogo."
        : "Nenhum modelo corresponde aos filtros.";
    }
    for (const model of rows) {
      const key = keyOf(model);
      const active = matches(model, current);
      const favorite = favorites.has(key);
      const row = document.createElement("div");
      row.innerHTML = `<button class="k-chat-picker__select"><strong></strong><small></small></button>
        <button class="k-btn k-btn--ghost" data-favorite aria-pressed="${favorite}">${favorite ? "★" : "☆"}</button>`;
      const button = row.querySelector("button");
      button.dataset.pickModel = key;
      button.setAttribute("aria-current", String(active));
      button.querySelector("strong").textContent = model.name || model.id;
      button.querySelector("small").textContent = [key, modelPrice(model, byId.get(model.provider)),
        model.capabilities?.context_length && `${model.capabilities.context_length.toLocaleString("pt-BR")} tokens`,
        model.capabilities?.vision && "Visão", model.capabilities?.reasoning && "Raciocínio",
        model.capabilities?.tools && "Ferramentas", active && "Em uso"].filter(Boolean).join(" · ");
      button.addEventListener("click", async () => {
        if (active) { dialog.close(); return; }
        fields.disabled = true;
        status.textContent = "Aplicando seleção…";
        try {
          await choose(model);
          if (!disposed()) dialog.close();
        } catch (error) {
          status.textContent = error.message || "Falha ao trocar de modelo.";
        } finally {
          fields.disabled = false;
        }
      });
      const star = row.querySelector("[data-favorite]");
      star.setAttribute("aria-label", `Favorito · ${key}`);
      star.addEventListener("click", () => {
        if (favorite) favorites.delete(key);
        else favorites.add(key);
        status.textContent = saveFavorites(favorites) ? "" : "Preferência disponível só nesta tela.";
        render();
        const next = [...list.querySelectorAll("[data-pick-model]")].find((item) => item.dataset.pickModel === key);
        (next?.nextElementSibling || favoriteOnly).focus();
      });
      list.append(row);
    }
  }

  async function synchronize({ currentTarget: trigger }) {
    if (trigger === discover) {
      provider.value = "openrouter";
      type.value = "free";
      query.value = "";
      favoriteOnly.checked = false;
      list.scrollTop = 0;
      render();
    }
    fields.disabled = true;
    status.textContent = "Consultando catálogo…";
    try {
      const result = await api.atualizarCatalogo(refreshTarget());
      if (disposed()) return;
      if (!result?.source) throw new Error("Origem do catálogo ausente.");
      const payload = await api.modelos();
      if (disposed()) return;
      if (!Array.isArray(payload?.models)) throw new Error("Catálogo inválido.");
      refresh(payload);
      render();
      status.textContent = result.source === "dynamic" ? "Catálogo atualizado."
        : "Catálogo local. O provedor não retornou uma atualização ao vivo.";
    } catch {
      status.textContent = "Falha ao sincronizar. Catálogo anterior mantido.";
    } finally {
      fields.disabled = false;
      if (dialog.open && !dialog.contains(document.activeElement)) trigger.focus();
    }
  }
  sync.addEventListener("click", synchronize);
  discover.addEventListener("click", synchronize);
  fields.addEventListener("input", render);
  dialog.querySelector("[data-picker-close]").addEventListener("click", () => dialog.close());
  return () => {
    if (!fields.disabled) status.textContent = "";
    render();
    dialog.showModal();
    query.focus();
    query.select();
  };
}

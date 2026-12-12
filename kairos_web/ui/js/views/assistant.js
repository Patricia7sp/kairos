import { api } from "../api.js";

const labels = {
  queued: "Na fila", starting: "Em preparação", running: "Em execução",
  waiting_approval: "Aguardando aprovação", cancelling: "Cancelamento em andamento",
  recovering: "Recuperando estado", completed: "Concluído", failed: "Falhou",
  cancelled: "Cancelado", interrupted: "Interrompido",
};

function node(tag, text, classes) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (classes) element.className = classes;
  return element;
}

function localDate(value) {
  return value ? new Date(value).toLocaleString() : "Horário indisponível";
}

function section(title, source, emptyText) {
  const card = node("section", null, "k-card");
  card.append(node("h2", title));
  if (!source || source.status === "unavailable") {
    card.append(node("p", source?.reason === "source_not_integrated"
      ? "Fonte ainda não integrada" : "Fonte indisponível"));
  } else if (source.status === "empty") {
    card.append(node("p", emptyText));
  } else if (source.status === "partial") {
    card.append(node("p", "Informações incompletas"));
  }
  if (source?.updated_at) card.append(node("p", `Dados atualizados em ${localDate(source.updated_at)}`));
  return card;
}

function runtimeCard(source) {
  const card = section("Tarefas do runtime", source, "Nenhum turno no período para as sessões vinculadas.");
  if (source?.coverage === "bound_runtime_sessions_only") {
    card.append(node("p", "O painel acompanha as sessões vinculadas ao projeto."));
  }
  if (source?.counts && Object.keys(source.counts).length) {
    const summary = node("ul");
    for (const [key, count] of Object.entries(source.counts)) {
      summary.append(node("li", `${labels[key] || "Estado desconhecido"} · ${count}`));
    }
    card.append(summary);
  }
  if (source?.items?.length) {
    const list = node("ul");
    for (const item of source.items) {
      const row = node("li");
      const href = typeof item.href === "string" && /^\/api\/assistant\/projects\/[^/]+\/sessions\/[^/]+$/.test(item.href);
      const title = node(href ? "a" : "span", item.session_id);
      if (href) {
        title.href = item.href;
        title.dataset.focusKey = item.href;
      }
      row.append(title, node("p", [
        item.activity_unconfirmed ? "Inatividade ainda não confirmada" : (labels[item.state] || "Estado desconhecido"),
        item.runtime === "codex" ? "Codex" : "Runtime",
        item.profile === "read_only" ? "Somente leitura" : item.profile,
        "Custo desconhecido",
      ].filter(Boolean).join(" · ")));
      if (item.task?.parent_id) row.append(node("p", `Filha da tarefa ${item.task.parent_id.slice(0, 8)}`));
      if (item.task?.dispatch_unavailable) row.append(node("p", "Execução delegada indisponível"));
      if (item.updated_at) row.append(node("p", localDate(item.updated_at)));
      list.append(row);
    }
    card.append(list);
  }
  return card;
}

export async function assistantView(root, _route, { signal } = {}) {
  const header = node("header", null, "k-page-head");
  const project = node("select", null, "k-select");
  const projectLabel = node("label", "Projeto ");
  projectLabel.append(project);
  const date = node("input", null, "k-select");
  date.type = "date";
  const dateLabel = node("label", "Dia ");
  dateLabel.append(date);
  const prepare = node("a", "Abrir sessão vinculada");
  prepare.hidden = true;
  const status = node("p");
  status.setAttribute("role", "status");
  const body = node("div", null, "k-grid");
  const pager = node("nav");
  pager.setAttribute("aria-label", "Páginas de tarefas");
  const previous = node("button", "Anterior", "k-btn");
  const next = node("button", "Próxima", "k-btn");
  previous.type = next.type = "button";
  previous.disabled = next.disabled = true;
  pager.append(previous, next);
  header.append(node("h1", "Assistente"), projectLabel, dateLabel, prepare);
  root.replaceChildren(header, status, body, pager);

  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  let stopped = false;
  let creationAvailable = false;
  let active = null;
  let pages = [null];
  let nextCursor = null;
  let timer;

  let loaded = false;
  let loading = null;
  let notice = "";

  const keepFocus = (render) => {
    const key = body.contains(document.activeElement) ? document.activeElement?.dataset?.focusKey : null;
    render();
    if (!key) return;
    const match = [...body.querySelectorAll("[data-focus-key]")].find((element) => element.dataset.focusKey === key);
    match?.focus();
  };

  const forget = (id) => {
    const option = [...project.options].find((entry) => entry.value === id);
    const name = option?.textContent || "o projeto";
    option?.remove();
    notice = `Acesso a ${name} revogado ou expirado. O projeto saiu da lista. `;
    status.textContent = notice;
    if (!project.value) {
      loaded = false;
      notice = "";
      body.replaceChildren();
      project.disabled = date.disabled = true;
      prepare.hidden = true;
      status.textContent += " Nenhum projeto disponível para este painel.";
      return false;
    }
    return true;
  };

  const refresh = async (keepStatus = false) => {
    if (stopped || !project.value) return;
    active?.abort();
    const controller = new AbortController();
    active = controller;
    if (!keepStatus) status.textContent = "Carregando resumo…";
    previous.disabled = next.disabled = true;
    const selected = project.value;
    try {
      const response = await api.assistantOverview(selected, {
        day: date.value, timeZone, cursor: pages.at(-1), signal: controller.signal,
      });
      if (stopped || active !== controller) return;
      const { runtime, audit, cron } = response.sources;
      const revoked = notice;
      notice = "";
      status.textContent = `${revoked}Resumo de ${localDate(response.period.from)} a ${localDate(response.period.until)}. Atualizado em ${localDate(response.generated_at)}.`;
      keepFocus(() => body.replaceChildren(runtimeCard(runtime), section("Segurança", audit, "Nenhuma auditoria no período."),
        section("Agendamentos", cron, "Nenhum agendamento no período.")));
      nextCursor = runtime?.next_cursor || null;
      previous.disabled = pages.length < 2;
      next.disabled = !nextCursor;
    } catch (error) {
      if (stopped || active !== controller) return;
      if (error?.status === 404) {
        if (forget(selected)) await changeScope(true);
        return;
      }
      body.replaceChildren();
      status.textContent = "Resumo indisponível. Atualize após restabelecer a conexão.";
    }
  };

  const changeScope = (keepStatus = false) => {
    pages = [null];
    nextCursor = null;
    body.replaceChildren();
    prepare.hidden = !project.value || !creationAvailable;
    prepare.href = `#/runtime?project=${encodeURIComponent(project.value)}`;
    return refresh(keepStatus === true);
  };

  const loadProjects = async () => {
    try {
      const result = await api.assistantProjects({ signal });
      if (stopped) return;
      creationAvailable = result.linked_session_creation_available === true;
      project.replaceChildren();
      for (const entry of result.projects) {
        const visibleName = result.projects.some((other) => other !== entry && other.name === entry.name)
          ? `${entry.name} · ${entry.id.slice(0, 8)}` : entry.name;
        const option = node("option", visibleName);
        option.value = entry.id;
        project.append(option);
      }
      loaded = Boolean(project.value);
      if (!project.value) {
        status.textContent = "Nenhum projeto disponível para este painel.";
        project.disabled = date.disabled = true;
        return;
      }
      project.disabled = date.disabled = false;
      await changeScope();
    } catch {
      if (stopped) return;
      status.textContent = "Projetos indisponíveis. Nova tentativa ao restabelecer a conexão.";
      project.disabled = date.disabled = true;
    }
  };

  const update = () => {
    if (stopped) return;
    if (!loaded) {
      loading ??= loadProjects().finally(() => { loading = null; });
      return;
    }
    void refresh(true);
  };
  const visible = () => { if (!document.hidden) update(); };
  const dispose = () => {
    stopped = true;
    active?.abort();
    clearInterval(timer);
    window.removeEventListener("online", update);
    document.removeEventListener("visibilitychange", visible);
    signal?.removeEventListener("abort", dispose);
  };
  signal?.addEventListener("abort", dispose, { once: true });
  if (signal?.aborted) {
    dispose();
    return dispose;
  }

  project.addEventListener("change", changeScope);
  date.addEventListener("change", changeScope);
  previous.addEventListener("click", () => { if (pages.length > 1) { pages.pop(); update(); } });
  next.addEventListener("click", () => { if (nextCursor) { pages.push(nextCursor); update(); } });
  // Registrados antes da primeira carga: uma falha inicial precisa se recuperar.
  window.addEventListener("online", update);
  document.addEventListener("visibilitychange", visible);
  timer = setInterval(visible, 30000);
  await loadProjects();
  return dispose;
}

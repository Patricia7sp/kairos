// @vitest-environment jsdom
import { expect, it } from "vitest";
import { el, http, json } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { dashboardView } from "../../../kairos_web/ui/js/views/dashboard.js";
// @ts-expect-error Módulo JS da SPA.
import { emBreveView } from "../../../kairos_web/ui/js/views/em-breve.js";

function card(label: string) {
  const title = [...document.querySelectorAll(".k-stat__label")].find(n => n.textContent === label);
  return title?.parentElement?.textContent;
}

it("troca os indicadores de carga pelos totais, origens e padrão reais", async () => {
  const data = new Map<string, unknown>([
    ["/api/health", { status: "ok", version: "v1" }],
    ["/api/skills", { skills: [{ enabled: true, source: "builtin" }, { enabled: false, source: "user" }] }],
    ["/api/sessions", { total: 12 }],
    ["/api/models", { models: [{}, {}], default_model: "<img>modelo" }],
  ]);
  http.mockImplementation(async url => json(data.get(String(url))));
  const ready = dashboardView(el("main"));
  expect(document.querySelector("[data-stats] .k-skeleton")).not.toBeNull();
  await ready;
  expect(document.querySelector(".k-skeleton")).toBeNull();
  expect(card("Serviço")).toMatch(/no ar\s*versão v1/);
  expect(card("Skills ativas")).toMatch(/1\/2\s*1 pessoal\s*$/);
  expect(card("Conversas")).toContain("12");
  expect(card("Modelos")).toMatch(/2\s*padrão: <img>modelo/);
  expect(document.querySelector("img")).toBeNull();
});

it("isola falhas de serviço e de permissão sem perder totais iguais a zero", async () => {
  http.mockImplementation(async url => {
    if (url === "/api/health") return json({}, 503);
    if (url === "/api/skills") return json({}, 403);
    if (url === "/api/sessions") return json({ total: 0 });
    return json({ models: [] });
  });
  await dashboardView(el("main"));
  expect(card("Serviço")).toContain("indisponível");
  expect(card("Skills ativas")).toContain("—");
  expect(card("Conversas")).toContain("0");
  expect(card("Modelos")).toMatch(/0\s*Escolha um modelo padrão/);
});

it("identifica a rota pendente e oferece navegação para Skills", () => {
  const titulo = 'Relatórios <img src="x"> & histórico';
  emBreveView(el("main"), { titulo });
  expect(el("h1").textContent).toBe(titulo);
  expect(document.querySelector("h1 img")).toBeNull();
  expect(el("main").textContent).toContain("Ainda não migrada");
  expect(el('a[href="#/skills"]').textContent).toContain("Ir para Skills");
});

it("mantém o chat e a voz acessíveis enquanto os indicadores chegam de forma independente", async () => {
  let deliver!: (response: Response) => void;
  http.mockImplementation(async url => {
    if (url === "/api/skills") return new Promise(resolve => { deliver = resolve; });
    if (url === "/api/health") return json({ status: "ok", version: "v1" });
    if (url === "/api/cron/jobs") return json({ jobs: [] });
    return json({}, 503);
  });
  const ready = dashboardView(el("main"));
  expect(el('a[href="#/voz"]').textContent).toMatch(/voz/i);
  expect(el('a[href="#/chat?new=1"]').textContent).toContain("Nova conversa");
  await expect.poll(() => card("Serviço")).toContain("no ar");
  expect(el('a[href="#/agendamentos"]').textContent).toContain("Criar agendamento");
  expect(document.querySelector(".k-skeleton")).not.toBeNull();
  deliver(json({ skills: [] }));
  await ready;
  expect(card("Skills ativas")).toContain("0/0");
  expect(document.querySelector(".k-skeleton")).toBeNull();
});

it("mostra só o primeiro horário elegível, sem revelar instruções da agenda", async () => {
  const job = { enabled: true, schedule: { kind: "once" }, next_run_at: "2030-08-14T12:00:00Z" };
  http.mockImplementation(async url => url === "/api/cron/jobs" ? json({
    jobs: [
      { ...job, name: "Desligado", enabled: false },
      { ...job, name: "Pausado", paused: true },
      { ...job, name: "Concluído", repeat: { completed: 1 } },
      { ...job, name: "Esgotado", schedule: { kind: "interval" }, repeat: { completed: 2, times: 2 } },
      { ...job, name: "Último", next_run_at: "2030-08-18T12:00:00Z" },
      { ...job, name: "<img> reunião", next_run_at: "2030-08-15T12:00:00Z", prompt: "privado" },
    ],
  }) : json({}, 503));
  await dashboardView(el("main"));
  const agenda = el('a[href="#/agendamentos"]');
  expect(agenda.textContent).toContain("<img> reunião");
  expect(agenda.textContent).not.toMatch(/privado|Pausado|Desligado|Concluído|Esgotado|Último/);
  expect(agenda.querySelector("img")).toBeNull();
  expect(agenda.querySelector("time")?.dateTime).toBe("2030-08-15T12:00:00.000Z");
});

it("retoma apenas sessões disponíveis pela rota do tipo correto", async () => {
  const base = { status: "aberta", execution_kind: "model" };
  http.mockImplementation(async url => url === "/api/sessions" ? json({
    total: 7,
    sessions: [
      { ...base, id: "fim", title: "Encerrada", status: "encerrada" },
      { ...base, id: "old", title: "Arquivada", archived: true },
      { ...base, id: "hidden", title: "Oculta", hidden: true },
      { ...base, id: "protected_123", title: "Protegida" },
      { ...base, id: "future", execution_kind: "unknown", title: "Incompatível" },
      { ...base, id: "a&b", title: "<img> Conversa" },
      { ...base, id: "exec", execution_kind: "agent_runtime", title: "Projeto" },
    ],
  }) : json({}, 403));
  await dashboardView(el("main"));
  expect(el('a[href="#/chat?session=a%26b"]').textContent).toContain("<img> Conversa");
  expect(el('a[href="#/runtime?session=exec"]').textContent).toContain("Projeto");
  expect(el("main").textContent).not.toMatch(/Encerrada|Arquivada|Oculta|Protegida|Incompatível/);
  expect(document.querySelector("img")).toBeNull();
});

it("permite repetir a consulta e distingue indisponibilidade de agenda vazia", async () => {
  let failed = true;
  http.mockImplementation(async url => {
    if (url === "/api/cron/jobs" && !failed) return json({ jobs: [] });
    if (url === "/api/models") return json({ models: null });
    return json({}, 403);
  });
  await dashboardView(el("main"));
  expect(el('a[href="#/agendamentos"]').textContent).toContain("Sem permissão");
  expect(card("Modelos")).toContain("—");
  expect(card("Modelos")).not.toContain("0");
  failed = false;
  el("button").click();
  await expect.poll(() => el('a[href="#/agendamentos"]').textContent).toContain("Criar agendamento");
});

it("interrompe a atualização da tela ao sair e ignora cliques concorrentes", async () => {
  let respond!: (response: Response) => void;
  const consulta = new Promise<Response>(resolve => { respond = resolve; });
  http.mockImplementation(async url => url === "/api/sessions" ? consulta : json({}, 503));
  const controller = new AbortController();
  const main = el("main");
  const ready = dashboardView(main, {}, { signal: controller.signal });
  const atualizar = el("button");
  atualizar.click();
  expect(http.mock.calls.filter(([url]) => url === "/api/sessions")).toHaveLength(1);
  controller.abort();
  main.textContent = "Outra tela";
  respond(json({ total: 1, sessions: [{ status: "aberta", id: "sessao", execution_kind: "model" }] }));
  await ready;
  atualizar.click();
  expect(http.mock.calls.filter(([url]) => url === "/api/sessions")).toHaveLength(1);
  expect(main.textContent).toBe("Outra tela");
});

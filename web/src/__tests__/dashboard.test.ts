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
  expect(card("Skills ativas")).toMatch(/1\/2\s*1 suas/);
  expect(card("Sessões")).toContain("12");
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
  expect(card("Sessões")).toContain("0");
  expect(card("Modelos")).toMatch(/0\s*padrão: —/);
});

it("identifica a rota pendente e oferece navegação para Skills", () => {
  const titulo = 'Relatórios <img src="x"> & histórico';
  emBreveView(el("main"), { titulo });
  expect(el("h1").textContent).toBe(titulo);
  expect(document.querySelector("h1 img")).toBeNull();
  expect(el("main").textContent).toContain("Ainda não migrada");
  expect(el('a[href="#/skills"]').textContent).toContain("Ir para Skills");
});

// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { el, expectRequest, http, json, pendingRequest } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { protectedModelsView } from "../../../kairos_web/ui/js/views/modelos-protegidos.js";

const path = "/api/protected/models";
const models = [
  { provider: "local", model: "alpha", name: "<b>Local</b>", free: true },
  { provider: "remoto", model: "alpha", name: "Nuvem", free: false },
];
const catalog = {
  models, provider_ready: true, catalog_state: "cache",
  selected: { provider: "remoto", model: "alpha", available: true },
};
const current = () => el("[data-protected-model-selected]").textContent;
const status = () => el('[role="status"]').textContent;

it.each([200, 503])("ignora resposta %i do catálogo após sair da rota", async code => {
  const controller = new AbortController();
  const finish = pendingRequest();
  const ready = protectedModelsView(el("main"), {}, { signal: controller.signal });
  expect(http.mock.calls[0]?.[1]?.signal).toBe(controller.signal);
  const loading = current();
  controller.abort();
  await finish(json(catalog, code));
  await ready;
  expect(current()).toBe(loading);
  expect(el("form").hidden).toBe(true);
  expect(el("[data-protected-catalog-state]").hidden).toBe(true);
});

it.each([
  ["troca", 200], ["troca", 503], ["reconsulta", 200], ["reconsulta", 503],
] as const)("ignora a %s tardia com HTTP %i e não reativa controles após sair", async (stage, code) => {
  const controller = new AbortController();
  http.mockResolvedValueOnce(json(catalog));
  await protectedModelsView(el("main"), {}, { signal: controller.signal });
  const retry = stage === "reconsulta";
  if (retry) http.mockResolvedValueOnce(json({}, 422));
  const finish = pendingRequest();
  const select = el<HTMLSelectElement>("select");
  select.selectedIndex = 0;
  const button = el<HTMLButtonElement>("button");
  button.click();
  if (retry) await vi.waitFor(() => expectRequest(2, "GET", `${path}?refresh=false`));
  expect(http.mock.calls.at(-1)?.[1]?.signal).toBe(controller.signal);
  const previous = current();
  const message = status();
  expect(message).toContain(retry ? "indisponível" : "Salvando");
  controller.abort();
  const selected = { provider: "local", model: "alpha", available: true };
  await finish(json(retry ? { ...catalog, selected } : selected, code));
  expect(current()).toBe(previous);
  expect(status()).toBe(message);
  expect(http).toHaveBeenCalledTimes(retry ? 3 : 2);
  expect(select.disabled && button.disabled).toBe(true);
});

it("distingue provedores do mesmo modelo e salva uma vez usando só a sessão por cookie", async () => {
  vi.stubGlobal("__KAIROS_SESSION_TOKEN__", "legado");
  const choice = { provider: "local", model: "alpha" };
  http.mockResolvedValueOnce(json(catalog)).mockResolvedValueOnce(json(choice));
  const ready = protectedModelsView(el("main"));
  expect(current()).toContain("Consultando");
  expect(el("form").hidden).toBe(true);
  await ready;
  expect(el("form").hidden).toBe(false);
  expect(el("[data-protected-catalog-state]").hidden).toBe(false);
  expect(el("[data-protected-catalog-state]").textContent).toContain("catálogo salvo");
  const input = el<HTMLSelectElement>("select");
  const button = el<HTMLButtonElement>("button");
  expect(input.selectedOptions[0]?.text).toContain("Nuvem · Custo");
  expect(input.options[0]?.text).toContain("<b>Local</b> · Gratuito");
  expect(current()).toContain("remoto · alpha");
  input.selectedIndex = 0;
  button.click();
  expect(input.disabled && button.disabled).toBe(true);
  expect(status()).toContain("Salvando");
  el<HTMLFormElement>("form").requestSubmit();
  expect(http).toHaveBeenCalledTimes(2);
  expectRequest(0, "GET", path);
  expectRequest(1, "POST", path, choice);
  for (const [, init] of http.mock.calls) {
    expect(init?.credentials).toBe("same-origin");
    expect(new Headers(init?.headers).has("X-Kairos-Session-Token")).toBe(false);
  }
  await vi.waitFor(() => expect(status()).toContain("Modelo salvo"));
  expect(current()).toContain("local · alpha");
  expect(input.disabled || button.disabled).toBe(false);
});

it.each([
  [false, "unavailable", "Provedor indisponível"],
  [true, "unavailable", "Catálogo indisponível"],
  [true, "live", "Nenhum modelo elegível"],
] as const)("explica catálogo vazio (provedor %s, estado %s)", async (provider_ready, catalog_state, reason) => {
  http.mockResolvedValueOnce(json({
    provider_ready, catalog_state, models: [], selected: { ...catalog.selected, available: false },
  }));
  await protectedModelsView(el("main"));
  expect(current()).toContain("alpha · indisponível");
  expect(status()).toContain(reason);
  expect(el("form").hidden).toBe(true);
});

it("não oferece troca quando a consulta inicial é recusada", async () => {
  http.mockResolvedValueOnce(json({ error: "privado" }, 401));
  await protectedModelsView(el("main"));
  expect(current()).toContain("Catálogo de modelos indisponível");
  expect(el("form").hidden).toBe(true);
  expect(document.body.textContent).not.toContain("privado");
});

it.each([422, 503])("reconsulta sem forçar atualização após erro %i, sem assumir sucesso", async code => {
  http.mockResolvedValueOnce(json(catalog))
    .mockResolvedValueOnce(json({}, code))
    .mockResolvedValueOnce(code === 422
      ? json({ ...catalog, selected: { ...catalog.selected, available: false } })
      : json({}, 503));
  await protectedModelsView(el("main"));
  el<HTMLSelectElement>("select").selectedIndex = 0;
  const submit = el<HTMLButtonElement>("button");
  submit.click();
  await vi.waitFor(() => expect(submit.disabled).toBe(false));
  expectRequest(2, "GET", `${path}?refresh=false`);
  expect(status()).toContain(code === 422 ? "opção ficou indisponível" : "Não foi possível confirmar");
  expect(current()).toContain(code === 422 ? "remoto · alpha · indisponível" : "indisponível para consulta");
});

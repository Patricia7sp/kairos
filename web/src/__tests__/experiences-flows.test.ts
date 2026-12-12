// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { el, expectRequest, http, json, pendingRequest } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { experienciasView } from "../../../kairos_web/ui/js/views/experiencias.js";

const path = "/api/experiences";
const candidate = {
  id: "exp-1", trigger: "Falha <img>", correction: "Tentar amanhã", observation: "Cota diária",
  scope: "global", status: "candidata", confidence: 0.837, hits: 0, successes: 0,
};
const empty = { items: [], counts: { total: 0 } };
const list = (item = candidate) => ({ items: [item], counts: { total: 1, [item.status]: 1 } });
const summary = () => el("[data-exp-summary]").textContent;
const refresh = () => el<HTMLButtonElement>("[data-exp-refresh]");
const loaded = () => vi.waitFor(() => expect(refresh().disabled).toBe(false));

async function mount(data = list()) {
  http.mockResolvedValueOnce(json(data));
  await experienciasView(el("main"));
  await loaded();
}

it("não inicia uma rota já cancelada", async () => {
  const controller = new AbortController();
  controller.abort();
  el("main").textContent = "Outra tela";
  await experienciasView(el("main"), {}, { signal: controller.signal });
  expect(el("main").textContent).toBe("Outra tela");
  expect(http).not.toHaveBeenCalled();
});

it.each([200, 503])("ignora carga %i em andamento ao cancelar a rota", async code => {
  const controller = new AbortController();
  const finish = pendingRequest();
  await experienciasView(el("main"), {}, { signal: controller.signal });
  expect(summary()).toContain("Carregando");
  controller.abort();
  await finish(json(list(), code));
  expect(summary()).toContain("Carregando");
  expect(refresh().disabled).toBe(true);
  expect(document.querySelector("table, [role=alert]")).toBeNull();
});

it("desmontar remove também o listener de envio do formulário", async () => {
  http.mockResolvedValueOnce(json(empty));
  const dispose = await experienciasView(el("main"));
  await loaded();
  el("summary").click();
  el<HTMLInputElement>('[name="trigger"]').value = "Gatilho";
  el<HTMLInputElement>('[name="correction"]').value = "Correção";
  const submit = el<HTMLButtonElement>('button[type="submit"]');
  dispose();
  // O refresh também consulta disposed. O submit depende da remoção do listener.
  const event = new Event("submit", { cancelable: true });
  el("form").dispatchEvent(event);
  expect(event.defaultPrevented).toBe(false);
  expect(submit.disabled).toBe(false);
  expect(http).toHaveBeenCalledOnce();
});

async function changeWhileLoading() {
  const first = pendingRequest();
  const latest = pendingRequest();
  await experienciasView(el("main"));
  const filter = el<HTMLSelectElement>("[data-exp-status]");
  filter.value = "ativa";
  filter.dispatchEvent(new Event("change"));
  expectRequest(0, "GET", path);
  expectRequest(1, "GET", `${path}?status=ativa`);
  return { first, latest };
}

it.each([200, 503])("mantém o filtro mais recente quando a consulta anterior termina depois com %i", async code => {
  const { first, latest } = await changeWhileLoading();
  await latest(json(list({ ...candidate, status: "ativa", trigger: "Atual" })));
  expect(el("tbody strong").textContent).toBe("Atual");
  await first(json(code === 200 ? list() : { detail: "Falha anterior" }, code));
  expect(el("tbody strong").textContent).toBe("Atual");
  expect(summary()).toContain("1 ativas");
  expect(document.querySelector("[role=alert]")).toBeNull();
});

it("mantém Atualizar bloqueado enquanto o novo filtro ainda carrega", async () => {
  const { first, latest } = await changeWhileLoading();
  await first(json(list()));
  expect(refresh().disabled).toBe(true);
  expect(summary()).toContain("Carregando");
  await latest(json(empty));
  expect(refresh().disabled).toBe(false);
  expect(summary()).toContain("Nenhuma experiência");
});

it("permite corrigir criação recusada e só limpa o formulário após confirmação", async () => {
  await mount(empty);
  expect(summary()).toContain("Nenhuma experiência registrada");
  expect(el("[data-exp-content]").textContent).toContain("Registre a primeira experiência");
  el("summary").click();
  const field = (name: string) => el<HTMLInputElement>(`[name="${name}"]`);
  field("trigger").value = " Falha ";
  field("correction").value = " Aguardar ";
  field("scope").value = "  ";
  field("observation").value = " Cota ";
  field("confirm").click();
  const submit = el<HTMLButtonElement>('button[type="submit"]');
  http.mockResolvedValueOnce(json({ detail: "<img>recusado" }, 403))
    .mockResolvedValueOnce(json({}, 201))
    .mockResolvedValueOnce(json(list({ ...candidate, trigger: "Falha", correction: "Rever", status: "ativa" })));
  submit.click();
  expect(submit.disabled).toBe(true);
  await vi.waitFor(() => expect(summary()).toContain("<img>recusado"));
  expect(document.querySelector("img")).toBeNull();
  expect(field("correction").value).toBe(" Aguardar ");
  field("correction").value = " Rever ";
  submit.click();
  expectRequest(2, "POST", path, {
    trigger: "Falha", correction: "Rever", observation: "Cota", scope: "global", confirm: true,
  });
  await vi.waitFor(() => expect(summary()).toContain("Experiência registrada."));
  expectRequest(3, "GET", path);
  expect(el("tbody").textContent).toContain("Ativa");
  expect(field("trigger").value).toBe("");
  expect(field("scope").value).toBe("global");
  expect(field("confirm").checked).toBe(false);
  expect(submit.disabled).toBe(false);
});

it("não repete como observação o mesmo texto da correção", async () => {
  await mount(list({ ...candidate, observation: candidate.correction }));
  const row = el("tbody").textContent!;
  expect(row.split(candidate.correction)).toHaveLength(2);
  expect(row).not.toContain("Observação:");
});

it("permite repetir uma consulta indisponível e filtrar inclusive inválidas", async () => {
  http.mockResolvedValueOnce(json({ detail: "<img>manutenção" }, 503))
    .mockResolvedValueOnce(json(list()))
    .mockResolvedValueOnce(json(list({ ...candidate, status: "invalida" })))
    .mockResolvedValueOnce(json(empty));
  const dispose = await experienciasView(el("main"));
  expect(refresh().disabled).toBe(true);
  expect(summary()).toContain("Carregando");
  await loaded();
  expect(el('[role="alert"]').textContent).toContain("<img>manutenção");
  expect(document.querySelector("img")).toBeNull();
  refresh().click();
  await loaded();
  expect(el("tbody").textContent).toContain("Falha <img>");
  expect(document.querySelector("img")).toBeNull();
  expect(el("tbody").textContent).toContain("Observação: Cota diária");
  expect(el("tbody").textContent).toContain("84%");
  expect(el("tbody").textContent).toContain("sem uso registrado");
  const filter = el<HTMLSelectElement>("[data-exp-status]");
  filter.value = "all";
  filter.dispatchEvent(new Event("change"));
  await loaded();
  expectRequest(2, "GET", `${path}?include_all=true`);
  expect(el("tbody").textContent).toContain("Inválida");
  expect(document.querySelector("[data-exp-confirm], [data-exp-invalidate]")).toBeNull();
  filter.value = "ativa";
  filter.dispatchEvent(new Event("change"));
  await loaded();
  expectRequest(3, "GET", `${path}?status=ativa`);
  expect(document.querySelector("tbody")).toBeNull();
  dispose();
  refresh().click();
  expect(http).toHaveBeenCalledTimes(4);
});

it.each([
  ["confirm", "confirm", undefined, "ativa", "Ativa"],
  ["invalidate", "invalidate", undefined, "invalida", "Inválida"],
  ["ok", "record", true, "candidata", "1/1 ok"],
  ["fail", "record", false, "candidata", "0/1 ok"],
] as const)("ação %s atualiza o registro a partir da lista do servidor", async (action, route, success, status, text) => {
  await mount();
  http.mockResolvedValueOnce(json({})).mockResolvedValueOnce(json(list({
    ...candidate, status, hits: success === undefined ? 0 : 1, successes: success ? 1 : 0,
  })));
  const button = el<HTMLButtonElement>(`[data-exp-${action}]`);
  button.click();
  expect(button.disabled).toBe(true);
  expectRequest(1, "POST", `${path}/${candidate.id}/${route}`, success === undefined ? undefined : { success });
  await vi.waitFor(() => expect(el("tbody").textContent).toContain(text));
  expectRequest(2, "GET", path);
  if (status !== "candidata") expect(document.querySelector("[data-exp-confirm]")).toBeNull();
});

it("exige confirmação para apagar e mantém o item se o servidor recusar", async () => {
  await mount();
  vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  const remove = el<HTMLButtonElement>("[data-exp-remove]");
  remove.click();
  expect(http).toHaveBeenCalledOnce();
  http.mockResolvedValueOnce(json({ detail: "Sessão expirada" }, 401))
    .mockResolvedValueOnce(json({})).mockResolvedValueOnce(json(empty));
  remove.click();
  await vi.waitFor(() => expect(summary()).toContain("Sessão expirada"));
  expect(remove.disabled).toBe(false);
  expect(remove.isConnected).toBe(true);
  remove.click();
  expectRequest(2, "DELETE", `${path}/${candidate.id}`);
  await vi.waitFor(() => expect(summary()).toContain("Experiência removida"));
  expect(document.querySelector("tbody")).toBeNull();
});

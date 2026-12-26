// @vitest-environment jsdom
import { expect, it } from "vitest";
import { el, http, json } from "./view-fixture";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { avisoDeGastos, gastosCard } from "../../../kairos_web/ui/js/views/gastos.js";

const periodo = (spent_usd: number, limit_usd: number | null, state: string) =>
  ({ spent_usd, limit_usd, state, unknown_calls: 0 });
const dados = {
  today: periodo(0.5, 1, "ok"), month: periodo(3, 10, "ok"),
  providers: [{ provider: "openrouter", spent_usd: 3 }],
  unpriced: [{ id: "anthropic", name: "Anthropic", allowed: false }],
  time_zone: "UTC",
};
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const abrir = (corpo: unknown, status = 200) => {
  http.mockResolvedValueOnce(json(corpo, status));
  return gastosCard(el("main"), { signal: new AbortController().signal });
};
const enviar = async () => {
  el("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  await flush();
};

it("sends an empty field as no limit and only the released providers", async () => {
  await abrir(dados);
  expect(el("dl").textContent).toContain("US$ 0,50");
  el<HTMLInputElement>("[name=daily_usd]").value = "2.5";
  el<HTMLInputElement>("[name=monthly_usd]").value = "";
  el<HTMLInputElement>("[name=unpriced]").checked = true;
  http.mockResolvedValueOnce(json({ ...dados, month: periodo(3, null, "unlimited") }));
  await enviar();
  expect(JSON.parse(String(http.mock.calls[1]![1]!.body))).toMatchObject({
    daily_usd: 2.5, monthly_usd: null, unpriced_providers: ["anthropic"],
  });
  expect(el("dl").textContent).toContain("sem limite");
  expect(el("[data-gastos-status]").textContent).toContain("Limites salvos");
});

it("keeps what was typed when saving fails", async () => {
  await abrir(dados);
  el<HTMLInputElement>("[name=daily_usd]").value = "7";
  http.mockResolvedValueOnce(json({ detail: "x" }, 500));
  await enviar();
  expect(el<HTMLInputElement>("[name=daily_usd]").value).toBe("7");
  expect(el<HTMLButtonElement>("[type=submit]").disabled).toBe(false);
});

it("does not offer a form over a record it could not read", async () => {
  await abrir({ detail: "x" }, 503);
  expect(document.querySelector("form")).toBeNull();
  expect(el("main").textContent).toContain("indisponível");
});

it("warns near the limit and gives priority to the one already reached", () => {
  expect(avisoDeGastos(dados)).toBe("");
  expect(avisoDeGastos({ ...dados, today: periodo(0.85, 1, "warning") })).toContain("80%");
  const texto = avisoDeGastos({ today: periodo(0.85, 1, "warning"), month: periodo(10, 10, "reached") });
  expect(texto).toContain("atingido (este mês)");
  expect(texto).toContain("US$ 10,00 de US$ 10,00");
});

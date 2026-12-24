// @vitest-environment jsdom
import { expect, it } from "vitest";
import { el, http, json } from "./view-fixture";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { sobreMimView } from "../../../kairos_web/ui/js/views/sobre-mim.js";

const saved = { text: "", enabled: true, free_models: false, max_chars: 4000, readable: true,
  preview_paid: "Você é o Kairos", preview_free: "Você é o Kairos" };
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const submit = () => el("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));

it("sends exactly what the person chose and shows the server preview as text", async () => {
  http.mockResolvedValueOnce(json(saved));
  await sobreMimView(el("main"), {});
  expect(el("[data-sobre-previa]").textContent).toBe("Você é o Kairos");
  el<HTMLTextAreaElement>("textarea").value = "Gosto de listas";
  http.mockResolvedValueOnce(json({ ...saved, text: "Gosto de listas", preview_paid: "<b>Gosto</b>" }));
  submit();
  await flush();
  expect(JSON.parse(String(http.mock.calls[1]![1]!.body))).toEqual({
    text: "Gosto de listas", enabled: true, free_models: false,
  });
  expect(el("[data-sobre-previa]").textContent).toBe("<b>Gosto</b>");
  expect(el("[data-sobre-situacao]").textContent).toContain("quando o modelo da conversa é pago");
  expect(el("[data-sobre-gratuitos]").hidden).toBe(false);
  expect(el("[data-sobre-previa-gratuitos]").textContent).toBe("Você é o Kairos");
});

it("keeps the typed text when saving fails", async () => {
  http.mockResolvedValueOnce(json(saved));
  await sobreMimView(el("main"), {});
  el<HTMLTextAreaElement>("textarea").value = "Não perca isto";
  http.mockResolvedValueOnce(json({ detail: "x" }, 500));
  submit();
  await flush();
  expect(el<HTMLTextAreaElement>("textarea").value).toBe("Não perca isto");
  expect(el<HTMLTextAreaElement>("textarea").disabled).toBe(false);
  expect(el("[data-sobre-status]").textContent).toContain("Não foi possível salvar");
});

it("does not allow overwriting a text that could not be loaded", async () => {
  http.mockResolvedValueOnce(json({ error: "x" }, 500));
  await sobreMimView(el("main"), {});
  expect(el<HTMLButtonElement>("[type=submit]").disabled).toBe(true);
});

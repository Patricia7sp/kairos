// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { el, expectRequest, http, json } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { loginView } from "../../../kairos_web/ui/js/views/login.js";
// @ts-expect-error Módulo JS da SPA.
import { aplicarTema, temaAtual, toast } from "../../../kairos_web/ui/js/ui.js";

function login() {
  const aoEntrar = vi.fn();
  loginView({ aoEntrar });
  const form = el<HTMLFormElement>("form");
  // jsdom não implementa o acesso por nome diretamente no formulário.
  Object.defineProperty(form, "token", { get: () => form.elements.namedItem("token") });
  return {
    aoEntrar, token: el<HTMLInputElement>('input[name="token"]'),
    submit: el<HTMLButtonElement>('button[type="submit"]'), alert: el('[role="alert"]'),
  };
}

it("recusa token em branco antes de enviar e associa o aviso ao campo", () => {
  const { token, submit, alert } = login();
  token.value = "   ";
  submit.click();
  expect(http).not.toHaveBeenCalled();
  expect(token.type).toBe("password");
  expect(token.getAttribute("aria-describedby")).toBe(alert.id);
  expect(alert.hidden).toBe(false);
  expect(alert.textContent).toContain("Informe o token");
  expect(document.activeElement).toBe(token);
});

it.each([
  [401, "Token inválido."], [403, "HTTP 403"], [503, "HTTP 503"], [0, "Sem resposta"],
] as const)("após falha %i seleciona o token e permite nova tentativa", async (code, message) => {
  if (code) http.mockResolvedValueOnce(json({ error: "<img>segredo" }, code));
  else http.mockRejectedValueOnce(new TypeError("offline"));
  const { token, submit, alert, aoEntrar } = login();
  token.value = "inválido";
  submit.click();
  await vi.waitFor(() => expect(alert.hidden).toBe(false));
  expect(alert.textContent).toContain(message);
  expect(alert.textContent).not.toContain("segredo");
  expect(document.activeElement).toBe(token);
  expect([token.selectionStart, token.selectionEnd]).toEqual([0, token.value.length]);
  expect(submit.disabled).toBe(false);
  expect(aoEntrar).not.toHaveBeenCalled();

  http.mockResolvedValueOnce(json({ ok: true }));
  token.value = "  novo  ";
  submit.click();
  expect(alert.hidden).toBe(true);
  expect(submit.disabled).toBe(true);
  expect(submit.textContent).toContain("Entrando");
  expectRequest(1, "POST", "/api/auth/login", { token: "novo" });
  await vi.waitFor(() => expect(aoEntrar).toHaveBeenCalledOnce());
  expect(submit.disabled).toBe(false);
});

afterEach(() => {
  document.documentElement.removeAttribute("data-theme");
  localStorage.removeItem("kairos.tema");
});

it("persiste o tema escolhido e devolve o controle ao sistema em automático", () => {
  aplicarTema("dark");
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(temaAtual()).toBe("dark");
  aplicarTema("auto");
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  expect(temaAtual()).toBe("auto");
});

it("mantém a escolha visual mesmo com armazenamento bloqueado", () => {
  const denied = () => { throw new DOMException("bloqueado", "SecurityError"); };
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(denied);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(denied);
  expect(temaAtual()).toBe("auto");
  aplicarTema("light");
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(temaAtual()).toBe("light");
});

it("anuncia avisos como texto e remove cada um no seu próprio prazo", () => {
  vi.useFakeTimers();
  toast("Gravado");
  const live = el('[role="status"]');
  expect(live.getAttribute("aria-live")).toBe("polite");
  vi.advanceTimersByTime(2000);
  toast("<img> erro", "erro");
  expect(live.children).toHaveLength(2);
  expect(live.querySelector("img")).toBeNull();
  vi.advanceTimersByTime(2500);
  expect(live.textContent).toBe("<img> erro");
  vi.runAllTimers();
  expect(live.children).toHaveLength(0);
});

// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from "vitest";
import { el, expectRequest, http, json } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { loginView } from "../../../kairos_web/ui/js/views/login.js";
// @ts-expect-error Módulo JS da SPA.
import { acessosCard } from "../../../kairos_web/ui/js/views/acessos.js";

const pedido = (challenge: string) => json({ challenge, expires_in: 600, resend_after: 60 }, 202);
const enviar = (passo: string) => el<HTMLButtonElement>(`[data-passo=${passo}] [type=submit]`).click();
const visivel = (passo: string) => !el(`[data-passo=${passo}]`).hidden;

beforeEach(() => sessionStorage.clear());

function abrir() {
  const aoEntrar = vi.fn();
  loginView({ aoEntrar, codigo: true });
  return { aoEntrar, email: el<HTMLInputElement>("[name=email]"), codigo: el<HTMLInputElement>("[name=codigo]") };
}

async function pedirCodigo(email: HTMLInputElement) {
  http.mockResolvedValueOnce(pedido("desafio-1"));
  email.value = " Ana@Exemplo.org ";
  enviar("email");
  await vi.waitFor(() => expect(visivel("codigo")).toBe(true));
}

it("pede o código, aceita espaços e entra", async () => {
  const { aoEntrar, email, codigo } = abrir();
  expect(el("[data-login-token]").hidden).toBe(true);
  await pedirCodigo(email);
  expectRequest(0, "POST", "/api/auth/code", { email: "ana@exemplo.org", previous: "" });
  expect(document.activeElement).toBe(codigo);
  http.mockResolvedValueOnce(json({ authenticated: true }));
  // Colar com espaço não pode perder dígitos.
  expect(codigo.maxLength).toBeGreaterThanOrEqual("123 456".length);
  codigo.value = "123 456";
  enviar("codigo");
  await vi.waitFor(() => expect(aoEntrar).toHaveBeenCalledOnce());
  expectRequest(1, "POST", "/api/auth/verify", { challenge: "desafio-1", code: "123456" });
});

it("código recusado mantém o passo e permite corrigir", async () => {
  const { aoEntrar, email, codigo } = abrir();
  await pedirCodigo(email);
  http.mockResolvedValueOnce(json({ error: "invalid_code" }, 401));
  codigo.value = "000000";
  enviar("codigo");
  await vi.waitFor(() => expect(el("#k-login-codigo-aviso").textContent).toContain("incorreto"));
  expect(codigo.getAttribute("aria-invalid")).toBe("true");
  expect(visivel("codigo")).toBe(true);
  expect(aoEntrar).not.toHaveBeenCalled();
});

it("reenvio só libera depois da espera e invalida o pedido anterior", async () => {
  vi.useFakeTimers();
  const { email } = abrir();
  await pedirCodigo(email);
  const reenviar = el<HTMLButtonElement>("[data-reenviar]");
  expect(reenviar.disabled).toBe(true);
  vi.advanceTimersByTime(61_000);
  expect(reenviar.disabled).toBe(false);
  http.mockResolvedValueOnce(pedido("desafio-2"));
  reenviar.click();
  await vi.waitFor(() => expect(reenviar.disabled).toBe(true));
  expectRequest(1, "POST", "/api/auth/code", { email: "ana@exemplo.org", previous: "desafio-1" });
});

it("pedido apressado conserva o código já enviado", async () => {
  const { aoEntrar, email, codigo } = abrir();
  await pedirCodigo(email);
  el("[data-trocar]").click();
  http.mockResolvedValueOnce(json({ error: "too_many_requests", retry_after: 40 }, 429));
  enviar("email");
  await vi.waitFor(() => expect(visivel("codigo")).toBe(true));
  expect(el("#k-login-codigo-aviso").textContent).toContain("40 segundos");
  http.mockResolvedValueOnce(json({ authenticated: true }));
  codigo.value = "123456";
  enviar("codigo");
  await vi.waitFor(() => expect(aoEntrar).toHaveBeenCalledOnce());
  expectRequest(2, "POST", "/api/auth/verify", { challenge: "desafio-1", code: "123456" });
});

it("o token continua a um clique", () => {
  abrir();
  el("[data-usar-token]").click();
  expect(el("[data-login-token]").hidden).toBe(false);
  expect(el("[data-login-codigo]").hidden).toBe(true);
  el("[data-usar-codigo]").click();
  expect(el("[data-login-codigo]").hidden).toBe(false);
});

it("lista aparelhos sem interpretar o texto deles e encerra o escolhido", async () => {
  const dados = {
    user: { name: "<img>Ana", email: "ana@exemplo.org" },
    sessions: [{ id: "s1", device: "Mozilla (iPhone) Safari/1", last_seen_at: 1, current: true },
      { id: "s2", device: "<img src=x>", last_seen_at: 1, current: false }],
    access: [{ at: 1, event: "login" }],
  };
  http.mockResolvedValueOnce(json(dados));
  const raiz = el("main");
  await acessosCard(raiz, { signal: new AbortController().signal });
  expect(raiz.querySelector("img")).toBeNull();
  expect(raiz.textContent).toContain("Safari em iPhone (este)");
  http.mockResolvedValueOnce(json({ revoked: 1 }));
  http.mockResolvedValueOnce(json({ authenticated: true }));
  http.mockResolvedValueOnce(json({ ...dados, sessions: dados.sessions.slice(0, 1) }));
  el('[data-encerrar="s2"]').click();
  await vi.waitFor(() => expect(raiz.querySelector('[data-encerrar="s2"]')).toBeNull());
  expect(document.activeElement?.textContent).toBe("Acesso encerrado.");
  expectRequest(1, "POST", "/api/auth/sessions/revoke", { session_id: "s2" });
});

it("recarregar a página conserva o código já enviado até ele vencer", async () => {
  vi.useFakeTimers();
  await pedirCodigo(abrir().email);
  const { aoEntrar, codigo } = abrir();
  expect(visivel("codigo")).toBe(true);
  expect(document.activeElement).toBe(codigo);
  expect(el<HTMLButtonElement>("[data-reenviar]").disabled).toBe(true);
  http.mockResolvedValueOnce(json({ authenticated: true }));
  codigo.value = "123456";
  enviar("codigo");
  await vi.waitFor(() => expect(aoEntrar).toHaveBeenCalledOnce());
  expectRequest(1, "POST", "/api/auth/verify", { challenge: "desafio-1", code: "123456" });
  abrir();
  expect(visivel("email")).toBe(true);

  await pedirCodigo(abrir().email);
  vi.advanceTimersByTime(601_000);
  abrir();
  expect(visivel("email")).toBe(true);
});

it("mostra a espera e não aceita reenvio em dobro", async () => {
  vi.useFakeTimers();
  const { email } = abrir();
  await pedirCodigo(email);
  vi.advanceTimersByTime(61_000);
  const reenviar = el<HTMLButtonElement>("[data-reenviar]");
  let falhar!: (motivo: Error) => void;
  http.mockReturnValueOnce(new Promise((_, recusar) => { falhar = recusar; }));
  reenviar.click();
  reenviar.click();
  expect(http).toHaveBeenCalledTimes(2);
  expect(el("[role=status]").textContent).toBe("Enviando…");
  falhar(new TypeError("offline"));
  await vi.waitFor(() => expect(reenviar.disabled).toBe(false));
  expect(el("#k-login-codigo-aviso").textContent).toContain("Sem resposta");
});

it("falha ao carregar os acessos oferece nova tentativa", async () => {
  http.mockResolvedValueOnce(json({ error: "code_login_unavailable" }, 503));
  const raiz = el("main");
  await acessosCard(raiz, { signal: new AbortController().signal });
  http.mockResolvedValueOnce(json({ user: { name: "Ana", email: "a@b.c" }, sessions: [], access: [] }));
  el("[data-acessos-recarregar]").click();
  await vi.waitFor(() => expect(raiz.textContent).toContain("Nenhum aparelho"));
});

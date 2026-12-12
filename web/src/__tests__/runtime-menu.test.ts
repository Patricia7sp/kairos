// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
// @ts-expect-error A SPA é servida diretamente em JavaScript.
import { iniciar } from "../../../kairos_web/ui/js/app.js";
// @ts-expect-error A SPA é servida diretamente em JavaScript.
import { runtimeView } from "../../../kairos_web/ui/js/views/runtime.js";

function servidor(enabled: boolean) {
  const chamadas: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    chamadas.push(url);
    switch (url) {
      case "/api/auth/me": return Response.json({ authenticated: true });
      case "/api/health": return Response.json({ status: "ok", version: "teste" });
      case "/api/runtime/status": return Response.json({
        enabled, state: enabled ? "ready" : "disabled", authorized_projects: [], sandbox_profiles: [],
      });
      case "/api/runtime/account":
        return Response.json({ message: "Conta do Codex indisponível" }, { status: 503 });
      case "/api/settings": return Response.json({ generation: {} });
      default: throw new Error(`Requisição inesperada: ${url}`);
    }
  });
  history.replaceState(null, "", "#/runtime");
  return chamadas;
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it("orienta a ativação sem consultar a conta do runtime desabilitado", async () => {
  const chamadas = servidor(false);
  const root = document.body.appendChild(document.createElement("main"));
  const dispose = await runtimeView(root);
  expect(chamadas).toContain("/api/runtime/status");
  expect(chamadas).not.toContain("/api/runtime/account");
  expect(root.textContent).toMatch(/runtime está desabilitado/i);
  expect(root.textContent).toContain("agent_runtime.enabled");
  expect(root.querySelector(".k-error")).toBeNull();
  dispose();
});

it("mostra o erro 503 da conta quando o runtime está pronto", async () => {
  const chamadas = servidor(true);
  const root = document.body.appendChild(document.createElement("main"));
  const dispose = await runtimeView(root);
  expect(chamadas).toContain("/api/runtime/account");
  expect(root.querySelector('[role="alert"]')?.textContent).toContain("Conta do Codex indisponível");
  dispose();
});

it("sincroniza nome, expansão e foco do menu ao abrir, escapar e navegar", async () => {
  servidor(false);
  await iniciar();
  const main = document.querySelector("main")!;
  await vi.waitFor(() => expect(document.activeElement).toBe(main));
  const menu = document.querySelector<HTMLButtonElement>("[data-menu]")!;
  const barra = document.querySelector<HTMLElement>("[data-sidebar]")!;
  const estado = (aberto: boolean) => {
    expect(barra.dataset.open).toBe(String(aberto));
    expect(menu.getAttribute("aria-expanded")).toBe(String(aberto));
    expect(menu.getAttribute("aria-label")).toBe(aberto ? "Fechar menu" : "Abrir menu");
  };
  estado(false);
  menu.click();
  estado(true);
  expect(document.activeElement).toBe(barra.querySelector('[aria-current="page"]'));
  document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  estado(false);
  expect(document.activeElement).toBe(menu);
  menu.click();
  const ajustes = barra.querySelector<HTMLAnchorElement>('[data-rota="ajustes"]')!;
  ajustes.click();
  await vi.waitFor(() => expect(ajustes.getAttribute("aria-current")).toBe("page"));
  estado(false);
  expect(document.activeElement).toBe(main);
});

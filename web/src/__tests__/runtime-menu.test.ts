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
  expect(root.querySelector<HTMLFormElement>("[data-runtime-create-form]")?.hidden).toBe(true);
  expect(root.querySelector(".k-error")).toBeNull();
  dispose();
});

it("mostra o erro 503 da conta quando o runtime está pronto", async () => {
  const chamadas = servidor(true);
  const root = document.body.appendChild(document.createElement("main"));
  const dispose = await runtimeView(root);
  expect(chamadas).toContain("/api/runtime/account");
  expect(root.querySelector<HTMLFormElement>("[data-runtime-create-form]")?.hidden).toBe(false);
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
  barra.querySelector<HTMLAnchorElement>('[aria-current="page"]')!.click();
  estado(false);
  expect(document.activeElement).toBe(main);
  menu.click();
  const ajustes = barra.querySelector<HTMLAnchorElement>('[data-rota="ajustes"]')!;
  ajustes.click();
  await vi.waitFor(() => expect(ajustes.getAttribute("aria-current")).toBe("page"));
  estado(false);
  expect(document.activeElement).toBe(main);
});

it("ao alargar a janela mantém o foco na navegação e deixa Escape livre no desktop", async () => {
  servidor(false);
  vi.stubGlobal("innerWidth", 390);
  await iniciar();
  const menu = document.querySelector<HTMLButtonElement>("[data-menu]")!;
  const barra = document.querySelector<HTMLElement>("[data-sidebar]")!;
  menu.click();
  const link = barra.querySelector<HTMLAnchorElement>('[aria-current="page"]')!;
  expect(document.activeElement).toBe(link);
  vi.stubGlobal("innerWidth", 1400);
  window.dispatchEvent(new Event("resize"));
  expect(barra.dataset.open).toBe("false");
  expect(menu.getAttribute("aria-expanded")).toBe("false");
  expect(menu.getAttribute("aria-label")).toBe("Abrir menu");
  const escape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
  link.dispatchEvent(escape);
  expect(escape.defaultPrevented).toBe(false);
  expect(document.activeElement).toBe(link);
  vi.stubGlobal("innerWidth", 900);
  window.dispatchEvent(new Event("resize"));
  expect(document.activeElement).toBe(menu);
});

it("abre no primeiro link quando a navegação não indica uma página atual", async () => {
  servidor(false);
  await iniciar();
  const barra = document.querySelector<HTMLElement>("[data-sidebar]")!;
  barra.querySelector('[aria-current="page"]')!.removeAttribute("aria-current");
  document.querySelector<HTMLButtonElement>("[data-menu]")!.click();
  expect(document.activeElement).toBe(barra.querySelector("a"));
});

it("recusa o atalho direto para voz quando a sessão autenticada é protegida", async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === "/api/auth/me") return Response.json({ authenticated: true, protected_session: "protected_qa" });
    if (url === "/api/health") return Response.json({ status: "ok" });
    return Response.json({});
  });
  history.replaceState(null, "", "#/voz");
  await iniciar();
  expect(location.hash).toBe("#/chat?session=protected_qa");
  expect(document.querySelector('[href="#/voz"]')).toBeNull();
  expect(document.querySelector("[data-voz]")).toBeNull();
  expect(document.querySelector('nav [aria-current="page"]')?.getAttribute("data-rota")).toBe("chat");
});

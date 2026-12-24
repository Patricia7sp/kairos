// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
// @ts-expect-error Native SPA JavaScript.
import { provedoresView } from "../../../kairos_web/ui/js/views/provedores.js";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const flush = async () => { for (let i = 0; i < 6; i++) await new Promise((resolve) => setTimeout(resolve, 0)); };
const ACCOUNT = "/api/providers/chatgpt/account";

beforeEach(() => vi.stubGlobal("CSS", { escape: (value: string) => value }));
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function mount(options: { url?: string; revoked?: boolean } = {}) {
  let connected = false;
  const sent: unknown[] = [];
  const account = () => ({ state: connected ? "connected" : "disconnected",
    account: connected ? "<b>pessoa</b>@example.com" : null, registered: connected });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/providers") return json({ providers: [{ id: "chatgpt", name: "ChatGPT",
      auth_methods: ["chatgpt_account"], requires_credential: true, configured: connected }] });
    if (path === `${ACCOUNT}/login`) {
      return json({ authorization_url: options.url ?? "https://auth.openai.com/api/accounts/authorize?state=s" });
    }
    if (path === `${ACCOUNT}/complete`) {
      const body = JSON.parse(String(init?.body));
      sent.push(body);
      if (body.address === "errado") return json({ detail: "Este não é o endereço de retorno." }, 409);
      connected = true;
      return json(account());
    }
    if (path === ACCOUNT && init?.method === "DELETE") {
      connected = false;
      return json({ ...account(), revoked: options.revoked ?? true });
    }
    if (path === ACCOUNT) return json(account());
    if (path === "/api/models/refresh") return json({ models: [1, 2], source: "dynamic" });
    throw new Error(path);
  }));
  const root = document.createElement("main");
  await provedoresView(root, {}, {});
  await flush();
  const find = <T extends HTMLElement>(name: string) => root.querySelector<T>(`[data-chatgpt-${name}]`)!;
  const paste = async (address: string) => {
    root.querySelector<HTMLInputElement>("#chatgpt-address")!.value = address;
    find("steps").dispatchEvent(new Event("submit", { cancelable: true }));
    await flush();
  };
  return { root, find, paste, sent };
}

it("conecta colando o endereço, mostra o uso do plano e carrega os modelos", async () => {
  const { root, find, paste, sent } = await mount();
  expect(root.querySelector("[data-credential-form]")).toBeNull();
  expect(find("steps").hidden).toBe(true);
  find("login").click();
  await flush();
  expect(find<HTMLAnchorElement>("link").href).toContain("https://auth.openai.com/");
  await paste("errado");
  expect(find("error").textContent).toContain("não é o endereço");
  expect(find("steps").hidden).toBe(false);
  await paste("http://127.0.0.1:47615/auth/callback?code=c");
  expect(sent).toHaveLength(2);
  expect(root.querySelector<HTMLInputElement>("#chatgpt-address")!.value).toBe("");
  expect(find("summary").textContent).toContain("Você está usando seu plano do ChatGPT (<b>pessoa</b>@example.com)");
  expect(find("steps").hidden).toBe(true);
  expect(find("usage").hidden).toBe(false);
  expect(root.textContent).toContain("Conta conectada");
  expect(root.querySelector("[data-provider-status]")!.textContent).toContain("2 modelos");
});

it("não abre um endereço de entrada fora da OpenAI", async () => {
  const { find } = await mount({ url: "https://auth.openai.com.evil.example/x" });
  find("login").click();
  await flush();
  expect(find("steps").hidden).toBe(true);
  expect(find("error").textContent).toContain("inesperado");
});

it("avisa quando a OpenAI não confirma a desconexão", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const { root, find, paste } = await mount({ revoked: false });
  find("login").click();
  await flush();
  await paste("http://127.0.0.1:47615/auth/callback?code=c");
  find("logout").click();
  await flush();
  expect(find("login").hidden).toBe(false);
  expect(root.querySelector("[data-provider-status]")!.textContent).toContain("não confirmou");
});

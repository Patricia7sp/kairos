// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
// @ts-expect-error Native SPA JavaScript.
import { consumoResumido } from "../../../kairos_web/ui/js/views/consumo.js";
// @ts-expect-error Native SPA JavaScript.
import { provedoresView } from "../../../kairos_web/ui/js/views/provedores.js";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((resolve) => setTimeout(resolve, 0)); };
const ACCOUNT = "/api/providers/claude/account";
const WINDOWS = [
  { group: "session", model: null, percent: 7.4, resets_at: "2026-12-27T00:10:00+00:00" },
  { group: "weekly", model: null, percent: 22, resets_at: null },
  { group: "weekly", model: "<b>Fable</b>", percent: 100, resets_at: "inválido" },
];

beforeEach(() => vi.stubGlobal("CSS", { escape: (value: string) => value }));
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function mount(state: string, extra = {}) {
  let enabled = state === "connected";
  const account = () => ({ state: enabled ? "connected" : state, enabled, account: "pessoa@example.com",
    plan: "pro", reason: null, login_command: "claude auth login", ...extra });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/providers") return json({ providers: [{ id: "claude", name: "Conta Claude",
      auth_methods: ["claude_account"], requires_credential: true, configured: enabled }] });
    if (path === `${ACCOUNT}/enable`) { enabled = true; return json(account()); }
    if (path === `${ACCOUNT}/usage`) return json({ windows: WINDOWS });
    if (path === ACCOUNT) return json(account());
    if (path === "/api/providers/claude/credentials" && init?.method === "DELETE") {
      enabled = false;
      return json({ removed: true });
    }
    if (path === "/api/models/refresh") return json({ models: [1], source: "dynamic" });
    throw new Error(path);
  }));
  const root = document.createElement("main");
  await provedoresView(root, {}, {});
  await flush();
  return { root, find: <T extends HTMLElement>(name: string) => root.querySelector<T>(`[data-claude-${name}]`)! };
}

it("só usa a assinatura depois de ativada e mostra o percentual de cada limite", async () => {
  const { root, find } = await mount("ready");
  expect(root.querySelector("[data-credential-form]")).toBeNull();
  expect(find("usage").textContent).toBe("");
  find("enable").click();
  await flush();
  expect([...find("usage").querySelectorAll("meter")].map((item) => item.value)).toEqual([7.4, 22, 100]);
  expect(find("usage").textContent).toContain("7% usado · renova");
  expect(find("usage").textContent).toContain("Semana · <b>Fable</b>");
  expect(find("usage").querySelector("b")).toBeNull();
  find("disable").click();
  await flush();
  expect(find("enable").hidden).toBe(false);
  expect(find("usage").textContent).toBe("");
});

it("sem login, mostra o comando e não oferece ativar", async () => {
  const { find } = await mount("signed_out");
  expect(find("login").hidden).toBe(false);
  expect(find("command").textContent).toBe("claude auth login");
  expect(find("enable").hidden).toBe(true);
});

it("resume no Chat só os limites gerais", () => {
  expect(consumoResumido(WINDOWS)).toBe("sessão 7% · semana 22%");
});

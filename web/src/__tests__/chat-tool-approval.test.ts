// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://example.test/"}
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { chatView, initialTurnState, reduceTurn, turnMarkup } from "../../../kairos_web/ui/js/views/chat.js";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { ChatClient } from "../../../kairos_web/ui/js/chat-client.js";

type RecordValue = Record<string, any>;

class Socket {
  static current: Socket;
  readyState = 0;
  sent: RecordValue[] = [];
  listeners = new Map<string, Array<(event: any) => void>>();
  constructor(public url: string, public protocol = "") { Socket.current = this; }
  addEventListener(name: string, listener: (event: any) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) || []), listener]);
  }
  emit(name: string, event: any = {}) {
    if (name === "open") this.readyState = 1;
    this.listeners.get(name)?.forEach((listener) => listener(event));
  }
  event(payload: RecordValue) {
    this.emit("message", { data: JSON.stringify({ protocol: 1, ...payload }) });
  }
  send(value: string) { this.sent.push(JSON.parse(value)); }
  close() { this.readyState = 3; }
}

const toolsModel = {
  id: "reasoner", provider: "openai", name: "Reasoner", is_free: false,
  capabilities: { chat: true, tools: true },
};
const requests: Array<{ path: string; method: string; body: any }> = [];
const protectedId = `protected_${"a".repeat(32)}`;
const protectedDecision = `/api/chat/sessions/${protectedId}/tool-approvals/appr-1`;
const protectedHeaders: Array<Headers> = [];
function backend({ session = "saved", lostDecision = false } = {}) {
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method || "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ path, method, body });
    let payload: RecordValue;
    if (path === "/api/providers") payload = { providers: [
      { id: "openai", configured: true, requires_credential: true },
    ] };
    else if (path.startsWith("/api/models")) payload = {
      default_provider: "openai", default_model: "reasoner", models: [toolsModel],
    };
    else if (path.startsWith("/api/sessions?")) payload = { sessions: [{ id: session }] };
    else if (path === `/api/sessions/${session}`) payload = { id: session, selection: {
      provider: "openai", model: "reasoner", parameters: {} } };
    else if (path === `/api/sessions/${session}/messages`) payload = { messages: [] };
    else if (path === "/api/auth/ws-ticket") payload = { ticket: "test-ticket" };
    else if (path === "/api/chat/sessions/saved/tool-approvals/appr-1") payload = { status: "decided" };
    else if (path === protectedDecision) {
      protectedHeaders.push(new Headers(init?.headers));
      if (lostDecision) throw new Error("Resposta perdida");
      payload = { status: "decided" };
    }
    else if (path === `${protectedDecision}/status`) payload = { state: "effect_unknown" };
    else throw new Error(`Unexpected request: ${path}`);
    return new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } });
  });
}

let cleanup: (() => void) | undefined;
async function mount() {
  const root = document.createElement("main");
  document.body.append(root);
  cleanup = await chatView(root, {});
  Socket.current.emit("open");
  return root;
}
function submit(root: HTMLElement) {
  root.querySelector<HTMLTextAreaElement>("textarea")!.value = "Rode o comando";
  root.querySelector("form")!.dispatchEvent(new Event("submit", { cancelable: true }));
}

beforeEach(() => {
  requests.length = 0;
  protectedHeaders.length = 0;
  sessionStorage.clear();
  document.body.innerHTML = "";
  location.hash = "#/chat?session=saved";
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => setTimeout(() => callback(0), 0));
  vi.stubGlobal("cancelAnimationFrame", clearTimeout);
});
afterEach(() => { cleanup?.(); cleanup = undefined; vi.unstubAllGlobals(); });

describe("aprovação por turno das ferramentas do Chat", () => {
  it("marca a chamada mutadora como requerendo aprovação", () => {
    let state = reduceTurn(initialTurnState(), { protocol: 1, type: "tool_call",
      tool_call: { id: "tool-1", name: "bash", arguments: '{"command":"ls"}' } });
    state = reduceTurn(state, { protocol: 1, type: "tool_approval_request", approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "bash", arguments: '{"command":"ls"}' } });
    expect(state.tools[0]).toMatchObject({
      id: "tool-1", name: "bash", status: "awaiting", approvalId: "appr-1",
      arguments: '{"command":"ls"}',
    });
    const root = document.createElement("div");
    root.innerHTML = turnMarkup(state);
    expect(root.textContent).toContain("Requer aprovação");
    expect(root.textContent).toContain("Permitir");
    expect(root.textContent).toContain("Recusar");
    expect(root.querySelector('[data-approval-id="appr-1"]')).not.toBeNull();
  });

  it("conclui uma chamada aprovada e preserva o resultado", () => {
    let state = reduceTurn(initialTurnState(), { protocol: 1, type: "tool_call",
      tool_call: { id: "tool-1", name: "bash", arguments: "{}" } });
    state = reduceTurn(state, { protocol: 1, type: "tool_approval_request", approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "bash", arguments: "{}" } });
    state = reduceTurn(state, { protocol: 1, type: "tool_result",
      tool_result: { tool_call_id: "tool-1", content: '{"ok":true}', is_error: false } });
    expect(state.tools[0]).toMatchObject({ id: "tool-1", status: "done" });
    const root = document.createElement("div");
    root.innerHTML = turnMarkup(state);
    expect(root.textContent).toContain("Concluída");
    expect(root.textContent).not.toContain("Permitir");
  });

  it("rotula como recusada uma chamada negada", () => {
    let state = reduceTurn(initialTurnState(), { protocol: 1, type: "tool_call",
      tool_call: { id: "tool-1", name: "patch", arguments: "{}" } });
    state = reduceTurn(state, { protocol: 1, type: "tool_approval_request", approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "patch", arguments: "{}" } });
    state = { ...state, tools: state.tools.map((tool: any) =>
      tool.id === "tool-1" && tool.status === "awaiting"
        ? { ...tool, status: "running", decision: "deny" } : tool) };
    state = reduceTurn(state, { protocol: 1, type: "tool_result", tool_result: {
      tool_call_id: "tool-1", is_error: true,
      content: '{"status":"denied","error":"Execução recusada pelo usuário.","results":[]}',
    } });
    const root = document.createElement("div");
    root.innerHTML = turnMarkup(state);
    expect(root.textContent).toContain("Recusada");
    expect(root.textContent).toContain("Execução recusada pelo usuário.");
  });

  it("envia a flag tools apenas para modelos com capacidade e permite decidir na rota", async () => {
    backend();
    const root = await mount();
    expect(root.textContent).toContain("Ferramentas");
    submit(root);
    expect(Socket.current.sent[0]).toMatchObject({ tools: true });

    Socket.current.event({ type: "tool_call", session_id: "saved",
      tool_call: { id: "tool-1", name: "write_file", arguments: '{"path":"/tmp/x"}' } });
    Socket.current.event({ type: "tool_approval_request", session_id: "saved", approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "write_file", arguments: '{"path":"/tmp/x"}' } });

    await vi.waitFor(() => {
      expect(root.querySelector('[data-approval-id="appr-1"]')).not.toBeNull();
    });
    const allow = root.querySelector<HTMLButtonElement>('[data-approval="allow"]');
    expect(allow).not.toBeNull();
    allow!.click();
    await vi.waitFor(() => {
      expect(requests).toContainEqual({ path: "/api/chat/sessions/saved/tool-approvals/appr-1",
        method: "POST", body: { decision: "allow" } });
    });
    await vi.waitFor(() => {
      expect(root.textContent).toContain("Aguardando execução…");
    });
    Socket.current.event({ type: "tool_result", session_id: "saved",
      tool_result: { tool_call_id: "tool-1", content: '{"ok":true}', is_error: false } });
    await vi.waitFor(() => expect(root.textContent).toContain("Concluída"));
  });

  it("recusa envia deny e não executa", async () => {
    backend();
    const root = await mount();
    submit(root);
    Socket.current.event({ type: "tool_call", session_id: "saved",
      tool_call: { id: "tool-1", name: "bash", arguments: "{}" } });
    Socket.current.event({ type: "tool_approval_request", session_id: "saved", approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "bash", arguments: "{}" } });
    await vi.waitFor(() => {
      expect(root.querySelector('[data-approval="deny"]')).not.toBeNull();
    });
    root.querySelector<HTMLButtonElement>('[data-approval="deny"]')!.click();
    await vi.waitFor(() => {
      expect(requests).toContainEqual({ path: "/api/chat/sessions/saved/tool-approvals/appr-1",
        method: "POST", body: { decision: "deny" } });
    });
  });

  it("envia texto protegido com conteúdo livre e ferramentas desligadas por padrão", async () => {
    location.hash = `#/chat?session=${protectedId}`;
    backend({ session: protectedId });
    const root = await mount();
    const form = root.querySelector<HTMLFormElement>("[data-chat-form]")!;
    const input = form.querySelector<HTMLTextAreaElement>("textarea")!;
    input.value = "Crie uma nota";
    input.dispatchEvent(new Event("input"));
    expect(root.querySelector("[data-change-model]")).toBeNull();
    expect(root.querySelector("[data-chat-stop]")).toBeNull();
    expect(root.querySelector("[data-context-toggle], [data-conversation-usage]")).toBeNull();
    form.requestSubmit();
    Socket.current.event({ type: "turn_start", session_id: protectedId });
    Socket.current.event({ type: "turn_end", session_id: protectedId });
    expect(JSON.stringify(sessionStorage)).not.toContain("Crie uma nota");
    expect(JSON.stringify(localStorage)).not.toContain(protectedId);
    expect(requests).toEqual([]);
    expect(Socket.current.sent).toEqual([
      expect.objectContaining({ type: "message", session_id: protectedId, content: "Crie uma nota", tools: false }),
    ]);
  });

  it("solicita a criação protegida e recupera resposta perdida sem repetir POST de decisão", async () => {
    location.hash = `#/chat?session=${protectedId}`;
    vi.stubGlobal("__KAIROS_SESSION_TOKEN__", "legacy-header");
    backend({ session: protectedId, lostDecision: true });
    const root = await mount();
    expect(Socket.current.url).toBe("wss://example.test/ws/chat");
    expect(Socket.current.protocol).toBe("kairos.chat.v1.protected");
    expect(requests).toEqual([]);
    expect(requests.some(({ path }) => path === "/api/auth/ws-ticket")).toBe(false);
    const form = root.querySelector<HTMLFormElement>("[data-chat-form]")!;
    form.querySelector<HTMLTextAreaElement>("textarea")!.value = "Solicito a nota do catálogo";
    const create = form.querySelector<HTMLButtonElement>("[data-protected-create]");
    expect(create?.textContent).toBe("Solicitar criação de arquivo");
    create!.click();
    expect(Socket.current.sent).toEqual([
      expect.objectContaining({ type: "message", session_id: protectedId,
        content: "Solicito a nota do catálogo", tools: true }),
    ]);
    expect(create!.disabled).toBe(true);
    expect(requests).toEqual([]);
    Socket.current.event({ type: "tool_approval_request", session_id: protectedId, approval_id: "appr-1",
      tool_call: { id: "tool-1", name: "write_file", arguments: "PRIVATE_SENTINEL" },
      approval_summary: { version: 1, action: "create_file", project: "Projeto", workspace: "Área",
        destination: "note.md", template: "notes-v1", content: "Nota\n", bytes: 5,
        encoding: "UTF-8", expires_at: Date.now() / 1000 + 90 } });
    await vi.waitFor(() => expect(root.textContent).toContain("Criar arquivo sem sobrescrever"));
    expect(root.querySelector("[data-approval-id] pre")?.textContent).toBe("Nota\n");
    expect(root.textContent).toContain("Termina com quebra de linha.");
    expect(root.textContent).not.toContain("PRIVATE_SENTINEL");
    root.querySelector<HTMLButtonElement>('[data-approval="allow"]')!.click();
    await vi.waitFor(() => expect(root.textContent).toContain("Efeito incerto"));
    expect(requests.filter(({ path }) => path === protectedDecision)).toEqual([
      { path: protectedDecision, method: "POST", body: { decision: "allow" } },
    ]);
    expect(protectedHeaders[0]?.get("X-Kairos-Session-Token")).toBeNull();
    expect(requests).toContainEqual({ path: `${protectedDecision}/status`, method: "POST", body: {} });
  });

  it("não oferece permitir para resumo protegido de versão desconhecida", () => {
    const state = reduceTurn(initialTurnState(), { protocol: 1, type: "tool_approval_request",
      session_id: protectedId, approval_id: "appr-1", approval_summary: { version: 42 },
      tool_call: { id: "tool-1", name: "write_file", arguments: "PRIVATE_SENTINEL" } });
    const root = document.createElement("div");
    root.innerHTML = turnMarkup(state);
    expect(root.querySelector('[data-approval="allow"]')).toBeNull();
    expect(root.querySelector('[data-approval="deny"]')).not.toBeNull();
    expect(root.textContent).not.toContain("PRIVATE_SENTINEL");
  });

  it("fecha sem enviar o turno se o servidor não selecionar o subprotocolo protegido", () => {
    const onOpen = vi.fn();
    const client = new ChatClient({ onOpen });
    const socket = client.connect({ protectedMode: true, WebSocketImpl: Socket });
    socket.protocol = "";
    socket.emit("open");
    expect(onOpen).not.toHaveBeenCalled();
    expect(socket.readyState).toBe(3);
    expect(() => client.sendMessage({ sessionId: protectedId, content: "Não enviar" })).toThrow("Chat desconectado");
    expect(socket.sent).toEqual([]);
  });
});

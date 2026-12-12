// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { RuntimeClient } from "../../../kairos_web/ui/js/runtime-client.js";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { initialRuntimeState, projectLabel, reduceRuntime, renderRuntimeSession, renderRuntimeSetup, runtimeView, safeHttpUrl, successorRequest } from "../../../kairos_web/ui/js/views/runtime.js";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { api } from "../../../kairos_web/ui/js/api.js";

const event = (overrides: Record<string, unknown> = {}) => ({
  execution_kind: "agent_runtime",
  protocol_version: 1,
  event_id: "event-1",
  session_id: "runtime-1",
  turn_id: "turn-1",
  sequence: 1,
  cursor: "v1:runtime-1:1",
  kind: "text",
  payload: { itemId: "answer", delta: "Olá" },
  ...overrides,
});

describe("reducer do runtime servido", () => {
  it("aplica cursor uma vez e ignora o mesmo evento", () => {
    const before = initialRuntimeState("runtime-1", ["text"]);
    const incoming = event();
    const after = reduceRuntime(before, incoming);

    expect(reduceRuntime(after, incoming)).toEqual(after);
    expect(after.cursor).toBe(incoming.cursor);
    expect(after.items[0].text).toBe("Olá");
  });

  it("preserva o cursor e sinaliza lacuna antes de aplicar evento fora de ordem", () => {
    const first = reduceRuntime(initialRuntimeState("runtime-1"), event());
    const after = reduceRuntime(first, event({
      event_id: "event-3", sequence: 3, cursor: "v1:runtime-1:3",
      payload: { itemId: "answer", delta: " perdido" },
    }));

    expect(after.cursor).toBe("v1:runtime-1:1");
    expect(after.lastSequence).toBe(1);
    expect(after.gap).toBe(true);
    expect(after.items[0].text).toBe("Olá");
  });

  it("snapshot reconciliado substitui o item parcial e mantém a indicação da lacuna", () => {
    const partial = {
      ...reduceRuntime(initialRuntimeState("runtime-1"), event()),
      gap: true,
    };
    const after = reduceRuntime(partial, event({
      event_id: "event-2", sequence: 2, cursor: "v1:runtime-1:2",
      kind: "reconciled",
      payload: {
        reason: "sequence_gap",
        snapshot: { items: [{ id: "answer", type: "agentMessage", text: "Resposta final" }] },
      },
    }));

    expect(after.items).toHaveLength(1);
    expect(after.items[0].text).toBe("Resposta final");
    expect(after.gap).toBe(true);
    expect(after.reconciled).toBe(true);
  });

  it("snapshot de um turno substitui por identidade sem apagar itens anteriores", () => {
    let before = reduceRuntime(initialRuntimeState("runtime-1"), event({
      payload: { itemId: "older", delta: "Turno anterior" },
    }));
    before = reduceRuntime(before, event({
      event_id: "event-2", sequence: 2, cursor: "v1:runtime-1:2",
      payload: { itemId: "current", delta: "Parcial" },
    }));
    const after = reduceRuntime(before, event({
      event_id: "event-3", sequence: 3, cursor: "v1:runtime-1:3", kind: "reconciled",
      payload: { reason: "recovery", snapshot: { state: "completed", items: [
        { id: "current", type: "agentMessage", text: "Resposta final" },
      ] } },
    }));

    expect(after.items.map((item: { id: string }) => item.id)).toEqual(["older", "current"]);
    expect(after.items.map((item: { text: string }) => item.text))
      .toEqual(["Turno anterior", "Resposta final"]);
  });

  it("mantém uso desconhecido visível até chegar uso conhecido", () => {
    const state = reduceRuntime(initialRuntimeState("runtime-1"), event({
      kind: "turn_end", payload: { state: "completed", usage: { status: "unknown" } },
    }));
    const root = document.createElement("div");
    renderRuntimeSession(root, state, {
      session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "read_only", state: "ready", capabilities: { features: ["text"] },
    }, { connected: true });

    expect(root.textContent).toContain("Uso desconhecido");
    expect(root.textContent).not.toContain("0 tokens");
  });
});

describe("DOM e controles do runtime", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    localStorage.clear();
    sessionStorage.clear();
  });

  it("renderiza conteúdo e tools maliciosos somente como texto", () => {
    let state = reduceRuntime(initialRuntimeState("runtime-1", ["text", "tools"]), event({
      payload: { itemId: "answer", delta: '<img src=x onerror="globalThis.pwned=1">' },
    }));
    state = reduceRuntime(state, event({
      event_id: "event-2", sequence: 2, cursor: "v1:runtime-1:2", kind: "tool",
      payload: { item: { id: "tool-1", type: "commandExecution", command: "<svg/onload=alert(1)>" } },
    }));
    const root = document.createElement("div");
    renderRuntimeSession(root, state, {
      session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work/<script>",
      sandbox: "workspace_write", state: "ready", capabilities: { features: ["text", "tools"] },
    }, { connected: true });

    expect(root.querySelector("img, svg, script")).toBeNull();
    expect(root.textContent).toContain("<img src=x");
    expect(root.textContent).toContain("<svg/onload");
    expect(root.textContent).toContain("/work/<script>");
  });

  it("desabilita aprovação pendente enquanto desconectado", () => {
    const state = reduceRuntime(initialRuntimeState("runtime-1", ["approvals"]), event({
      kind: "approval_request",
      payload: { approval_id: "approval-1", details: { command: "git status" } },
    }));
    const root = document.createElement("div");
    renderRuntimeSession(root, state, {
      session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "workspace_write", state: "ready", capabilities: { features: ["approvals"] },
    }, { connected: false });

    expect(root.querySelectorAll("[data-runtime-approval] button:disabled")).toHaveLength(2);
    expect(root.textContent).toContain("Reconecte para responder");
  });

  it("preserva a saída parcial quando o cancelamento ainda não foi confirmado", () => {
    const state = reduceRuntime(initialRuntimeState("runtime-1", ["text", "cancel"]), event({
      payload: { itemId: "answer", delta: "Trecho já recebido" },
    }));
    const root = document.createElement("div");
    renderRuntimeSession(root, state, {
      session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "workspace_write", state: "ready",
      capabilities: { features: ["text", "cancel"] },
    }, { connected: true, error: { error: "cancel_partial" } });

    expect(root.textContent).toContain("Trecho já recebido");
    expect(root.textContent).toContain("Cancelamento ainda não confirmado");
  });

  it("preserva rascunho, foco e seleção quando um evento rerenderiza a sessão", () => {
    const session = { session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "workspace_write", state: "ready", capabilities: { features: ["text"] } };
    const root = document.createElement("div");
    document.body.append(root);
    let state = initialRuntimeState("runtime-1", ["text"]);
    renderRuntimeSession(root, state, session, { connected: true });
    const composer = root.querySelector<HTMLTextAreaElement>("[name=content]")!;
    composer.value = "Draft still typing";
    composer.focus();
    composer.setSelectionRange(6, 11);

    state = reduceRuntime(state, event());
    renderRuntimeSession(root, state, session, { connected: true });
    const after = root.querySelector<HTMLTextAreaElement>("[name=content]")!;

    expect(after.value).toBe("Draft still typing");
    expect(document.activeElement).toBe(after);
    expect([after.selectionStart, after.selectionEnd]).toEqual([6, 11]);
    root.remove();
  });

  it("sessão unavailable oferece somente sucessora; interrupted pode continuar com resume", () => {
    const root = document.createElement("div");
    const base = { session_id: "runtime-1", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "workspace_write", capabilities: { features: ["text", "resume"] } };
    renderRuntimeSession(root, initialRuntimeState("runtime-1", ["text", "resume"]),
      { ...base, state: "unavailable" }, { connected: true, runtimeReady: true });
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-resume]")!.disabled).toBe(true);
    expect(root.querySelector<HTMLTextAreaElement>("[name=content]")!.disabled).toBe(true);
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-successor]")!.disabled).toBe(false);

    renderRuntimeSession(root, initialRuntimeState("runtime-1", ["text", "resume"]),
      { ...base, state: "interrupted" }, { connected: true, runtimeReady: true });
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-resume]")!.disabled).toBe(false);
    expect(root.querySelector<HTMLTextAreaElement>("[name=content]")!.disabled).toBe(false);
  });

  it("sessão vinculada mostra projeto e revisão e sucede pelo vínculo, sem caminho local", () => {
    const project = { id: "8203afb2-6951-4892-89c7-adb7d963ad81", revision: "a".repeat(40) };
    const bound = { session_id: "runtime-1", runtime_kind: "codex", cwd: null, canonical_cwd: null,
      project, sandbox: "read_only", state: "unavailable", capabilities: { features: ["text", "resume"] } };
    const root = document.createElement("div");
    renderRuntimeSession(root, initialRuntimeState("runtime-1", ["text", "resume"]), bound,
      { connected: true, runtimeReady: true });
    expect(root.textContent).toContain(projectLabel(bound));
    expect(projectLabel(bound)).toBe(`${project.id} @ ${"a".repeat(12)}`);
    expect(successorRequest(bound)).toEqual({ project_id: project.id, revision: project.revision });
    expect(successorRequest({ ...bound, project: null, cwd: "/work", sandbox: "workspace_write" }))
      .toEqual({ cwd: "/work", sandbox: "workspace_write", consent: false, parent_session_id: "runtime-1" });
  });

  it("bloqueia criação quando runtime está desabilitado e exige consentimento broad_access", () => {
    const root = document.createElement("div");
    renderRuntimeSetup(root, {
      enabled: false, state: "disabled", authorized_projects: [], sandbox_profiles: [],
    }, null);
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-create]")?.disabled).toBe(true);

    renderRuntimeSetup(root, {
      enabled: true, state: "ready", authorized_projects: ["/work"],
      sandbox_profiles: ["read_only", "workspace_write", "broad_access"],
    }, null);
    const sandbox = root.querySelector<HTMLSelectElement>("[name=sandbox]")!;
    sandbox.value = "broad_access";
    sandbox.dispatchEvent(new Event("change"));
    expect(root.querySelector("[data-runtime-broad-consent]")).not.toBeNull();
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-create]")?.disabled).toBe(true);
    root.querySelector<HTMLInputElement>("[name=consent]")!.click();
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-create]")?.disabled).toBe(false);
  });

  it("aceita somente URLs HTTP(S) para login transitório", () => {
    expect(safeHttpUrl("https://auth.openai.com/start")?.protocol).toBe("https:");
    expect(safeHttpUrl("http://localhost/device")?.protocol).toBe("http:");
    expect(safeHttpUrl("javascript:alert(1)")).toBeNull();
    expect(safeHttpUrl("data:text/html,pwned")).toBeNull();
  });

  it("acompanha login pendente até o estado terminal sem persistir a resposta", async () => {
    vi.useFakeTimers();
    location.hash = "#/runtime";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({
      enabled: true, state: "ready", authorized_projects: ["/work"],
      sandbox_profiles: ["read_only"],
    });
    vi.spyOn(api, "runtimeAccount")
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "idle" })
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "pending" })
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "pending" })
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: true, auth_mode: "chatgpt",
        email: "dev@example.com", plan_type: "plus", login_state: "succeeded" });
    vi.spyOn(api, "runtimeLogin").mockResolvedValue({
      mode: "chatgpt", state: "pending", login_id: "transient-id",
      auth_url: "https://auth.openai.com/start",
    });
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);

    root.querySelector<HTMLFormElement>("[data-runtime-login-form]")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(3_000);

    expect(root.textContent).toContain("dev@example.com");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    cleanup();
  });

  it("não renderiza nem consulta conta quando login conclui depois de sair da view", async () => {
    location.hash = "#/runtime";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({
      enabled: true, state: "ready", authorized_projects: ["/work"],
      sandbox_profiles: ["read_only"],
    });
    const account = vi.spyOn(api, "runtimeAccount").mockResolvedValue({
      requires_openai_auth: true, authenticated: false, auth_mode: null,
      email: null, plan_type: null, login_state: "idle",
    });
    let finishLogin!: (value: unknown) => void;
    vi.spyOn(api, "runtimeLogin").mockImplementation(() => new Promise((resolve) => {
      finishLogin = resolve;
    }));
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);
    const form = root.querySelector<HTMLFormElement>("[data-runtime-login-form]")!;
    const method = form.elements.namedItem("method") as HTMLSelectElement;
    const key = form.elements.namedItem("api_key") as HTMLInputElement;
    method.value = "apiKey";
    method.dispatchEvent(new Event("change"));
    key.value = "sk-transient-sentinel";
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(key.value).toBe("");
    cleanup();

    finishLogin({ mode: "chatgptDeviceCode", state: "pending", login_id: "late",
      user_code: "LATE-CODE", verification_url: "https://auth.openai.com/late" });
    await Promise.resolve();
    await Promise.resolve();

    expect(account).toHaveBeenCalledOnce();
    expect(root.textContent).not.toContain("LATE-CODE");
    expect(root.innerHTML).not.toContain("auth.openai.com/late");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("só consulta a conta e mostra a criação após recuperar o runtime indisponível", async () => {
    location.hash = "#/runtime";
    const config = { enabled: true, authorized_projects: ["/work"], sandbox_profiles: ["read_only"] };
    vi.spyOn(api, "runtimeStatus")
      .mockResolvedValueOnce({ ...config, state: "unavailable" })
      .mockResolvedValueOnce({ ...config, state: "ready" });
    const account = vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false });
    const root = document.createElement("main");
    const cleanup = await runtimeView(root);
    const form = () => root.querySelector<HTMLFormElement>("[data-runtime-create-form]");

    expect(account).not.toHaveBeenCalled();
    expect(root.textContent).toMatch(/runtime está indisponível/i);
    expect(form()?.hidden).toBe(true);
    expect(root.textContent).toMatch(/verifique.*serviço/i);
    const retry = Array.from(root.querySelectorAll("button")).find(b => b.textContent === "Tentar novamente");
    expect(retry).toBeDefined();
    retry!.click();
    await vi.waitFor(() => expect(form()?.hidden).toBe(false));
    expect(account).toHaveBeenCalledOnce();
    expect(root.textContent).not.toMatch(/indisponível|tentar novamente/i);
    expect(root.querySelector<HTMLButtonElement>("[data-runtime-create]")?.disabled).toBe(false);
    cleanup();
  });

  it("carrega transcript persistido quando o host está indisponível", async () => {
    location.hash = "#/runtime?session=runtime-1";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({ enabled: true, state: "unavailable",
      authorized_projects: ["/work"], sandbox_profiles: ["read_only"] });
    const sessionLoad = vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1",
      execution_kind: "agent_runtime", runtime_kind: "codex", canonical_cwd: "/work",
      sandbox: "read_only", runtime_state: "interrupted",
      capabilities: { features: ["text", "resume"] } });
    vi.spyOn(api, "mensagens").mockResolvedValue({ messages: [
      { id: "message-1", role: "assistant", content: "Resposta persistida", turn_id: "turn-1",
        turn_state: "interrupted", execution_kind: "agent_runtime" },
    ] });
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);

    expect(sessionLoad).toHaveBeenCalledOnce();
    expect(root.textContent).toContain("Resposta persistida");
    expect(root.querySelector<HTMLTextAreaElement>("[name=content]")!.disabled).toBe(true);
    cleanup();
  });

  it("remove URL e código transitórios quando o login é cancelado", async () => {
    location.hash = "#/runtime";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({
      enabled: true, state: "ready", authorized_projects: ["/work"],
      sandbox_profiles: ["read_only"],
    });
    vi.spyOn(api, "runtimeAccount")
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "idle" })
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "pending" })
      .mockResolvedValueOnce({ requires_openai_auth: true, authenticated: false, auth_mode: null,
        email: null, plan_type: null, login_state: "cancelled" });
    vi.spyOn(api, "runtimeLogin").mockResolvedValue({ mode: "chatgptDeviceCode", state: "pending",
      login_id: "transient-id", user_code: "DEVICE-CODE",
      verification_url: "https://auth.openai.com/device" });
    vi.spyOn(api, "runtimeLoginCancel").mockResolvedValue({ status: "cancelled" });
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);
    const method = root.querySelector<HTMLSelectElement>("[name=method]")!;
    method.value = "chatgptDeviceCode";
    root.querySelector<HTMLFormElement>("[data-runtime-login-form]")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await Promise.resolve();
    await Promise.resolve();
    expect(root.textContent).toContain("DEVICE-CODE");
    expect(root.querySelector<HTMLAnchorElement>('a[href="https://auth.openai.com/device"]')).not.toBeNull();

    root.querySelector<HTMLButtonElement>("[data-runtime-login-cancel]")!.click();
    await Promise.resolve();
    await Promise.resolve();
    expect(root.textContent).not.toContain("DEVICE-CODE");
    expect(root.innerHTML).not.toContain("auth.openai.com/device");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    cleanup();
  });
});

describe("cliente WebSocket do runtime", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("reconecta com o último cursor aplicado sem reenviar turno", async () => {
    const sockets: FakeSocket[] = [];
    class FakeSocket {
      static OPEN = 1;
      readyState = 0;
      listeners = new Map<string, ((event: any) => void)[]>();
      sent: string[] = [];
      constructor(public url: string) { sockets.push(this); }
      addEventListener(name: string, fn: (event: any) => void) {
        this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
      }
      emit(name: string, event: any = {}) {
        if (name === "open") this.readyState = 1;
        for (const fn of this.listeners.get(name) || []) fn(event);
      }
      send(value: string) { this.sent.push(value); }
      close() { this.readyState = 3; this.emit("close", { code: 1012 }); }
    }
    let cursor: string | null = null;
    const ticket = vi.fn()
      .mockResolvedValueOnce({ ticket: "one" })
      .mockResolvedValueOnce({ ticket: "two" });
    const client = new RuntimeClient({
      ticket, getCursor: () => cursor, reconnectDelay: () => 0,
      WebSocketImpl: FakeSocket as any,
    });

    await client.connect("runtime-1");
    sockets[0]!.emit("open");
    expect(JSON.parse(sockets[0]!.sent[0]!)).toEqual({
      type: "subscribe", session_id: "runtime-1",
    });
    cursor = "v1:runtime-1:7";
    sockets[0]!.close();
    await new Promise((resolve) => setTimeout(resolve, 5));
    sockets[1]!.emit("open");
    expect(JSON.parse(sockets[1]!.sent[0]!)).toEqual({
      type: "subscribe", session_id: "runtime-1", cursor: "v1:runtime-1:7",
    });
    expect(ticket).toHaveBeenCalledTimes(2);
    client.dispose();
  });

  it("reagenda uma falha transitória de ticket antes de criar novo socket", async () => {
    vi.useFakeTimers();
    const sockets: RetrySocket[] = [];
    class RetrySocket {
      readyState = 0;
      listeners = new Map<string, ((event: any) => void)[]>();
      constructor(_url: string) { sockets.push(this); }
      addEventListener(name: string, fn: (event: any) => void) {
        this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
      }
      emit(name: string, value: any = {}) {
        if (name === "open") this.readyState = 1;
        for (const fn of this.listeners.get(name) || []) fn(value);
      }
      send() {}
      close() { this.readyState = 3; this.emit("close", { code: 1012 }); }
    }
    const ticket = vi.fn()
      .mockResolvedValueOnce({ ticket: "one" })
      .mockRejectedValueOnce(new Error("ticket transient"))
      .mockResolvedValueOnce({ ticket: "three" });
    const client = new RuntimeClient({
      ticket, reconnectDelay: () => 0, WebSocketImpl: RetrySocket as any,
    });
    await client.connect("runtime-1");
    sockets[0]!.emit("open");
    sockets[0]!.close();
    await vi.runAllTimersAsync();

    expect(ticket).toHaveBeenCalledTimes(3);
    expect(sockets).toHaveLength(2);
    client.dispose();
  });

  it("ao sair da tela encerra somente a assinatura e não reconecta", async () => {
    const sockets: Array<{ close: ReturnType<typeof vi.fn> }> = [];
    class DisposableSocket {
      static OPEN = 1;
      readyState = 0;
      listeners = new Map<string, ((event: any) => void)[]>();
      sent: string[] = [];
      close = vi.fn(() => {
        this.readyState = 3;
        for (const fn of this.listeners.get("close") || []) fn({ code: 1000 });
      });
      constructor(_url: string) { sockets.push(this); }
      addEventListener(name: string, fn: (event: any) => void) {
        this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
      }
      send(value: string) { this.sent.push(value); }
    }
    const ticket = vi.fn().mockResolvedValue({ ticket: "one-use" });
    const client = new RuntimeClient({
      ticket, reconnectDelay: () => 0, WebSocketImpl: DisposableSocket as any,
    });

    await client.connect("runtime-1");
    client.dispose();
    await new Promise((resolve) => setTimeout(resolve, 5));

    expect(sockets).toHaveLength(1);
    expect(sockets[0]!.close).toHaveBeenCalledOnce();
    expect(ticket).toHaveBeenCalledOnce();
  });

  it("a view reconecta com código aceito pelo navegador e o último cursor aplicado", async () => {
    vi.useFakeTimers();
    location.hash = "#/runtime?session=runtime-1";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({
      enabled: true, state: "ready", authorized_projects: ["/work"],
      sandbox_profiles: ["workspace_write"],
    });
    vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false,
      authenticated: true, auth_mode: "chatgpt", email: null, plan_type: null,
      login_state: "succeeded" });
    vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1", execution_kind: "agent_runtime",
      runtime_kind: "codex", canonical_cwd: "/work", cwd: "/work",
      sandbox: "workspace_write", runtime_state: "ready",
      capabilities: { features: ["text", "snapshot_reconcile"] } });
    const ticket = vi.spyOn(api, "wsTicket")
      .mockResolvedValueOnce({ ticket: "one" })
      .mockResolvedValueOnce({ ticket: "two" })
      .mockResolvedValueOnce({ ticket: "three" });
    class ViewSocket {
      static instances: ViewSocket[] = [];
      readyState = 0;
      sent: string[] = [];
      listeners = new Map<string, ((event: any) => void)[]>();
      close = vi.fn((code = 1000) => {
        // Chromium rejeita códigos reservados quando o cliente inicia o close.
        if (code !== 1000 && (code < 3000 || code > 4999)) {
          throw new DOMException("Invalid client close code", "InvalidAccessError");
        }
        this.readyState = 3;
        this.emit("close", { code });
      });
      constructor(_url: string) { ViewSocket.instances.push(this); }
      addEventListener(name: string, fn: (event: any) => void) {
        this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
      }
      emit(name: string, value: any = {}) {
        if (name === "open") this.readyState = 1;
        for (const fn of this.listeners.get(name) || []) fn(value);
      }
      send(value: string) { this.sent.push(value); }
    }
    vi.stubGlobal("WebSocket", ViewSocket);
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);
    await Promise.resolve();
    ViewSocket.instances[0]!.emit("open");
    ViewSocket.instances[0]!.emit("message", { data: JSON.stringify(event()) });
    ViewSocket.instances[0]!.emit("message", { data: JSON.stringify(event({
      event_id: "event-3", sequence: 3, cursor: "v1:runtime-1:3",
    })) });
    expect(ViewSocket.instances[0]!.close).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(500);
    ViewSocket.instances[1]!.emit("open");
    expect(JSON.parse(ViewSocket.instances[1]!.sent[0]!)).toEqual({
      type: "subscribe", session_id: "runtime-1", cursor: "v1:runtime-1:1",
    });
    ViewSocket.instances[1]!.emit("message", { data: JSON.stringify(event({
      event_id: "event-2", sequence: 2, cursor: "v1:runtime-1:2",
    })) });
    ViewSocket.instances[1]!.emit("message", { data: JSON.stringify(event({
      event_id: "event-4", sequence: 4, cursor: "v1:runtime-1:4",
    })) });

    expect(ViewSocket.instances[1]!.close).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(500);
    ViewSocket.instances[2]!.emit("open");
    expect(JSON.parse(ViewSocket.instances[2]!.sent[0]!)).toEqual({
      type: "subscribe", session_id: "runtime-1", cursor: "v1:runtime-1:2",
    });
    expect(ticket).toHaveBeenCalledTimes(3);
    cleanup();
  });

  it("sair da view enquanto o ticket está pendente não cria socket depois", async () => {
    location.hash = "#/runtime?session=runtime-1";
    vi.spyOn(api, "runtimeStatus").mockResolvedValue({ enabled: true, state: "ready",
      authorized_projects: ["/work"], sandbox_profiles: ["read_only"] });
    vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false,
      authenticated: true, auth_mode: "chatgpt", email: null, plan_type: null,
      login_state: "succeeded" });
    vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1", execution_kind: "agent_runtime",
      runtime_kind: "codex", canonical_cwd: "/work", sandbox: "read_only",
      runtime_state: "ready", capabilities: { features: ["text"] } });
    let finishTicket!: (value: { ticket: string }) => void;
    vi.spyOn(api, "wsTicket").mockImplementation(() => new Promise((resolve) => {
      finishTicket = resolve;
    }));
    const sockets: unknown[] = [];
    vi.stubGlobal("WebSocket", class {
      constructor(_url: string) { sockets.push(this); }
      addEventListener() {}
      close() {}
    });
    const root = document.createElement("div");
    const cleanup = await runtimeView(root);
    cleanup();
    finishTicket({ ticket: "late-ticket" });
    await Promise.resolve();
    await Promise.resolve();

    expect(sockets).toHaveLength(0);
  });
});

it("envia turnos em HTTP sem randomUUID com chaves distintas e preserva a instrução", async () => {
  const getRandomValues = crypto.getRandomValues.bind(crypto);
  vi.stubGlobal("crypto", { getRandomValues });
  location.hash = "#/runtime?session=runtime-1";
  vi.spyOn(api, "runtimeStatus").mockResolvedValue({ enabled: true, state: "ready" });
  vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false });
  vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1", execution_kind: "agent_runtime",
    runtime_state: "ready", capabilities: { features: ["text"] } });
  vi.spyOn(api, "mensagens").mockResolvedValue({ messages: [] });
  const submitted: Array<{ content: string; idempotency_key: string }> = [];
  vi.spyOn(api, "runtimeTurn").mockImplementation(async (_session: string, body: any) => {
    submitted.push(body);
    return { turn_id: `turn-${submitted.length}` };
  });
  vi.spyOn(RuntimeClient.prototype, "connect").mockImplementation(async function (this: any) {
    this.socket = { readyState: 1, close() {} };
    this.onOpen();
  });
  const root = document.createElement("div");
  const cleanup = await runtimeView(root);
  try {
    for (const content of ["Primeira instrução HTTP", "Segunda instrução HTTP"]) {
      const form = root.querySelector<HTMLFormElement>("[data-runtime-composer]")!;
      form.querySelector<HTMLTextAreaElement>("textarea")!.value = content;
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await vi.waitFor(() => expect(root.textContent).toContain(content));
    }
    expect(submitted.map((body) => body.content)).toEqual([
      "Primeira instrução HTTP", "Segunda instrução HTTP",
    ]);
    for (const body of submitted) expect(body.idempotency_key).toMatch(/^[0-9a-f]{32}$/);
    expect(submitted[0]!.idempotency_key).not.toBe(submitted[1]!.idempotency_key);
    expect(root.querySelector(".k-error")).toBeNull();
  } finally {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  }
});

it("mantém instrução aceita online, no reload e após cancelar, mesclando journal por turno", async () => {
  location.hash = "#/runtime?session=runtime-1";
  vi.spyOn(api, "runtimeStatus").mockResolvedValue({ enabled: true, state: "ready" });
  vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false });
  vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1", execution_kind: "agent_runtime",
    runtime_state: "ready", capabilities: { features: ["text", "cancel"] } });
  const messages = vi.spyOn(api, "mensagens").mockResolvedValue({ messages: [] });
  vi.spyOn(api, "runtimeTurn").mockResolvedValue({ turn_id: "queued-real" });
  const cancel = vi.spyOn(api, "runtimeCancel").mockResolvedValue({});
  let connection: any;
  vi.spyOn(RuntimeClient.prototype, "connect").mockImplementation(async function (this: any) {
    connection = this;
    this.socket = { readyState: 1, close() {} };
    this.onOpen();
  });
  const root = document.createElement("div");
  let cleanup = await runtimeView(root);
  const form = root.querySelector<HTMLFormElement>("[data-runtime-composer]")!;
  form.querySelector<HTMLTextAreaElement>("textarea")!.value = "Instrução preservada";
  messages.mockResolvedValue({ messages: [{ id: 12, role: "user", content: "Instrução preservada",
    turn_id: "queued-real", turn_state: "queued" }] });
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  await vi.waitFor(() => expect(root.textContent).toContain("Instrução preservada"));
  expect(root.querySelector<HTMLButtonElement>("[data-runtime-cancel]")!.disabled).toBe(false);
  cleanup();
  cleanup = await runtimeView(root);
  connection.onEvent(event({ turn_id: "queued-real", kind: "turn_state", payload: { state: "queued" } }));
  expect(root.textContent).toContain("Instrução preservada");
  root.querySelector<HTMLButtonElement>("[data-runtime-cancel]")!.click();
  await vi.waitFor(() => expect(cancel).toHaveBeenCalledWith("runtime-1", "queued-real"));
  connection.onEvent(event({ turn_id: "queued-real", sequence: 2, kind: "turn_end",
    payload: { state: "cancelled", content: "" } }));
  expect(root.textContent).toContain("Instrução preservada");
  expect(root.querySelector<HTMLButtonElement>("[data-runtime-cancel]")!.disabled).toBe(true);
  cleanup();
  messages.mockResolvedValue({ messages: [
    { id: 12, role: "user", content: "Instrução preservada", turn_id: "queued-real", turn_state: "cancelled" },
    { id: 13, role: "assistant", content: "Resposta final", turn_id: "other", turn_state: "completed" },
  ] });
  cleanup = await runtimeView(root);
  connection.onEvent(event({ turn_id: "other", kind: "reconciled", payload: { snapshot: {
    items: [{ id: "answer", type: "agentMessage", text: "Resposta final" }], state: "completed",
  } } }));
  expect(root.textContent!.split("Resposta final")).toHaveLength(2);
  expect(root.textContent).toContain("Instrução preservada");
  cleanup();
});


describe("revisão de alterações", () => {
  afterEach(() => vi.restoreAllMocks());
  it("identifica versões e mostra revisão como texto seguro somente quando ocioso", () => {
    const root = document.createElement("div");
    renderRuntimeSetup(root, { enabled: true, state: "ready", authorized_projects: ["/legacy", "/v/workspace"],
      sandbox_profiles: ["workspace_write"], project_versions: [{ cwd: "/v/workspace", name: "app", revision: "abcdef012345" }] });
    expect(root.querySelectorAll("option")[1]!.textContent).toBe("app · abcdef01");
    const state = { ...initialRuntimeState("runtime-1"), status: "completed", terminalTurns: ["turn-1"] };
    const session = { session_id: "runtime-1", sandbox: "workspace_write", state: "ready" };
    const review = { bundle: { base_commit: "a".repeat(40), review_id: "b".repeat(64), changes: [{ path: "<img src=x onerror=alert(1)>", kind: "add" }], diff: "<script>bad()</script>" } };
    renderRuntimeSession(root, state, session, { review });
    expect(root.querySelector("[data-runtime-review]")).not.toBeNull();
    expect(root.querySelector("[data-runtime-download]")).not.toBeNull();
    expect(root.textContent).toContain("<script>bad()</script>");
    expect(root.querySelector("script,img")).toBeNull();
    renderRuntimeSession(root, { ...state, activeTurnId: "next" }, session, { review });
    expect(root.querySelector("[data-runtime-review]")).toBeNull();
    expect(root.querySelector("[data-runtime-download]")).toBeNull();
  });
});

it("carrega e baixa JSON compacto e invalida a revisão ao iniciar um turno", async () => {
  location.hash = "#/runtime?session=runtime-1";
  vi.spyOn(api, "runtimeStatus").mockResolvedValue({ enabled: true, state: "ready", authorized_projects: [], sandbox_profiles: [] });
  vi.spyOn(api, "runtimeAccount").mockResolvedValue({ requires_openai_auth: false });
  vi.spyOn(api, "sessao").mockResolvedValue({ id: "runtime-1", execution_kind: "agent_runtime", runtime_state: "ready", capabilities: ["text"] });
  vi.spyOn(api, "mensagens").mockResolvedValue([{ id: "m1", role: "assistant", content: "done", turn_id: "t1", turn_state: "completed" }]);
  vi.spyOn(api, "wsTicket").mockRejectedValue({ retryable: false });
  const bundle = { session_id: "runtime-1", base_commit: null, review_id: "id", changes: [], diff: "diff" };
  const load = vi.spyOn(api, "runtimeChanges").mockResolvedValue(bundle);
  let downloaded: Blob | undefined;
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL(blob: Blob) { downloaded = blob; return "blob:review"; }
    static revokeObjectURL = vi.fn();
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  vi.spyOn(api, "runtimeTurn").mockImplementation(() => new Promise(() => {}));
  const root = document.createElement("div");
  const cleanup = await runtimeView(root);
  root.querySelector<HTMLButtonElement>("[data-runtime-review]")!.click();
  expect(root.textContent).toContain("Preparando revisão");
  await vi.waitFor(() => expect(root.querySelector("[data-runtime-download]")).not.toBeNull());
  root.querySelector<HTMLButtonElement>("[data-runtime-download]")!.click();
  expect(load).toHaveBeenCalledWith("runtime-1");
  expect(downloaded!.size).toBe(new Blob([JSON.stringify(bundle)]).size);
  root.querySelector<HTMLTextAreaElement>("[name=content]")!.value = "next";
  root.querySelector("[data-runtime-composer]")!.dispatchEvent(new Event("submit", { cancelable: true }));
  expect(root.querySelector("[data-runtime-download]")).toBeNull();
  expect(root.querySelector("[data-runtime-review]")).toBeNull();
  cleanup();
  await new Promise((resolve) => setTimeout(resolve, 5));
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { chatView } from "../../../kairos_web/ui/js/views/chat.js";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { clearChatState } from "../../../kairos_web/ui/js/views/chat-state.js";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { modelosView } from "../../../kairos_web/ui/js/views/modelos.js";

type JsonRecord = Record<string, any>;

const credentialedProviders = [
  {
    id: "openai", provider: "openai", name: "OpenAI", auth_methods: ["api_key"],
    requires_credential: true, configured: true, credential_state: "configured",
  },
  {
    id: "openrouter", provider: "openrouter", name: "OpenRouter", auth_methods: ["api_key"],
    requires_credential: true, configured: true, credential_state: "configured",
  },
];

const models = [
  {
    id: "gpt-test", provider: "openai", name: "GPT Test", kind: "chat",
    stability: "stable", is_free: false,
    pricing: { prompt: "0.1", completion: "0.2", request: null },
    capabilities: { chat: true, tools: true, vision: false, streaming: true,
      context_length: 128000, max_output_tokens: 4096 },
    origins: ["curated"], supported_parameters: ["temperature"],
    input_modalities: ["text"], output_modalities: ["text"], expiration_date: null,
  },
  {
    id: "vendor/model:free", provider: "openrouter", name: "Vendor Free", kind: "chat",
    stability: "stable", is_free: true,
    pricing: { prompt: "0", completion: "0", request: "0" },
    capabilities: { chat: true, tools: false, vision: false, streaming: true,
      context_length: 64000, max_output_tokens: 2048 },
    origins: ["dynamic"], supported_parameters: ["temperature"],
    input_modalities: ["text"], output_modalities: ["text"], expiration_date: null,
  },
  {
    id: "llama-test", provider: "ollama", name: "Llama Test", kind: "chat",
    stability: "stable", is_free: true,
    pricing: { prompt: "0", completion: "0", request: "0" },
    capabilities: { chat: true, tools: false, vision: false, streaming: true,
      context_length: 8192, max_output_tokens: 1024 },
    origins: ["dynamic"], supported_parameters: ["temperature"],
    input_modalities: ["text"], output_modalities: ["text"], expiration_date: null,
  },
];

const oldSession = {
  id: "existing-session", source: "web", title: "Conversa antiga", model: "gpt-test",
  started_at: 1, ended_at: null, end_reason: null, status: "aberta", archived: false,
  pinned: false, hidden: false, message_count: 1, tool_call_count: 0,
  input_tokens: 0, output_tokens: 0, execution_kind: "model",
};

const jsonResponse = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json" },
});

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
};

class FakeSocket {
  static instances: FakeSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  closeCalls: Array<[number?, string?]> = [];
  listeners = new Map<string, Array<(event: any) => void>>();

  constructor(readonly url: string) { FakeSocket.instances.push(this); }
  addEventListener(name: string, listener: (event: any) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) || []), listener]);
  }
  emit(name: string, event: any = {}) {
    if (name === "open") this.readyState = 1;
    if (name === "close") this.readyState = 3;
    for (const listener of this.listeners.get(name) || []) listener(event);
  }
  send(value: string) { this.sent.push(value); }
  close(code?: number, reason?: string) {
    this.closeCalls.push([code, reason]);
    this.readyState = 3;
    this.emit("close", { code: code ?? 1000 });
  }
}

type BackendOptions = {
  providers?: JsonRecord[];
  sessions?: JsonRecord[];
  details?: Record<string, JsonRecord>;
  messages?: Record<string, JsonRecord[]>;
  probeResults?: Array<JsonRecord | Promise<JsonRecord>>;
  overrides?: (path: string, method: string, init?: RequestInit) => Response | Promise<Response> | undefined;
};

function installBackend(options: BackendOptions = {}) {
  const requests: Array<{ path: string; method: string; body: any }> = [];
  const probeResults = [...(options.probeResults || [])];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method || "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ path, method, body });
    const overridden = options.overrides?.(path, method, init);
    if (overridden) return await overridden;
    if (path === "/api/providers") return jsonResponse({ providers: options.providers ?? credentialedProviders });
    if (path.startsWith("/api/models?" ) || path === "/api/models") return jsonResponse({
      default_provider: "openai", default_model: "gpt-test", models,
    });
    if (path.startsWith("/api/sessions?")) return jsonResponse({
      sessions: options.sessions || [], total: (options.sessions || []).length,
      offset: 0, limit: 50, has_more: false,
    });
    if (path === "/api/auth/ws-ticket") return jsonResponse({ ticket: "ws-ticket", expires_in: 30 });
    const detail = path.match(/^\/api\/sessions\/([^/]+)$/);
    if (detail) {
      const id = decodeURIComponent(detail[1]!);
      return jsonResponse(options.details?.[id] || { error: "session_not_found" },
        options.details?.[id] ? 200 : 404);
    }
    const transcript = path.match(/^\/api\/sessions\/([^/]+)\/messages$/);
    if (transcript) {
      const id = decodeURIComponent(transcript[1]!);
      return jsonResponse({ session_id: id, execution_kind: "model", messages: options.messages?.[id] || [] });
    }
    if (/^\/api\/providers\/[^/]+\/test$/.test(path)) {
      return jsonResponse(await (probeResults.shift() || { connected: false, state: "unavailable" }));
    }
    if (path === "/api/models/selection" && method === "POST") {
      return jsonResponse({ status: "updated", selection: body });
    }
    throw new Error(`requisição inesperada: ${method} ${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { requests, fetchMock };
}

const submit = (root: HTMLElement, content: string) => {
  const form = root.querySelector<HTMLFormElement>("[data-chat-form]")!;
  const textarea = form.elements.namedItem("content") as HTMLTextAreaElement;
  textarea.value = content;
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
};

const flush = async () => {
  await Promise.resolve();
  await Promise.resolve();
};

beforeEach(() => {
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
    configurable: true, value() { this.open = true; },
  });
  Object.defineProperty(HTMLDialogElement.prototype, "close", {
    configurable: true, value() {
      if (!this.open) return;
      this.open = false;
      this.dispatchEvent(new Event("close"));
    },
  });
});

describe("fluxos reais do Chat", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    localStorage.clear();
    sessionStorage.clear();
    location.hash = "#/chat";
    FakeSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const saved = { ...oldSession, selection: { provider: "openai", model: "gpt-test", parameters: {} } };
  const mount = async () => {
    const root = document.createElement("main");
    document.body.replaceChildren(root);
    const cleanup = await chatView(root, {});
    const socket = FakeSocket.instances.at(-1)!;
    socket.emit("open");
    return { root, cleanup, socket, input: root.querySelector<HTMLTextAreaElement>("textarea")! };
  };
  const edit = (input: HTMLTextAreaElement | HTMLInputElement, value: string) => {
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const press = (input: HTMLTextAreaElement, key: string, options: KeyboardEventInit = {}) =>
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, key, ...options }));

  describe("consumo da conversa", () => {
    const totals = {
      input_tokens: 1234, output_tokens: 19, tokens: 1253, requests: 3,
      cost_status: "mixed", actual_cost_usd: 0.03, estimated_cost_usd: 0.000007,
      unknown_cost_routes: 0, cost_totals_complete: true,
    };
    const detail = { ...saved, conversation_usage: totals };
    const event = (socket: FakeSocket, type: string, fields = {}) => socket.emit("message", {
      data: JSON.stringify({ protocol: 1, session_id: saved.id, type, ...fields }),
    });

    it("restaura o acumulado persistido sem somar mensagens nem misturar custos", async () => {
      const { requests } = installBackend({ sessions: [saved], details: { [saved.id]: detail },
        messages: { [saved.id]: [{ role: "assistant", usage: { input_tokens: 8, output_tokens: 2 } }] } });
      const { root, cleanup } = await mount();
      const toggle = root.querySelector<HTMLButtonElement>("[data-context-toggle]")!;
      expect(toggle.textContent).toContain("Consumo");
      toggle.click();
      const panel = root.querySelector<HTMLElement>("#chat-context")!;
      expect(panel.hidden).toBe(false);
      const usage = panel.querySelector("[data-conversation-usage]")!;
      expect(usage.querySelector("[data-usage-input]")?.textContent).toBe("1.234");
      expect(usage.querySelector("[data-usage-output]")?.textContent).toBe("19");
      expect(usage.textContent).toContain("1.253");
      expect(usage.textContent).toMatch(/Chamadas\s*3/);
      expect(usage.textContent).toMatch(/informado\s*US\$ 0,03/);
      expect(usage.textContent).toMatch(/estimado\s*US\$ 0,000007/);
      expect(usage.textContent).not.toMatch(/0,030007|parcial/i);
      expect(requests.filter(({ path }) => path === "/api/sessions/" + saved.id)).toHaveLength(1);
      expect(document.activeElement).toBe(panel);
      panel.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      expect(panel.hidden).toBe(true);
      expect(document.activeElement).toBe(toggle);
      root.querySelector<HTMLButtonElement>("[data-new-chat]")!.click();
      expect(usage.querySelector("[data-usage-input]")).toBeNull();
      expect(usage.textContent).not.toContain("US$");
      cleanup();
    });

    it("distingue custo desconhecido de custo parcial, mesmo com valor informado zero", async () => {
      const unknown = { ...totals, cost_status: "unknown", cost_totals_complete: false,
        unknown_cost_routes: 1, actual_cost_usd: null, estimated_cost_usd: null };
      const details: Record<string, JsonRecord> = { [saved.id]: { ...saved, conversation_usage: unknown } };
      installBackend({ sessions: [saved], details });
      const { root, socket, cleanup } = await mount();
      const usage = root.querySelector("[data-conversation-usage]")!;
      expect(usage.textContent).toContain("Custo desconhecido");
      expect(usage.textContent).not.toMatch(/US\$|gratuito/i);
      submit(root, "teste");
      event(socket, "turn_start");
      details[saved.id]!.conversation_usage = { ...unknown, actual_cost_usd: 0 };
      event(socket, "turn_error", { error: "interrompido" });
      await vi.waitFor(() => expect(usage.textContent).toContain("Custo parcial"));
      expect(usage.textContent).toContain("US$ 0,00");
      cleanup();
    });

    it("descarta o consumo da conversa anterior quando o histórico muda durante a consulta", async () => {
      const other = { ...saved, id: "outra", conversation_usage: { ...totals, input_tokens: 4, tokens: 23 } };
      const slow = deferred<Response>();
      const results = [jsonResponse(detail), slow.promise];
      installBackend({ sessions: [saved, other], details: { outra: other }, overrides: (path) =>
        path === "/api/sessions/" + saved.id ? results.shift() : undefined });
      const { root, socket, cleanup } = await mount();
      submit(root, "teste");
      event(socket, "turn_start");
      event(socket, "turn_end");
      expect(results).toHaveLength(0);
      root.querySelector<HTMLButtonElement>('[data-session-id="outra"]')!.click();
      const inputCount = () => root.querySelector("[data-usage-input]")?.textContent;
      await vi.waitFor(() => expect(inputCount()).toBe("4"));
      slow.resolve(jsonResponse(detail));
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(inputCount()).toBe("4");
      cleanup();
    });

    it("consulta uma vez por turno, ignora retorno tardio e isola a falha do resumo", async () => {
      const slow = deferred<Response>();
      const results = [jsonResponse({ ...saved, conversation_usage: null }), slow.promise,
        jsonResponse(detail), jsonResponse({ error: "detalhe interno" }, 503)];
      const { requests } = installBackend({ sessions: [saved], overrides: (path) =>
        path === "/api/sessions/" + saved.id ? results.shift() : undefined });
      const { root, input, socket, cleanup } = await mount();
      const usage = root.querySelector("[data-conversation-usage]")!;
      expect(usage.textContent).toContain("indisponível");
      const turn = () => {
        submit(root, "teste");
        event(socket, "turn_start");
        event(socket, "delta", { text: "resposta" });
        event(socket, "usage", { usage: { input_tokens: 99, output_tokens: 7 } });
        event(socket, "turn_end");
      };
      turn();
      turn();
      await vi.waitFor(() => expect(usage.textContent).toContain("1.234"));
      slow.resolve(jsonResponse({ ...saved, conversation_usage: null }));
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(usage.textContent).toContain("1.234");
      turn();
      await vi.waitFor(() => expect(usage.textContent).toContain("indisponível"));
      expect(usage.textContent).not.toMatch(/detalhe interno|1\.234/);
      expect(input.disabled).toBe(false);
      expect(requests.filter(({ path }) => path === "/api/sessions/" + saved.id)).toHaveLength(4);
      cleanup();
    });
  });

  it("restaura a sessão escolhida mesmo fora do topo e guarda texto apenas na aba", async () => {
    const other = { ...saved, id: "outra", title: "Mais recente" };
    installBackend({
      sessions: [other, saved], details: { outra: other, [saved.id]: saved },
      messages: { [saved.id]: [{ role: "user", content: "mensagem anterior" }] },
    });
    location.hash = `#/chat?session=${saved.id}`;
    const first = await mount();
    edit(first.input, "rascunho privado");
    expect(JSON.stringify(localStorage)).not.toContain("rascunho privado");
    first.cleanup();
    const reload = await mount();
    expect(reload.input.value).toBe("rascunho privado");
    expect(reload.root.querySelector("[data-chat-messages]")!.textContent).toContain("mensagem anterior");
    reload.root.querySelector<HTMLButtonElement>('[data-session-id="outra"]')!.click();
    await vi.waitFor(() => expect(location.hash).toBe("#/chat?session=outra"));
    expect(reload.input.value).toBe("");
    reload.root.querySelector<HTMLButtonElement>(`[data-session-id="${saved.id}"]`)!.click();
    await vi.waitFor(() => expect(reload.input.value).toBe("rascunho privado"));
    reload.cleanup();
  });

  it("reabre a última sessão depois de fechar a aba, sem o texto que ficou nela", async () => {
    const other = { ...saved, id: "outra", title: "Mais recente" };
    installBackend({ sessions: [other, saved], details: { outra: other, [saved.id]: saved } });
    location.hash = `#/chat?session=${saved.id}`;
    const previous = await mount();
    edit(previous.input, "rascunho privado");
    previous.cleanup();
    sessionStorage.clear();
    location.hash = "#/chat";
    const reopened = await mount();
    expect(location.hash).toBe(`#/chat?session=${saved.id}`);
    expect(reopened.input.value).toBe("");
    expect(reopened.root.querySelector("[data-session-id][aria-current=true]")?.textContent).toContain(saved.title);
    reopened.cleanup();
  });

  it.each(["apagada", "arquivada", "runtime"])("descarta a última sessão %s fora da primeira página", async (kind) => {
    localStorage.setItem("kairos.chat.last-session", "ausente");
    const backend = installBackend({
      details: { [saved.id]: saved, ...(kind === "apagada" ? {} : { ausente: { ...saved, id: "ausente",
        archived: kind === "arquivada", execution_kind: kind === "runtime" ? "agent_runtime" : "model" } }) },
      overrides: (path) => path.startsWith("/api/sessions?") ? jsonResponse({ sessions: [saved], has_more: true }) : undefined,
    });
    const { input, cleanup, socket } = await mount();
    expect(location.hash).toBe(`#/chat?session=${saved.id}`);
    expect(localStorage.getItem("kairos.chat.last-session")).toBe(saved.id);
    expect(input.disabled).toBe(false);
    expect(socket.sent).toHaveLength(0);
    expect(backend.requests.some(({ method, path }) => path.startsWith("/api/sessions") && method !== "GET")).toBe(false);
    cleanup();
  });

  it("abre só um rascunho local quando a última sessão foi excluída e não há conversa elegível", async () => {
    localStorage.setItem("kairos.chat.last-session", "ausente");
    installBackend({ overrides: (path) => path.startsWith("/api/sessions?")
      ? jsonResponse({ sessions: [{ id: "runtime", execution_kind: "agent_runtime" }], has_more: true }) : undefined });
    const { input, cleanup, socket } = await mount();
    expect(location.hash).toContain("new=1");
    expect(localStorage.getItem("kairos.chat.last-session")).toBeNull();
    expect(input.disabled).toBe(false);
    expect(socket.sent).toHaveLength(0);
    cleanup();
  });

  it("bloqueia o envio e conserva a última sessão em falha transitória", async () => {
    localStorage.setItem("kairos.chat.last-session", "remota");
    installBackend({ overrides: (path) => {
      if (path.startsWith("/api/sessions?")) return jsonResponse({ sessions: [saved], has_more: true });
      if (path === "/api/sessions/remota") throw new Error("rede");
    } });
    const { root, input, cleanup, socket } = await mount();
    expect(input.disabled).toBe(true);
    expect(root.querySelector("[data-chat-retry]")).not.toBeNull();
    expect(localStorage.getItem("kairos.chat.last-session")).toBe("remota");
    expect(socket.sent).toHaveLength(0);
    cleanup();
  });

  it("pesquisa mensagens no servidor, oferece paginação e mantém runtime e protegido fora do histórico", async () => {
    const hidden = [{ id: "protected_abc" }, { id: "runtime", execution_kind: "agent_runtime" }];
    const found = { ...saved, id: "found", title: "Pesquisa" };
    const { requests } = installBackend({ sessions: [...hidden, saved], details: { [saved.id]: saved },
      overrides: (path) => {
        if (!path.startsWith("/api/sessions?q=")) return;
        const query = new URL(path, location.href).searchParams;
        if (query.get("q") !== "olá") return;
        return jsonResponse(query.get("offset") === "1" ? { sessions: [found], has_more: false }
          : { sessions: [saved], has_more: true });
      },
    });
    const { root, cleanup } = await mount();
    expect(root.querySelector("[data-session-list]")!.textContent).not.toContain("Agent Runtime");
    expect(requests.some(({ path }) => /sessions\/(protected_|runtime)/.test(path))).toBe(false);
    edit(root.querySelector<HTMLInputElement>("[data-session-search]")!, "olá");
    const more = root.querySelector<HTMLButtonElement>("[data-session-more]")!;
    await vi.waitFor(() => expect(more.hidden).toBe(false), { timeout: 3000 });
    more.click();
    await vi.waitFor(() => expect(root.querySelector('[data-session-id="found"]')).not.toBeNull());
    expect(location.hash).toBe(`#/chat?session=${saved.id}`);
    cleanup();
  });

  it("distingue edição, composição e envio, só apaga o texto na admissão e atualiza o histórico", async () => {
    const sessions: JsonRecord[] = [];
    installBackend({ sessions });
    const { root, input, socket, cleanup } = await mount();
    Object.defineProperty(input, "scrollHeight", { configurable: true, value: 95 });
    edit(input, "minha pergunta");
    expect(Number.parseFloat(input.style.height)).toBeGreaterThanOrEqual(95);
    expect(press(input, "Enter", { shiftKey: true })).toBe(true);
    expect(press(input, "Enter", { isComposing: true })).toBe(true);
    expect(socket.sent).toHaveLength(0);
    expect(press(input, "Enter")).toBe(false);
    const sent = JSON.parse(socket.sent[0]!);
    expect(sent.content).toBe("minha pergunta");
    expect(JSON.stringify(sessionStorage)).toContain("minha pergunta");
    sessions.push({ ...saved, id: sent.session_id, title: "Conversa recém-criada" });
    socket.emit("message", { data: JSON.stringify({ protocol: 1, type: "turn_start", session_id: sent.session_id }) });
    socket.emit("message", { data: JSON.stringify({ protocol: 1, type: "turn_end", session_id: sent.session_id }) });
    expect(JSON.stringify(sessionStorage)).not.toContain("minha pergunta");
    await vi.waitFor(() => expect(root.querySelector("[data-session-list]")?.textContent).toContain("Conversa recém-criada"));
    press(input, "ArrowUp");
    expect(input.value).toBe("minha pergunta");
    edit(input, "outro texto");
    press(input, "ArrowUp");
    expect(input.value).toBe("outro texto");
    cleanup();
  });

  it("reconhece a primeira mensagem se a página atualizar entre a admissão e turn_start", async () => {
    location.hash = `#/chat?provider=openai&model=gpt-test&new=1&session=${saved.id}`;
    installBackend({ sessions: [saved], details: { [saved.id]: saved },
      messages: { [saved.id]: [{ role: "user", content: "minha pergunta" }] } });
    const reloaded = await mount();
    expect(reloaded.root.querySelector("[data-chat-messages]")?.textContent).toContain("minha pergunta");
    expect(location.hash).toBe(`#/chat?session=${saved.id}`);
    reloaded.cleanup();
  });

  it("interrompe via Esc, mantém a resposta parcial e reconecta sem reenvio", async () => {
    installBackend();
    const { root, input, socket, cleanup } = await mount();
    submit(root, "pergunta");
    const { session_id } = JSON.parse(socket.sent[0]!);
    const event = (type: string, text = "") => socket.emit("message", {
      data: JSON.stringify({ protocol: 1, session_id, type, text }),
    });
    event("turn_start");
    event("delta", "resposta parcial");
    const menu = document.createElement("button");
    document.body.append(menu);
    menu.focus();
    menu.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(socket.closeCalls).toHaveLength(0);
    document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(socket.closeCalls).toHaveLength(1);
    expect(input.disabled).toBe(true);
    event("delta", "ignorar");
    expect(root.textContent).toContain("resposta parcial");
    expect(root.textContent).toContain("Transmissão interrompida");
    expect(root.textContent).not.toContain("ignorar");
    await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(2));
    const next = FakeSocket.instances[1]!;
    next.emit("open");
    expect(next.sent).toHaveLength(0);
    expect(input.disabled).toBe(false);
    cleanup();
  });

  it("sinaliza entrega incerta antes de turn_start sem reenviar ao reconectar", async () => {
    installBackend();
    const { root, cleanup, input } = await mount();
    submit(root, "não duplicar");
    const stop = root.querySelector<HTMLButtonElement>("[data-chat-stop]")!;
    expect(document.activeElement).toBe(stop);
    stop.click();
    await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(2));
    const next = FakeSocket.instances.at(-1)!;
    next.emit("open");
    expect(input.value).toBe("não duplicar");
    expect(root.querySelector<HTMLElement>("[data-delivery-warning]")!.hidden).toBe(false);
    expect(next.sent).toHaveLength(0);
    cleanup();
  });

  it("preserva Enter virtual e oferece quebra de linha sem impedir o teclado físico", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    installBackend();
    const { root, input, socket, cleanup } = await mount();
    edit(input, "antesdepois");
    input.setSelectionRange(5, 5);
    expect(press(input, "Enter", { code: "Unidentified" })).toBe(true);
    root.querySelector<HTMLButtonElement>("[data-newline]")!.click();
    expect(input.value).toBe("antes\ndepois");
    expect(socket.sent).toHaveLength(0);
    expect(press(input, "Enter", { code: "Enter" })).toBe(false);
    expect(JSON.parse(socket.sent[0]!).content).toBe("antes\ndepois");
    cleanup();
  });

  it("seleciona modelo por provedor, tipo e favorito no rascunho, sem mudar de tela ou padrão", async () => {
    const { requests } = installBackend();
    const { root, input, cleanup } = await mount();
    edit(input, "texto ainda em edição");
    const picker = root.querySelector<HTMLAnchorElement>("[data-change-model]")!;
    expect(picker.getAttribute("role")).toBe("button");
    expect(picker.hash).toContain("#/modelos?");
    picker.dispatchEvent(new KeyboardEvent("keydown", { key: " ", cancelable: true }));
    expect(root.querySelector("dialog")?.open).toBe(true);
    const search = root.querySelector<HTMLInputElement>("[data-model-search]")!;
    const provider = root.querySelector<HTMLSelectElement>("[data-model-provider]")!;
    expect(provider.querySelector('[value="openrouter"]')?.textContent).toContain("requer chave");
    const type = root.querySelector<HTMLSelectElement>("[data-model-type]")!;
    provider.value = "";
    type.value = "paid";
    edit(search, "");
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("Pago · por uso");
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("128.000 tokens");
    expect(root.querySelector('[data-pick-model="openrouter/vendor/model:free"]')).toBeNull();
    provider.value = "openrouter";
    type.value = "free";
    edit(search, "vendor");
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("Vendor Free");
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("Gratuito · requer chave");
    expect(root.querySelector('[data-pick-model="openai/gpt-test"]')).toBeNull();
    root.querySelector<HTMLButtonElement>("[data-favorite]")!.click();
    provider.value = "";
    type.value = "";
    edit(search, "");
    root.querySelector<HTMLInputElement>("[data-model-favorites]")!.click();
    expect(root.querySelectorAll("[data-pick-model]")).toHaveLength(1);
    root.querySelector<HTMLButtonElement>("[data-pick-model]")!.click();
    await vi.waitFor(() => expect(root.querySelector("dialog")?.open).toBe(false));
    expect(location.hash).toContain("#/chat?provider=openrouter&model=");
    expect(input.value).toBe("texto ainda em edição");
    expect(requests.some(({ method, path }) => method === "POST" && path.startsWith("/api/models"))).toBe(false);
    cleanup();
    location.hash = "#/chat";
    const again = await mount();
    expect(again.input.value).toBe("texto ainda em edição");
    press(again.input, "Enter");
    expect(JSON.parse(again.socket.sent[0]!)).toMatchObject({ provider: "openrouter", model: "vendor/model:free",
      parameters: { routing: { data_collection: "deny" } } });
    again.cleanup();
  });

  it("persiste troca de modelo só na conversa, com confirmação do servidor antes do envio", async () => {
    const confirmation = deferred<Response>();
    const { requests } = installBackend({ sessions: [saved], details: { [saved.id]: saved },
      overrides: (path) => path === "/api/models/selection" ? confirmation.promise : undefined,
    });
    const { root, input, cleanup, socket } = await mount();
    edit(input, "continuar");
    root.querySelector<HTMLAnchorElement>("[data-change-model]")!.click();
    root.querySelector<HTMLButtonElement>('[data-pick-model="openrouter/vendor/model:free"]')!.click();
    expect(input.disabled).toBe(true);
    const choice = { scope: "conversation", model: "vendor/model:free", provider: "openrouter" };
    expect(requests.find(({ path }) => path === "/api/models/selection")?.body).toMatchObject(
      { ...choice, session_id: saved.id });
    confirmation.resolve(jsonResponse({ status: "updated", selection: choice }));
    await vi.waitFor(() => expect(input.disabled).toBe(false));
    expect(input.value).toBe("continuar");
    expect(location.hash).toBe(`#/chat?session=${saved.id}`);
    press(input, "Enter");
    expect(JSON.parse(socket.sent[0]!)).toMatchObject({ model: choice.model, session_id: saved.id });
    cleanup();
  });

  it("conserva rascunhos não enviados ao alternar conversas e os limpa ao sair", async () => {
    installBackend();
    const { root, input, cleanup } = await mount();
    const initialHash = location.hash;
    edit(input, "texto privado");
    root.querySelector<HTMLButtonElement>("[data-new-chat]")!.click();
    expect(input.value).toBe("");
    expect(location.hash).not.toBe(initialHash);
    root.querySelector<HTMLButtonElement>("[data-draft-id]")!.click();
    expect(input.value).toBe("texto privado");
    expect(location.hash).toBe(initialHash);
    cleanup();
    sessionStorage.setItem("outro", "preservar");
    clearChatState();
    expect(JSON.stringify(sessionStorage)).not.toContain("texto privado");
    expect(sessionStorage.getItem("outro")).toBe("preservar");
  });

  it("busca gratuitos do OpenRouter sob demanda, sem chave, e conta apenas os modelos elegíveis do catálogo", async () => {
    const discovery = deferred<Response>();
    const fresh = { ...models[1], name: "Modelo novo", id: "vendor/novo" };
    const ineligible = [
      { ...fresh, id: "caro:free", pricing: { request: "0.01" } },
      { ...fresh, id: "incerto", is_free: false },
      { ...fresh, id: "outro", provider: "ollama" },
      { ...fresh, id: "imagem", capabilities: { chat: false } },
      { ...fresh, id: "desconhecido", capabilities: { chat: null } },
      { ...fresh, id: "preview", stability: "preview" },
      { ...fresh, id: "antigo", stability: "deprecated" },
    ];
    let syncing = false;
    const { requests } = installBackend({
      providers: [credentialedProviders[0]!, { ...credentialedProviders[1], configured: false, credential_state: "missing" }],
      overrides: (path) => {
        if (path === "/api/models/refresh") {
          syncing = true;
          return discovery.promise;
        }
        if (path === "/api/models" && syncing) return jsonResponse({ models: [...models, ...ineligible, fresh] });
      },
    });
    const { root, input, cleanup } = await mount();
    edit(input, "rascunho em edição");
    const initialHash = location.hash;
    root.querySelector<HTMLAnchorElement>("[data-change-model]")!.click();
    const search = root.querySelector<HTMLInputElement>("[data-model-search]")!;
    const favorites = root.querySelector<HTMLInputElement>("[data-model-favorites]")!;
    const provider = root.querySelector<HTMLSelectElement>("[data-model-provider]")!;
    const type = root.querySelector<HTMLSelectElement>("[data-model-type]")!;
    const discover = root.querySelector<HTMLButtonElement>("[data-model-discover-free]")!;
    const status = root.querySelector("dialog [role=status]")!;
    const count = root.querySelector("[data-model-count]")!;
    provider.value = "openai";
    type.value = "paid";
    edit(search, "gpt");
    favorites.click();
    expect(syncing).toBe(false);
    expect(root.querySelector("[data-model-free-hint]")?.textContent).toContain("chave do OpenRouter");
    discover.click();
    expect(status.textContent).toContain("Consultando");
    expect(discover.matches(":disabled")).toBe(true);
    expect(requests.find(({ path }) => path === "/api/models/refresh")).toMatchObject({
      method: "POST", body: { provider: "openrouter" },
    });
    discovery.resolve(jsonResponse({ source: "dynamic", models: [...ineligible, fresh] }));
    await vi.waitFor(() => expect(status.textContent).toContain("Catálogo atualizado"));
    expect(provider.value).toBe("openrouter");
    expect(type.value).toBe("free");
    expect(favorites.checked).toBe(false);
    expect(search.value).toBe("");
    const rows = [...root.querySelectorAll<HTMLElement>("[data-pick-model]")];
    expect(rows.map((row) => row.dataset.pickModel)).toEqual(["openrouter/vendor/model:free", "openrouter/vendor/novo"]);
    expect(count.textContent).toBe(`${rows.length} modelos`);
    edit(search, "novo");
    expect(count.textContent).toBe("1 modelo");
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("Modelo novo");
    expect(root.querySelector("[data-model-label]")?.textContent).toBe("GPT Test");
    expect(requests.some(({ path }) => path === "/api/models/selection")).toBe(false);
    expect(input.value).toBe("rascunho em edição");
    expect(location.hash).toBe(initialHash);
    cleanup();
  });

  it("distingue o catálogo local de uma atualização sem gratuitos e de um filtro sem resultados", async () => {
    let source = "cache";
    installBackend({ overrides: (path) => {
      if (path === "/api/models/refresh") return jsonResponse({ source, models: [] });
      if (path === "/api/models" && source === "dynamic") return jsonResponse({ models: [models[0], models[2]] });
    } });
    const { root, cleanup } = await mount();
    root.querySelector<HTMLAnchorElement>("[data-change-model]")!.click();
    const status = root.querySelector("dialog [role=status]")!;
    const list = root.querySelector("[data-model-list]")!;
    const discover = root.querySelector<HTMLButtonElement>("[data-model-discover-free]")!;
    discover.click();
    await vi.waitFor(() => expect(status.textContent).toContain("Catálogo local"));
    expect(list.textContent).toContain("Vendor Free");
    edit(root.querySelector<HTMLInputElement>("[data-model-search]")!, "inexistente");
    expect(list.textContent).toContain("Nenhum modelo corresponde aos filtros");
    source = "dynamic";
    discover.click();
    await vi.waitFor(() => expect(status.textContent).toContain("Catálogo atualizado"));
    expect(list.textContent).toContain("Nenhum modelo gratuito do OpenRouter");
    expect(root.querySelector("[data-model-count]")?.textContent).toBe("0 modelos");
    cleanup();
  });

  it.each(["/api/models/refresh", "/api/models"])("mantém o catálogo e libera nova busca se %s falhar", async (endpoint) => {
    let syncing = false;
    installBackend({ overrides: (path) => {
      if (path === "/api/models/refresh") syncing = true;
      if (syncing && path === endpoint) return jsonResponse({ error: "indisponível" }, 503);
      if (path === "/api/models/refresh") return jsonResponse({ source: "dynamic", models: [] });
    } });
    const { root, cleanup } = await mount();
    root.querySelector<HTMLAnchorElement>("[data-change-model]")!.click();
    const discover = root.querySelector<HTMLButtonElement>("[data-model-discover-free]")!;
    discover.click();
    await vi.waitFor(() => expect(root.querySelector("dialog [role=status]")?.textContent).toContain("Falha ao sincronizar"));
    expect(discover.matches(":disabled")).toBe(false);
    expect(root.querySelector("[data-pick-model]")?.textContent).toContain("Vendor Free");
    expect(root.querySelector("[data-model-count]")?.textContent).toBe("1 modelo");
    cleanup();
  });

  it("sincroniza o catálogo e mantém modelo e texto anteriores se a troca falhar", async () => {
    const fresh = { ...models[1], name: "Modelo novo", id: "vendor/novo" };
    let synced = false;
    const { requests } = installBackend({ sessions: [saved], details: { [saved.id]: saved },
      overrides: (path) => {
        if (path === "/api/models/refresh") {
          synced = true;
          return jsonResponse({ source: "dynamic", models: [fresh] });
        }
        if (path === "/api/models" && synced) return jsonResponse({ models: [...models, fresh] });
        if (path === "/api/models/selection") return jsonResponse({ error: "Modelo indisponível" }, 422);
      },
    });
    const { root, input, cleanup } = await mount();
    edit(input, "rascunho");
    root.querySelector<HTMLAnchorElement>("[data-change-model]")!.click();
    root.querySelector<HTMLButtonElement>("[data-model-refresh]")!.click();
    const added = await vi.waitFor(() => {
      const button = root.querySelector<HTMLButtonElement>('[data-pick-model="openrouter/vendor/novo"]');
      expect(button).not.toBeNull();
      return button!;
    });
    expect(requests.find(({ path }) => path === "/api/models/refresh")?.body).toEqual({ provider: "openrouter" });
    added.click();
    await vi.waitFor(() => expect(root.querySelector("dialog [role=status]")?.textContent).toContain("Modelo indisponível"));
    expect(root.querySelector("[data-model-label]")?.textContent).toBe("GPT Test");
    expect(input.value).toBe("rascunho");
    expect(input.disabled).toBe(false);
    cleanup();
  });

  it("preserva a mensagem de sessão existente se o servidor recusar antes da admissão", async () => {
    installBackend({ sessions: [saved], details: { [saved.id]: saved } });
    const { root, input, cleanup, socket } = await mount();
    edit(input, "  preservar o original  ");
    press(input, "Enter");
    socket.emit("message", { data: JSON.stringify({ type: "turn_error", protocol: 1, session_id: saved.id,
      error: "Falha de admissão" }) });
    expect(input.value).toBe("  preservar o original  ");
    expect(root.querySelector(".k-chat-message--user")).toBeNull();
    expect(input.disabled).toBe(false);
    cleanup();
  });

  it("cria a primeira conversa com UUID v4 quando randomUUID não existe", async () => {
    installBackend();
    vi.stubGlobal("crypto", {
      getRandomValues(bytes: Uint8Array) { bytes.fill(0); return bytes; },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "Olá");

    expect(JSON.parse(socket.sent[0]!)).toEqual({
      web_search: false, tools: true, skills: true,
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      type: "message", protocol: 1,
      session_id: "00000000-0000-4000-8000-000000000000",
      content: "Olá", provider: "openai", model: "gpt-test",
    });
    cleanup();
  });

  it("honra nova conversa e seleção da rota mesmo com histórico existente", async () => {
    location.hash = "#/chat?provider=openrouter&model=vendor%2Fmodel%3Afree&new=1";
    installBackend({
      sessions: [oldSession],
      details: { "existing-session": { ...oldSession, selection: {
        provider: "openai", model: "gpt-test", parameters: {}, reason: "global_default",
      } } },
      messages: { "existing-session": [{ id: "m-old", role: "user", content: "old message", created_at: 1 }] },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const draftHash = location.hash;
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "nova mensagem");

    const sent = JSON.parse(socket.sent[0]!);
    expect(sent.session_id).not.toBe("existing-session");
    expect(sent.provider).toBe("openrouter");
    expect(sent.model).toBe("vendor/model:free");
    expect(root.querySelector("[data-chat-messages]")!.textContent).not.toContain("old message");
    expect(draftHash).toContain("new=1");
    expect(draftHash).toContain(`session=${encodeURIComponent(sent.session_id)}`);
    expect(location.hash).toBe(draftHash);
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_start", session_id: sent.session_id,
      provider: "openrouter", model: "vendor/model:free", selection_reason: "message_override",
    }) });
    expect(location.hash).toBe(`#/chat?session=${encodeURIComponent(sent.session_id)}`);
    cleanup();
  });

  it("preserva o rascunho quando a admissão falha antes de turn_start", async () => {
    location.hash = "#/chat?provider=openrouter&model=vendor%2Fmodel%3Afree&new=1";
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const draftHash = location.hash;
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "mensagem que precisa ser recuperada");
    const sessionId = JSON.parse(socket.sent[0]!).session_id;
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_error", session_id: sessionId,
      error: "não foi possível admitir o turno", error_kind: "persistence", retryable: true,
    }) });

    expect(location.hash).toBe(draftHash);
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.value)
      .toBe("mensagem que precisa ser recuperada");
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    cleanup();
  });

  it("mantém a mensagem do rascunho disponível se o socket desconecta antes de turn_start", async () => {
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const draftHash = location.hash;
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "mensagem preservada na desconexão");
    socket.emit("close", { code: 1006 });

    expect(location.hash).toBe(draftHash);
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.value)
      .toBe("mensagem preservada na desconexão");
    cleanup();
  });

  it("restaura a seleção persistida da conversa existente", async () => {
    location.hash = "#/chat?session=existing-session";
    installBackend({
      sessions: [oldSession],
      details: { "existing-session": { ...oldSession, selection: {
        provider: "openrouter", model: "vendor/model:free",
        parameters: { temperature: 0.25 }, reason: "conversation_override",
      } } },
      messages: { "existing-session": [{ id: "m-old", role: "assistant", content: "histórico", created_at: 1 }] },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "continue");

    expect(JSON.parse(socket.sent[0]!)).toEqual({
      web_search: false, tools: false, skills: false,
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      type: "message", protocol: 1, session_id: "existing-session", content: "continue",
      provider: "openrouter", model: "vendor/model:free", parameters: { temperature: 0.25 },
    });
    expect(root.textContent).toContain("histórico");
    cleanup();
  });

  it("aplica uma troca à conversa atual sem alterar o padrão global", async () => {
    location.hash = "#/modelos?session=existing-session";
    const backend = installBackend({ details: { "existing-session": { ...oldSession,
      selection: { provider: "openai", model: "gpt-test", parameters: {} },
    } } });
    const root = document.createElement("main");
    await modelosView(root, {}, { signal: new AbortController().signal });
    root.querySelector<HTMLButtonElement>(
      '[data-choose-model="openrouter/vendor/model:free"]',
    )!.click();

    await vi.waitFor(() => expect(root.querySelector<HTMLButtonElement>("[data-apply-model]")!.disabled).toBe(false));

    root.querySelector<HTMLButtonElement>("[data-apply-model]")!.click();
    await flush();

    const writes = backend.requests.filter((request) => request.path === "/api/models/selection");
    expect(writes).toEqual([{ path: "/api/models/selection", method: "POST", body: {
      provider: "openrouter", model: "vendor/model:free", scope: "conversation",
      session_id: "existing-session",
      profile: "",
      parameters: { routing: { data_collection: "deny", require_parameters: true, allow_fallbacks: true } },
    } }]);
    expect(writes[0]!.body.scope).not.toBe("global");
  });

  it("mantém a seleção de um rascunho na rota sem fingir que a sessão existe", async () => {
    location.hash = "#/modelos?session=draft-1&provider=openai&model=gpt-test&new=1";
    const backend = installBackend();
    const root = document.createElement("main");
    await modelosView(root, {}, { signal: new AbortController().signal });
    root.querySelector<HTMLButtonElement>(
      '[data-choose-model="openrouter/vendor/model:free"]',
    )!.click();

    root.querySelector<HTMLButtonElement>("[data-apply-model]")!.click();
    await flush();

    expect(backend.requests.some((request) => request.path === "/api/models/selection")).toBe(false);
    expect(location.hash).toBe(
      "#/chat?provider=openrouter&model=vendor%2Fmodel%3Afree&new=1&session=draft-1",
    );
  });

  it("bloqueia o provider selecionado indisponível mesmo se outro estiver configurado", async () => {
    location.hash = "#/chat?provider=openai&model=gpt-test&new=1";
    installBackend({ providers: [
      { ...credentialedProviders[0], configured: false, credential_state: "missing" },
      { id: "ollama", provider: "ollama", name: "Ollama", auth_methods: [],
        requires_credential: false, configured: true, credential_state: "not_required" },
    ] });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    FakeSocket.instances[0]!.emit("open");

    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(true);
    expect(root.querySelector("[data-chat-readiness]")!.textContent).toContain("openai");
    cleanup();
  });

  it("permite repetir a descoberta do Ollama após falha", async () => {
    location.hash = "#/chat?provider=ollama&model=llama-test&new=1";
    const backend = installBackend({
      providers: [{ id: "ollama", provider: "ollama", name: "Ollama", auth_methods: [],
        requires_credential: false, configured: true, credential_state: "not_required" }],
      probeResults: [
        { provider: "ollama", connected: false, state: "unavailable", message: "Ollama offline." },
        { provider: "ollama", connected: true, state: "available", message: "Ollama conectado." },
      ],
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    FakeSocket.instances[0]!.emit("open");

    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(true);
    expect(root.querySelector("[data-chat-readiness]")!.textContent).toContain("Ollama offline");
    root.querySelector<HTMLButtonElement>("[data-chat-retry]")!.click();
    await vi.waitFor(() => {
      expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    });

    expect(root.querySelector("[data-chat-readiness]")!.textContent).toContain("Ollama conectado");
    expect(backend.requests.filter((request) => request.path === "/api/providers/ollama/test"))
      .toHaveLength(2);
    cleanup();
  });

  it("mantém o compositor bloqueado enquanto outra conversa carrega e ignora a descoberta anterior", async () => {
    location.hash = "#/chat?provider=openai&model=gpt-test&new=1";
    const ollamaSession = { ...oldSession, id: "ollama-session", title: "Ollama" };
    const routerSession = { ...oldSession, id: "router-session", title: "OpenRouter" };
    const ollamaProbe = deferred<JsonRecord>();
    const routerHistory = deferred<Response>();
    installBackend({
      providers: [
        ...credentialedProviders,
        { id: "ollama", provider: "ollama", name: "Ollama", auth_methods: [],
          requires_credential: false, configured: true, credential_state: "not_required" },
      ],
      sessions: [ollamaSession, routerSession],
      details: {
        "ollama-session": { ...ollamaSession, selection: { provider: "ollama", model: "llama-test",
          parameters: {}, reason: "conversation_override" } },
        "router-session": { ...routerSession, selection: { provider: "openrouter",
          model: "vendor/model:free", parameters: {}, reason: "conversation_override" } },
      },
      probeResults: [ollamaProbe.promise],
      overrides: (path) => path === "/api/sessions/router-session/messages"
        ? routerHistory.promise : undefined,
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    root.querySelector<HTMLButtonElement>('[data-session-id="ollama-session"]')!.click();
    await vi.waitFor(() => {
      expect(root.querySelector("[data-chat-readiness]")!.textContent).toContain("Testando conexão");
    });
    root.querySelector<HTMLButtonElement>('[data-session-id="router-session"]')!.click();
    ollamaProbe.resolve({ provider: "ollama", connected: true, state: "available" });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(true);
    submit(root, "não enviar para Ollama");
    expect(socket.sent).toHaveLength(0);

    routerHistory.resolve(jsonResponse({
      session_id: "router-session", execution_kind: "model",
      messages: [{ id: "router-history", role: "assistant", content: "histórico B", created_at: 2 }],
    }));
    await vi.waitFor(() => {
      expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    });
    submit(root, "mensagem B");

    expect(JSON.parse(socket.sent[0]!)).toMatchObject({
      session_id: "router-session", provider: "openrouter", model: "vendor/model:free",
    });
    expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("histórico B");
    cleanup();
  });

  it("recupera a conversa atual quando o carregamento de outra sessão falha", async () => {
    location.hash = "#/chat?provider=openai&model=gpt-test&new=1";
    const brokenSession = { ...oldSession, id: "broken-session", title: "Quebrada" };
    installBackend({
      sessions: [brokenSession],
      details: { "broken-session": { ...brokenSession, selection: {
        provider: "openrouter", model: "vendor/model:free",
        parameters: {}, reason: "conversation_override",
      } } },
      overrides: (path) => path === "/api/sessions/broken-session/messages"
        ? jsonResponse({ error: "falha ao carregar histórico" }, 500) : undefined,
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const originalHash = location.hash;
    FakeSocket.instances[0]!.emit("open");

    root.querySelector<HTMLButtonElement>('[data-session-id="broken-session"]')!.click();

    await vi.waitFor(() => {
      expect(root.querySelector("[data-chat-status]")!.textContent).toContain("falha ao carregar histórico");
      expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    });
    expect(location.hash).toBe(originalHash);
    cleanup();
  });

  it("bloqueia envio após falha inicial e recarrega a seleção persistida no retry", async () => {
    location.hash = "#/chat?session=existing-session";
    let detailAttempts = 0;
    installBackend({
      sessions: [oldSession],
      details: { "existing-session": { ...oldSession, selection: {
        provider: "openrouter", model: "vendor/model:free",
        parameters: { temperature: 0.3 }, reason: "conversation_override",
      } } },
      messages: { "existing-session": [
        { id: "persisted", role: "assistant", content: "histórico recuperado", created_at: 1 },
      ] },
      overrides: (path) => {
        if (path === "/api/sessions/existing-session" && detailAttempts++ === 0) {
          return jsonResponse({ error: "falha ao carregar seleção persistida" }, 500);
        }
        return undefined;
      },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    expect(root.querySelector("[data-chat-status]")!.textContent)
      .toContain("falha ao carregar seleção persistida");
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(true);
    submit(root, "não usar o padrão global");
    expect(socket.sent).toHaveLength(0);

    root.querySelector<HTMLButtonElement>("[data-chat-retry]")!.click();
    await vi.waitFor(() => {
      expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
      expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("histórico recuperado");
    });
    submit(root, "usar o override persistido");

    expect(JSON.parse(socket.sent[0]!)).toEqual({
      web_search: false, tools: false, skills: false,
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      type: "message", protocol: 1, session_id: "existing-session",
      content: "usar o override persistido", provider: "openrouter",
      model: "vendor/model:free", parameters: { temperature: 0.3 },
    });
    cleanup();
  });

  it("atualiza preço e capacidades junto com a seleção da conversa", async () => {
    location.hash = "#/chat?provider=openai&model=gpt-test&new=1";
    const routerSession = { ...oldSession, id: "router-session", title: "OpenRouter" };
    installBackend({
      sessions: [routerSession],
      details: { "router-session": { ...routerSession, selection: {
        provider: "openrouter", model: "vendor/model:free",
        parameters: {}, reason: "conversation_override",
      } } },
      messages: { "router-session": [] },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    FakeSocket.instances[0]!.emit("open");

    root.querySelector<HTMLButtonElement>('[data-session-id="router-session"]')!.click();
    await vi.waitFor(() => {
      expect(location.hash).toBe("#/chat?session=router-session");
    });

    const context = root.querySelector(".k-chat__context")!;
    expect(context.textContent).toContain("Vendor Free");
    expect(context.textContent).toContain("Gratuito");
    expect(context.textContent).toContain("Chat");
    expect(context.textContent).not.toContain("Conforme catálogo");
    expect(context.textContent).not.toContain("Ferramentas");
    cleanup();
  });

  it("não sobrescreve outra rota se as APIs iniciais terminarem após abort", async () => {
    const providers = deferred<Response>();
    installBackend({ overrides: (path) => path === "/api/providers" ? providers.promise : undefined });
    const controller = new AbortController();
    const root = document.createElement("main");
    const mounting = chatView(root, {}, { signal: controller.signal });
    await flush();
    controller.abort();
    root.innerHTML = "<p>outra rota</p>";
    providers.resolve(jsonResponse({ providers: credentialedProviders }));

    const cleanup = await mounting;

    expect(root.textContent).toBe("outra rota");
    expect(FakeSocket.instances).toHaveLength(0);
    cleanup();
  });

  it("descarta histórico atrasado depois da troca de rota", async () => {
    location.hash = "#/chat?session=existing-session";
    const history = deferred<Response>();
    installBackend({
      sessions: [oldSession],
      details: { "existing-session": { ...oldSession, selection: {
        provider: "openai", model: "gpt-test", parameters: {}, reason: "global_default",
      } } },
      overrides: (path) => path.endsWith("/messages") ? history.promise : undefined,
    });
    const controller = new AbortController();
    const root = document.createElement("main");
    const mounting = chatView(root, {}, { signal: controller.signal });
    await flush();
    controller.abort();
    root.innerHTML = "<p>outra rota</p>";
    history.resolve(jsonResponse({ session_id: "existing-session", execution_kind: "model",
      messages: [{ id: "late", role: "user", content: "atrasada", created_at: 1 }] }));

    const cleanup = await mounting;

    expect(root.textContent).toBe("outra rota");
    expect(FakeSocket.instances).toHaveLength(0);
    cleanup();
  });

  it("descarta descoberta atrasada depois da troca de rota", async () => {
    location.hash = "#/chat?provider=ollama&model=llama-test&new=1";
    const probe = deferred<JsonRecord>();
    installBackend({
      providers: [{ id: "ollama", provider: "ollama", name: "Ollama", auth_methods: [],
        requires_credential: false, configured: true, credential_state: "not_required" }],
      probeResults: [probe.promise],
    });
    const controller = new AbortController();
    const root = document.createElement("main");
    const mounting = chatView(root, {}, { signal: controller.signal });
    await flush();
    controller.abort();
    root.innerHTML = "<p>outra rota</p>";
    probe.resolve({ provider: "ollama", connected: true, state: "available" });

    const cleanup = await mounting;

    expect(root.textContent).toBe("outra rota");
    expect(FakeSocket.instances).toHaveLength(0);
    cleanup();
  });

  it("fecha o socket, cancela o frame e ignora eventos tardios no cleanup", async () => {
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");
    submit(root, "pergunta");
    socket.emit("message", { data: JSON.stringify({ protocol: 1, type: "delta", text: "parcial" }) });

    cleanup();
    socket.emit("message", { data: JSON.stringify({ protocol: 1, type: "delta", text: "tardia" }) });
    for (const callback of frames.values()) callback(0);

    expect(socket.closeCalls).toEqual([[1000, "view closed"]]);
    expect(frames.size).toBe(0);
    expect(root.textContent).not.toContain("parcial");
    expect(root.textContent).not.toContain("tardia");
  });

  it("não renderiza a resposta concluída na conversa criada em seguida", async () => {
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");
    submit(root, "pergunta antiga");
    const firstSession = JSON.parse(socket.sent[0]!).session_id;
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_start", session_id: firstSession,
      provider: "openai", model: "gpt-test", selection_reason: "message_override",
    }) });
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "delta", session_id: firstSession, text: "resposta antiga",
    }) });
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_end", session_id: firstSession, finish_reason: "stop",
    }) });

    root.querySelector<HTMLButtonElement>("[data-new-chat]")!.click();
    for (const callback of [...frames.values()]) callback(0);

    expect(root.querySelector("[data-chat-messages]")!.textContent).not.toContain("resposta antiga");
    cleanup();
  });

  it("ignora eventos tardios da sessão anterior depois de criar outra conversa", async () => {
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");
    submit(root, "pergunta antiga");
    const firstSession = JSON.parse(socket.sent[0]!).session_id;
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_start", session_id: firstSession,
      provider: "openai", model: "gpt-test", selection_reason: "message_override",
    }) });
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_end", session_id: firstSession, finish_reason: "stop",
    }) });
    root.querySelector<HTMLButtonElement>("[data-new-chat]")!.click();

    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "delta", session_id: firstSession, text: "evento atrasado",
    }) });

    expect(root.querySelector("[data-chat-messages]")!.textContent).not.toContain("evento atrasado");
    cleanup();
  });

  it("materializa a resposta concluída antes de aceitar o próximo envio", async () => {
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
    installBackend();
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");
    submit(root, "primeira pergunta");
    const firstSession = JSON.parse(socket.sent[0]!).session_id;
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_start", session_id: firstSession,
      provider: "openai", model: "gpt-test", selection_reason: "message_override",
    }) });
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "delta", session_id: firstSession, text: "primeira resposta",
    }) });
    socket.emit("message", { data: JSON.stringify({
      protocol: 1, type: "turn_end", session_id: firstSession, finish_reason: "stop",
    }) });

    submit(root, "segunda pergunta");

    expect(socket.sent).toHaveLength(2);
    expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("primeira resposta");
    cleanup();
  });

  it("impede envio duplicado e troca de sessão durante um turno aceito", async () => {
    location.hash = "#/chat?session=existing-session";
    const second = { ...oldSession, id: "second-session", title: "Segunda" };
    const backend = installBackend({
      sessions: [oldSession, second],
      details: {
        "existing-session": { ...oldSession, selection: { provider: "openai", model: "gpt-test",
          parameters: {}, reason: "global_default" } },
        "second-session": { ...second, selection: { provider: "openrouter", model: "vendor/model:free",
          parameters: {}, reason: "conversation_override" } },
      },
      messages: { "existing-session": [], "second-session": [
        { id: "second-message", role: "user", content: "não carregar", created_at: 2 },
      ] },
    });
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    const socket = FakeSocket.instances[0]!;
    socket.emit("open");

    submit(root, "primeira");
    submit(root, "duplicada");
    root.querySelector<HTMLButtonElement>('[data-session-id="second-session"]')!.click();
    root.querySelector<HTMLButtonElement>("[data-new-chat]")!.click();

    expect(socket.sent).toHaveLength(1);
    expect(location.hash).toBe("#/chat?session=existing-session");
    expect(root.textContent).not.toContain("não carregar");
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(true);
    expect(backend.requests.some((request) => request.path.includes("second-session/messages")))
      .toBe(false);

    socket.emit("message", { data: JSON.stringify({ protocol: 1, type: "turn_end", finish_reason: "stop" }) });
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    cleanup();
  });
});

describe("menu de ações da conversa", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    localStorage.clear();
    sessionStorage.clear();
    location.hash = "#/chat";
    FakeSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const detail = (session: JsonRecord) => ({ ...session, selection: {
    provider: "openai", model: "gpt-test", parameters: {}, reason: "global_default",
  } });

  const mountExisting = async (options: BackendOptions) => {
    location.hash = "#/chat?session=existing-session";
    const backend = installBackend(options);
    const root = document.createElement("main");
    const cleanup = await chatView(root, {}, { signal: new AbortController().signal });
    FakeSocket.instances[0]!.emit("open");
    return { root, cleanup, backend };
  };

  it("mostra as ações apenas nas conversas comuns, sem runtime ou protegidas", async () => {
    const runtimeSession = { ...oldSession, id: "runtime-1", title: "Sessão Codex",
      execution_kind: "agent_runtime", runtime_state: "ready" };
    const { root, cleanup } = await mountExisting({
      sessions: [oldSession, runtimeSession, { ...oldSession, id: "protected_oculta", pinned: true }],
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [] },
    });
    const menus = root.querySelectorAll("[data-session-menu]");
    expect(menus).toHaveLength(1);
    expect(menus[0]!.getAttribute("data-session-menu")).toBe("existing-session");
    expect([...root.querySelectorAll("[data-menu-action]")].map((b) => b.textContent))
      .toEqual(expect.arrayContaining(["Fixar", "Renomear", "Compartilhar", "Exportar…", "Arquivar", "Excluir"]));
    cleanup();
  });

  describe("organização do histórico", () => {
    const pasta = 'A&B <img src=x>';
    const target = { ...oldSession, id: "target", title: "Plano", folder: pasta, favorite: true };
    async function abrir(overrides?: BackendOptions["overrides"]) {
      const app = await mountExisting({
        details: { [oldSession.id]: detail(oldSession) },
        messages: { [oldSession.id]: [] },
        overrides: (path, method, init) => overrides?.(path, method, init) ??
          (path.startsWith("/api/sessions?") ? jsonResponse({ sessions: [target, oldSession], folders: [pasta] }) : undefined),
      });
      document.body.append(app.root);
      const action = app.root.querySelector<HTMLButtonElement>('[data-session-menu="target"] [data-menu-action="organize"]');
      expect(action).not.toBeNull();
      action!.click();
      const dialog = app.root.querySelector<HTMLDialogElement>("dialog[open]")!;
      const folder = dialog.querySelector<HTMLInputElement>('[name="folder"]')!;
      const favorite = dialog.querySelector<HTMLInputElement>('[name="favorite"]')!;
      const save = dialog.querySelector<HTMLButtonElement>('[type="submit"]')!;
      return { ...app, dialog, folder, favorite, save };
    }

    it("escapa nomes e cancela sem escrever", async () => {
      const { root, folder, favorite, dialog, backend, cleanup } = await abrir();
      expect(folder.value).toBe(pasta);
      expect(favorite.checked).toBe(true);
      expect(root.querySelector("img")).toBeNull();
      expect(root.querySelector("[data-session-folder]")!.textContent).toContain(pasta);
      dialog.querySelector<HTMLButtonElement>("[data-organize-cancel]")!.click();
      expect(dialog.open).toBe(false);
      expect(backend.requests.some(r => r.method === "PATCH")).toBe(false);
      cleanup();
    });

    it("envia só o campo alterado e conserva a confirmação se a releitura falhar", async () => {
      let saved = false;
      const { root, folder, dialog, save, backend, cleanup } = await abrir((path, method) => {
        if (method === "PATCH") {
          saved = true;
          return jsonResponse({ ...target, folder: "Casa" });
        }
        if (saved && path.startsWith("/api/sessions?")) return jsonResponse({ error: "Falhou" }, 503);
      });
      folder.value = " Casa ";
      save.click();
      await vi.waitFor(() => expect(dialog.open).toBe(false));
      expect(backend.requests.filter(r => r.method === "PATCH")).toEqual([
        { path: "/api/sessions/target", method: "PATCH", body: { folder: "Casa" } },
      ]);
      await vi.waitFor(() => expect(root.querySelector('[data-session-id="target"]')!.textContent).toContain("Casa"));
      expect(root.querySelector("[data-history-notice]")!.textContent).toContain("Falhou");
      cleanup();
    });

    it.each([{ ...target, id: "outro", favorite: false }, target])("mantém o diálogo se a confirmação divergir", async response => {
      const { favorite, dialog, save, cleanup } = await abrir((_, method) =>
        method === "PATCH" ? jsonResponse(response) : undefined);
      favorite.click();
      save.click();
      await vi.waitFor(() => expect(dialog.querySelector("[role=status]")!.textContent).toMatch(/não confirmou/i));
      expect(save.disabled).toBe(false);
      expect(dialog.open).toBe(true);
      cleanup();
      expect(dialog.open).toBe(false);
    });

    it("restaura os filtros da lista visível se a consulta falhar", async () => {
      const { root, dialog, cleanup } = await abrir(path => {
        if (path.includes("favorite=true")) return jsonResponse({ error: "Falha de consulta" }, 503);
        if (path.includes("folder=")) return jsonResponse({ sessions: [target], folders: [pasta] });
      });
      dialog.close();
      const folder = root.querySelector<HTMLSelectElement>("[data-session-folder]")!;
      const favorites = root.querySelector<HTMLButtonElement>("[data-session-favorites]")!;
      folder.value = pasta;
      folder.dispatchEvent(new Event("change"));
      await vi.waitFor(() => expect(root.querySelectorAll("[data-session-id]")).toHaveLength(1));
      favorites.click();
      await vi.waitFor(() => expect(root.querySelector("[data-history-notice]")!.textContent).toContain("Falha de consulta"));
      expect(favorites.getAttribute("aria-pressed")).toBe("false");
      expect(folder.value).toBe(pasta);
      expect(root.querySelector('[data-session-id="target"]')).not.toBeNull();
      cleanup();
    });

    it("impede reenvio enquanto salva e permite repetir após erro HTTP", async () => {
      const patch = deferred<Response>();
      const { root, favorite, dialog, save, backend, cleanup } = await abrir((_, method) =>
        method === "PATCH" ? patch.promise : undefined);
      favorite.click();
      save.click();
      save.click();
      expect(save.disabled).toBe(true);
      expect(backend.requests.filter(r => r.method === "PATCH").map(r => r.body)).toEqual([{ favorite: false }]);
      patch.resolve(jsonResponse({ error: "Falha ao gravar" }, 503));
      await vi.waitFor(() => expect(save.disabled).toBe(false));
      expect(favorite.checked).toBe(false);
      expect(dialog.querySelector("[role=status]")!.textContent).toContain("Falha ao gravar");
      expect(root.querySelector('[data-session-id="target"]')!.textContent).toContain("favorita");
      cleanup();
    });

    it("combina favoritos, pasta, busca e paginação sem misturar resultados", async () => {
      const { root, dialog, cleanup } = await abrir((path) => {
        if (!path.startsWith("/api/sessions?")) return;
        const query = new URL(path, location.href).searchParams;
        if (query.get("folder") !== pasta || query.get("favorite") !== "true" || query.get("q") !== "Plano") return;
        return jsonResponse({ sessions: [{ ...target, id: query.has("offset") ? "outra" : "achada" }],
          folders: [pasta], has_more: !query.has("offset") });
      });
      dialog.close();
      const folder = root.querySelector<HTMLSelectElement>("[data-session-folder]")!;
      const search = root.querySelector<HTMLInputElement>("[data-session-search]")!;
      search.value = "Plano";
      search.dispatchEvent(new Event("input"));
      folder.options[2]!.selected = true;
      folder.dispatchEvent(new Event("change"));
      root.querySelector<HTMLButtonElement>("[data-session-favorites]")!.click();
      const more = root.querySelector<HTMLButtonElement>("[data-session-more]")!;
      await vi.waitFor(() => expect(more.hidden).toBe(false));
      more.click();
      await vi.waitFor(() => expect(root.querySelector('[data-session-id="outra"]')).not.toBeNull());
      expect(root.querySelector('[data-session-id="achada"]')).not.toBeNull();
      expect(root.querySelector('[data-session-id="target"]')).toBeNull();
      cleanup();
    });
  });

  describe("exportação pelo histórico", () => {
    const target = { ...oldSession, id: "target", title: "Plano <semanal>" };
    const confirmed = detail({ ...target, title: "Plano atualizado" });
    const messages = [
      { role: "user", content: "Primeira linha\nSegunda linha" },
      { role: "tool", tool_name: "consulta", content: { resultado: "olá" } },
    ];
    const payload = { session_id: target.id, execution_kind: "model", messages };

    async function openExport(overrides?: BackendOptions["overrides"]) {
      const { root, cleanup, backend } = await mountExisting({
        sessions: [oldSession, target], details: { [oldSession.id]: detail(oldSession), target: confirmed },
        messages: { [oldSession.id]: [{ role: "assistant", content: "Conversa ativa" }], target: messages },
        overrides,
      });
      document.body.append(root);
      const downloads: string[] = [];
      const createUrl = vi.fn((_blob: Blob) => "blob:export");
      const revokeUrl = vi.fn();
      vi.stubGlobal("URL", class extends URL {
        static createObjectURL = createUrl;
        static revokeObjectURL = revokeUrl;
      });
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
        downloads.push(this.download);
      });
      const input = root.querySelector("textarea")!;
      input.value = "Rascunho local";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      const menu = root.querySelector<HTMLDetailsElement>('[data-session-menu="target"]')!;
      menu.querySelector("summary")!.click();
      menu.querySelector<HTMLButtonElement>('[data-menu-action="export"]')!.click();
      const dialog = root.querySelector<HTMLDialogElement>("dialog[open]")!;
      expect(dialog.textContent).toContain(target.title);
      const json = dialog.querySelector<HTMLButtonElement>("[data-exportar-sessao]")!;
      const markdown = dialog.querySelector<HTMLButtonElement>("[data-exportar-markdown]")!;
      return { root, cleanup, backend, downloads, createUrl, revokeUrl, input, dialog, json, markdown };
    }

    it.each(["json", "md"])("baixa o %s confirmado da outra conversa sem trocar de sessão", async (extension) => {
      const { root, cleanup, downloads, createUrl, revokeUrl, input, dialog, json, markdown } = await openExport();
      (extension === "json" ? json : markdown).click();
      await vi.waitFor(() => expect(revokeUrl).toHaveBeenCalledWith("blob:export"));
      expect(downloads).toEqual([`kairos-session-target.${extension}`]);
      const reader = new FileReader();
      const content = await new Promise<string>((resolve, reject) => {
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsText(createUrl.mock.calls[0]![0]);
      });
      if (extension === "json") {
        expect(JSON.parse(content)).toEqual({ session: confirmed, messages });
      } else {
        expect(content).toContain("# Plano atualizado");
        expect(content).toContain("Primeira linha\nSegunda linha");
        expect(content).toContain("## tool (consulta)");
        expect(content).toContain(JSON.stringify(messages[1]!.content, null, 2));
        expect(content).not.toContain("Conversa ativa");
        expect(content).not.toContain(input.value);
      }
      expect(dialog.open).toBe(false);
      expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("Conversa ativa");
      expect(location.hash).toBe("#/chat?session=existing-session");
      expect(input.value).toBe("Rascunho local");
      cleanup();
    });

    it.each([
      ["detalhe de outra sessão", { ...confirmed, id: "outra" }, payload],
      ["sessão arquivada", { ...confirmed, archived: true }, payload],
      ["sessão runtime", { ...confirmed, execution_kind: "agent_runtime" }, payload],
      ["transcrição sem ID", confirmed, { messages, execution_kind: "model" }],
      ["transcrição de outra sessão", confirmed, { ...payload, session_id: "outra" }],
      ["transcrição runtime", confirmed, { ...payload, execution_kind: "agent_runtime" }],
      ["mensagens inválidas", confirmed, { ...payload, messages: {} }],
    ] as const)("recusa %s e libera nova tentativa", async (_, session, transcript) => {
      const { cleanup, dialog, json, markdown, createUrl } = await openExport((path) => {
        if (path === "/api/sessions/target") return jsonResponse(session);
        if (path === "/api/sessions/target/messages") return jsonResponse(transcript);
      });
      json.click();
      await vi.waitFor(() => expect(dialog.textContent).toContain("Não foi possível exportar"));
      expect(createUrl).not.toHaveBeenCalled();
      expect(json.disabled || markdown.disabled).toBe(false);
      cleanup();
    });

    it("tenta novamente após erro HTTP sem baixar em duplicidade", async () => {
      let failed = false;
      const { cleanup, dialog, markdown, json, downloads } = await openExport((path) => {
        if (path === "/api/sessions/target/messages" && !failed) {
          failed = true;
          return jsonResponse({ error: "indisponível" }, 503);
        }
      });
      markdown.click();
      await vi.waitFor(() => expect(dialog.textContent).toContain("indisponível"));
      expect(downloads).toEqual([]);
      json.click();
      markdown.click();
      await vi.waitFor(() => expect(downloads).toEqual(["kairos-session-target.json"]));
      cleanup();
    });

    it.each(["cancelar", "sair do Chat"])("descarta a resposta tardia ao %s", async (action) => {
      const pending = deferred<Response>();
      let signal: AbortSignal | null | undefined;
      const { cleanup, dialog, json, markdown, createUrl } = await openExport((path, _, init) => {
        if (path === "/api/sessions/target/messages") {
          signal = init?.signal;
          return pending.promise;
        }
      });
      markdown.click();
      expect(json.disabled && markdown.disabled).toBe(true);
      if (action === "cancelar") dialog.querySelector<HTMLButtonElement>("[data-export-cancel]")!.click();
      else cleanup();
      expect(signal?.aborted).toBe(true);
      const response = jsonResponse(payload);
      pending.resolve(response);
      await vi.waitFor(() => expect(response.bodyUsed).toBe(true));
      expect(createUrl).not.toHaveBeenCalled();
      expect(dialog.open).toBe(false);
      cleanup();
    });
  });

  it("fixa e desafixa outra conversa na ordem do servidor, preservando conversa, foco e rascunho", async () => {
    const target = { ...oldSession, id: "target", title: "Relatório" };
    const first = { ...oldSession, id: "first", title: "Prioridade", pinned: true };
    const patch = deferred<Response>();
    let sessions = [first, oldSession, target];
    const { root, cleanup, backend } = await mountExisting({
      details: { [oldSession.id]: detail(oldSession) },
      messages: { [oldSession.id]: [{ id: "m", role: "assistant", content: "Histórico original", created_at: 1 }] },
      overrides: (path, method) => {
        if (path.startsWith("/api/sessions?")) return jsonResponse({ sessions });
        if (path === "/api/sessions/target" && method === "PATCH") {
          if (!sessions[1]!.pinned) return patch.promise;
          sessions = [first, oldSession, target];
          return jsonResponse(target);
        }
      },
    });
    document.body.append(root);
    const input = root.querySelector("textarea")!;
    input.value = "texto ainda não enviado";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    const summary = () => root.querySelector<HTMLElement>('[data-session-menu="target"] summary')!;
    const action = () => root.querySelector<HTMLButtonElement>('[data-session-menu="target"] [data-menu-action="pin"]')!;
    const row = () => root.querySelector<HTMLButtonElement>('[data-session-id="target"]')!;
    const order = () => [...root.querySelectorAll<HTMLElement>("[data-session-id]")].map((el) => el.dataset.sessionId);
    summary().click();
    action().focus();
    action().click();
    expect(action().disabled).toBe(true);
    action().click();
    expect(row().dataset.pinned).toBe("false");
    const pinned = { ...target, pinned: true };
    sessions = [first, pinned, oldSession];
    patch.resolve(jsonResponse(pinned));
    await vi.waitFor(() => expect(action().textContent).toBe("Desafixar"));
    expect(order()).toEqual(sessions.map((session) => session.id));
    expect(row().dataset.pinned).toBe("true");
    expect(row().textContent).toContain("fixada");
    expect(document.activeElement).toBe(summary());
    expect(summary().closest("details")!.open).toBe(false);
    summary().click();
    action().click();
    input.focus();
    await vi.waitFor(() => expect(action().textContent).toBe("Fixar"));
    expect(order()).toEqual(sessions.map((session) => session.id));
    expect(row().dataset.pinned).toBe("false");
    expect(row().textContent).not.toContain("fixada");
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe("texto ainda não enviado");
    expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("Histórico original");
    expect(root.querySelector('[aria-current="true"][data-session-id]')!.getAttribute("data-session-id")).toBe(oldSession.id);
    expect(location.hash).toBe("#/chat?session=existing-session");
    expect(backend.requests.filter(({ method }) => method === "PATCH")).toEqual([
      { path: "/api/sessions/target", method: "PATCH", body: { pinned: true } },
      { path: "/api/sessions/target", method: "PATCH", body: { pinned: false } },
    ]);
    cleanup();
  });

  it.each([
    ["erro HTTP", { error: "falha" }, 500],
    ["outra sessão", { id: "outra", pinned: true }, 200],
    ["estado divergente", { id: oldSession.id, pinned: false }, 200],
    ["estado ausente", { id: oldSession.id }, 200],
  ] as const)("avisa e libera nova tentativa sem marcar a conversa como fixada em caso de %s", async (_, body, status) => {
    const { root, cleanup } = await mountExisting({
      sessions: [oldSession], details: { [oldSession.id]: detail(oldSession) },
      overrides: (_, method) => method === "PATCH" ? jsonResponse(body, status) : undefined,
    });
    const pin = () => root.querySelector<HTMLButtonElement>('[data-menu-action="pin"]')!;
    pin().click();
    await vi.waitFor(() => expect(root.querySelector("[data-history-notice]")!.textContent).toMatch(/não foi possível fixar/i));
    expect(pin().disabled).toBe(false);
    expect(pin().textContent).toBe("Fixar");
    expect(root.querySelector("[data-session-id]")!.getAttribute("data-pinned")).toBe("false");
    cleanup();
  });

  it("mantém a alteração confirmada e informa a falha ao recarregar a ordem no servidor", async () => {
    let confirmed = false;
    const { root, cleanup } = await mountExisting({
      sessions: [oldSession], details: { [oldSession.id]: detail(oldSession) },
      overrides: (path, method) => {
        if (method === "PATCH") {
          confirmed = true;
          return jsonResponse({ ...oldSession, pinned: true });
        }
        if (confirmed && path.startsWith("/api/sessions?")) return jsonResponse({ error: "Histórico indisponível" }, 503);
      },
    });
    root.querySelector<HTMLButtonElement>('[data-menu-action="pin"]')!.click();
    await vi.waitFor(() => expect(root.querySelector("[data-history-notice]")!.textContent).toContain("Histórico indisponível"));
    expect(root.querySelector('[data-menu-action="pin"]')!.textContent).toBe("Desafixar");
    expect(root.querySelector("[data-session-id]")!.getAttribute("data-pinned")).toBe("true");
    cleanup();
  });

  it("preserva a fixação confirmada se uma busca falhar durante a recarga da lista", async () => {
    const delayed = deferred<Response>();
    let confirmed = false;
    let refreshing = false;
    const { root, cleanup } = await mountExisting({
      sessions: [oldSession], details: { [oldSession.id]: detail(oldSession) },
      overrides: (path, method) => {
        if (method === "PATCH") {
          confirmed = true;
          return jsonResponse({ ...oldSession, pinned: true });
        }
        if (confirmed && path.startsWith("/api/sessions?")) {
          if (refreshing) return jsonResponse({ error: "Busca indisponível" }, 503);
          refreshing = true;
          return delayed.promise;
        }
      },
    });
    root.querySelector<HTMLButtonElement>('[data-menu-action="pin"]')!.click();
    await vi.waitFor(() => expect(refreshing).toBe(true));
    const search = root.querySelector<HTMLInputElement>("[data-session-search]")!;
    search.value = "relatório";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    await vi.waitFor(() => expect(root.querySelector("[data-history-notice]")!.textContent).toContain("Busca indisponível"));
    delayed.resolve(jsonResponse({ sessions: [] }));
    await vi.waitFor(() => expect(root.querySelector('[data-menu-action="pin"]')?.textContent).toBe("Desafixar"));
    expect(root.querySelector("[data-history-notice]")!.textContent).toContain("Busca indisponível");
    cleanup();
  });

  it("renomeia a conversa pelo menu e atualiza o título na lista", async () => {
    vi.stubGlobal("prompt", vi.fn().mockReturnValue("Relatório Q3"));
    let currentSessions = [oldSession];
    const { root, cleanup, backend } = await mountExisting({
      sessions: currentSessions,
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [] },
      overrides: (path, method) => {
        if (path === "/api/sessions/existing-session" && method === "PATCH") {
          currentSessions = [{ ...oldSession, title: "Relatório Q3" }];
          return jsonResponse({ ...oldSession, title: "Relatório Q3" });
        }
        if (path.startsWith("/api/sessions?") && method === "GET") {
          return jsonResponse({ sessions: currentSessions, total: currentSessions.length,
            offset: 0, limit: 50, has_more: false });
        }
        return undefined;
      },
    });

    root.querySelector<HTMLButtonElement>('[data-menu-action="rename"]')!.click();
    await vi.waitFor(() => {
      expect(root.querySelector('[data-session-id="existing-session"]')!.textContent)
        .toContain("Relatório Q3");
    });
    expect(backend.requests).toContainEqual({
      path: "/api/sessions/existing-session", method: "PATCH", body: { display_name: "Relatório Q3" },
    });
    expect(root.querySelector<HTMLTextAreaElement>("textarea")!.disabled).toBe(false);
    cleanup();
  });

  it("arquiva uma conversa que não é a atual e a tira da lista", async () => {
    const target = { ...oldSession, id: "target-session", title: "Para arquivar" };
    let currentSessions = [oldSession, target];
    const { root, cleanup, backend } = await mountExisting({
      sessions: currentSessions,
      details: { "existing-session": detail(oldSession), "target-session": detail(target) },
      messages: { "existing-session": [], "target-session": [] },
      overrides: (path, method) => {
        if (path === "/api/sessions/target-session" && method === "PATCH") {
          currentSessions = currentSessions.filter((s) => s.id !== "target-session");
          return jsonResponse({ ...target, archived: true });
        }
        if (path.startsWith("/api/sessions?") && method === "GET") {
          return jsonResponse({ sessions: currentSessions, total: currentSessions.length,
            offset: 0, limit: 50, has_more: false });
        }
        return undefined;
      },
    });

    root.querySelector<HTMLDetailsElement>('[data-session-menu="target-session"]')!
      .querySelector<HTMLButtonElement>('[data-menu-action="archive"]')!.click();

    await vi.waitFor(() => {
      expect(root.querySelector('[data-session-menu="target-session"]')).toBeNull();
    });
    expect(root.querySelector('[data-session-menu="existing-session"]')).not.toBeNull();
    expect(backend.requests).toContainEqual({
      path: "/api/sessions/target-session", method: "PATCH", body: { archived: true },
    });
    cleanup();
  });

  it("exclui a conversa atual e começa uma conversa nova", async () => {
    vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
    let currentSessions = [oldSession];
    const { root, cleanup, backend } = await mountExisting({
      sessions: currentSessions,
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [
        { id: "m-old", role: "assistant", content: "histórico", created_at: 1 },
      ] },
      overrides: (path, method) => {
        if (path === "/api/sessions/existing-session" && method === "DELETE") {
          currentSessions = [];
          return jsonResponse({ status: "deleted", id: "existing-session" });
        }
        if (path.startsWith("/api/sessions?") && method === "GET") {
          return jsonResponse({ sessions: currentSessions, total: currentSessions.length,
            offset: 0, limit: 50, has_more: false });
        }
        return undefined;
      },
    });
    expect(root.querySelector("[data-chat-messages]")!.textContent).toContain("histórico");

    root.querySelector<HTMLButtonElement>('[data-menu-action="delete"]')!.click();

    await vi.waitFor(() => {
      expect(location.hash).toMatch(
        /^#\/chat\?provider=openai&model=gpt-test&new=1&session=[0-9a-f-]+$/,
      );
    });
    expect(root.querySelector("[data-chat-messages]")!.textContent).not.toContain("histórico");
    expect(backend.requests).toContainEqual({
      path: "/api/sessions/existing-session", method: "DELETE", body: undefined,
    });
    cleanup();
  });

  it("não exclui quando o usuário cancela a confirmação", async () => {
    vi.stubGlobal("confirm", vi.fn().mockReturnValue(false));
    const { root, cleanup, backend } = await mountExisting({
      sessions: [oldSession],
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [] },
    });

    root.querySelector<HTMLButtonElement>('[data-menu-action="delete"]')!.click();
    await flush();

    expect(backend.requests.some((request) => request.method === "DELETE")).toBe(false);
    expect(root.querySelector('[data-session-menu="existing-session"]')).not.toBeNull();
    cleanup();
  });

  it("compartilha a conversa pelo menu e permite revogar o link", async () => {
    let shares: JsonRecord[] = [];
    const { root, cleanup, backend } = await mountExisting({
      sessions: [oldSession],
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [] },
      overrides: (path, method, init) => {
        if (path === "/api/sessions/existing-session/shares" && method === "POST") {
          const body = init?.body ? JSON.parse(String(init.body)) : {};
          const nova: JsonRecord = {
            id: 9, session_id: "existing-session", created_at: 1, expires_at: body.expires_at ?? null,
            revoked_at: null, active: true, url: "http://test/shared/segredo-token", token: "segredo-token",
          };
          shares = [nova];
          return jsonResponse({ share: nova }, 201);
        }
        if (path === "/api/sessions/existing-session/shares" && method === "GET") {
          return jsonResponse({ session_id: "existing-session", shares });
        }
        if (path === "/api/sessions/existing-session/shares/9" && method === "DELETE") {
          shares = shares.map((share) => ({ ...share, active: false, revoked_at: 2 }));
          return jsonResponse({ status: "revoked", id: 9 });
        }
        return undefined;
      },
    });

    root.querySelector<HTMLButtonElement>('[data-menu-action="share"]')!.click();
    const dlg = await vi.waitFor(() => {
      const el = document.querySelector<HTMLDialogElement>(".k-dialog");
      expect(el).not.toBeNull();
      return el!;
    });
    expect(dlg.textContent).toContain("Compartilhar conversa");
    expect(dlg.textContent).toContain("leitura");
    const expiracao = dlg.querySelector<HTMLSelectElement>("[data-share-expiry]");
    expect(expiracao?.value).toBe("604800");

    dlg.querySelector<HTMLButtonElement>("[data-share-criar]")!.click();
    await vi.waitFor(() => {
      expect(dlg.querySelector("[data-share-resultado]")!.textContent).toContain("Link criado");
    });
    const campo = dlg.querySelector<HTMLInputElement>("[data-share-resultado] input")!;
    expect(campo.value).toContain("segredo-token");
    expect(backend.requests).toContainEqual({
      path: "/api/sessions/existing-session/shares", method: "POST", body: { expires_at: expect.any(Number) },
    });
    expect(dlg.querySelector("[data-share-lista]")!.textContent).toContain("ativo");

    dlg.querySelector<HTMLButtonElement>("[data-revogar]")!.click();
    await vi.waitFor(() => {
      expect(dlg.querySelector("[data-share-lista]")!.textContent).toContain("revogado");
    });
    expect(backend.requests).toContainEqual({
      path: "/api/sessions/existing-session/shares/9", method: "DELETE", body: undefined,
    });
    expect(dlg.querySelector("[data-revogar]")).toBeNull();
    cleanup();
  });

  it("falha honesta quando criar o link não é possível", async () => {
    const { root, cleanup } = await mountExisting({
      sessions: [oldSession],
      details: { "existing-session": detail(oldSession) },
      messages: { "existing-session": [] },
      overrides: (path, method) => {
        if (path.startsWith("/api/sessions/existing-session/shares") && method === "GET") {
          return jsonResponse({ session_id: "existing-session", shares: [] });
        }
        return undefined;
      },
    });

    root.querySelector<HTMLButtonElement>('[data-menu-action="share"]')!.click();
    const dlg = await vi.waitFor(() => document.querySelector<HTMLDialogElement>(".k-dialog")!);
    expect(dlg).toBeTruthy();
    // POST inesperada: o backend-teste lança; o diálogo mostra o erro na tela
    dlg.querySelector<HTMLButtonElement>("[data-share-criar]")!.click();
    await vi.waitFor(() => {
      expect(dlg.querySelector("[data-share-resultado]")!.textContent).toContain("Falha ao criar o link");
    });
    cleanup();
  });
});

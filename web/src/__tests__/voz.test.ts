// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
// @ts-expect-error A SPA principal é JavaScript sem etapa de build.
import { vozView, voiceMarkup, readSafeLastSession, selectedSpeechVoice, speechRecognitionConstructor, modelHasPaidPricing } from "../../../kairos_web/ui/js/views/voz.js";
import { http, json, el, pendingRequest } from "./view-fixture";

describe("central de voz", () => {
  it("informa suporte real e oferece reconhecimento apenas após consentimento explícito", async () => {
    const started = vi.fn();
    class Recognition {
      static instance: Recognition;
      lang = ""; interimResults = false; continuous = true;
      listeners = new Map<string, (event?: any) => void>();
      constructor() { Recognition.instance = this; }
      addEventListener(name: string, callback: (event?: any) => void) { this.listeners.set(name, callback); }
      removeEventListener(name: string) { this.listeners.delete(name); }
      start() { started(); this.listeners.get("start")?.(); }
      abort() { this.listeners.get("end")?.(); }
    }
    vi.stubGlobal("SpeechRecognition", Recognition);
    http.mockImplementation(async () => json({ sessions: [] }));
    const controller = new AbortController();
    await vozView(el("main"), {}, { signal: controller.signal });
    expect(started).not.toHaveBeenCalled();
    expect(el("[data-voice-notice]").textContent).toContain("serviço externo do navegador");
    el("[data-mic]").click();
    expect(el("[data-voice-notice]").hidden).toBe(false);
    expect(document.activeElement).toBe(el("[data-accept-voice]"));
    el("[data-cancel-voice]").click();
    expect(document.activeElement).toBe(el("[data-mic]"));
    el("[data-mic]").click();
    el("[data-accept-voice]").click();
    expect(started).toHaveBeenCalledOnce();
    expect(el("[data-state]").textContent).toContain("ouvindo");
    Recognition.instance.listeners.get("error")?.({ error: "not-allowed" });
    Recognition.instance.listeners.get("end")?.();
    expect(el("[data-state]").textContent).toContain("indisponível");
    expect(el("[data-status]").textContent).toContain("não autorizou");
    controller.abort();
  });

  it.each(["turn_error", "close"])("preserva a resposta parcial depois de %s e encerra o socket ao sair", async failure => {
    class Socket {
      static last: Socket;
      readyState = 0; listeners = new Map<string, (event?: any) => void>(); sent: any[] = [];
      constructor() { Socket.last = this; setTimeout(() => { this.readyState = 1; this.listeners.get("open")?.(); }, 0); }
      addEventListener(name: string, callback: (event?: any) => void) { this.listeners.set(name, callback); }
      send(value: string) { this.sent.push(JSON.parse(value)); }
      close() { this.readyState = 3; this.listeners.get("close")?.({ code: 1000 }); }
    }
    vi.stubGlobal("WebSocket", Socket);
    http.mockImplementation(async (input) => {
      const path = String(input);
      if (path === "/api/sessions?status=abertas&limit=50") return json({ sessions: [] });
      if (path === "/api/auth/ws-ticket") return json({ ticket: "ticket" });
      if (path === "/api/models") return json({ default_provider: "demo", default_model: "model", models: [{ provider: "demo", id: "model", is_free: true, capabilities: { tools: true } }] });
      if (path === "/api/providers") return json({ providers: [{ id: "demo", configured: true }] });
      return json({});
    });
    const dispose = await vozView(el("main"), {}, {});
    el<HTMLTextAreaElement>("#voz-input").value = "Olá, Magneto";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(el("[data-status]").textContent).toContain("pensando"));
    expect(Socket.last.sent[0]).toMatchObject({ type: "message", content: "Olá, Magneto", provider: "demo", model: "model", tools: false, web_search: true });
    expect(http.mock.calls.map(([path]) => path)).toContain("/api/auth/ws-ticket");
    expect(http.mock.calls.map(([path]) => path)).toContain("/api/models");
    const emit = (type: string, text = "") => Socket.last.listeners.get("message")?.({
      data: JSON.stringify({ protocol: 1, type, text, session_id: Socket.last.sent[0].session_id }),
    });
    emit("turn_start");
    emit("delta", "Trecho anterior");
    if (failure === "close") Socket.last.close();
    else emit("turn_error");
    expect(document.querySelector("[data-live-reply]")).toBeNull();
    expect(el("[data-state]").textContent).toContain(failure === "close" ? "Conexão encerrada" : "Não consegui concluir");
    el<HTMLTextAreaElement>("#voz-input").value = "Continuar";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(Socket.last.sent.at(-1)?.content).toBe("Continuar"));
    emit("turn_start");
    emit("delta", "Segunda resposta");
    emit("turn_end");
    expect(el("[data-status]").textContent).toContain("Resposta recebida");
    const answers = document.querySelectorAll(".k-voz__message--assistant");
    expect(Array.from(answers, item => item.textContent)).toEqual(["Trecho anterior", "Segunda resposta"]);
    if (failure === "close") {
      Socket.last.listeners.get("close")?.({ code: 4401 });
      expect(el("[data-status]").textContent).toContain("Sessão expirada");
    }
    dispose();
    if (failure !== "close") expect(Socket.last.readyState).toBe(3);
    localStorage.clear();
  });

  it("bloqueia envio quando provedor não está configurado", async () => {
    http.mockImplementation(async (input) => {
      const path = String(input);
      if (path === "/api/sessions?status=abertas&limit=50") return json({ sessions: [] });
      if (path === "/api/models") return json({ default_provider: "demo", default_model: "model", models: [] });
      if (path === "/api/providers") return json({ providers: [{ id: "demo", configured: false }] });
      if (path === "/api/auth/ws-ticket") return json({ ticket: "ticket" });
      return json({});
    });
    const dispose = await vozView(el("main"), {}, {});
    el<HTMLTextAreaElement>("#voz-input").value = "Teste";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(el("[data-status]").textContent).toContain("não está configurado");
    expect(http.mock.calls.map(([path]) => path)).not.toContain("/api/auth/ws-ticket");
    dispose();
  });

  it("não envia usando modelo pago ou sem preço confirmado", async () => {
    http.mockImplementation(async (input) => {
      const path = String(input);
      if (path === "/api/sessions?status=abertas&limit=50") return json({ sessions: [] });
      if (path === "/api/models") return json({ default_provider: "demo", default_model: "model", models: [{ provider: "demo", id: "model", is_free: false }] });
      if (path === "/api/providers") return json({ providers: [{ id: "demo", configured: true }] });
      return json({ ticket: "never-used" });
    });
    const dispose = await vozView(el("main"), {}, {});
    const input = el<HTMLTextAreaElement>("#voz-input");
    input.value = "Pergunta com custo";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(el("[data-status]").textContent).toContain("não está confirmado como gratuito");
    expect(http.mock.calls.map(([path]) => path)).not.toContain("/api/auth/ws-ticket");
    expect(input.value).toBe("Pergunta com custo");
    expect(el("[data-history]").textContent).not.toContain("Pergunta com custo");
    dispose();
  });

  it("aguarda confirmar a última sessão antes de enviar", async () => {
    localStorage.setItem("kairos.chat.last-session", "normal-1");
    const respond = pendingRequest();
    http.mockImplementation(async (input) => {
      if (String(input) === "/api/sessions?status=abertas&limit=50") return new Promise<Response>(() => {});
      return json({});
    });
    const viewPromise = vozView(el("main"), {}, {});
    el<HTMLTextAreaElement>("#voz-input").value = "Ainda não";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(el("[data-status]").textContent).toContain("Verificando sua última conversa");
    expect(http.mock.calls.map(([path]) => path)).not.toContain("/api/auth/ws-ticket");
    respond(json({ sessions: [{ id: "normal-1", execution_kind: "model" }] }));
    await viewPromise;
    localStorage.removeItem("kairos.chat.last-session");
  });

  it("mostra honestamente ausência de APIs e não oferece botão de microfone", () => {
    const html = voiceMarkup({ recognitionAvailable: false, synthesisAvailable: false });
    const root = document.createElement("div"); root.innerHTML = html;
    expect(root.querySelector("[data-mic]")).toBeNull();
    expect(root.textContent).toContain("Reconhecimento de voz indisponível");
    expect(root.querySelector("[data-speak]")?.hasAttribute("disabled")).toBe(true);
    expect(root.querySelector("[data-history]")?.hasAttribute("aria-live")).toBe(false);
    expect(root.querySelector("[data-voice-notice]")?.hasAttribute("hidden")).toBe(true);
  });

  it("rejeita identificador protegido e detecta nomes alternativos do navegador", () => {
    const storage = { getItem: () => "protected_secret" };
    expect(readSafeLastSession(storage)).toBe("");
    const alt = { webkitSpeechRecognition: function WebkitSpeechRecognition() {} };
    expect(speechRecognitionConstructor(alt)).toBe(alt.webkitSpeechRecognition);
    const voice = { name: "Default" };
    expect(selectedSpeechVoice([voice], "")).toBeNull();
    expect(selectedSpeechVoice([voice], "0")).toBe(voice);
    expect(modelHasPaidPricing({ pricing: { prompt: "0.01", completion: "0" }, is_free: true })).toBe(true);
    expect(modelHasPaidPricing({ pricing: { prompt: "0", completion: "0" }, is_free: true })).toBe(false);
  });

  it("remove sessão ausente do armazenamento e permite começar uma nova", async () => {
    localStorage.setItem("kairos.chat.last-session", "archived-session");
    http.mockImplementation(async (input) => {
      if (String(input) === "/api/sessions?status=abertas&limit=50") return json({ sessions: [], has_more: false });
      return json({});
    });
    await vozView(el("main"), {}, {});
    expect(localStorage.getItem("kairos.chat.last-session")).toBeNull();
  });

  it("descarta sessão removida mesmo quando a listagem indica mais páginas", async () => {
    localStorage.setItem("kairos.chat.last-session", "deleted-session");
    http.mockImplementation(async (input) => {
      const path = String(input);
      if (path === "/api/sessions?status=abertas&limit=50") return json({ sessions: [], has_more: true });
      if (path.startsWith("/api/sessions/deleted-session")) return json({ error: "not_found" }, 404);
      return json({});
    });
    await vozView(el("main"), {}, {});
    expect(localStorage.getItem("kairos.chat.last-session")).toBeNull();
    expect(el(".k-voz__chat-link").getAttribute("href")).toBe("#/chat");
  });

  it("mantém o envio bloqueado quando a lista de conversas falha", async () => {
    localStorage.setItem("kairos.chat.last-session", "existing");
    http.mockImplementation(async () => json({ error: "unavailable" }, 503));
    const dispose = await vozView(el("main"), {}, {});
    expect(el("[data-status]").textContent).toMatch(/envio bloqueado/i);
    el<HTMLTextAreaElement>("#voz-input").value = "Guarde esta pergunta";
    el<HTMLFormElement>("[data-form]").dispatchEvent(new Event("submit", { cancelable: true }));
    expect(el("[data-status]").textContent).toContain("Abra o Chat");
    expect(el<HTMLTextAreaElement>("#voz-input").value).toBe("Guarde esta pergunta");
    expect(http).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("kairos.chat.last-session")).toBe("existing");
    localStorage.removeItem("kairos.chat.last-session");
    dispose();
  });
});

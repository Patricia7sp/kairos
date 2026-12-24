/* Cliente do protocolo de Chat v1. Eventos futuros são aditivos e ignoráveis. */

const PROTOCOL = 1;
const PROTECTED = "kairos.chat.v1.protected";
export const isProtectedChat = (sessionId) => typeof sessionId === "string" && sessionId.startsWith("protected_");
export const localTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const KNOWN_EVENTS = new Set([
  "turn_start",
  "skill_catalog_ready",
  "skill_catalog_skipped",
  "delta",
  "reasoning_delta",
  "tool_call",
  "tool_approval_request",
  "tool_result",
  "usage",
  "turn_error",
  "turn_end",
]);

export class ChatClient {
  constructor({ onEvent = () => {}, onAuthLost = () => {}, onClose = () => {}, onOpen = () => {} } = {}) {
    this.onEvent = onEvent;
    this.onAuthLost = onAuthLost;
    this.onClose = onClose;
    this.onOpen = onOpen;
    this.socket = null;
    this.turnStarted = false;
    this.disposed = false;
  }

  connect({ token, protectedMode = false, WebSocketImpl = WebSocket } = {}) {
    if (protectedMode && (location.protocol !== "https:" || token)) throw new Error("Chat protegido exige HTTPS e cookie de sessão.");
    if (!protectedMode && !token) throw new Error("ticket WebSocket obrigatório");
    this.disposed = false;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const url = `${scheme}://${location.host}/ws/chat`;
    const socket = protectedMode ? new WebSocketImpl(url, PROTECTED)
      : new WebSocketImpl(`${url}?token=${encodeURIComponent(token)}`);
    this.socket = socket;
    socket.addEventListener("open", () => {
      if (protectedMode && socket.protocol !== PROTECTED) {
        socket.close(1002, "subprotocolo protegido ausente");
        return;
      }
      if (!this.disposed && this.socket === socket) this.onOpen();
    });
    socket.addEventListener("message", (event) => {
      if (this.disposed || this.socket !== socket) return;
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch {
        return;
      }
      this.accept(payload);
    });
    socket.addEventListener("close", (event) => {
      if (this.disposed || this.socket !== socket) return;
      this.socket = null;
      if (event.code === 4401) this.onAuthLost();
      this.onClose({ code: event.code, reconnectable: !protectedMode && !this.turnStarted && event.code !== 4401 });
    });
    return socket;
  }

  accept(event) {
    if (this.disposed || !event || event.protocol !== PROTOCOL || !KNOWN_EVENTS.has(event.type)) return false;
    if (event.type === "turn_start") this.turnStarted = true;
    if (event.type === "turn_end" || event.type === "turn_error") this.turnStarted = false;
    this.onEvent(event);
    return true;
  }

  sendMessage({ sessionId, content, provider, model, profile, activity, parameters, webSearch = false, tools = false, skills = false } = {}) {
    if (!this.socket || this.socket.readyState !== 1) throw new Error("Chat desconectado");
    const message = {
      type: "message",
      protocol: PROTOCOL,
      session_id: sessionId,
      content,
      ...(!isProtectedChat(sessionId) ? { web_search: webSearch === true } : {}),
      tools: tools === true,
      // A conversa protegida tem contrato fechado: nada além do que ela já define.
      ...(!isProtectedChat(sessionId) ? { skills: skills === true, time_zone: localTimeZone() } : {}),
      ...(provider && model ? { provider, model } : {}),
      ...(profile ? { profile } : {}),
      ...(activity ? { activity } : {}),
      ...(parameters ? { parameters } : {}),
    };
    this.turnStarted = false;
    this.socket.send(JSON.stringify(message));
  }

  close() {
    const socket = this.socket;
    this.socket = null;
    this.disposed = true;
    this.turnStarted = false;
    socket?.close(1000, "view closed");
  }
}

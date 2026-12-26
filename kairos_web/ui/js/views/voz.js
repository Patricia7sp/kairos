/* Central de voz e texto. A captura de áudio só começa após ação e consentimento. */
import { api } from "../api.js";
import { ChatClient } from "../chat-client.js";
import { newConversationId } from "./chat.js";
import { forgetSession, normalSession, rememberSession } from "./chat-state.js";

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const LAST_SESSION = "kairos.chat.last-session";

export function readSafeLastSession(storage) {
  try {
    const id = (storage ?? globalThis.localStorage)?.getItem(LAST_SESSION);
    return typeof id === "string" && id && !id.startsWith("protected_") ? id : "";
  } catch { return ""; }
}

export function speechRecognitionConstructor(scope = globalThis) {
  return scope.SpeechRecognition || scope.webkitSpeechRecognition || null;
}

export function selectedSpeechVoice(available, selectedIndex) {
  if (selectedIndex === undefined || selectedIndex === "") return null;
  return available[Number(selectedIndex)] || null;
}

export function modelHasPaidPricing(model) {
  const values = [...Object.values(model?.pricing || {})];
  while (values.length) {
    const value = values.pop();
    if (value && typeof value === "object") {
      values.push(...Object.values(value));
      continue;
    }
    const amount = typeof value === "number" ? value : Number(String(value).replace(/^\$/, ""));
    if (Number.isFinite(amount) && amount > 0) return true;
  }
  return false;
}

const microphoneCopy = "O reconhecimento de voz pode enviar áudio a um serviço externo do navegador. O Kairos só recebe o texto reconhecido. Você pode revisar antes de enviar.";

export function voiceMarkup({ recognitionAvailable, synthesisAvailable, voiceNames = [], sessionId = "" } = {}) {
  return `<section class="k-voz" data-voz>
    <header class="k-voz__top"><div><p class="k-voz__eyebrow">CENTRAL PESSOAL</p><h1>Converse com Magneto</h1>
      <p>Seu assistente central para pensar, perguntar e agir.</p></div>
      <a class="k-voz__chat-link" href="#/chat${sessionId ? `?session=${encodeURIComponent(sessionId)}` : ""}">Abrir no chat <span aria-hidden="true">↗</span></a>
    </header>
    <div class="k-voz__workspace">
      <section class="k-voz__stage" aria-label="Assistente Magneto">
        <div class="k-voz__presence" data-presence="idle" role="img" aria-label="Magneto, pronto para conversar">
          <div class="k-voz__orbit k-voz__orbit--outer" aria-hidden="true"></div><div class="k-voz__orbit k-voz__orbit--inner" aria-hidden="true"></div>
          <div class="k-voz__aura" aria-hidden="true"><span></span><span></span><span></span></div>
          <div class="k-voz__core" aria-hidden="true"><i></i><i></i><i></i></div>
        </div>
        <p class="k-voz__state" data-state aria-live="polite">Pronto quando você estiver</p>
        <p class="k-voz__caption">Magneto <span>· assistente do Kairos</span></p>
        ${recognitionAvailable ? `<button type="button" class="k-voz__mic k-voz__orb-mic" data-mic aria-label="Falar com Magneto">◉ <span>Falar</span></button>` : `<p class="k-voz__unsupported k-voz__orb-note">Reconhecimento de voz indisponível neste navegador.</p>`}
      </section>
      <section class="k-voz__panel" aria-label="Conversa">
        <div class="k-voz__history" data-history><p class="k-voz__empty">Sua conversa aparecerá aqui.</p></div>
        <form class="k-voz__composer" data-form><label class="k-sr" for="voz-input">Mensagem para Magneto</label>
          <textarea id="voz-input" rows="2" placeholder="Escreva para Magneto…"></textarea>
          <button class="k-voz__send" type="submit" aria-label="Enviar mensagem">↑</button>
        </form>
        <div class="k-voz__tools">
          <label class="k-voz__speak"><input type="checkbox" data-speak ${synthesisAvailable ? "" : "disabled"}> Ler respostas</label>
          ${synthesisAvailable ? `<select data-voice aria-label="Voz de leitura"><option value="">Voz do dispositivo</option>${voiceNames.map((v,i)=>`<option value="${i}">${esc(v.name)} (${esc(v.lang)})</option>`).join("")}</select>` : `<span class="k-voz__unsupported">Síntese de voz não disponível.</span>`}
          <button type="button" data-stop disabled>Parar áudio</button>
        </div>
        <p class="k-voz__web"><label><input type="checkbox" data-web checked> Pesquisar na web quando precisar</label> <small>A consulta vai para o DuckDuckGo, e o Kairos abre as páginas encontradas.</small></p>
        <p class="k-voz__notice" data-voice-notice hidden>${microphoneCopy} <label>Idioma <select data-language><option value="pt-BR">Português</option><option value="en-US">English</option></select></label> <button type="button" data-accept-voice>Continuar</button> <button type="button" data-cancel-voice>Agora não</button></p>
        <p class="k-voz__preview" data-preview hidden><span data-transcript></span> <button type="button" data-use-transcript>Usar transcrição</button> <button type="button" data-discard-transcript>Descartar</button></p>
        <p class="k-voz__status" data-status role="status"></p>
      </section>
    </div>
  </section>`;
}

export async function vozView(root, _route, { signal } = {}) {
  let disposed = false, client = null, recognition = null, activeUtterance = null;
  let sessionId = "", connected = false, busy = false, sending = false;
  let sessionLoading = false, sessionLoadFailed = false, sessionKnown = false;
  let transcript = "", voices = [], selection = null, providers = [], models = [];
  let generation = 0, connectTimer = null, onOpenResolve = null, onOpenReject = null, openingPromise = null;
  const cancelSpeech = () => {
    if (activeUtterance) {
      activeUtterance.onstart = null;
      activeUtterance.onend = null;
      activeUtterance.onerror = null;
      activeUtterance = null;
    }
    globalThis.speechSynthesis?.cancel();
  };
  const stopRecognition = () => {
    if (!recognition) return;
    recognition.removeEventListener?.("start", onRecognitionStart);
    recognition.removeEventListener?.("result", onRecognitionResult);
    recognition.removeEventListener?.("error", onRecognitionError);
    recognition.removeEventListener?.("end", onRecognitionEnd);
    const active = recognition;
    recognition = null;
    active.abort();
  };
  const dispose = () => {
    if (disposed) return;
    disposed = true; generation += 1;
    stopRecognition();
    clearTimeout(connectTimer); onOpenReject?.(new Error("Tela encerrada.")); onOpenResolve = null; onOpenReject = null;
    cancelSpeech();
    client?.close(); client = null;
  };
  signal?.addEventListener("abort", dispose, { once: true });
  if (signal?.aborted) { dispose(); return dispose; }
  const Recognition = speechRecognitionConstructor();
  const synth = globalThis.speechSynthesis;
  voices = synth?.getVoices?.() || [];
  root.innerHTML = voiceMarkup({ recognitionAvailable: Boolean(Recognition), synthesisAvailable: Boolean(synth && globalThis.SpeechSynthesisUtterance), voiceNames: voices });
  const $ = (s) => root.querySelector(s), form = $("[data-form]"), input = form.querySelector("textarea"), history = $("[data-history]"), state = $("[data-state]"), status = $("[data-status]");
  const setState = (next, label) => { const node = $("[data-presence]"); node.dataset.presence = next; node.setAttribute("aria-label", `Magneto, ${label}`); state.textContent = label; };
  const addMessage = (role, text) => { if (history.querySelector(".k-voz__empty")) history.replaceChildren(); const p = document.createElement("p"); p.className = `k-voz__message k-voz__message--${role}`; p.textContent = text; history.append(p); history.scrollTop = history.scrollHeight; };
  const loadChatConfiguration = async () => {
    if (providers.length && models.length) return;
    status.textContent = "Carregando o provedor…";
    const [modelPayload, providerPayload] = await Promise.all([api.modelos(), api.provedores()]);
    models = modelPayload.models || [];
    providers = providerPayload.providers || [];
    if (!selection) {
      selection = {
        provider: modelPayload.default_provider,
        model: modelPayload.default_model,
        parameters: modelPayload.default_parameters || {},
      };
    }
  };
  const speak = (text) => {
    if (!$("[data-speak]").checked || !synth || !globalThis.SpeechSynthesisUtterance || disposed) return;
    cancelSpeech();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = $(`[data-language]`)?.value || "pt-BR";
    const selected = selectedSpeechVoice(voices, $("[data-voice]")?.value);
    if (selected) utterance.voice = selected;
    activeUtterance = utterance;
    utterance.onstart = () => {
      if (!disposed && activeUtterance === utterance) setState("speaking", "respondendo em voz alta");
    };
    utterance.onend = () => {
      if (activeUtterance !== utterance) return;
      activeUtterance = null;
      utterance.onstart = null;
      utterance.onend = null;
      if (!disposed) setState("idle", "Pronto quando você estiver");
    };
    utterance.onerror = () => {
      if (activeUtterance !== utterance) return;
      activeUtterance = null;
      utterance.onstart = null;
      utterance.onend = null;
      utterance.onerror = null;
      if (!disposed) {
        setState("error", "Síntese de voz indisponível");
        status.textContent = "Não foi possível reproduzir a resposta em voz alta.";
      }
    };
    synth.speak(utterance);
  };
  const loadHistory = async (id, requestGeneration) => {
    if (!id) return;
    try {
      const [{ messages = [] }, detail] = await Promise.all([api.mensagens(id), api.sessao(id)]);
      if (disposed || requestGeneration !== generation) return;
      if (!normalSession({ id, ...detail })) {
        forgetSession(id);
        sessionId = "";
        sessionKnown = false;
        return "invalid";
      }
      sessionId = id;
      selection = detail.selection || selection;
      sessionKnown = true;
      history.replaceChildren();
      for (const msg of messages) if (["user", "assistant"].includes(msg.role) && msg.content) addMessage(msg.role, msg.content);
      if (!messages.length) history.innerHTML = '<p class="k-voz__empty">Sua conversa aparecerá aqui.</p>';
      root.querySelector(".k-voz__chat-link").href = `#/chat?session=${encodeURIComponent(id)}`;
      return true;
    } catch (error) {
      if (disposed || requestGeneration !== generation) return;
      if (error?.status === 404) {
        forgetSession(id);
        sessionId = "";
        sessionKnown = false;
        history.innerHTML = '<p class="k-voz__empty">Sua conversa anterior não existe mais. Comece uma nova.</p>';
        root.querySelector(".k-voz__chat-link").href = "#/chat";
        return "invalid";
      }
      status.textContent = "Não foi possível carregar o histórico da conversa.";
      return "error";
    }
  };
  const clientForSession = async () => {
    if (sessionLoading) throw new Error("Aguarde a verificação da última conversa.");
    if (client && connected) return;
    if (client && openingPromise) return openingPromise;
    const ticket = await api.wsTicket();
    if (disposed) return;
    openingPromise = new Promise((resolve, reject) => {
      onOpenResolve = resolve; onOpenReject = reject;
      connectTimer = setTimeout(() => { client?.close(); client = null; connected = false; openingPromise = null; reject(new Error("Tempo esgotado ao conectar ao chat.")); }, 10000);
    });
    client = new ChatClient({
      onOpen: () => {
        if (disposed) return;
        connected = true;
        clearTimeout(connectTimer);
        connectTimer = null;
        status.textContent = "Conectado.";
        onOpenResolve?.();
        onOpenResolve = null;
        onOpenReject = null;
        openingPromise = null;
      },
      onClose: ({ code }) => {
        connected = false;
        clearTimeout(connectTimer);
        connectTimer = null;
        busy = false;
        transcript = "";
        history.querySelector("[data-live-reply]")?.removeAttribute("data-live-reply");
        client = null;
        openingPromise = null;
        if (!disposed) {
          setState("idle", "Conexão encerrada");
          status.textContent = code === 4401
            ? "Sessão expirada. Atualize a página para entrar novamente."
            : "Confira o histórico antes de reenviar.";
          onOpenReject?.(new Error("Conexão encerrada ao abrir o chat."));
        }
        onOpenResolve = null;
        onOpenReject = null;
      },
      onEvent: (event) => {
        if (disposed || event.session_id && event.session_id !== sessionId) return;
        if (event.type === "turn_start") {
          busy = true;
          sessionKnown = true;
          rememberSession(sessionId);
          setState("thinking", "pensando");
        }
        if (event.type === "tool_call") {
          const label = event.tool_call?.name === "web_extract" ? "lendo uma página" : "pesquisando na web";
          setState("thinking", label);
          status.textContent = `Magneto está ${label}…`;
        }
        if (event.type === "delta") {
          if (!transcript) status.textContent = "Magneto está respondendo…";
          transcript += String(event.text || "");
          let node = history.querySelector("[data-live-reply]");
          if (!node) {
            node = document.createElement("p");
            node.className = "k-voz__message k-voz__message--assistant";
            node.dataset.liveReply = "";
            history.append(node);
          }
          node.textContent = transcript;
        }
        if (event.type === "turn_end") {
          busy = false;
          const last = history.querySelector("[data-live-reply]");
          const answer = transcript;
          if (last) last.removeAttribute("data-live-reply");
          transcript = "";
          setState("idle", "Pronto quando você estiver");
          status.textContent = answer ? "Resposta recebida." : "Turno concluído.";
          speak(answer);
        }
        if (event.type === "turn_error") {
          busy = false;
          history.querySelector("[data-live-reply]")?.removeAttribute("data-live-reply");
          transcript = "";
          setState("idle", "Não consegui concluir a resposta");
          status.textContent = String(event.error || event.error_kind || "Falha ao responder.");
        }
      },
    });
    client.connect({ token: ticket.ticket });
    const opening = openingPromise;
    await opening;
  };
  const send = async (content) => {
    const text = String(content || "").trim();
    if (!text || busy || sending || disposed) return;
    if (sessionLoading) {
      status.textContent = "Verificando sua última conversa; aguarde para enviar.";
      return;
    }
    if (sessionLoadFailed) {
      status.textContent = "Não consegui verificar a conversa anterior. Abra o Chat para escolher uma sessão.";
      return;
    }
    sending = true;
    status.textContent = "Conectando ao chat…";
    try {
      if (!sessionId) sessionId = newConversationId();
      await loadChatConfiguration();
      const provider = providers.find((item) => (item.id || item.provider) === selection.provider);
      if (provider?.configured !== true) {
        status.innerHTML = `O provedor ${esc(selection.provider || "padrão")} não está configurado. <a href="#/provedores">Configurar provedor</a>.`;
        return;
      }
      const model = models.find((item) => item.provider === selection.provider && item.id === selection.model);
      if (model?.is_free !== true || modelHasPaidPricing(model)) {
        const destination = sessionKnown ? `#/chat?session=${encodeURIComponent(sessionId)}` : "#/chat";
        status.innerHTML = `O custo deste modelo não está confirmado como gratuito. Revise a seleção antes de enviar pelo <a href="${destination}">chat</a>.`;
        return;
      }
      await clientForSession();
      transcript = "";
      client.sendMessage({
        sessionId,
        content: text,
        provider: selection.provider,
        model: selection.model,
        profile: selection.profile,
        parameters: selection.parameters,
        webSearch: $("[data-web]").checked,
        tools: false,
      });
      busy = true;
      if (input.value.trim() === text) input.value = "";
      addMessage("user", text);
      status.textContent = "Magneto está pensando…";
    } catch (error) {
      status.textContent = error.message || "Não foi possível enviar a mensagem.";
      if (!input.value) input.value = text;
    } finally {
      sending = false;
    }
  };
  form.addEventListener("submit", (event) => { event.preventDefault(); void send(input.value); });
  $("[data-mic]")?.addEventListener("click", () => {
    const notice = $("[data-voice-notice]");
    notice.hidden = false;
    notice.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    $("[data-accept-voice]").focus();
  });
  $("[data-cancel-voice]")?.addEventListener("click", () => {
    $("[data-voice-notice]").hidden = true;
    $("[data-mic]")?.focus();
  });
  let recognitionError = false;
  $("[data-accept-voice]")?.addEventListener("click", () => {
    $("[data-voice-notice]").hidden = true;
    try {
      recognitionError = false;
      stopRecognition();
      $("[data-transcript]").textContent = "";
      $("[data-preview]").hidden = true;
      recognition = new Recognition();
      recognition.lang = $("[data-language]").value;
      recognition.interimResults = true;
      recognition.continuous = false;
      recognition.addEventListener?.("start", onRecognitionStart);
      recognition.addEventListener?.("result", onRecognitionResult);
      recognition.addEventListener?.("error", onRecognitionError);
      recognition.addEventListener?.("end", onRecognitionEnd);
      recognition.start();
    } catch (error) {
      recognitionError = true;
      setState("error", "Reconhecimento de voz indisponível");
      status.textContent = error.message || "Não foi possível iniciar o reconhecimento de voz.";
    }
  });
  $("[data-stop]").disabled = !Recognition && !synth;
  $("[data-stop]").addEventListener("click", () => {
    stopRecognition();
    cancelSpeech();
    setState("idle", "Áudio parado");
  });
  function onRecognitionStart() {
    if (disposed) return;
    recognitionError = false;
    setState("listening", "ouvindo · a transcrição ficará em prévia");
    $("[data-stop]").disabled = false;
  }
  function onRecognitionResult(event) {
    const draft = [...event.results].map((result) => result[0]?.transcript || "").join("").trim();
    if (!draft) return;
    $("[data-transcript]").textContent = draft;
    $("[data-preview]").hidden = false;
    if ([...event.results].some((result) => result.isFinal)) {
      $("[data-preview]").scrollIntoView?.({ block: "nearest", behavior: "smooth" });
      $("[data-use-transcript]").focus();
    }
  }
  function onRecognitionError(event) {
    if (disposed) return;
    recognitionError = true;
    setState("error", "Reconhecimento de voz indisponível");
    status.textContent = event.error === "not-allowed" || event.error === "service-not-allowed"
      ? "O navegador não autorizou o microfone. Verifique as permissões do site."
      : `Reconhecimento de voz falhou (${event.error || "erro"}).`;
  }
  function onRecognitionEnd() { if (!disposed) { $(`[data-stop]`).disabled = !synth || !$(`[data-speak]`).checked; if (!recognitionError) setState("idle", "Revise a transcrição antes de usar"); } }
  $("[data-use-transcript]").addEventListener("click", () => { input.value = [input.value.trim(), $("[data-transcript]").textContent.trim()].filter(Boolean).join(" "); $("[data-preview]").hidden = true; input.focus(); });
  $("[data-discard-transcript]").addEventListener("click", () => { $("[data-transcript]").textContent = ""; $("[data-preview]").hidden = true; });
  $("[data-speak]").addEventListener("change", (e) => { $("[data-stop]").disabled = !e.currentTarget.checked; });
  const updateVoices = () => { if (disposed) return; const selected = $("[data-voice]")?.value || ""; voices = synth?.getVoices?.() || []; const select = $("[data-voice]"); if (!select) return; select.innerHTML = `<option value="">Voz do dispositivo</option>${voices.map((v,i)=>`<option value="${i}">${esc(v.name)} (${esc(v.lang)})</option>`).join("")}`; if (voices[selected]) select.value = selected; };
  synth?.addEventListener?.("voiceschanged", updateVoices);
  signal?.addEventListener("abort", () => synth?.removeEventListener?.("voiceschanged", updateVoices), { once: true });
  const last = readSafeLastSession();
  if (last) {
    sessionLoading = true;
    try {
      const { sessions = [], has_more: hasMore } = await api.sessoes({ status: "abertas", limit: 50 });
      if (disposed) return dispose;
      const valid = sessions.find((item) => normalSession(item) && item.id === last);
      if (valid || hasMore) {
        const result = await loadHistory(last, ++generation);
        if (result === "error") sessionLoadFailed = true;
        if (result === "invalid") forgetSession(last);
      } else {
        forgetSession(last);
      }
    } catch (error) {
      if (disposed) return dispose;
      if (error?.status === 404) {
        forgetSession(last);
      } else {
        sessionLoadFailed = true;
        status.textContent = "Não foi possível verificar sua última conversa. Envio bloqueado.";
      }
    } finally {
      sessionLoading = false;
    }
  }
  return dispose;
}

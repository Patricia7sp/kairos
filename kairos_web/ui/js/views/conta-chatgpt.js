/* Entrada com a conta ChatGPT. Os tokens ficam no servidor; esta tela nunca os recebe. */

import { api } from "../api.js";

const USAGE_URL = "https://chatgpt.com/settings/usage";

export function chatgptAccountMarkup() {
  return `<div class="k-provider__credential" data-chatgpt-account>
    <p data-chatgpt-summary role="status">Consultando a conta…</p>
    <div class="k-provider__actions">
      <button type="button" class="k-btn k-btn--primary" data-chatgpt-login hidden>Continuar com ChatGPT</button>
      <button type="button" class="k-btn k-btn--ghost" data-chatgpt-other hidden>Usar outra conta</button>
      <button type="button" class="k-btn k-btn--ghost" data-chatgpt-logout hidden>Desconectar</button>
      <a class="k-btn k-btn--ghost" data-chatgpt-usage href="${USAGE_URL}" target="_blank"
        rel="noopener noreferrer" hidden>Gerenciar uso</a>
    </div>
    <form data-chatgpt-steps class="k-provider__credential" hidden>
      <p><strong>1.</strong> <a data-chatgpt-link target="_blank" rel="noopener noreferrer">Abra a página da OpenAI</a>
        e autorize o Kairos a usar seu plano.</p>
      <p><strong>2.</strong> No fim, o navegador vai mostrar uma página que não abre, começando com
        <code>http://127.0.0.1:47615</code>. É esperado: copie o endereço completo da barra.</p>
      <label for="chatgpt-address"><strong>3.</strong> Cole o endereço aqui</label>
      <div class="k-provider__actions">
        <input class="k-input" id="chatgpt-address" name="address" type="password" autocomplete="off"
          required aria-describedby="chatgpt-address-help">
        <button type="submit" class="k-btn k-btn--primary">Concluir</button>
      </div>
      <small id="chatgpt-address-help">Vale uma única vez e expira em poucos minutos. Não envie este endereço a ninguém.</small>
    </form>
    <p class="k-provider__status k-provider__status--error" data-chatgpt-error role="alert"></p>
  </div>`;
}

function summary(account) {
  const who = account.account ? ` (${account.account})` : "";
  if (account.state === "connected") return `Você está usando seu plano do ChatGPT${who}.`;
  if (account.state === "damaged") return "Os dados desta conta estão incompletos. Desconecte e entre de novo.";
  if (account.state === "locked") return "O cofre de credenciais está indisponível.";
  if (account.registered) return `Conta desconectada${who}.`;
  return "Use os modelos incluídos no seu plano do ChatGPT.";
}

export function bindChatGPTAccount(card, isActive, onChange) {
  const find = (name) => card.querySelector(`[data-chatgpt-${name}]`);
  const steps = find("steps");
  const buttons = [find("login"), find("other"), find("logout"), steps.querySelector("button")];
  const fail = (error, fallback) => {
    find("error").textContent = error.body?.detail || error.message || fallback;
  };

  function show(account) {
    const connected = account.state === "connected";
    const damaged = account.state === "damaged";
    find("summary").textContent = summary(account);
    find("login").hidden = account.state !== "disconnected";
    find("other").hidden = account.state !== "disconnected" || !account.registered;
    find("logout").hidden = !connected && !damaged;
    find("usage").hidden = !connected;
    if (connected) steps.hidden = true;
  }

  /* Uma ação por vez; o que chegar depois de sair da tela é descartado. */
  async function act(action, fallback) {
    if (!isActive() || buttons[0].disabled) return;
    for (const button of buttons) button.disabled = true;
    find("error").textContent = "";
    try {
      await action();
    } catch (error) {
      if (isActive()) fail(error, fallback);
    } finally {
      for (const button of buttons) button.disabled = false;
    }
  }

  const login = (other) => act(async () => {
    const { authorization_url: url } = await api.entrarChatGPT(other);
    if (!isActive()) return;
    if (new URL(url).origin !== "https://auth.openai.com") throw new Error("Endereço de entrada inesperado.");
    find("link").href = url;
    steps.reset();
    steps.hidden = false;
    find("link").focus();
  }, "Não foi possível iniciar a entrada.");

  find("login").addEventListener("click", () => login(false));
  find("other").addEventListener("click", () => login(true));
  steps.addEventListener("submit", (event) => {
    event.preventDefault();
    const address = steps.elements.address.value;
    act(async () => {
      steps.elements.address.value = "";
      const account = await api.concluirChatGPT(address);
      if (!isActive()) return;
      show(account);
      await onChange("Conta conectada. As conversas com estes modelos usam o seu plano do ChatGPT.");
    }, "Não foi possível concluir a entrada.");
  });
  find("logout").addEventListener("click", () => {
    if (!window.confirm("Desconectar a conta ChatGPT do Kairos?")) return;
    act(async () => {
      const account = await api.sairChatGPT();
      if (!isActive()) return;
      show(account);
      await onChange(account.revoked ? "Conta desconectada."
        : "Conta removida daqui, mas a OpenAI não confirmou. Desconecte o Kairos também nas configurações do ChatGPT.");
    }, "Não foi possível desconectar.");
  });

  api.contaChatGPT().then((account) => { if (isActive()) show(account); })
    .catch((error) => {
      if (!isActive()) return;
      find("summary").textContent = "Estado da conta indisponível.";
      fail(error, "Não foi possível consultar a conta.");
    });
}

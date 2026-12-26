/* Uso da assinatura Claude pelo Claude Code oficial. O login acontece nele, fora desta tela. */

import { api } from "../api.js";
import { consumoLista } from "./consumo.js";

export function claudeAccountMarkup() {
  return `<div class="k-provider__credential" data-claude-account>
    <p data-claude-summary role="status">Consultando o Claude Code…</p>
    <div data-claude-login class="k-provider__credential" hidden>
      <p>Entre pelo terminal da máquina onde o Kairos roda, com o usuário do Kairos. O login é feito no Claude Code, da Anthropic; o Kairos não recebe a sua senha nem o token.</p>
      <code data-claude-command></code>
    </div>
    <div data-claude-usage></div>
    <div class="k-provider__actions">
      <button type="button" class="k-btn k-btn--primary" data-claude-enable hidden>Usar minha assinatura</button>
      <button type="button" class="k-btn k-btn--ghost" data-claude-check>Verificar de novo</button>
      <button type="button" class="k-btn k-btn--ghost" data-claude-disable hidden>Parar de usar</button>
    </div>
    <p class="k-provider__status k-provider__status--error" data-claude-error role="alert"></p>
  </div>`;
}

function resumo(conta) {
  const dados = [conta.account, conta.plan].filter(Boolean).join(" · ");
  const quem = dados ? ` (${dados})` : "";
  if (conta.state === "connected") return `Você está usando sua assinatura do Claude${quem}.`;
  if (conta.state === "ready") return `Assinatura encontrada${quem}. Falta ativar o uso no Kairos.`;
  if (conta.state === "signed_out") return "O Claude Code está instalado, mas ninguém entrou nele.";
  return conta.reason || "O Claude Code não está disponível.";
}

export function bindClaudeAccount(card, isActive, onChange) {
  const find = (name) => card.querySelector(`[data-claude-${name}]`);
  const botoes = [find("enable"), find("check"), find("disable")];

  async function consumo() {
    try {
      const { windows } = await api.consumoClaude();
      if (isActive()) find("usage").replaceChildren(consumoLista(windows));
    } catch (error) {
      if (isActive()) find("usage").textContent = error.body?.detail || "Não foi possível ler o consumo agora.";
    }
  }

  function mostrar(conta) {
    find("summary").textContent = resumo(conta);
    find("login").hidden = !["signed_out", "not_subscription"].includes(conta.state);
    find("command").textContent = conta.login_command;
    find("enable").hidden = conta.state !== "ready";
    find("disable").hidden = !conta.enabled;
    find("usage").textContent = "";
    if (conta.state === "connected") void consumo();
  }

  /* Uma ação por vez; o que chegar depois de sair da tela é descartado. */
  async function agir(acao, falha) {
    if (!isActive() || botoes[0].disabled) return;
    for (const botao of botoes) botao.disabled = true;
    find("error").textContent = "";
    try {
      await acao();
    } catch (error) {
      if (isActive()) find("error").textContent = error.body?.detail || falha;
    } finally {
      for (const botao of botoes) botao.disabled = false;
    }
  }

  const consultar = () => agir(async () => {
    const conta = await api.contaClaude();
    if (isActive()) mostrar(conta);
  }, "Não foi possível consultar o Claude Code.");

  find("check").addEventListener("click", () => void consultar());
  find("enable").addEventListener("click", () => agir(async () => {
    const conta = await api.ativarClaude();
    if (!isActive()) return;
    mostrar(conta);
    await onChange("Assinatura ativada. As conversas com estes modelos usam o seu plano do Claude.");
  }, "Não foi possível ativar o uso."));
  find("disable").addEventListener("click", () => agir(async () => {
    await api.removerCredencial("claude");
    const conta = await api.contaClaude();
    if (!isActive()) return;
    mostrar(conta);
    await onChange("O Kairos parou de usar a assinatura. O login continua no Claude Code.");
  }, "Não foi possível parar o uso."));
  void consultar();
}

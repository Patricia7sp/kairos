/* Aparelhos conectados e histórico de acesso, dentro de Ajustes. */
import { api } from "../api.js";

const EVENTOS = {
  user_activated: "Cadastro ativado",
  user_deactivated: "Cadastro desativado",
  code_requested: "Código pedido",
  code_rejected: "Código incorreto",
  login: "Entrada",
  logout: "Saída",
  sessions_revoked: "Sessões encerradas",
};
const esc = (valor) => String(valor).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const quando = (segundos) => new Date(segundos * 1000).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });

function aparelho(texto) {
  const navegador = [["Edg/", "Edge"], ["Firefox/", "Firefox"], ["Chrome/", "Chrome"], ["Safari/", "Safari"]]
    .find(([marca]) => texto.includes(marca))?.[1] ?? "Navegador";
  const sistema = [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android"], ["Mac OS", "Mac"], ["Windows", "Windows"], ["Linux", "Linux"]]
    .find(([marca]) => texto.includes(marca))?.[1];
  return sistema ? `${navegador} em ${sistema}` : navegador;
}

export async function acessosCard(raiz, { signal }) {
  const carregar = async (aviso = "") => {
    let dados;
    try {
      dados = await api.acessos();
    } catch {
      if (signal.aborted) return;
      raiz.hidden = false;
      raiz.innerHTML = '<h2>Acesso</h2><p role="status">Não foi possível carregar os acessos.</p>'
        + '<button class="k-btn" type="button" data-acessos-recarregar>Tentar novamente</button>';
      return;
    }
    // Sem pessoa cadastrada não existe sessão a administrar: só o token entra.
    if (signal.aborted || !dados.user) return;
    raiz.hidden = false;
    raiz.innerHTML = `
      <h2>Acesso</h2>
      <p>${esc(dados.user.name)} · ${esc(dados.user.email)}</p>
      <h3>Aparelhos conectados</h3>
      <ul class="k-acessos">${dados.sessions.map((s) => `
        <li><span>${esc(aparelho(s.device))}${s.current ? " (este)" : ""}<br>
          <small>Último uso: ${quando(s.last_seen_at)}</small></span>
          <button class="k-btn k-btn--ghost" type="button" data-encerrar="${esc(s.id)}"
            aria-label="Encerrar ${esc(aparelho(s.device))}${s.current ? ", este aparelho" : `, usado em ${quando(s.last_seen_at)}`}">Encerrar</button></li>`).join("")
        || "<li>Nenhum aparelho entrou com código.</li>"}</ul>
      ${dados.sessions.length ? '<button class="k-btn" type="button" data-encerrar="">Sair de todos os aparelhos</button>' : ""}
      <details><summary>Histórico de acesso</summary>
        <ul>${dados.access.map((a) => `<li>${quando(a.at)} · ${esc(EVENTOS[a.event] ?? a.event)}</li>`).join("")}</ul></details>
      <p role="status" aria-live="polite" data-acessos-status tabindex="-1"></p>`;
    if (aviso) {
      // A lista foi refeita e o botão usado sumiu: o foco vai para o resultado.
      const status = raiz.querySelector("[data-acessos-status]");
      status.textContent = aviso;
      status.focus();
    }
  };
  raiz.addEventListener("click", async (ev) => {
    if (ev.target.closest("[data-acessos-recarregar]")) {
      await carregar();
      return;
    }
    const botao = ev.target.closest("[data-encerrar]");
    if (!botao) return;
    botao.disabled = true;
    try {
      await api.encerrarAcesso(botao.dataset.encerrar || null);
      if (signal.aborted) return;
      // A sessão encerrada pode ser esta: só o servidor sabe, e a tela de entrada é o destino.
      if ((await api.quemSou()).authenticated) await carregar("Acesso encerrado.");
      else location.reload();
    } catch {
      botao.disabled = false;
      raiz.querySelector("[data-acessos-status]").textContent = "Não foi possível encerrar. Tente novamente.";
    }
  }, { signal });
  await carregar();
}

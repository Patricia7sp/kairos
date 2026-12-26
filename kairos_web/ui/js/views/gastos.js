/* Gastos com modelos cobrados por uso e os tetos, dentro de Ajustes. */
import { api } from "../api.js";
import { localTimeZone } from "../chat-client.js";

const esc = (valor) => String(valor).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const dolares = (valor) => `US$ ${valor.toLocaleString("pt-BR", {
  minimumFractionDigits: 2, maximumFractionDigits: valor > 0 && valor < 0.01 ? 6 : 2,
})}`;
const PERIODOS = [["today", "Hoje"], ["month", "Este mês"]];

/** O que o Chat avisa depois de uma resposta; vazio quando está tudo bem. */
export function avisoDeGastos(dados) {
  const periodo = (estado) => PERIODOS.find(([chave]) => dados?.[chave]?.state === estado);
  const atingido = periodo("reached");
  const perto = periodo("warning");
  if (!atingido && !perto) return "";
  const [chave, nome] = atingido ?? perto;
  const { spent_usd: gasto, limit_usd: limite } = dados[chave];
  const valores = `${dolares(gasto)} de ${dolares(limite)}`;
  return atingido
    ? `Limite de gastos atingido (${nome.toLowerCase()}): ${valores}. Modelos pagos ficam bloqueados; os gratuitos e as contas de assinatura continuam.`
    : `Você já usou mais de 80% do limite de gastos (${nome.toLowerCase()}): ${valores}.`;
}

function linha(nome, periodo) {
  const limite = periodo.limit_usd === null ? "sem limite" : `de ${dolares(periodo.limit_usd)}`;
  const barra = periodo.limit_usd > 0
    ? `<meter min="0" max="${periodo.limit_usd}" low="${periodo.limit_usd * 0.8}" high="${periodo.limit_usd * 0.999}"
        optimum="0" value="${periodo.spent_usd}" aria-label="${nome}: gasto em relação ao limite"></meter>` : "";
  return `<div><dt>${nome}</dt><dd><span>${dolares(periodo.spent_usd)} ${limite}</span> ${barra}</dd></div>`;
}

export async function gastosCard(raiz, { signal }) {
  const mostrar = (dados, aviso = "") => {
    const campo = (nome, rotulo, valor) => `<label class="k-field">${rotulo}
      <input class="k-input" name="${nome}" type="number" min="0" max="100000" step="0.01"
        placeholder="Sem limite" value="${valor ?? ""}"></label>`;
    const semValor = dados.month.unknown_calls;
    raiz.innerHTML = `
      <h2>Gastos</h2>
      <p>Vale para modelos cobrados por uso, em chave de API. Modelos gratuitos e contas de assinatura não entram no limite.</p>
      <dl>${PERIODOS.map(([chave, nome]) => linha(nome, dados[chave])).join("")}
        ${dados.providers.map((item) => `<div><dt>${esc(item.provider)} (mês)</dt><dd>${dolares(item.spent_usd)}</dd></div>`).join("")}</dl>
      ${semValor ? `<p data-gastos-sem-valor>${semValor} ${semValor === 1 ? "chamada paga deste mês não informou" : "chamadas pagas deste mês não informaram"} o valor e não ${semValor === 1 ? "está" : "estão"} no total.</p>` : ""}
      <form class="k-form">
        ${campo("daily_usd", "Limite por dia, em dólares", dados.today.limit_usd)}
        ${campo("monthly_usd", "Limite por mês, em dólares", dados.month.limit_usd)}
        <p>Ao atingir o limite, o Kairos para de chamar modelos pagos. A última resposta pode passar um pouco, porque o valor só é conhecido no fim. Deixe vazio para não limitar.</p>
        ${dados.unpriced.length ? `<fieldset><legend>Usar mesmo sem saber o preço</legend>
          <p>Estes provedores cobram, mas não informam quanto. O gasto deles fica fora do limite.</p>
          ${dados.unpriced.map((item) => `<label><input type="checkbox" name="unpriced" value="${esc(item.id)}" ${item.allowed ? "checked" : ""}> ${esc(item.name)}</label>`).join("")}
        </fieldset>` : ""}
        <button class="k-btn k-btn--primary" type="submit">Salvar limites</button>
      </form>
      <p role="status" aria-live="polite" data-gastos-status></p>`;
    raiz.querySelector("[data-gastos-status]").textContent = aviso;
  };
  raiz.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target;
    const botao = form.querySelector("[type=submit]");
    const status = raiz.querySelector("[data-gastos-status]");
    if (botao.disabled || !form.reportValidity()) return;
    const valor = (nome) => {
      const texto = form.elements.namedItem(nome).value.trim();
      return texto === "" ? null : Number(texto);
    };
    const pedido = {
      daily_usd: valor("daily_usd"),
      monthly_usd: valor("monthly_usd"),
      unpriced_providers: [...form.querySelectorAll("[name=unpriced]:checked")].map((item) => item.value),
      time_zone: localTimeZone(),
    };
    botao.disabled = true;
    status.textContent = "Salvando…";
    try {
      const dados = await api.salvarGastos(pedido);
      if (!signal.aborted) mostrar(dados, "Limites salvos. Já valem para a próxima chamada.");
    } catch {
      if (signal.aborted) return;
      botao.disabled = false;
      status.textContent = "Não foi possível salvar os limites. Tente novamente.";
    }
  }, { signal });
  try {
    const dados = await api.gastos();
    if (!signal.aborted) mostrar(dados);
  } catch {
    if (!signal.aborted) {
      raiz.innerHTML = '<h2>Gastos</h2><p role="status">O registro de gastos está indisponível. Enquanto isso, modelos pagos não são chamados.</p>';
    }
  }
}

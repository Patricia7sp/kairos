/* Quanto de cada limite da assinatura já foi usado, com os números do próprio serviço. */

const elemento = (nome, texto = "") => Object.assign(document.createElement(nome), { textContent: texto });
const porcento = (valor) => `${Math.round(valor)}%`;

function nome(janela) {
  const base = janela.group === "session" ? "Sessão de 5 horas" : "Semana";
  return janela.model ? `${base} · ${janela.model}` : base;
}

function renova(valor) {
  const data = new Date(valor ?? "");
  if (Number.isNaN(data.getTime())) return "";
  const texto = data.toLocaleString("pt-BR", { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  return ` · renova ${texto}`;
}

export function consumoLista(janelas) {
  if (!janelas.length) return elemento("p", "O serviço não informou limites para esta conta.");
  const lista = elemento("dl");
  lista.className = "k-consumo";
  for (const janela of janelas) {
    const barra = elemento("meter");
    Object.assign(barra, { min: 0, max: 100, low: 80, high: 99.9, optimum: 0, value: janela.percent });
    barra.setAttribute("aria-label", `${nome(janela)}: parte do limite já usada`);
    const valor = elemento("dd");
    valor.append(elemento("span", `${porcento(janela.percent)} usado${renova(janela.resets_at)}`), barra);
    const linha = elemento("div");
    linha.append(elemento("dt", nome(janela)), valor);
    lista.append(linha);
  }
  return lista;
}

/** Uma linha para o Chat: os limites gerais, sem os de um modelo só. */
export function consumoResumido(janelas) {
  return janelas.filter((janela) => !janela.model)
    .map((janela) => `${janela.group === "session" ? "sessão" : "semana"} ${porcento(janela.percent)}`)
    .join(" · ");
}

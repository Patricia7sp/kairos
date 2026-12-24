/* Sobre mim: só a pessoa escreve, e a prévia é o texto que o servidor envia. */
import { api } from "../api.js";
import { localTimeZone } from "../chat-client.js";

const situacao = (dados) => {
  if (!dados.text.trim()) return "Você ainda não escreveu nada.";
  if (!dados.enabled) return "Seu texto não é enviado: o envio está desligado.";
  if (!dados.free_models) return "Seu texto só é enviado quando o modelo da conversa é pago.";
  return "Seu texto é enviado em cada mensagem, a qualquer modelo do catálogo.";
};

export async function sobreMimView(raiz, _rota, { signal } = {}) {
  raiz.innerHTML = `
    <div class="k-page-head"><h1>Sobre mim</h1>
      <p>O que você quer que o Kairos saiba sobre você. Só você edita este texto, e ele vale já na próxima mensagem.</p></div>
    <section class="k-card">
      <form class="k-form">
        <label class="k-field">Seu texto
          <textarea class="k-input" name="text" rows="10" disabled
            placeholder="Como prefere ser chamado(a), com o que trabalha, o que está em andamento, como gosta das respostas."></textarea>
        </label>
        <p data-sobre-contagem></p>
        <p>Não escreva senhas, chaves ou documentos. O texto vai para o provedor do modelo que você usar no Chat, na Assistente Central e na linha de comando.</p>
        <label><input type="checkbox" name="enabled" disabled> Enviar este texto nas conversas</label>
        <label><input type="checkbox" name="free_models" disabled> Enviar também a modelos gratuitos ou sem preço confirmado</label>
        <p>Modelos gratuitos podem guardar ou usar o que recebem. Por isso esta opção começa desligada.</p>
        <p>O que o modelo responder fica no histórico da conversa. Se você trocar de modelo ou compartilhar a conversa, isso vai junto.</p>
        <button class="k-btn k-btn--primary" type="submit" disabled>Salvar</button>
      </form>
      <p role="status" aria-live="polite" data-sobre-status>Carregando…</p>
    </section>
    <section class="k-card">
      <h2>O que o modelo recebe antes da conversa</h2>
      <p data-sobre-situacao></p>
      <h3 data-sobre-titulo></h3>
      <pre data-sobre-previa tabindex="0" aria-label="Texto enviado" style="white-space:pre-wrap"></pre>
      <div data-sobre-gratuitos hidden>
        <h3>Modelos gratuitos ou sem preço confirmado</h3>
        <pre data-sobre-previa-gratuitos tabindex="0" aria-label="Texto enviado a modelos gratuitos" style="white-space:pre-wrap"></pre>
      </div>
      <p>Com “Usar skills” ligado no Chat, vai também a lista de nomes e descrições das skills. O Chat protegido não recebe nada disto.</p>
    </section>`;
  const form = raiz.querySelector("form");
  const { text, enabled, free_models: freeModels } = form.elements;
  const salvar = form.querySelector("[type=submit]");
  const status = raiz.querySelector("[data-sobre-status]");
  const contagem = raiz.querySelector("[data-sobre-contagem]");
  const travar = (valor) => {
    for (const campo of [text, enabled, freeModels, salvar]) campo.disabled = valor;
  };
  const contar = () => {
    contagem.textContent = `${text.value.length.toLocaleString("pt-BR")} de ${text.maxLength.toLocaleString("pt-BR")} caracteres`;
  };
  const mostrar = (dados) => {
    text.maxLength = dados.max_chars;
    text.value = dados.text;
    enabled.checked = dados.enabled;
    freeModels.checked = dados.free_models;
    contar();
    const iguais = dados.preview_paid === dados.preview_free;
    raiz.querySelector("[data-sobre-situacao]").textContent = situacao(dados);
    raiz.querySelector("[data-sobre-titulo]").textContent = iguais ? "Todos os modelos" : "Modelos pagos";
    raiz.querySelector("[data-sobre-previa]").textContent = dados.preview_paid;
    raiz.querySelector("[data-sobre-gratuitos]").hidden = iguais;
    raiz.querySelector("[data-sobre-previa-gratuitos]").textContent = dados.preview_free;
  };
  text.addEventListener("input", contar);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (salvar.disabled) return;
    const pedido = { text: text.value, enabled: enabled.checked, free_models: freeModels.checked };
    travar(true);
    status.textContent = "Salvando…";
    try {
      const dados = await api.salvarSobreMim(pedido, localTimeZone());
      if (signal?.aborted) return;
      mostrar(dados);
      status.textContent = "Salvo. Vale a partir da próxima mensagem.";
    } catch {
      if (signal?.aborted) return;
      status.textContent = "Não foi possível salvar. Seu texto continua aqui; tente novamente.";
    }
    travar(false);
  });
  try {
    const dados = await api.sobreMim(localTimeZone());
    if (signal?.aborted) return;
    mostrar(dados);
    status.textContent = dados.readable ? "" : "O arquivo salvo está ilegível e nada dele é enviado. Salvar aqui o substitui.";
    travar(false);
  } catch {
    if (!signal?.aborted) status.textContent = "Não foi possível carregar. Reabra esta página para tentar de novo.";
  }
}

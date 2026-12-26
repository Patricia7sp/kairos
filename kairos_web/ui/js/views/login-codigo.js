/* Entrada sem senha: e-mail, depois o código de seis dígitos. */
import { api } from "../api.js";

const CHAVE = "kairos.login.pedido";

function lerPedido() {
  try {
    const guardado = JSON.parse(sessionStorage.getItem(CHAVE)) ?? {};
    return guardado.validade > Date.now() ? guardado : {};
  } catch {
    return {}; // armazenamento bloqueado: o login segue, só não sobrevive ao F5
  }
}

function guardarPedido(dados) {
  try {
    if (dados) sessionStorage.setItem(CHAVE, JSON.stringify(dados));
    else sessionStorage.removeItem(CHAVE);
  } catch { /* idem */ }
}

const FALHA = "Sem resposta do servidor. Tente de novo.";

export function loginPorCodigo(raiz, { aoEntrar, usarToken }) {
  raiz.innerHTML = `
    <form class="k-login__form" data-passo="email" novalidate>
      <h2>Entrar</h2>
      <p class="k-login__ajuda">Você recebe um código de seis dígitos por e-mail. Não há senha para lembrar.</p>
      <label class="k-field">
        <span class="k-label">E-mail</span>
        <input class="k-input" type="email" name="email" autocomplete="email" required
               aria-describedby="k-login-codigo-aviso">
      </label>
      <button class="k-btn k-btn--primary k-login__enviar" type="submit">Enviar código</button>
    </form>
    <form class="k-login__form" data-passo="codigo" novalidate hidden>
      <h2>Digite o código</h2>
      <p class="k-login__ajuda" id="k-login-enviado" data-enviado></p>
      <label class="k-field">
        <span class="k-label">Código</span>
        <input class="k-input k-login__codigo" type="text" name="codigo" inputmode="numeric"
               autocomplete="one-time-code" maxlength="12" required aria-describedby="k-login-enviado k-login-codigo-aviso">
      </label>
      <button class="k-btn k-btn--primary k-login__enviar" type="submit">Entrar</button>
      <button class="k-btn k-btn--ghost" type="button" data-reenviar>Reenviar código</button>
      <button class="k-btn k-btn--ghost" type="button" data-trocar>Usar outro e-mail</button>
    </form>
    <div class="k-login__form">
      <p class="k-login__erro" id="k-login-codigo-aviso" role="alert" hidden></p>
      <p class="k-sr-only" role="status"></p>
      <button class="k-btn k-btn--ghost" type="button" data-usar-token>Entrar com token de acesso</button>
    </div>`;
  const passo = (nome) => raiz.querySelector(`[data-passo=${nome}]`);
  const email = raiz.querySelector("[name=email]");
  const codigo = raiz.querySelector("[name=codigo]");
  const aviso = raiz.querySelector("[role=alert]");
  const espera = raiz.querySelector("[role=status]");
  const reenviar = raiz.querySelector("[data-reenviar]");
  // Celular descarta a aba enquanto a pessoa lê o e-mail: sem guardar o pedido, o
  // código recebido não serviria mais. Ele não abre nada sem o código.
  let { pedido = "", destino = "", validade = 0, liberado = 0 } = lerPedido();
  let relogio;

  const avisar = (texto) => {
    aviso.textContent = texto;
    aviso.hidden = !texto;
    for (const campo of [email, codigo]) campo.toggleAttribute("aria-invalid", false);
  };
  const recusar = (campo, texto) => {
    avisar(texto);
    campo.setAttribute("aria-invalid", "true");
    campo.focus();
  };
  const mostrar = (nome) => {
    passo("email").hidden = nome !== "email";
    passo("codigo").hidden = nome !== "codigo";
    // O aviso acompanha o campo que ele manda corrigir.
    passo(nome).querySelector(".k-field").after(aviso);
    (nome === "email" ? email : codigo).focus();
  };
  const aguardar = (segundos) => {
    clearInterval(relogio);
    const fim = Date.now() + segundos * 1000;
    const pintar = () => {
      const resta = Math.ceil((fim - Date.now()) / 1000);
      reenviar.disabled = resta > 0;
      reenviar.textContent = resta > 0 ? `Reenviar código em ${resta} s` : "Reenviar código";
      if (resta > 0 && raiz.isConnected) return;
      clearInterval(relogio);
      espera.textContent = "Você já pode reenviar o código.";
    };
    relogio = setInterval(pintar, 1000);
    pintar();
  };
  const ocupado = async (botao, texto, tarefa) => {
    const original = botao.textContent;
    botao.disabled = true;
    botao.textContent = espera.textContent = texto;
    avisar("");
    try {
      await tarefa();
    } finally {
      botao.disabled = false;
      botao.textContent = original;
      espera.textContent = "";
    }
  };

  const explicar = () => {
    raiz.querySelector("[data-enviado]").textContent = `Se ${destino} tiver acesso, o código chega em instantes `
      + `e vale até ${new Date(validade).toLocaleTimeString("pt-BR", { timeStyle: "short" })}.`;
  };

  async function pedir(para) {
    try {
      const resposta = await api.pedirCodigo(para, para === destino ? pedido : "");
      pedido = resposta.challenge;
      destino = para;
      validade = Date.now() + resposta.expires_in * 1000;
      liberado = Date.now() + resposta.resend_after * 1000;
      guardarPedido({ pedido, destino, validade, liberado });
      explicar();
      codigo.value = "";
      mostrar("codigo");
      aguardar(resposta.resend_after);
    } catch (erro) {
      const segundos = erro.body?.retry_after;
      if (erro.status === 429) {
        // O código já enviado continua valendo: quem o recebeu volta a digitá-lo.
        avisar(`Aguarde ${segundos > 90 ? `${Math.ceil(segundos / 60)} minutos` : `${segundos} segundos`} para pedir outro código.`);
        if (pedido && para === destino) {
          mostrar("codigo");
          liberado = Date.now() + segundos * 1000;
          guardarPedido({ pedido, destino, validade, liberado });
          aguardar(segundos);
        }
      } else if (erro.status === 422) recusar(email, "Informe um e-mail válido.");
      else if (erro.status === 503) avisar("O envio de códigos está indisponível. Entre com o token de acesso.");
      else avisar(FALHA);
    }
  }

  passo("email").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const para = email.value.trim().toLowerCase();
    if (!para) {
      recusar(email, "Informe seu e-mail.");
      return;
    }
    void ocupado(passo("email").querySelector("[type=submit]"), "Enviando…", () => pedir(para));
  });
  passo("codigo").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const valor = codigo.value.replace(/\D/g, "");
    if (valor.length !== 6) {
      recusar(codigo, "O código tem seis dígitos.");
      return;
    }
    void ocupado(passo("codigo").querySelector("[type=submit]"), "Verificando…", async () => {
      try {
        await api.entrarComCodigo(pedido, valor);
        clearInterval(relogio);
        guardarPedido(null);
        aoEntrar();
      } catch (erro) {
        if (erro.status === 401) recusar(codigo, "Código incorreto ou vencido. Confira ou peça outro.");
        else avisar(FALHA);
        codigo.focus();
        codigo.select();
      }
    });
  });
  reenviar.addEventListener("click", async () => {
    avisar("");
    reenviar.disabled = true;
    espera.textContent = "Enviando…";
    const anterior = pedido;
    await pedir(destino);
    espera.textContent = "";
    // Depois de um envio, quem libera o botão é a contagem regressiva.
    if (pedido === anterior && !/ s$/.test(reenviar.textContent)) reenviar.disabled = false;
  });
  raiz.querySelector("[data-trocar]").addEventListener("click", () => {
    avisar("");
    mostrar("email");
  });
  raiz.querySelector("[data-usar-token]").addEventListener("click", usarToken);
  mostrar("email");
  if (pedido) {
    explicar();
    mostrar("codigo");
    if (liberado > Date.now()) aguardar((liberado - Date.now()) / 1000);
  }
}

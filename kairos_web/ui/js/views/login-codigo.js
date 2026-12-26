/* Entrada sem senha: e-mail, depois o código de seis dígitos. */
import { api } from "../api.js";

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
      <p class="k-login__ajuda" data-enviado></p>
      <label class="k-field">
        <span class="k-label">Código</span>
        <input class="k-input k-login__codigo" type="text" name="codigo" inputmode="numeric"
               autocomplete="one-time-code" maxlength="6" required aria-describedby="k-login-codigo-aviso">
      </label>
      <button class="k-btn k-btn--primary k-login__enviar" type="submit">Entrar</button>
      <button class="k-btn k-btn--ghost" type="button" data-reenviar>Reenviar código</button>
      <button class="k-btn k-btn--ghost" type="button" data-trocar>Usar outro e-mail</button>
    </form>
    <div class="k-login__form">
      <p class="k-login__erro" id="k-login-codigo-aviso" role="alert" hidden></p>
      <button class="k-btn k-btn--ghost" type="button" data-usar-token>Entrar com token de acesso</button>
    </div>`;
  const passo = (nome) => raiz.querySelector(`[data-passo=${nome}]`);
  const email = raiz.querySelector("[name=email]");
  const codigo = raiz.querySelector("[name=codigo]");
  const aviso = raiz.querySelector("[role=alert]");
  const reenviar = raiz.querySelector("[data-reenviar]");
  let pedido = "";
  let destino = "";
  let relogio;

  const avisar = (texto) => {
    aviso.textContent = texto;
    aviso.hidden = !texto;
  };
  const mostrar = (nome) => {
    passo("email").hidden = nome !== "email";
    passo("codigo").hidden = nome !== "codigo";
    (nome === "email" ? email : codigo).focus();
  };
  const aguardar = (segundos) => {
    clearInterval(relogio);
    const fim = Date.now() + segundos * 1000;
    const pintar = () => {
      const resta = Math.ceil((fim - Date.now()) / 1000);
      reenviar.disabled = resta > 0;
      reenviar.textContent = resta > 0 ? `Reenviar código em ${resta} s` : "Reenviar código";
      if (resta <= 0 || !raiz.isConnected) clearInterval(relogio);
    };
    relogio = setInterval(pintar, 1000);
    pintar();
  };
  const ocupado = async (botao, tarefa) => {
    botao.disabled = true;
    avisar("");
    try {
      await tarefa();
    } finally {
      botao.disabled = false;
    }
  };

  async function pedir(para) {
    try {
      const resposta = await api.pedirCodigo(para, para === destino ? pedido : "");
      pedido = resposta.challenge;
      destino = para;
      raiz.querySelector("[data-enviado]").textContent =
        `Se ${para} tiver acesso, o código chega em instantes e vale por ${Math.round(resposta.expires_in / 60)} minutos.`;
      codigo.value = "";
      mostrar("codigo");
      aguardar(resposta.resend_after);
    } catch (erro) {
      const espera = erro.body?.retry_after;
      if (erro.status === 429) {
        // O código já enviado continua valendo: quem o recebeu volta a digitá-lo.
        avisar(`Aguarde ${espera > 90 ? `${Math.ceil(espera / 60)} minutos` : `${espera} segundos`} para pedir outro código.`);
        if (pedido && para === destino) {
          mostrar("codigo");
          aguardar(espera);
        }
      } else if (erro.status === 422) avisar("Informe um e-mail válido.");
      else if (erro.status === 503) avisar("O envio de códigos está indisponível. Entre com o token de acesso.");
      else avisar(FALHA);
    }
  }

  passo("email").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const para = email.value.trim().toLowerCase();
    if (!para) {
      avisar("Informe seu e-mail.");
      email.focus();
      return;
    }
    void ocupado(passo("email").querySelector("[type=submit]"), () => pedir(para));
  });
  passo("codigo").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const valor = codigo.value.replace(/\D/g, "");
    if (valor.length !== 6) {
      avisar("O código tem seis dígitos.");
      codigo.focus();
      return;
    }
    void ocupado(passo("codigo").querySelector("[type=submit]"), async () => {
      try {
        await api.entrarComCodigo(pedido, valor);
        clearInterval(relogio);
        aoEntrar();
      } catch (erro) {
        avisar(erro.status === 401 ? "Código incorreto ou vencido. Confira ou peça outro." : FALHA);
        codigo.focus();
        codigo.select();
      }
    });
  });
  reenviar.addEventListener("click", () => void pedir(destino));
  raiz.querySelector("[data-trocar]").addEventListener("click", () => {
    avisar("");
    mostrar("email");
  });
  raiz.querySelector("[data-usar-token]").addEventListener("click", usarToken);
}

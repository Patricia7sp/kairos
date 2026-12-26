/* Servidor SMTP mínimo só para os testes: recebe as mensagens e devolve o último
 * código. Escuta em 127.0.0.1 e nada sai da máquina. Assim o login de teste usa o
 * mesmo caminho da produção, sem código fixo nem atalho no servidor. */
const { createServer } = require('node:net');
const { once } = require('node:events');

async function abrirCorreio() {
  const mensagens = [];
  const servidor = createServer(socket => {
    let resto = '';
    let corpo = null;
    const responder = linha => socket.write(`${linha}\r\n`);
    socket.on('error', () => {});
    socket.on('data', dados => {
      resto += dados.toString('utf8');
      for (let fim = resto.indexOf('\r\n'); fim >= 0; fim = resto.indexOf('\r\n')) {
        const linha = resto.slice(0, fim);
        resto = resto.slice(fim + 2);
        if (corpo !== null) {
          if (linha !== '.') { corpo.push(linha); continue; }
          mensagens.push(corpo.join('\n'));
          corpo = null;
          responder('250 recebida');
        } else if (/^EHLO/i.test(linha)) socket.write('250-correio\r\n250 AUTH PLAIN\r\n');
        else if (/^AUTH/i.test(linha)) responder('235 ok');
        else if (/^DATA/i.test(linha)) { corpo = []; responder('354 siga'); }
        else if (/^QUIT/i.test(linha)) { responder('221 ate logo'); socket.end(); }
        else responder('250 ok');
      }
    });
    responder('220 correio');
  });
  servidor.listen(0, '127.0.0.1');
  await once(servidor, 'listening');
  return {
    porta: servidor.address().port,
    async codigo(posicao = 1) {
      const prazo = Date.now() + 10000;
      while (mensagens.length < posicao) {
        if (Date.now() > prazo) throw new Error('O código não chegou ao correio de teste');
        await new Promise(r => setTimeout(r, 50));
      }
      const corpo = mensagens[posicao - 1].split('\n\n').slice(1).join('\n');
      const texto = /base64/i.test(mensagens[posicao - 1]) ? Buffer.from(corpo, 'base64').toString('utf8') : corpo;
      return texto.match(/\b\d{6}\b/)[0];
    },
    fechar: () => new Promise(r => servidor.close(r)),
  };
}

module.exports = { abrirCorreio };

const { readdirSync, readFileSync } = require('node:fs');
const { join } = require('node:path');

const raiz = process.argv[2] || 'test-results';
let total = 0;
for (const dir of readdirSync(raiz).filter(d => d.startsWith('painel-auditoria-'))) {
  for (const nome of readdirSync(join(raiz, dir)).filter(n => n.endsWith('.json'))) {
    const { overflow, cortes, sobreposicoes, axe } = JSON.parse(readFileSync(join(raiz, dir, nome)));
    const regras = axe.map(v => `${v.impact}:${v.id}(${v.nodes.length})`);
    console.log(dir.split('-').pop(), nome, `+${overflow}px`,
      `cortes:${cortes.length}`, `sobreposições:${sobreposicoes.length}`, ...regras);
    total++;
  }
}
console.log(`${total} combinações coletadas`);
if (!total) process.exitCode = 1;

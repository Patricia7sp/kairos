const { execFileSync, spawn } = require('node:child_process');
const { mkdtemp, readFile, rm, stat } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const { test: base, expect } = require('@playwright/test');

const cwd = resolve(__dirname, '..');
const bin = join(cwd, '.venv/bin');

const test = base.extend({
  painel: async ({ page }, use, info) => {
    const erros = [];
    const registrar = mensagem => erros.push([page.url(), mensagem]);
    page.on('pageerror', e => registrar(e.message));
    page.on('console', m => {
      if (m.type() === 'error') registrar(`${m.location().url} ${m.text()}`);
    });
    page.on('requestfailed', r => registrar(`${r.url()} ${r.failure().errorText}`));
    page.on('response', r => {
      if (r.status() >= 400) registrar(`${r.url()} ${r.status()}`);
    });
    const home = await mkdtemp(join(tmpdir(), 'kairos-qa-'));
    const env = {
      HOME: home, KAIROS_HOME: home, PATH: `${bin}:/usr/bin:/bin`,
      DOCKER_HOST: `unix://${home}/sem-docker.sock`,
    };
    let servidor;
    let runtime;
    try {
      execFileSync(join(bin, 'kairos'), ['token', 'new'], { cwd, env });
      // Como no container (s6 sobe `main-kairos runtime`), o host do runtime
      // existe ao lado da Web. Sem `agent_runtime` habilitado ele fica ocioso e
      // responde só status (D-AR.1). Sem ele, a SPA consulta um socket ausente.
      runtime = spawn(join(bin, 'kairos'), ['runtime', 'serve'], { cwd, env, stdio: 'ignore' });
      const socket = join(home, 'run', 'runtime.sock');
      const prazo = Date.now() + 15000;
      while (!(await stat(socket).then(s => s.isSocket(), () => false))) {
        if (runtime.exitCode !== null) throw new Error(`runtime saiu com ${runtime.exitCode}`);
        if (Date.now() > prazo) throw new Error('Host do runtime não abriu o socket');
        await new Promise(r => setTimeout(r, 100));
      }
      const token = (await readFile(join(home, 'web-token'), 'utf8')).trim();
      servidor = spawn(join(bin, 'python'), [
        '-m', 'uvicorn', 'kairos_web.server:app', '--host', '127.0.0.1', '--port', '0',
        '--no-access-log',
      ], { cwd, env });
      let url;
      const linhas = createInterface({ input: servidor.stderr });
      for await (const linha of linhas) {
        url = linha.match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
        if (url) break;
        if (!linha.startsWith('INFO')) console.error(linha);
      }
      if (!url) throw new Error('Servidor não iniciou');
      await page.goto(url);
      await page.locator('[name=token]').fill(token);
      await page.getByRole('button', { name: 'Entrar' }).click();
      await expect(page.locator('nav [aria-current=page]')).toHaveCount(1);
      expect((await page.context().cookies()).some(c => c.httpOnly)).toBe(true);
      await use({ page, erros });
      await info.attach('erros', { body: JSON.stringify(erros), contentType: 'application/json' });
      expect(erros).toEqual([]);
    } finally {
      if (servidor?.pid && servidor.exitCode === null && !servidor.signalCode) {
        const saiu = once(servidor, 'exit');
        servidor.kill();
        const limite = setTimeout(() => servidor.kill('SIGKILL'), 3000);
        await saiu;
        clearTimeout(limite);
      }
      if (runtime?.pid && runtime.exitCode === null && !runtime.signalCode) {
        const saiu = once(runtime, 'exit');
        runtime.kill('SIGINT');
        const limite = setTimeout(() => runtime.kill('SIGKILL'), 5000);
        await saiu;
        clearTimeout(limite);
      }
      await rm(home, { recursive: true, force: true });
    }
  },
});

module.exports = { test, expect };

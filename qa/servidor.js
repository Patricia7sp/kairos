const { execFileSync, spawn } = require('node:child_process');
const { mkdir, mkdtemp, readFile, rm, stat, writeFile } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const { test: base, expect } = require('@playwright/test');
const { abrirCorreio } = require('./correio');

const cwd = resolve(__dirname, '..');
const bin = join(cwd, '.venv/bin');
const python = join(bin, 'python');
const cli = ['-m', 'kairos_cli.main'];

const test = base.extend({
  chatLocal: [false, { option: true }],
  modeloPadrao: ['openrouter/free', { option: true }],
  skills: [{}, { option: true }],
  loginPorCodigo: [false, { option: true }],
  // Programas falsos, à frente do PATH: nome → texto do executável.
  programas: [{}, { option: true }],
  painel: async ({ page, chatLocal, modeloPadrao, skills, loginPorCodigo, programas }, use, info) => {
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
      HOME: home, KAIROS_HOME: home, PATH: `${join(home, 'programas')}:${bin}:/usr/bin:/bin`,
      // É o agent_runtime desabilitado no home novo que evita o uso do Docker.
      // DOCKER_HOST não isola o backend: ele usa unix:///var/run/docker.sock fixo.
      DOCKER_HOST: `unix://${home}/sem-docker.sock`,
    };
    let servidor;
    let runtime;
    let correio;
    const saida = [];
    let concluido = false;
    try {
      execFileSync(python, [...cli, 'token', 'new'], { cwd, env });
      // O broker atende ao status e ao catálogo do Assistente mesmo desabilitado.
      // Só ele recebe a autoridade privada, sem projetos nem permissões.
      const autoridade = join(home, 'autoridade');
      await mkdir(autoridade, { mode: 0o700 });
      const broker = { ...env, KAIROS_PROJECT_AUTHORITY_HOME: autoridade };
      execFileSync(python, [
        '-c', 'from kairos_tools.authorization import configured_project_authority; configured_project_authority().initialize()',
      ], { cwd, env: broker });
      runtime = spawn(python, [...cli, 'runtime', 'serve'], { cwd, env: broker, stdio: 'ignore' });
      // events.once rejeita em 'error' (inclusive ENOENT) antes de 'spawn'.
      await once(runtime, 'spawn');
      const socket = join(home, 'run', 'runtime.sock');
      const prazo = Date.now() + 15000;
      while (!(await stat(socket).then(s => s.isSocket(), () => false))) {
        if (runtime.exitCode !== null) throw new Error(`runtime saiu com ${runtime.exitCode}`);
        if (Date.now() > prazo) throw new Error('Host do runtime não abriu o socket');
        await new Promise(r => setTimeout(r, 100));
      }
      await mkdir(join(home, 'programas'));
      for (const [nome, texto] of Object.entries(programas)) {
        await writeFile(join(home, 'programas', nome), texto, { mode: 0o755 });
      }
      const token = (await readFile(join(home, 'web-token'), 'utf8')).trim();
      for (const [caminho, texto] of Object.entries(skills)) {
        await mkdir(join(home, 'skills', caminho), { recursive: true });
        await writeFile(join(home, 'skills', caminho, 'SKILL.md'), texto);
      }
      if (chatLocal) {
        env.KAIROS_DISABLE_KEYRING = '1';
        env.KAIROS_VAULT_PASSPHRASE_FILE = join(home, 'vault-test');
        await writeFile(env.KAIROS_VAULT_PASSPHRASE_FILE, require('node:crypto').randomUUID(), { mode: 0o600 });
        await writeFile(join(home, 'config.yaml'), `provider: openrouter\nmodel: ${modeloPadrao}\n`);
      }
      if (loginPorCodigo) {
        correio = await abrirCorreio();
        execFileSync(python, [...cli, 'user', 'create', '--email', 'qa@exemplo.org', '--name', 'Kairos QA Agent'], { cwd, env });
        execFileSync(python, ['-c', `
import sys
from pathlib import Path
from kairos_gateway.adapters.config import load_config, save_config, save_platform_secret
home, porta = Path(sys.argv[1]), int(sys.argv[2])
doc = load_config(home)
doc["email"].update(enabled=True, smtp_host="127.0.0.1", smtp_port=porta, tls=False, from_addr="kairos@exemplo.org")
save_config(home, doc)
save_platform_secret(home, "email", "sintetica")
`, home, String(correio.porta)], { cwd, env });
      }
      servidor = spawn(python, [
        '-m', 'uvicorn', chatLocal ? 'qa.chat_app:app' : 'kairos_web.server:app', '--host', '127.0.0.1', '--port', '0',
        '--no-access-log',
      ], { cwd, env });
      const url = await new Promise((resolve, reject) => {
        servidor.once('error', reject);
        servidor.once('close', codigo => reject(new Error(`Uvicorn saiu antes de iniciar: ${codigo}`)));
        for (const canal of ['stdout', 'stderr']) {
          const linhas = createInterface({ input: servidor[canal] });
          linhas.on('line', linha => {
            saida.push(`[${canal}] ${linha}`);
            const endereco = linha.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/);
            if (endereco) resolve(endereco[1]);
          });
        }
      });
      await page.goto(url);
      if (correio) {
        await page.locator('[name=email]').fill('qa@exemplo.org');
        await page.screenshot({ path: info.outputPath('login-email.png') });
        await page.getByRole('button', { name: 'Enviar código' }).click();
        await page.locator('[name=codigo]').fill(await correio.codigo());
        await page.screenshot({ path: info.outputPath('login-codigo.png') });
      } else await page.locator('[name=token]').fill(token);
      await page.getByRole('button', { name: 'Entrar', exact: true }).click();
      await expect(page.locator('nav [aria-current=page]')).toHaveCount(1);
      expect((await page.context().cookies()).some(c => c.httpOnly)).toBe(true);
      await use({ page, erros });
      await info.attach('erros', { body: JSON.stringify(erros), contentType: 'application/json' });
      expect(erros).toEqual([]);
      concluido = true;
    } finally {
      await correio?.fechar();
      if (servidor?.pid && servidor.exitCode === null && !servidor.signalCode) {
        const saiu = once(servidor, 'close');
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
      if (!concluido || info.status !== 'passed') {
        await info.attach('uvicorn.log', { body: saida.join('\n'), contentType: 'text/plain' });
      }
    }
  },
});

module.exports = { test, expect };

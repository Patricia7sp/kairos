const { readFile } = require('node:fs/promises');
const { test, expect } = require('./servidor');
test.use({ chatLocal: true, actionTimeout: 20000 });
test.setTimeout(180000);

// A API de fala não existe em todos os Chromium de CI. Simule apenas a fronteira do navegador.
function prepararFala() {
  window.SpeechRecognition = class extends EventTarget {
    start() {
      window.ultimaEscuta = this;
      this.dispatchEvent(new Event('start'));
    }
    abort() { this.dispatchEvent(new Event('end')); }
  };
  window.SpeechSynthesisUtterance = class {
    constructor(text) { this.text = text; }
  };
  Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: {
    getVoices: () => [],
    cancel: () => { window.ultimaLeitura = null; },
    speak: fala => {
      window.ultimaLeitura = fala;
      fala.onstart?.();
    },
  } });
}

async function testarExportacao(page, info, id, acionar) {
  const dialogo = page.getByRole('dialog', { name: 'Exportar conversa' });
  const baixar = async (formato, extensao) => {
    await acionar('Exportar…');
    await expect(dialogo).toContainText('Plano semanal');
    await expect(dialogo.getByRole('button', { name: 'Cancelar' })).toBeInViewport();
    expect(await dialogo.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    if (formato === 'Markdown') await page.screenshot({ path: info.outputPath('exportar.png') });
    const [arquivo] = await Promise.all([
      page.waitForEvent('download', { timeout: 15000 }),
      dialogo.getByRole('button', { name: `Exportar ${formato}` }).click(),
    ]);
    await expect(dialogo).toBeHidden();
    expect(arquivo.suggestedFilename()).toBe(`kairos-session-${id}.${extensao}`);
    const texto = await readFile(await arquivo.path(), 'utf8');
    expect(texto).not.toContain('Planejar a próxima viagem');
    expect(texto).not.toContain('Consultar os horários');
    return texto;
  };
  const markdown = await baixar('Markdown', 'md');
  expect(markdown).toContain('# Plano semanal');
  expect(markdown).toContain('Primeira linha\nSegunda linha');
  expect(markdown).toContain('Resposta 2 de qa/segundo:free');
  const dados = JSON.parse(await baixar('JSON', 'json'));
  expect(dados.session).toMatchObject({ id, title: 'Plano semanal' });
  expect(dados.messages.filter(m => m.role === 'user').map(m => m.content)).toEqual([
    'Primeira linha\nSegunda linha', 'Rascunho em andamento',
  ]);
  expect(dados.messages).toContainEqual(expect.objectContaining({
    role: 'assistant', content: 'Resposta 2 de qa/segundo:free',
  }));
}

async function testarHistorico(page, info, abrirHistorico) {
  const campo = page.locator('[data-chat-form] textarea');
  const conversas = page.locator('[data-session-list] [data-session-id]');
  await campo.fill('Planejar a próxima viagem');
  await campo.press('Enter');
  await expect(page.locator('[data-chat-messages]')).toContainText('Resposta 1 de ', { timeout: 25000 });
  await expect(campo).toBeEnabled();
  await campo.fill('Consultar os horários');
  const endereco = page.url();
  await abrirHistorico();
  await expect(conversas.nth(1)).toContainText('Plano semanal');
  const anterior = await conversas.nth(1).getAttribute('data-session-id');
  const atual = await conversas.first().getAttribute('data-session-id');
  const menu = page.locator(`[data-session-menu="${anterior}"]`);
  const acionar = async nome => {
    await menu.locator('summary').press('Enter');
    await expect(menu.getByRole('menuitem', { name: 'Excluir' })).toBeInViewport();
    await menu.getByRole('menuitem', { name: nome, exact: true }).click();
  };
  const verificar = async fixada => {
    const plano = conversas.nth(fixada ? 0 : 1);
    await expect(plano).toHaveAttribute('data-session-id', anterior);
    await expect(plano).toHaveAttribute('data-pinned', String(fixada));
    await expect(page.locator('[data-session-id][aria-current=true]')).toHaveAttribute('data-session-id', atual);
    await expect(page).toHaveURL(endereco);
    await expect(campo).toHaveValue('Consultar os horários');
  };
  const alterarEReabrir = async (nome, fixada) => {
    await acionar(nome);
    await verificar(fixada);
    await expect(menu.locator('summary')).toBeFocused();
    await page.reload();
    await expect(campo).toHaveValue('Consultar os horários', { timeout: 20000 });
    await abrirHistorico();
    await verificar(fixada);
  };
  await alterarEReabrir('Fixar', true);
  await page.screenshot({ path: info.outputPath('fixada.png') });
  await testarExportacao(page, info, anterior, acionar);
  await verificar(true);
  await expect(menu.locator('summary')).toBeFocused();
  await alterarEReabrir('Desafixar', false);
  await acionar('Organizar…');
  const organizar = page.getByRole('dialog', { name: 'Organizar conversa' });
  await organizar.getByLabel('Pasta', { exact: true }).fill('Planejamento');
  await organizar.getByRole('checkbox', { name: 'Favorita' }).check();
  await page.screenshot({ path: info.outputPath('organizar.png') });
  await organizar.getByRole('button', { name: 'Salvar' }).click();
  await expect(conversas.nth(1)).toContainText('Planejamento');
  await expect(menu.locator('summary')).toBeFocused();
  await page.reload();
  await expect(campo).toHaveValue('Consultar os horários', { timeout: 20000 });
  await abrirHistorico();
  await verificar(false);
  const pastas = page.getByRole('combobox', { name: 'Filtrar por pasta' });
  const favoritas = page.getByRole('button', { name: 'Somente favoritas' });
  await pastas.selectOption({ label: 'Planejamento' });
  await expect(conversas).toHaveCount(1);
  await favoritas.click();
  await expect(favoritas).toHaveAttribute('aria-pressed', 'true');
  await expect(conversas.first()).toHaveAttribute('data-session-id', anterior);
  await expect(page.locator('[data-history-notice]')).toBeEmpty();
  await page.screenshot({ path: info.outputPath('organizacao.png') });
  await acionar('Organizar…');
  await organizar.getByLabel('Pasta', { exact: true }).fill('');
  await organizar.getByRole('checkbox', { name: 'Favorita' }).uncheck();
  await organizar.getByRole('button', { name: 'Salvar' }).click();
  await expect(conversas).toHaveCount(0);
  await pastas.selectOption({ label: 'Sem pasta' });
  await expect(page.locator('[data-history-notice]')).toBeEmpty();
  await expect(conversas).toHaveCount(0);
  await favoritas.click();
  await expect(conversas).toHaveCount(2);
  await verificar(false);
  await conversas.nth(1).click();
}

test('chat com serviço real, provedor HTTP local e histórico após F5', async ({ painel: { page } }, info) => {
  const abrir = async id => {
    await page.evaluate(rota => { location.hash = '#/' + rota; }, id);
    await expect(page.locator('nav [aria-current="page"]')).toHaveAttribute('data-rota', id);
  };
  const provedor = page.locator('[data-provider="openrouter"]');
  const verificar = async (valor, estado) => {
    await provedor.locator('input[name=secret]').fill(valor);
    await provedor.locator('[data-credential-form] button[type=submit]').click();
    await expect(provedor.locator('[data-provider-status]')).toContainText('salva no cofre', { timeout: 20000 });
    await provedor.locator('[data-test-provider]').click();
    await expect(provedor.locator('[data-provider-connection]')).toHaveText(estado, { timeout: 20000 });
  };
  const trocar = page.getByRole('button', { name: /Trocar modelo/ });
  const modelo = page.locator('[data-pick-model="openrouter/qa/segundo:free"]');
  const descobrir = page.getByRole('button', { name: 'Buscar gratuitos do OpenRouter' });
  await abrir('chat');
  await trocar.click();
  await descobrir.click();
  await expect(modelo).toContainText('Gratuito · requer chave');
  await expect(page.locator('[data-model-free-hint]')).toContainText('chave do OpenRouter');
  await page.locator('[data-picker-close]').click();
  await abrir('provedores');
  await verificar('invalida-qa', 'Falha na conexão');
  page.once('dialog', dialog => dialog.accept());
  await verificar('fixture-kairos-local', 'Conexão verificada');
  await abrir('chat');
  const campo = page.locator('[data-chat-form] textarea');
  await expect(campo).toBeEnabled({ timeout: 20000 });
  await campo.fill('Primeira linha');
  await campo.press('Shift+Enter');
  await campo.pressSequentially('Segunda linha');
  await expect(campo).toHaveValue('Primeira linha\nSegunda linha');
  await campo.press('Enter');
  const historico = page.locator('[data-chat-messages]');
  await expect(historico).toContainText('Resposta 1 de openrouter/free', { timeout: 25000 });
  await expect(campo).toBeEnabled();
  await campo.fill('Rascunho em andamento');
  const url = page.url();
  await page.reload();
  await expect(historico).toContainText('Resposta 1 de openrouter/free', { timeout: 20000 });
  await expect(campo).toHaveValue('Rascunho em andamento');
  await expect(trocar).toHaveAccessibleName(/Trocar modelo.*OpenRouter/i);
  await trocar.press('Space');
  const dialogo = page.getByRole('dialog', { name: 'Escolher modelo' });
  const pago = page.locator('[data-pick-model="openrouter/qa/conflito:free"]');
  const incerto = page.locator('[data-pick-model="openrouter/qa/indefinido"]');
  await expect(pago).toContainText('Pago · por uso');
  await expect(incerto).toContainText('Preço não informado');
  await descobrir.press('Enter');
  await expect(dialogo.getByRole('status')).toHaveText('Catálogo atualizado.');
  await expect(page.locator('[data-model-provider]')).toHaveValue('openrouter');
  await expect(page.locator('[data-model-type]')).toHaveValue('free');
  await expect(pago).toHaveCount(0);
  await expect(incerto).toHaveCount(0);
  await expect(modelo).toBeVisible();
  await expect(dialogo.locator('[aria-current=true]')).toHaveAttribute('data-pick-model', 'openrouter/openrouter/free');
  await expect(campo).toHaveValue('Rascunho em andamento');
  await expect(page).toHaveURL(url);
  expect(await dialogo.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('gratuitos.png') });
  await page.locator('[data-model-search]').fill('Segundo modelo');
  await expect(page.locator('[data-model-count]')).toHaveText('1 modelo');
  await expect(modelo).toBeVisible();
  await page.screenshot({ path: info.outputPath('seletor.png') });
  await modelo.click();
  await expect(page.locator('[data-model-label]')).toHaveText('Segundo modelo QA');
  await expect(page).toHaveURL(url);
  await campo.press('Enter');
  await expect(historico).toContainText('Resposta 2 de qa/segundo:free', { timeout: 20000 });
  const contexto = page.locator('[data-context-toggle]');
  const abrirContexto = async () => {
    if (await contexto.getAttribute('aria-expanded') !== 'true') await contexto.click();
    await expect(contexto).toHaveAttribute('aria-expanded', 'true');
  };
  const fecharContexto = async () => {
    if (await contexto.getAttribute('aria-expanded') === 'true') await contexto.click();
    await expect(contexto).toHaveAttribute('aria-expanded', 'false');
  };
  const verificarConsumo = async () => {
    await abrirContexto();
    const consumo = page.locator('[data-conversation-usage]');
    await expect(consumo).toBeVisible();
    await expect(consumo.locator('[data-usage-input]')).toHaveText('18');
    await expect(consumo.locator('[data-usage-output]')).toHaveText('8');
  };
  await verificarConsumo();
  await page.screenshot({ path: info.outputPath('consumo.png') });
  await fecharContexto();
  await page.reload();
  await expect(historico).toContainText('Resposta 2 de qa/segundo:free', { timeout: 20000 });
  await verificarConsumo();
  await fecharContexto();
  const abrirHistorico = async () => {
    if (await page.locator('button[data-history-open]').isVisible()) await page.locator('button[data-history-open]').click();
  };
  await abrirHistorico();
  await page.locator('[data-session-menu] summary').first().click();
  page.once('dialog', dialog => dialog.accept('Plano semanal'));
  await page.locator('[data-menu-action="rename"]').first().click();
  await expect(page.locator('[data-session-id]').first()).toContainText('Plano semanal');
  await page.locator('[data-new-chat]').click();
  await expect(historico).not.toContainText('Resposta 2');
  await abrirContexto();
  await expect(page.locator('[data-conversation-usage]')).toContainText('Nenhum consumo registrado');
  await expect(page.locator('[data-usage-input], [data-usage-output]')).toHaveCount(0);
  await fecharContexto();
  await testarHistorico(page, info, abrirHistorico);
  await expect(historico).toContainText('Resposta 2 de qa/segundo:free');
  await verificarConsumo();
  await fecharContexto();
  await page.reload();
  await expect(page.locator('[data-chat-title]')).toHaveText('Plano semanal', { timeout: 20000 });
  await expect(page.locator('[data-model-label]')).toHaveText('Segundo modelo QA');
  await verificarConsumo();
  await fecharContexto();
  await page.screenshot({ path: info.outputPath('conversa.png') });
  await page.evaluate(prepararFala);
  await abrir('voz');
  const voz = page.locator('[data-voz]');
  await expect(voz.locator('[data-history]')).toContainText('Resposta 2 de qa/segundo:free');
  await voz.locator('[data-mic]').click();
  await expect(voz.locator('[data-voice-notice]')).toBeVisible();
  await expect(voz.locator('[data-accept-voice]')).toBeFocused();
  await expect(voz.locator('[data-accept-voice]')).toBeInViewport();
  expect(await voz.locator('[data-accept-voice]').evaluate(el => el.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44);
  await page.screenshot({ path: info.outputPath('consentimento.png') });
  await voz.locator('[data-cancel-voice]').click();
  await expect(voz.locator('[data-mic]')).toBeFocused();
  expect(await page.evaluate(() => Boolean(window.ultimaEscuta))).toBe(false);
  await voz.locator('[data-mic]').click();
  await voz.locator('[data-accept-voice]').click();
  await expect(voz.locator('[data-presence]')).toHaveAttribute('data-presence', 'listening');
  await page.evaluate(() => {
    const event = new Event('result');
    event.results = [Object.assign([{ transcript: 'Revisar meu plano' }], { isFinal: true })];
    window.ultimaEscuta.dispatchEvent(event);
    window.ultimaEscuta.dispatchEvent(new Event('end'));
  });
  await expect(voz.locator('textarea')).toHaveValue('');
  await expect(voz.locator('[data-use-transcript]')).toBeFocused();
  await voz.locator('[data-use-transcript]').click();
  await expect(voz.locator('textarea')).toHaveValue('Revisar meu plano');
  await voz.locator('[data-speak]').check();
  await voz.locator('button[type=submit]').click();
  await expect(voz.locator('[data-history]')).toContainText('Resposta 3 de qa/segundo:free', { timeout: 20000 });
  await expect(voz.locator('[data-presence]')).toHaveAttribute('data-presence', 'speaking');
  expect(await page.evaluate(() => window.ultimaLeitura.text)).toBe('Resposta 3 de qa/segundo:free');
  await voz.locator('[data-stop]').click();
  expect(await page.evaluate(() => window.ultimaLeitura)).toBeNull();
  await voz.locator('.k-voz__chat-link').click();
  await expect(historico).toContainText('Resposta 3 de qa/segundo:free');
  await expect(page.locator('[data-chat-title]')).toHaveText('Plano semanal');
  await abrir('provedores');
  page.once('dialog', dialog => dialog.accept());
  await provedor.locator('[data-remove-credential]').click();
  await expect(provedor.locator('[data-provider-status]')).toContainText('removida do cofre');
});

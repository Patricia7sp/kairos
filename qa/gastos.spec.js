const { test, expect } = require('./servidor');
const { AxeBuilder } = require('@axe-core/playwright');
test.use({ chatLocal: true, actionTimeout: 20000 });
test.setTimeout(180000);

test('o limite de gastos para o modelo pago e deixa o gratuito passar', async ({ painel: { page } }, info) => {
  const abrir = async id => {
    await page.evaluate(rota => { location.hash = '#/' + rota; }, id);
    await expect(page.locator('nav [aria-current="page"]')).toHaveAttribute('data-rota', id);
  };
  const enviar = async texto => {
    const campo = page.locator('[data-chat-form] textarea');
    await expect(campo).toBeEnabled();
    await campo.fill(texto);
    await campo.press('Enter');
  };
  const escolher = async id => {
    await page.getByRole('button', { name: /Trocar modelo/ }).click();
    const gratuitos = page.getByRole('button', { name: 'Buscar gratuitos do OpenRouter' });
    if (await gratuitos.isVisible()) await gratuitos.click();
    await page.locator('[data-model-type]').selectOption(id.endsWith(':free') ? 'free' : '');
    await page.locator(`[data-pick-model="openrouter/${id}"]`).click();
  };
  const ultima = page.locator('[data-chat-messages] article').last();
  const gastos = page.locator('[data-gastos]');

  await abrir('ajustes');
  await expect(gastos.locator('[name=daily_usd]')).toHaveValue('1');
  await gastos.locator('[name=daily_usd]').fill('0.01');
  await gastos.getByRole('button', { name: 'Salvar limites' }).click();
  await expect(gastos.locator('[data-gastos-status]')).toContainText('Limites salvos');

  await abrir('provedores');
  const provedor = page.locator('[data-provider="openrouter"]');
  await provedor.locator('input[name=secret]').fill('fixture-kairos-local');
  await provedor.locator('[data-credential-form] button[type=submit]').click();
  await expect(provedor.locator('[data-provider-status]')).toContainText('salva no cofre');

  await abrir('chat');
  await escolher('qa/pago');
  await enviar('Primeira');
  await expect(ultima).toContainText('Resposta 1', { timeout: 25000 });
  await expect(page.locator('[data-spending-notice]')).toContainText('Limite de gastos atingido');
  await page.screenshot({ path: info.outputPath('aviso.png') });
  await enviar('Segunda');
  await expect(page.locator('[data-chat-messages]')).toContainText('US$ 0,02 de US$ 0,01', { timeout: 25000 });

  await escolher('qa/segundo:free');
  await enviar('Terceira');
  await expect(ultima).toContainText('qa/segundo:free', { timeout: 25000 });

  await abrir('ajustes');
  await expect(gastos).toContainText('US$ 0,02');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const { violations } = await new AxeBuilder({ page }).include('[data-gastos]').analyze();
  expect(violations.map(v => [v.id, v.nodes.map(n => n.target)])).toEqual([]);
  await page.screenshot({ path: info.outputPath('gastos.png'), fullPage: true });
});

const { test, expect } = require('./servidor');
test.use({ chatLocal: true, actionTimeout: 20000 });

test('a entrada com ChatGPT guia a pessoa e recusa um endereço que não é desta tentativa', async ({ painel: { page, erros } }, info) => {
  await page.evaluate(() => { location.hash = '#/provedores'; });
  const cartao = page.locator('[data-provider="chatgpt"]');
  for (const oculto of ['other', 'logout', 'usage', 'steps']) {
    await expect(cartao.locator(`[data-chatgpt-${oculto}]`)).toBeHidden();
  }
  await cartao.getByRole('button', { name: 'Continuar com ChatGPT' }).click();
  await expect(cartao.locator('[data-chatgpt-link]')).toHaveAttribute('href', /^https:\/\/auth\.openai\.com\/api\/accounts\/authorize\?/);
  await cartao.locator('#chatgpt-address').fill('http://127.0.0.1:47615/auth/callback?code=c&state=outro');
  await cartao.getByRole('button', { name: 'Concluir' }).click();
  await expect(cartao.getByRole('alert')).toContainText('não é o endereço de retorno');
  await expect(cartao.locator('[data-chatgpt-steps]')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  // A recusa provocada aqui é o único erro aceito; qualquer outro reprova na fixture.
  const recusas = erros.splice(0);
  expect(recusas.length).toBeGreaterThan(0);
  for (const [, texto] of recusas) expect(texto).toMatch(/chatgpt\/account\/complete .*409/);
  await cartao.screenshot({ path: info.outputPath('conta-chatgpt.png') });
});

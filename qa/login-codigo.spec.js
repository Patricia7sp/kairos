const { test, expect } = require('./servidor');

test.use({ chatLocal: true, loginPorCodigo: true });

test('entra com o código recebido, mantém a sessão e a encerra', async ({ painel, context }, info) => {
  const { page } = painel;
  await page.reload();
  await expect(page.locator('nav [aria-current=page]')).toHaveCount(1);
  const cookie = (await context.cookies()).find(c => c.name === 'kairos_session');
  expect(cookie.httpOnly).toBe(true);
  expect(cookie.expires - Date.now() / 1000).toBeGreaterThan(29 * 86400);

  await page.goto(`${new URL(page.url()).origin}/#/ajustes`);
  const acesso = page.locator('[data-acessos]');
  await expect(acesso.getByText('(este)')).toBeVisible();
  await acesso.scrollIntoViewIfNeeded();
  await page.screenshot({ path: info.outputPath('acessos.png') });
  await acesso.getByRole('button', { name: 'Sair de todos os aparelhos' }).click();
  await expect(page.getByRole('button', { name: 'Enviar código' })).toBeVisible();
});

test('depois de Sair, o código por e-mail continua oferecido', async ({ painel }) => {
  const { page } = painel;
  if (!await page.locator('[data-sair]').isVisible()) await page.locator('[data-menu]').click();
  await page.locator('[data-sair]').click();
  await expect(page.getByRole('button', { name: 'Enviar código' })).toBeVisible();
});

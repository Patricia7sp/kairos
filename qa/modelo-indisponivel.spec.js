const { test, expect } = require('./servidor');
// O provedor retirou o modelo escolhido como padrão da instalação.
test.use({ chatLocal: true, modeloPadrao: 'qa/retirado:free', actionTimeout: 20000 });
test.setTimeout(180000);

test('modelo retirado é explicado e a conversa segue após a escolha', async ({ painel: { page } }, info) => {
  const abrir = async id => {
    await page.evaluate(rota => { location.hash = '#/' + rota; }, id);
    await expect(page.locator('nav [aria-current="page"]')).toHaveAttribute('data-rota', id);
  };
  await abrir('provedores');
  const provedor = page.locator('[data-provider="openrouter"]');
  await provedor.locator('input[name=secret]').fill('fixture-kairos-local');
  await provedor.locator('[data-credential-form] button[type=submit]').click();
  await expect(provedor.locator('[data-provider-status]')).toContainText('salva no cofre');

  await abrir('chat');
  const campo = page.locator('[data-chat-form] textarea');
  const mensagens = page.locator('[data-chat-messages]');
  await expect(campo).toBeEnabled();
  await campo.fill('Organize minha semana');
  await campo.press('Enter');
  await expect(mensagens).toContainText('qa/retirado:free não está disponível');
  await page.screenshot({ path: info.outputPath('indisponivel.png') });
  await expect(page.locator('[data-chat-status]')).toHaveText('Nada foi respondido.');
  await expect(campo).toHaveValue('Organize minha semana');
  // Nenhuma resposta veio de outro modelo sem que a pessoa escolhesse.
  await expect(mensagens).not.toContainText('Resposta');

  await page.getByRole('button', { name: /Trocar modelo/ }).click();
  await page.getByRole('button', { name: 'Buscar gratuitos do OpenRouter' }).click();
  await page.locator('[data-pick-model="openrouter/qa/segundo:free"]').click();
  await expect(campo).toBeEnabled();
  await campo.fill('Organize minha semana');
  await campo.press('Enter');
  await expect(mensagens).toContainText('de qa/segundo:free', { timeout: 25000 });
  await page.screenshot({ path: info.outputPath('retomada.png') });
});

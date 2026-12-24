const { test, expect } = require('./servidor');
test.use({
  chatLocal: true, actionTimeout: 20000,
  skills: {
    'docs/revisar-docs': '---\nname: revisar-docs\ndescription: Revise documentos.\n---\nLeia em voz alta antes de publicar.',
  },
});
test.setTimeout(180000);

test('o chat usa skills de categoria e só envia Sobre mim quando permitido', async ({ painel: { page } }, info) => {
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
  const ultima = page.locator('[data-chat-messages] article').last();

  await abrir('sobre-mim');
  const form = page.locator('main form');
  const previa = page.locator('[data-sobre-previa]');
  await expect(previa).toContainText('Você é o Kairos');
  await form.locator('textarea').fill('Prefiro respostas em tópicos.');
  await form.getByRole('button', { name: 'Salvar' }).click();
  await expect(page.locator('[data-sobre-status]')).toContainText('Salvo');
  await expect(page.locator('[data-sobre-situacao]')).toContainText('é pago');
  await expect(previa).toContainText('em tópicos');
  await expect(page.locator('[data-sobre-previa-gratuitos]')).toContainText('Você é o Kairos');
  await expect(page.locator('[data-sobre-previa-gratuitos]')).not.toContainText('em tópicos');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('sobre-mim.png'), fullPage: true });

  await abrir('provedores');
  const provedor = page.locator('[data-provider="openrouter"]');
  await provedor.locator('input[name=secret]').fill('fixture-kairos-local');
  await provedor.locator('[data-credential-form] button[type=submit]').click();
  await expect(provedor.locator('[data-provider-status]')).toContainText('salva no cofre');

  await abrir('chat');
  await page.getByRole('button', { name: /Trocar modelo/ }).click();
  await page.getByRole('button', { name: 'Buscar gratuitos do OpenRouter' }).click();
  await page.locator('[data-pick-model="openrouter/qa/ferramentas:free"]').click();
  await enviar('Revise meu texto');
  await expect(ultima).toContainText('Skill lida: Leia em voz alta antes de publicar.', { timeout: 25000 });
  await expect(page.locator('[data-context-skills]')).toHaveText('1 disponíveis');
  await page.screenshot({ path: info.outputPath('skills.png') });

  const usar = page.getByLabel('Usar skills');
  await expect(usar).toBeChecked();
  await usar.uncheck();
  await enviar('Quem é você?');
  await expect(ultima).toContainText('Contexto recebido: Você é o Kairos', { timeout: 25000 });
  await expect(ultima).not.toContainText('revisar-docs');
  await expect(ultima).not.toContainText('em tópicos');

  await abrir('sobre-mim');
  await form.getByLabel('Enviar também a modelos gratuitos').check();
  await form.getByRole('button', { name: 'Salvar' }).click();
  await expect(page.locator('[data-sobre-gratuitos]')).toBeHidden();
  await abrir('chat');
  await expect(usar).not.toBeChecked();
  await enviar('E agora?');
  await expect(ultima).toContainText('Prefiro respostas em tópicos.', { timeout: 25000 });
});

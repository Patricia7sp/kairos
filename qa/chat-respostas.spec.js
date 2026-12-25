const { test, expect } = require('./servidor');
const { AxeBuilder } = require('@axe-core/playwright');
test.use({ chatLocal: true, actionTimeout: 20000 });
test.setTimeout(180000);

const RESPOSTA = `## Plano da semana

1. Revisar o **contrato**
2. Responder os e-mails

| Dia | Tarefa | Observação |
| --- | --- | --- |
| Segunda | Contrato | uma-observacao-longa-sem-nenhum-espaco-para-quebrar |

\`\`\`python
def proximo(dia): return {"segunda": "terça", "terça": "quarta"}.get(dia, "segunda") or "uma linha bem longa"
\`\`\`

![rastreador](https://rastreador.test/pixel.png)

Veja [a documentação](https://example.com/docs).`;

test('começo de conversa e resposta formatada', async ({ painel: { page } }, info) => {
  const externos = [];
  page.on('request', r => { if (new URL(r.url()).hostname !== '127.0.0.1') externos.push(r.url()); });
  const semFalhas = async () => {
    for (const tema of ['dark', 'light']) {
      await page.evaluate(t => { document.documentElement.dataset.theme = t; }, tema);
      // Medir no meio da transição de cores acusaria um contraste que ninguém vê.
      await page.evaluate(() => new Promise(requestAnimationFrame).then(() => Promise.allSettled(
        document.getAnimations().filter(a => a instanceof CSSTransition).map(a => a.finished))));
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.filter(v => ['serious', 'critical'].includes(v.impact))
        .map(v => [v.id, v.nodes.map(n => n.target)]), tema).toEqual([]);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  };
  await page.evaluate(() => { location.hash = '#/provedores'; });
  const provedor = page.locator('[data-provider="openrouter"]');
  await provedor.locator('input[name=secret]').fill('fixture-kairos-local');
  await provedor.locator('[data-credential-form] button[type=submit]').click();
  await expect(provedor.locator('[data-provider-status]')).toContainText('salva no cofre', { timeout: 20000 });

  await page.evaluate(() => { location.hash = '#/chat'; });
  const campo = page.locator('[data-chat-form] textarea');
  const comecos = page.locator('[data-idea]');
  await expect(campo).toBeEnabled({ timeout: 20000 });
  await expect(comecos).toHaveCount(4);
  await page.screenshot({ path: info.outputPath('inicio.png') });
  await semFalhas();
  await comecos.first().click();
  await expect(campo).toBeFocused();
  await expect(campo).toHaveValue(/^Organize meu dia/);
  await expect(comecos.first()).toBeHidden();

  // O aviso de privacidade aparece junto com a busca, antes de qualquer envio.
  const aviso = page.locator('#chat-search-notice');
  await expect(aviso).toBeHidden();
  await page.getByRole('checkbox', { name: 'Buscar na web' }).check();
  await expect(aviso).toBeVisible();
  await page.getByRole('checkbox', { name: 'Buscar na web' }).uncheck();

  await campo.press('Enter');
  const mensagens = page.locator('[data-chat-messages]');
  await expect(mensagens).toContainText('Resposta 1 de ', { timeout: 25000 });
  await expect(campo).toBeEnabled();
  await expect(comecos.first()).toBeHidden();
  await page.route('**/messages*', async rota => {
    const resposta = await rota.fetch();
    const json = await resposta.json();
    for (const m of json.messages) if (m.role === 'assistant') m.content = RESPOSTA;
    await rota.fulfill({ response: resposta, json });
  });
  await page.reload();
  await expect(mensagens.getByRole('heading', { name: 'Plano da semana' })).toBeVisible({ timeout: 20000 });
  await expect(mensagens.locator('td').first()).toHaveText('Segunda');
  await expect(mensagens.getByRole('link', { name: 'a documentação' })).toHaveAttribute('target', '_blank');
  await semFalhas();
  await page.screenshot({ path: info.outputPath('resposta.png') });
  expect(externos).toEqual([]);
});

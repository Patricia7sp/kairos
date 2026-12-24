const { test, expect } = require('./servidor');
const { AxeBuilder } = require('@axe-core/playwright');
const { writeFile } = require('node:fs/promises');

async function abrir(page, id) {
  const menu = page.locator('[data-menu]');
  if (await menu.isVisible()) await menu.click();
  const link = page.locator(`nav [data-rota="${id}"]`);
  await link.click();
  await expect(link).toHaveAttribute('aria-current', 'page');
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
  await expect(page.locator('#conteudo')).not.toBeEmpty();
  await page.evaluate(() => scrollTo(0, 0));
}

function geometria() {
  const cortes = [], sobreposicoes = [], controles = [];
  for (const el of document.querySelectorAll('main *, header *, nav *')) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.right <= 0 || !el.checkVisibility()) continue;
    const nome = `${el.tagName}.${el.className} ${el.innerText?.slice(0, 45) ?? ''}`;
    if (el.clientWidth && el.scrollWidth > el.clientWidth + 2) {
      cortes.push([nome, el.scrollWidth, el.clientWidth, getComputedStyle(el).overflowX]);
    }
    if (!el.matches('button,a,input,summary,textarea,select')) continue;
    for (const [outro, caixa] of controles) {
      if (Math.min(caixa.right, r.right) - Math.max(caixa.left, r.left) > 2 &&
          Math.min(caixa.bottom, r.bottom) - Math.max(caixa.top, r.top) > 2) {
        sobreposicoes.push([nome, outro]);
      }
    }
    controles.push([nome, r]);
  }
  const estados = document.querySelector('main').innerText.split('\n')
    .filter(t => /nenhum|não foi possível|erro|carregando|desabilitado|indisponível|sem resultados/i.test(t));
  return { cortes, sobreposicoes, estados, overflow: document.documentElement.scrollWidth - innerWidth };
}

test('auditoria do menu', async ({ painel: { page, erros } }, info) => {
  // A fonte da marca vem do próprio Kairos; sem ela a tela cai na fonte do sistema.
  await expect.poll(() => page.evaluate(() =>
    [...document.fonts].some(f => f.family.includes('Space Grotesk') && f.status === 'loaded'))).toBe(true);
  const rotas = await page.locator('nav [data-rota]').evaluateAll(links => links.map(a => a.dataset.rota));
  expect(rotas).toEqual(expect.arrayContaining(['voz', 'chat', 'visao-geral', 'assistente', 'modelos', 'provedores',
    'agendamentos', 'sessoes', 'ferramentas', 'registros', 'integracoes', 'experiencias', 'skills', 'ajustes', 'runtime']));
  for (const id of rotas) {
    await test.step(id, async () => {
      const inicio = erros.length;
      await page.evaluate(() => {
        window.transicoes = new Set();
        window.observador = new MutationObserver(() => {
          for (const el of document.querySelectorAll('main :is(.k-skeleton,.k-empty,.k-error,[role=alert],[role=status])')) {
            if (el.getClientRects().length) window.transicoes.add(el.innerText || el.className);
          }
        });
        window.observador.observe(document.querySelector('main'), { childList: true, subtree: true });
      });
      await abrir(page, id);
      if (id === 'runtime') {
        await expect.soft(page.getByText(/runtime está desabilitado/i)).toBeVisible();
        await expect.soft(page.locator('[data-runtime-create-form]')).toBeHidden();
      }
      if (id === 'assistente') {
        await expect.soft(page.getByText(/nenhum projeto disponível/i)).toBeVisible();
      }
      await expect.soft(page.locator('main .k-skeleton:visible'), id).toHaveCount(0, { timeout: 30000 });
      await page.evaluate(() => document.fonts.ready);
      const { violations } = await new AxeBuilder({ page }).options({ resultTypes: ['violations'] }).analyze();
      const axe = violations.filter(v => ['serious', 'critical'].includes(v.impact))
        .map(({ id, impact, nodes }) => ({ id, impact, nodes: nodes.map(n => [n.target, n.failureSummary]) }));
      const medidas = await page.evaluate(geometria);
      medidas.erros = erros.slice(inicio);
      medidas.menu = await page.evaluate(() => ({
        aberto: document.querySelector('[data-sidebar]').dataset.open,
        anunciado: document.querySelector('[data-menu]').getAttribute('aria-expanded'),
      }));
      medidas.transicoes = await page.evaluate(() => {
        window.observador.disconnect();
        return [...window.transicoes];
      });
      await page.screenshot({ path: info.outputPath(`${id}.png`) });
      await writeFile(info.outputPath(`${id}.json`), JSON.stringify({ ...medidas, axe }, null, 2));
      expect.soft(medidas.overflow, id).toBe(0);
      expect.soft(axe, id).toEqual([]);
      await expect.soft(page.getByText('Esta tela falhou ao montar')).toHaveCount(0);
    });
  }
});

test('teclado, formulários, filtros e persistência', async ({ painel: { page } }) => {
  const menu = page.locator('[data-menu]');
  const atual = page.locator('nav [aria-current=page]');
  if (await menu.isVisible()) {
    await menu.press('Enter');
    await expect(atual).toBeFocused();
    await expect(menu).toHaveAccessibleName('Fechar menu');
    await page.keyboard.press('Escape');
    await expect(menu).toBeFocused();
    await expect(menu).toHaveAccessibleName('Abrir menu');
    await expect(atual).toBeHidden();
    await menu.press('Enter');
  } else {
    await atual.focus();
  }
  await page.keyboard.press('Tab');
  const destino = page.locator('nav :focus');
  await expect(destino).toHaveCount(1);
  const id = await destino.getAttribute('data-rota');
  await page.keyboard.press('Enter');
  await expect(page.locator('nav [aria-current=page]')).toHaveAttribute('data-rota', id);
  await expect(page.locator('main')).toBeFocused();
  if (id !== 'agendamentos') await abrir(page, 'agendamentos');
  const usar = page.locator('[data-blueprint-use]').first();
  await usar.click();
  const formulario = page.locator('[data-blueprint-form-inner]');
  await expect(formulario).toBeVisible();
  await expect(formulario.locator(':focus')).toBeInViewport();
  await formulario.getByText('Cancelar').click();
  await expect(formulario).toBeHidden();
  await expect(usar).toBeFocused();
  await abrir(page, 'integracoes');
  await page.getByRole('tab', { name: 'Webhooks' }).click();
  await expect(page.locator('[data-wh-enabled]')).toHaveAccessibleName(/webhooks/i);
  await abrir(page, 'ferramentas');
  const grupo = page.locator('[data-tools-group]');
  await grupo.selectOption({ index: 1 });
  const resumo = page.locator('[data-tools-summary]');
  await expect(resumo).toHaveText(/^[1-9]/);
  const conjunto = await grupo.inputValue();
  const rotulos = await page.locator('[data-tool] .k-skill__meta > :first-child').allTextContents();
  expect(new Set(rotulos)).toEqual(new Set([conjunto]));
  const busca = page.locator('[data-tools-search]');
  await busca.fill('qa-inexistente-837');
  await expect(page.getByText('Nenhuma ferramenta encontrada')).toBeVisible();
  await busca.clear();
  await expect(resumo).toHaveText(/^[1-9]/);
  await abrir(page, 'sessoes');
  const resposta = page.waitForResponse(r => r.url().includes('/api/sessions?') &&
    new URL(r.url()).searchParams.get('q') === 'teste-qa');
  await page.locator('[data-busca-sessoes]').fill('teste-qa');
  expect((await resposta).ok()).toBe(true);
  await expect(page.getByText('Nenhuma sessão encontrada')).toBeVisible();
  await abrir(page, 'ajustes');
  const limite = page.locator('[name=max_tokens]');
  await expect(limite).toBeEnabled();
  await expect(limite).not.toHaveValue('837');
  await limite.fill('837');
  await page.getByText('Salvar preferências').click();
  await expect(page.getByText(/Preferências salvas/)).toBeVisible();
  await page.reload();
  await expect(limite).toHaveValue('837');
});

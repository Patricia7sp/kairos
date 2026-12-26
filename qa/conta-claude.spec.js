const { test, expect } = require('./servidor');
const { AxeBuilder } = require('@axe-core/playwright');

// Um Claude Code falso: situação do login, consumo e uma resposta em partes.
const claude = `#!/usr/bin/python3 -I
import json, sys
args = sys.argv[1:]
def linha(valor): print(json.dumps(valor), flush=True)
def evento(tipo, **campos): linha({"type": "stream_event", "event": {"type": tipo, **campos}})
if args == ["--version"]:
    print("2.1.358 (Claude Code)")
elif args[:2] == ["auth", "status"]:
    linha({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "email": "qa@exemplo.org", "subscriptionType": "pro"})
elif "/usage" in args:
    linha({"type": "assistant", "usage_report": {"rate_limits": {"limits": [
        {"group": "session", "percent": 12, "resets_at": "2027-01-02T03:00:00+00:00"},
        {"group": "weekly", "percent": 86, "resets_at": "2027-01-05T03:00:00+00:00"},
        {"group": "weekly", "percent": 100, "resets_at": "2027-01-05T03:00:00+00:00", "scope": {"model": {"display_name": "Fable"}}}]}}})
else:
    assert json.loads(sys.stdin.readline())["client_composed"] is True
    linha({"type": "system", "subtype": "init", "apiKeySource": "none"})
    evento("message_start", message={"usage": {"input_tokens": 9}})
    evento("content_block_delta", index=0, delta={"type": "text_delta", "text": "Resposta pela "})
    evento("content_block_delta", index=0, delta={"type": "text_delta", "text": "assinatura"})
    evento("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 4})
    evento("message_stop")
`;
test.use({ chatLocal: true, actionTimeout: 20000, programas: { claude } });
test.setTimeout(120000);

test('a assinatura Claude é ativada pela pessoa, responde no Chat e mostra o consumo', async ({ painel: { page } }, info) => {
  await page.evaluate(() => { location.hash = '#/provedores'; });
  const cartao = page.locator('[data-provider="claude"]');
  await cartao.getByRole('button', { name: 'Usar minha assinatura' }).click();
  await expect(cartao.locator('[data-claude-summary]')).toContainText('usando sua assinatura');
  await expect(cartao.locator('meter')).toHaveCount(3);
  await expect(cartao).toContainText('86% usado');
  const { violations } = await new AxeBuilder({ page }).include('[data-provider="claude"]').analyze();
  expect(violations.map(item => item.id)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await cartao.screenshot({ path: info.outputPath('conta-claude.png') });

  await page.evaluate(() => { location.hash = '#/chat'; });
  await page.getByRole('button', { name: /Trocar modelo/ }).click();
  await page.locator('[data-model-type]').selectOption('');
  await page.locator('[data-pick-model="claude/opus"]').click();
  await expect(page.locator('[data-claude-plan]')).toHaveText('Usando sua assinatura do Claude · sessão 12% · semana 86%');
  const campo = page.locator('[data-chat-form] textarea');
  await expect(campo).toBeEnabled();
  await campo.fill('Olá');
  await campo.press('Enter');
  await expect(page.locator('[data-chat-messages] article').last()).toContainText('Resposta pela assinatura', { timeout: 25000 });
  await expect(page.locator('[data-spending-notice]')).toBeHidden();
  await page.screenshot({ path: info.outputPath('chat-claude.png') });
});

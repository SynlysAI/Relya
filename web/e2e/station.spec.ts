import { expect, test, type Page } from '@playwright/test';

async function signIn(page: Page) {
  const password = process.env.RELYA_DEMO_PASSWORD;
  if (!password) throw new Error('Set RELYA_DEMO_PASSWORD and seed the dedicated test station.');
  await page.goto('/');
  await page.getByLabel('用户名').fill(process.env.RELYA_DEMO_USER || 'operator');
  await page.getByLabel('密码').fill(password);
  await page.getByLabel('密码').press('Enter');
  await expect(page.getByRole('heading', { name: '站端总览', exact: true })).toBeVisible();
}

test('operator stores an item and confirms outbound handoff', async ({ page }) => {
  await signIn(page);
  const stateResponse = await page.request.get('/api/v1/stations/demo/state');
  const state = await stateResponse.json();
  const storage = state.slots.find((slot: { kind: string; status: string }) =>
    slot.kind === 'storage' && slot.status === 'empty',
  );
  const buffer = state.slots.find((slot: { kind: string; status: string }) =>
    slot.kind === 'buffer' && slot.status === 'empty',
  );
  const barcode = `E2E-${Date.now()}`;
  await page.getByRole('link', { name: '入库与退回' }).click();
  await page.getByLabel('物料条码').fill(barcode);
  await page.getByLabel('存储位').selectOption(storage.id);
  await page.getByLabel('缓冲位').selectOption(buffer.id);
  await page.getByRole('button', { name: '开始入库' }).click();
  await page.getByRole('button', { name: '确认入库' }).click({ timeout: 12_000 });
  await expect.poll(async () => {
    const response = await page.request.get('/api/v1/stations/demo/state');
    const value = await response.json();
    return value.slots.find((slot: { id: string }) => slot.id === storage.id)?.barcode;
  }).toBe(barcode);

  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByLabel('领用单').fill('OUT-1001');
  await page.getByLabel('物料条码').fill('MAT-0001');
  await page.getByRole('button', { name: '开始出库' }).click();
  await page.getByRole('button', { name: '确认出库' }).click({ timeout: 12_000 });
  await expect.poll(async () => {
    const response = await page.request.get('/api/v1/stations/demo/state');
    const value = await response.json();
    return value.outbox.some((item: { kind: string }) => item.kind === 'OUT');
  }).toBe(true);
});

for (const width of [390, 768, 1440]) {
  test(`keyboard login and layout at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await signIn(page);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.keyboard.press('Tab');
    await expect.poll(() => page.evaluate(() => document.activeElement?.tagName)).not.toBe('BODY');
  });
}

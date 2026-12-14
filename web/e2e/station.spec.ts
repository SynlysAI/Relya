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
    if (width === 390) {
      await page.keyboard.press('Tab');
      await expect(page.getByRole('button', { name: '打开导航' })).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(page.locator('#sidebar img[src$="/relya.png"]')).toBeVisible();
    }
    await page.getByRole('link', { name: '库位与库存' }).click();
    await expect(page.getByRole('button', { name: width === 390 ? '表格' : '库位图', exact: true }))
      .toHaveAttribute('aria-pressed', 'true');
    await page.getByRole('button', { name: '库位图' }).click();
    await expect(page.getByRole('table', { name: 'DEMO-01 库位图' }).getByRole('button')).toHaveCount(92);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if (width === 390) {
      const grid = page.getByRole('table', { name: 'DEMO-01 库位图' });
      const slot = grid.getByRole('button', { name: /^J-04 / });
      await slot.click();
      await expect(page.getByRole('heading', { name: '库位详情' })).toBeFocused();
      const position = await page.evaluate(() => ({
        y: window.scrollY, x: document.querySelector('.slot-map-scroll')!.scrollLeft,
      }));
      expect(position.x).toBeGreaterThan(0);
      await page.reload();
      await expect(page.getByRole('heading', { name: '库位详情' })).toBeFocused();
      await expect.poll(() => page.evaluate(() => ({
        y: window.scrollY, x: document.querySelector('.slot-map-scroll')!.scrollLeft,
      }))).toEqual(position);
    }
  });
}

test('M1 topology, filters, slot details and reload', async ({ page }) => {
  await signIn(page);
  await expect(page.getByRole('link', { name: '正式库位总位数 92' })).toBeVisible();
  await expect(page.getByRole('link', { name: '交接缓存总位数 2' })).toBeVisible();
  await page.getByRole('link', { name: '正式库位总位数 92' }).click();
  const map = page.getByRole('table', { name: 'DEMO-01 库位图' });
  await expect(map.getByRole('button')).toHaveCount(92);
  await expect(map.locator('tbody tr')).toHaveCount(14);
  for (const [height, columns] of [[50, 4], [110, 4], [200, 2]]) {
    await expect(map.getByRole('columnheader', { name: `≤${height} mm` })).toHaveAttribute('colspan', String(columns));
  }
  await expect(map.locator('tbody td:empty')).toHaveCount(48);
  await map.getByRole('button', { name: /^A-01 / }).focus();
  await page.keyboard.press('ArrowDown');
  await expect(map.getByRole('button', { name: /^A-02 / })).toBeFocused();
  await page.keyboard.press('Enter');
  const detail = page.getByRole('complementary', { name: '库位详情' });
  await expect(detail.getByText('C01-R02', { exact: true })).toBeVisible();
  const search = page.getByRole('searchbox', { name: '搜索库位、坐标或条码' });
  await search.fill('C01-R02');
  await expect(map.getByRole('button', { name: /^A-01 / })).toBeDisabled();
  await page.getByRole('button', { name: '表格', exact: true }).click();
  const row = page.getByRole('region', { name: '正式库位' }).getByRole('button', { name: 'A-02' });
  await expect(row).toHaveAttribute('aria-pressed', 'true');
  await row.focus();
  await page.getByRole('button', { name: '刷新站点' }).click();
  await expect(row).toBeFocused();
  await page.reload();
  await expect(row).toBeFocused();
  await expect(search).toHaveValue('C01-R02');
  await expect(detail.getByRole('button', { name: '停用', exact: true })).toBeDisabled();
  await detail.getByRole('button', { name: '关闭库位详情' }).click();
  await expect(row).toBeFocused();
});

test('M1 signs in with the horizontal logo and renders both sidebar states', async ({ page }) => {
  await page.goto('/');
  const loginLogo = page.getByRole('img', { name: 'Relya' });
  await expect(loginLogo).toBeVisible();
  await expect.poll(() => loginLogo.evaluate((img: HTMLImageElement) => [img.naturalWidth, img.clientWidth])).toEqual([1322, 168]);
  await signIn(page);
  const home = page.getByRole('link', { name: 'Relya 首页' });
  await expect(home.locator('img[src$="/relya.png"]')).toBeVisible();
  await page.getByRole('button', { name: '折叠侧栏' }).click();
  await expect(home.locator('img[src$="/relya-mark.png"]')).toBeVisible();
  await expect(home.locator('img[src$="/relya.png"]')).toBeHidden();
  await expect(await home.locator('img[src$="/relya-mark.png"]').evaluate((img: HTMLImageElement) => img.clientHeight)).toBe(24);
  const favicon = page.locator('link[rel="icon"]');
  await expect(favicon).toHaveAttribute('sizes', '16x16 32x32');
  const icon = await page.request.get((await favicon.getAttribute('href'))!);
  expect(icon.ok()).toBeTruthy();
  const bytes = await icon.body();
  expect(bytes.readUInt16LE(4)).toBe(2);
  expect([bytes[6], bytes[22]].sort()).toEqual([16, 32]);
});

test('M1 station switching isolates delayed results and falls back to the legacy table', async ({ page }) => {
  test.skip(!process.env.RELYA_E2E_SECOND_STATION, 'Requires the second M1 acceptance station');
  await signIn(page);
  await page.getByRole('link', { name: '库位与库存' }).click();
  await expect(page.getByRole('table', { name: 'DEMO-01 库位图' })).toBeVisible();
  let release!: () => void;
  let started!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  const waiting = new Promise<void>((resolve) => { started = resolve; });
  await page.route('**/api/v1/stations/demo/state', async (route) => {
    started();
    await held;
    await route.continue();
  });
  await page.getByRole('button', { name: '刷新站点' }).click();
  await waiting;
  await page.getByRole('combobox', { name: '站点' }).selectOption(process.env.RELYA_E2E_SECOND_STATION!);
  await expect(page.getByRole('button', { name: 'LEGACY-01' })).toBeVisible();
  release();
  await page.getByRole('button', { name: 'LEGACY-01' }).click();
  await expect(page.getByText('坐标未配置', { exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'DEMO-01 库位图' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '停用', exact: true })).toHaveCount(0);
  await page.goto('/stations/restricted/storage');
  await expect(page.getByText('此站点不存在或当前账户无访问权限。')).toBeVisible();
});

test('M1 buffer batch reports and retries only failed slots', async ({ page }) => {
  test.skip(!process.env.RELYA_E2E_SECOND_STATION, 'Requires the M1 acceptance buffer fixture');
  await signIn(page);
  await page.getByRole('link', { name: '交接缓存总位数 2' }).click();
  await page.getByText('批量调整交接位').click();
  await page.getByRole('checkbox', { name: /^BUFFER-01/ }).check();
  await page.getByRole('checkbox', { name: /^BUFFER-02/ }).check();
  await page.getByLabel('操作原因').fill('批量验收');
  await page.getByRole('button', { name: '确认停用' }).click();
  await expect(page.getByText('成功 1 位，失败 1 位。')).toBeVisible();
  await expect(page.getByText('BUFFER-02 有料，无法停用。')).toBeVisible();
  const retry = page.waitForRequest('**/api/v1/stations/demo/actions/buffer.toggle');
  await page.getByRole('button', { name: '重试失败项' }).click();
  expect((await retry).postDataJSON().slot_ids).toHaveLength(1);
  await expect(page.getByText('成功 0 位，失败 1 位。')).toBeVisible();
});

test('M1 confirms and reverses a storage allocation restriction', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: '库位与库存' }).click();
  const slot = page.getByRole('table', { name: 'DEMO-01 库位图' }).getByRole('button', { name: /^J-01 / });
  await slot.click();
  const detail = page.getByRole('complementary', { name: '库位详情' });
  for (const [action, status] of [['停用', '已停用'], ['解除停用', '空闲']]) {
    await detail.getByRole('button', { name: action, exact: true }).click();
    await detail.getByLabel('操作原因').fill('库位操作验收');
    await detail.getByRole('button', { name: `确认${action}` }).click();
    await expect(detail.getByRole('status')).toContainText(`J-01 已${action}`);
    await expect(slot).toHaveAccessibleName(`J-01 ${status}`);
  }
});

import { randomUUID } from 'node:crypto';
import { expect, test, type Page } from '@playwright/test';
import type { StationState } from '../src/api';
import { signIn } from './session';

async function stationState(page: Page): Promise<StationState> {
  const response = await page.request.get('/api/v1/stations/demo/state');
  expect(response.ok()).toBeTruthy();
  return response.json();
}

async function action(page: Page, name: string, data: object, key = randomUUID() as string) {
  const token = (await page.context().cookies()).find(({ name }) => name === 'csrftoken');
  return page.request.post(`/api/v1/stations/demo/actions/${name}`, {
    data, headers: { 'X-CSRFToken': token!.value, 'Idempotency-Key': key },
  });
}

test('operator stores an item and confirms outbound handoff', async ({ page }) => {
  await signIn(page);
  const state = await stationState(page);
  const storage = state.slots.find((slot) => slot.kind === 'storage' && slot.allocatable)!;
  const buffer = state.slots.find((slot) => slot.kind === 'buffer' && slot.allocatable)!;
  const barcode = `E2E-${Date.now()}`;
  await page.getByText('模拟器设置').click();
  await page.getByLabel('模拟交接位').selectOption(buffer.id);
  await page.getByLabel('模拟条码').fill(barcode);
  await page.getByRole('button', { name: '模拟放板' }).click();
  await expect.poll(async () => (await stationState(page)).slots.find(({ id }) => id === buffer.id)?.barcode)
    .toBe(barcode);
  await page.getByRole('link', { name: '入库与退回' }).click();
  const scan = page.getByLabel('物料条码');
  await expect(scan).toBeFocused();
  await scan.fill(barcode);
  await scan.press('Enter');
  await expect(page.getByLabel('交接位')).toBeFocused();
  await page.getByLabel('交接位').selectOption(buffer.id);
  await page.getByLabel('目标库位').selectOption(storage.id);
  await page.getByRole('button', { name: '开始入库' }).click();
  const confirm = page.getByRole('button', { name: '确认入库' });
  await expect(confirm).toBeVisible({ timeout: 12_000 });
  const moved = await stationState(page);
  expect(moved.slots.find(({ id }) => id === buffer.id)).toMatchObject({ barcode: null, status: 'reserved' });
  expect(moved.slots.find(({ id }) => id === storage.id)).toMatchObject({ barcode, status: 'reserved' });
  expect(moved.outbox).toEqual(state.outbox);
  await confirm.click();
  await expect(page.getByText(`${barcode} 已完成入库。`)).toBeVisible();
  await expect(scan).toHaveValue('');
  await expect(scan).toBeFocused();
  const stored = await stationState(page);
  expect(stored.slots.find(({ id }) => id === storage.id)).toMatchObject({ barcode, status: 'occupied' });
  expect(stored.outbox).toEqual(state.outbox);

  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByLabel('领用单').fill('OUT-1001');
  await page.getByLabel('物料条码').fill('MAT-0001');
  const outboundUrl = '**/api/v1/stations/demo/actions/outbound.start';
  let outboundKey = '';
  await page.route(outboundUrl, async (route) => {
    expect((await route.fetch()).ok()).toBeTruthy();
    outboundKey = route.request().headers()['idempotency-key'];
    await route.abort();
  }, { times: 1 });
  await page.getByRole('button', { name: '开始出库' }).click();
  await expect(page.getByRole('alert')).toContainText('无法连接服务');
  await expect(page.locator('.candidate-reason.blocked')).toBeVisible();
  const retried = page.waitForRequest(outboundUrl);
  await page.getByRole('button', { name: '重试出库提交' }).click();
  expect((await retried).headers()['idempotency-key']).toBe(outboundKey);
  await page.getByRole('button', { name: '确认出库' }).click({ timeout: 12_000 });
  await expect.poll(async () => {
    const response = await page.request.get('/api/v1/stations/demo/state');
    const value = await response.json();
    return value.outbox.some((item: { kind: string }) => item.kind === 'OUT');
  }).toBe(true);
});

test('M2 rejects invalid inbound and retries a committed request with the same key', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 860 });
  await signIn(page);
  const state = await stationState(page);
  const buffer = state.slots.find((slot) => slot.kind === 'buffer' && slot.allocatable)!;
  const occupied = state.slots.find((slot) => slot.kind === 'storage' && slot.status === 'occupied')!;
  const storage = state.slots.find((slot) => slot.zone === 'C' && slot.allocatable)!;
  const barcode = `RETRY-${Date.now()}`;
  await page.goto('/stations/demo/inbound');
  const scan = page.getByLabel('物料条码');
  const handoff = page.getByLabel('交接位');
  const target = page.getByLabel('目标库位');
  const start = page.getByRole('button', { name: '开始入库' });
  await scan.fill(barcode);
  await handoff.selectOption(buffer.id);
  await target.selectOption(storage.id);
  await start.click();
  await expect(page.getByRole('alert')).toContainText('交接位无料');
  await expect(scan).toHaveValue(barcode);
  await expect(handoff).toHaveValue(buffer.id);
  await expect(target).toHaveValue(storage.id);

  expect((await action(page, 'simulator.buffer', { buffer_id: buffer.id, barcode })).ok()).toBeTruthy();
  await target.selectOption(occupied.id);
  await start.click();
  await expect(page.getByRole('alert')).toContainText(`目标库位 ${occupied.code} 已被占用`);
  const stocktake = await action(page, 'stocktake.start', { scope: storage.zone });
  expect(stocktake.ok()).toBeTruthy();
  await target.selectOption(storage.id);
  await start.click();
  await expect(page.getByRole('alert')).toContainText(`目标库位 ${storage.code} 已被预留`);
  expect((await action(page, 'job.cancel', { job_id: (await stocktake.json()).job.id })).ok()).toBeTruthy();

  expect((await action(page, 'simulator.configure', { online: false })).ok()).toBeTruthy();
  await start.click();
  await expect(page.getByRole('alert')).toContainText('站点离线');
  await expect(scan).toHaveValue(barcode);
  await expect(handoff).toHaveValue(buffer.id);
  await expect(target).toHaveValue(storage.id);
  expect((await action(page, 'simulator.configure', { online: true })).ok()).toBeTruthy();

  const url = '**/api/v1/stations/demo/actions/inbound.start';
  let committedKey = '';
  await page.route(url, async (route) => {
    const response = await route.fetch();
    expect(response.ok()).toBeTruthy();
    committedKey = route.request().headers()['idempotency-key'];
    await route.abort('failed');
  }, { times: 1 });
  await start.click();
  await expect(page.getByRole('alert')).toContainText('无法连接服务');
  await expect(scan).toHaveValue(barcode);
  const retry = page.waitForRequest(url);
  await start.click();
  expect((await retry).headers()['idempotency-key']).toBe(committedKey);
  await expect.poll(async () => (await stationState(page)).jobs.filter((job) =>
    job.kind === 'inbound' && job.lines.some((line) => line.barcode === barcode)).length).toBe(1);
  await page.getByRole('button', { name: '确认入库' }).click({ timeout: 12_000 });
  await expect(scan).toBeFocused();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('M2 confirms pickup while paused and returns to a linked outbound line exactly once', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByLabel('领用单').fill('OUT-1001');
  await page.getByLabel('物料条码').fill('MAT-0002');
  await page.getByRole('button', { name: '开始出库' }).click();
  const pickup = page.getByRole('row').filter({ hasText: 'MAT-0002' }).getByRole('button', { name: '确认出库' });
  await expect(pickup).toBeVisible({ timeout: 12_000 });
  expect((await action(page, 'control', { command: 'pause' })).ok()).toBeTruthy();
  await pickup.click();
  await expect(pickup).toHaveCount(0);
  expect((await action(page, 'control', { command: 'resume' })).ok()).toBeTruthy();
  const state = await stationState(page);
  const outbound = state.jobs.find((job) => job.kind === 'outbound' &&
    job.lines.some((line) => line.barcode === 'MAT-0002' && line.status === 'completed'))!;
  const original = outbound.lines.find((line) => line.barcode === 'MAT-0002')!;
  const buffer = state.slots.find((slot) => slot.kind === 'buffer' && slot.allocatable)!;
  expect((await action(page, 'simulator.buffer', { buffer_id: buffer.id, barcode: 'MAT-0002' })).ok()).toBeTruthy();
  await page.getByRole('link', { name: '入库与退回' }).click();
  await page.getByRole('button', { name: '退回', exact: true }).click();
  const scan = page.getByLabel('物料条码');
  await scan.fill('MAT-0002');
  await scan.press('Enter');
  await expect(page.getByText(outbound.id, { exact: true })).toBeVisible();
  await expect(page.getByText('OUT-1001', { exact: true })).toBeVisible();
  await expect(page.getByLabel('交接位')).toBeFocused();
  await page.getByLabel('交接位').selectOption(buffer.id);
  await page.getByLabel('目标库位').selectOption(original.slot_id!);
  await page.getByRole('button', { name: '开始退回' }).click();
  const confirm = page.getByRole('button', { name: '确认退回' });
  await expect(confirm).toBeVisible({ timeout: 12_000 });
  const awaiting = await stationState(page);
  const job = awaiting.jobs.find((entry) => entry.kind === 'return' && entry.status === 'awaiting_confirmation')!;
  expect(job.lines[0].return_source).toMatchObject({ job_id: outbound.id, line_id: original.id, reference: 'OUT-1001' });
  expect(awaiting.outbox.filter((event) => event.kind === 'RETURN')).toHaveLength(0);
  const confirmUrl = '**/api/v1/stations/demo/actions/return.confirm';
  await page.route(confirmUrl, async (route) => {
    expect((await route.fetch()).ok()).toBeTruthy();
    await route.abort('failed');
  }, { times: 1 });
  const confirmation = page.waitForRequest(confirmUrl);
  await confirm.click();
  const key = (await confirmation).headers()['idempotency-key'];
  await expect(page.getByText('MAT-0002 已完成退回。')).toBeVisible({ timeout: 12_000 });
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(scan).toBeFocused();
  const results = await Promise.all([
    action(page, 'return.confirm', { job_id: job.id }, key),
    action(page, 'return.confirm', { job_id: job.id }),
  ]);
  expect(results.map((result) => result.status())).toEqual([200, 200]);
  await expect.poll(async () => (await stationState(page)).outbox.filter((event) => event.kind === 'RETURN')
    .map((event) => event.status)).toEqual(['delivered']);
});

test('M2 viewer is denied intake actions and return-source lookup', async ({ page }) => {
  const viewer = process.env.RELYA_E2E_VIEWER;
  test.skip(!viewer, 'Requires the M2 acceptance viewer');
  await signIn(page, viewer);
  await page.goto('/stations/demo/inbound');
  await expect(page.getByRole('heading', { name: '入库与退回' })).toBeVisible();
  await expect(page.getByRole('button', { name: '开始入库' })).toHaveCount(0);
  const state = await stationState(page);
  const jobId = state.jobs.find((entry) => entry.kind === 'return')?.id ?? randomUUID();
  for (const [name, data] of Object.entries({
    'inbound.start': { barcode: 'UNAUTHORIZED' },
    'return.start': { barcode: 'UNAUTHORIZED' },
    'return.confirm': { job_id: jobId },
    'outbound.terminate': { job_id: jobId },
    'stocktake.review': { job_id: jobId, decisions: [{ slot_id: randomUUID(), decision: 'apply' }] },
    'simulator.buffer': { barcode: 'UNAUTHORIZED' },
  })) {
    expect((await action(page, name, data)).status()).toBe(403);
  }
  await page.getByRole('link', { name: '盘点', exact: true }).click();
  await expect(page.getByRole('button', { name: '开始盘点' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '提交复核' })).toHaveCount(0);
  expect((await page.request.get('/api/v1/stations/demo/returns/source?barcode=MAT-0002')).status()).toBe(403);
  expect((await stationState(page)).jobs.map(({ id }) => id)).toEqual(state.jobs.map(({ id }) => id));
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

test('M2 terminates a handoff, keeps last known positions and closes the pickup todo', async ({ page }) => {
  await signIn(page);
  // M1 批量停用用例留下了停用的 BUFFER-01，先恢复一个空闲交接位。
  const disabled = (await stationState(page)).slots.filter((slot) => slot.kind === 'buffer' && !slot.enabled);
  if (disabled.length) {
    expect((await action(page, 'buffer.toggle', {
      slot_ids: disabled.map((slot) => slot.id), enabled: true, reason: '出库验收恢复',
    })).ok()).toBeTruthy();
  }
  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByLabel('领用单').fill('OUT-E2E-TERM');
  await page.getByLabel('物料条码').fill('E2E-TERM-1\nE2E-TERM-2');
  await page.getByRole('button', { name: '开始出库' }).click();
  const pickup = page.getByRole('row').filter({ hasText: 'E2E-TERM-1' }).getByRole('button', { name: '确认出库' });
  await expect(pickup).toBeVisible({ timeout: 15_000 });
  const before = await stationState(page);
  const job = before.jobs.find((entry) => entry.kind === 'outbound' && entry.reference === 'OUT-E2E-TERM')!;
  expect(job.lines.map((line) => line.status)).toEqual(['awaiting_confirmation', 'pending']);
  expect(job.lines[0].last_known.unknown).toBe(false);
  expect(job.lines[0].arrived_at).toBeTruthy();
  const buffer = before.slots.find((slot) => slot.id === job.lines[0].buffer_id)!;
  expect(buffer.barcode).toBe('E2E-TERM-1');
  expect(before.todos.filter((todo) => todo.status === 'open').map((todo) => todo.kind)).toContain('pickup');

  await page.getByRole('link', { name: '站端总览' }).click();
  await expect(page.getByRole('region', { name: '待处理事项' }).getByText('取板 E2E-TERM-1')).toBeVisible();
  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByRole('button', { name: '终止交接' }).click();
  const dialog = page.locator('.termination');
  await expect(dialog).toContainText('将终止 2 件未完成物料');
  await expect(dialog).toContainText('E2E-TERM-1 · 待取板 · 最后已知 ' + buffer.code);
  await expect(dialog).toContainText('待取板物料保留在交接位');
  await dialog.getByLabel('终止原因').fill('领用方取消剩余物料');
  await dialog.getByRole('button', { name: '确认终止' }).click();
  await expect(page.getByText('已终止交接，2 件未完成物料保留最后已知位置。')).toBeVisible();
  await expect(page.getByRole('button', { name: '终止交接' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '确认出库' })).toHaveCount(0);
  const after = await stationState(page);
  const terminated = after.jobs.find((entry) => entry.id === job.id)!;
  expect(terminated.status).toBe('cancelled');
  expect(terminated.lines.map((line) => line.status)).toEqual(['cancelled', 'cancelled']);
  expect(terminated.lines[0].last_known).toEqual({ slot_id: buffer.id, code: buffer.code, unknown: false });
  expect(terminated.lines[1].last_known.code).toBe('C-02');
  expect(after.slots.find((slot) => slot.id === buffer.id)).toMatchObject({ barcode: 'E2E-TERM-1', status: 'occupied' });
  expect(after.slots.find((slot) => slot.code === 'C-02')).toMatchObject({ barcode: 'E2E-TERM-2', status: 'occupied' });
  expect(after.outbox.filter((event) => event.kind === 'OUT' && event.line_id && job.lines.some((line) => line.id === event.line_id))).toHaveLength(0);
  expect(after.todos.filter((todo) => todo.status === 'open')).toHaveLength(0);
  expect(after.todos.map((todo) => todo.decision)).toContain('terminated');
  expect(after.audit.some((row) => row.action === 'outbound.terminate' && String(row.detail).includes('领用方取消剩余物料'))).toBe(true);
  await page.getByRole('link', { name: '站端总览' }).click();
  await expect(page.getByText('当前没有待处理事项。')).toBeVisible();
});

test('M2 reviews stocktake differences row by row with read failure and reason', async ({ page }) => {
  await signIn(page);
  const started = await action(page, 'stocktake.start', { scope: 'J' });
  expect(started.ok()).toBeTruthy();
  const jobId = (await started.json()).job.id as string;
  const state = await stationState(page);
  const zone = state.slots.filter((slot) => slot.zone === 'J');
  expect(zone).toHaveLength(4);
  const code = (suffix: string) => zone.find((slot) => slot.code === suffix)!;
  for (const [slot, payload] of [
    [code('J-01'), { barcode: 'E2E-INV-B' }],
    [code('J-02'), { barcode: null }],
    [code('J-03'), { read_failed: true }],
    [code('J-04'), { barcode: null }],
  ] as const) {
    expect((await action(page, 'stocktake.observe', { job_id: jobId, slot_id: slot.id, ...payload })).ok()).toBeTruthy();
  }
  expect((await action(page, 'stocktake.submit', { job_id: jobId })).ok()).toBeTruthy();
  await page.getByRole('link', { name: '盘点', exact: true }).click();
  const table = page.getByRole('region', { name: '盘点差异' });
  await expect(table.getByRole('row')).toHaveCount(4);
  await expect(table.getByRole('row').filter({ hasText: 'J-01' })).toContainText('多出');
  await expect(table.getByRole('row').filter({ hasText: 'J-02' })).toContainText('缺失');
  await expect(table.getByRole('row').filter({ hasText: 'J-03' })).toContainText('读取失败');
  await expect(page.getByText('已复核 0 / 3 项')).toBeVisible();
  await expect(page.getByRole('button', { name: '提交复核' })).toBeDisabled();

  await table.getByRole('checkbox', { name: '选择 J-02' }).check();
  await table.getByLabel('J-02 复核原因').fill('实盘为空');
  await page.getByRole('button', { name: '提交复核' }).click();
  await expect(page.getByText('已复核 1 项，剩余 2 项。')).toBeVisible();
  const partial = await stationState(page);
  // 范围预留到整场复核完成才释放，中途只改变账面条码。
  expect(partial.slots.find((slot) => slot.code === 'J-02')).toMatchObject({ barcode: null, reserved_by: jobId });
  expect(partial.jobs.find((job) => job.id === jobId)!.status).toBe('awaiting_review');
  expect(partial.slots.find((slot) => slot.code === 'J-03')!.status).toBe('unknown');
  await expect(page.getByRole('row').filter({ hasText: 'J-02' })).toContainText('operator · ');

  await page.getByRole('row').filter({ hasText: 'J-03' }).getByRole('button', { name: '重读' }).click();
  await page.getByLabel('空库位').check();
  await page.getByRole('button', { name: '记录重读' }).click();
  await expect(page.getByText('已记录 J-03。')).toBeVisible();
  await expect(table.getByRole('row')).toHaveCount(3);

  await table.getByRole('checkbox', { name: '选择 J-01' }).check();
  await table.getByLabel('J-01 复核决策').selectOption('apply');
  await table.getByLabel('J-01 复核原因').fill('多出物料已核实');
  await page.getByRole('button', { name: '提交复核' }).click();
  await expect(page.getByText('已复核 1 项，剩余 0 项。')).toBeVisible();
  const done = await stationState(page);
  const job = done.jobs.find((entry) => entry.id === jobId)!;
  expect(job.status).toBe('completed');
  expect(job.differences!.map((row) => [row.code, row.decision])).toEqual([['J-01', 'apply'], ['J-02', 'apply']]);
  expect(done.slots.find((slot) => slot.code === 'J-01')).toMatchObject({ barcode: 'E2E-INV-B', status: 'occupied' });
  expect(done.slots.find((slot) => slot.code === 'J-02')).toMatchObject({ barcode: null, status: 'empty' });
  expect(done.slots.find((slot) => slot.code === 'J-03')).toMatchObject({ status: 'empty' });
  // 试点规则：盘点差异经快照与 Plane 盘点单处理，ADJUST 只保留本地记录，不投递。
  await expect.poll(async () => (await stationState(page)).outbox
    .filter((event) => event.kind === 'ADJUST' && event.job_id === jobId)
    .map((event) => event.status), { timeout: 12_000 }).toEqual(['local', 'local']);
  expect(done.outbox.filter((event) => event.kind === 'SNAPSHOT')).toHaveLength(0);
  await expect(page.getByText('选区盘点不生成全站快照')).toBeVisible();
  await expect(page.getByRole('button', { name: '提交复核' })).toHaveCount(0);
  await expect(page.getByRole('row').filter({ hasText: 'J-01' })).toContainText('按实盘调整');
  await expect(page.getByRole('row').filter({ hasText: 'J-01' })).toContainText('多出物料已核实');
  const reviews = done.audit.filter((row) => row.action === 'stocktake.review').map((row) => String(row.detail));
  expect(reviews).toHaveLength(2);
  expect(reviews[0]).toContain('多出物料已核实');
  expect(reviews.join(' ')).toContain('实盘为空');
});

test('M2 records page keeps one todo per id, guides alarms and traces a barcode', async ({ page }) => {
  await signIn(page);
  // 前面的用例留下了停用的交接位和滞留板料，先恢复一个空闲交接位。
  const before = await stationState(page);
  const disabled = before.slots.filter((slot) => slot.kind === 'buffer' && !slot.enabled);
  if (disabled.length) {
    expect((await action(page, 'buffer.toggle', {
      slot_ids: disabled.map((slot) => slot.id), enabled: true, reason: '记录验收恢复',
    })).ok()).toBeTruthy();
  }
  for (const buffer of before.slots.filter((slot) => slot.kind === 'buffer' && slot.barcode && slot.barcode !== 'M1-BUFFER-FIXTURE')) {
    expect((await action(page, 'simulator.buffer', { buffer_id: buffer.id, barcode: null })).ok()).toBeTruthy();
  }
  expect((await action(page, 'outbound.start', { reference: 'OUT-E2E-REC', barcodes: ['E2E-REC-1'] })).ok()).toBeTruthy();
  await expect.poll(async () => (await stationState(page)).todos.filter((todo) => todo.status === 'open' && todo.kind === 'pickup').length,
    { timeout: 15_000 }).toBe(1);
  const todoId = (await stationState(page)).todos.find((todo) => todo.status === 'open')!.id;

  await page.getByRole('link', { name: '告警与记录' }).click();
  const todos = page.getByRole('region', { name: '待处理事项' });
  await expect(todos.getByText('取板 E2E-REC-1')).toHaveCount(1);
  await expect(todos.getByRole('link', { name: '查看交接' })).toBeVisible();
  await expect(page.getByRole('link', { name: '待办 1' })).toBeVisible();
  await todos.getByRole('link', { name: '查看交接' }).click();
  await expect(page).toHaveURL(/^http:\/\/[^/]+\/stations\/demo\/outbound$/);
  await expect(page.getByRole('heading', { name: '出库', exact: true })).toBeVisible();
  await page.getByRole('link', { name: '告警与记录' }).click();
  await page.reload();
  await expect(todos.getByText('取板 E2E-REC-1')).toHaveCount(1);
  await page.getByRole('link', { name: '站端总览' }).click();
  await page.getByRole('link', { name: '告警与记录' }).click();
  await expect(todos.getByText('取板 E2E-REC-1')).toHaveCount(1);
  expect((await stationState(page)).todos.filter((todo) => todo.id === todoId)).toHaveLength(1);

  await page.getByRole('button', { name: '活动告警', exact: true }).click();
  const alarms = page.getByRole('region', { name: '活动告警' });
  await expect(alarms.getByText('STATION_OFFLINE')).toBeVisible();
  await expect(alarms.getByText('停止新派发，核对在途任务与交接位后再恢复。')).toBeVisible();
  await page.getByLabel('级别').selectOption('low');
  await expect(alarms.getByText('没有符合条件的告警。')).toBeVisible();
  await page.getByLabel('级别').selectOption('');
  await alarms.getByRole('button', { name: '确认告警' }).click();
  await expect(alarms.getByText('暂无告警。')).toBeVisible();
  await page.getByRole('button', { name: '历史告警', exact: true }).click();
  const history = page.getByRole('region', { name: '历史告警' });
  await expect(history.getByText('STATION_OFFLINE')).toBeVisible();
  await expect(history.getByText('已确认')).toBeVisible();

  await page.getByRole('button', { name: '条码追溯', exact: true }).click();
  await page.getByLabel('物料条码').fill('E2E-REC-1');
  await page.getByRole('button', { name: '追溯', exact: true }).click();
  const timeline = page.getByRole('region', { name: '条码时间线' });
  await expect(timeline.getByText('出库', { exact: true })).toBeVisible();
  await expect(timeline.getByText('到达', { exact: true })).toBeVisible();
  await expect(timeline.getByText('待取板')).toBeVisible();
  await expect(page.getByText(/当前 BUFFER-/)).toBeVisible();
  await page.getByLabel('物料条码').fill('E2E-UNKNOWN-9');
  await page.getByRole('button', { name: '追溯', exact: true }).click();
  await expect(page.getByText('站内没有该条码的记录。')).toBeVisible();

  await page.getByRole('button', { name: /^待处理/ }).click();
  await todos.getByRole('button', { name: '确认取走' }).click();
  await expect(todos.getByText('当前没有待处理事项。')).toBeVisible();
  await expect(page.getByRole('link', { name: '待办 0' })).toBeVisible();
  await expect.poll(async () => {
    const current = await stationState(page);
    return current.outbox.find((event) => event.kind === 'OUT' && event.barcode === 'E2E-REC-1')?.status;
  }, { timeout: 12_000 }).toBe('delivered');
  const after = await stationState(page);
  expect(after.todos.find((todo) => todo.id === todoId)).toMatchObject({ status: 'done', decision: 'picked' });
  const delivered = after.outbox.filter((event) => event.kind === 'OUT' && event.barcode === 'E2E-REC-1');
  expect(delivered).toHaveLength(1);
  expect(delivered[0].status).toBe('delivered');
  // 演示站的回执来自模拟接收端，页面把它与 Plane 正式回执区分开。
  expect(delivered[0].receipt).toMatchObject({ mode: 'simulated', replayed: false });
  expect(after.material_sink).toBe('simulated');
  await page.getByRole('button', { name: '同步事件', exact: true }).click();
  await expect(page.getByRole('region', { name: '同步事件' }).getByText('模拟回执').first()).toBeVisible();
  await page.getByRole('button', { name: /^待处理/ }).click();
  // 库位详情直接进入仍滞留在来源位的 E2E-TERM-2 的时间线。
  await page.getByRole('link', { name: '库位与库存' }).click();
  await page.getByRole('table', { name: 'DEMO-01 库位图' }).getByRole('button', { name: /^C-02 / }).click();
  await page.getByRole('complementary', { name: '库位详情' }).getByRole('link', { name: '查条码记录' }).click();
  await expect(page.getByLabel('物料条码')).toHaveValue('E2E-TERM-2');
  await expect(page.getByRole('region', { name: '条码时间线' }).getByText('已终止')).toBeVisible();
});

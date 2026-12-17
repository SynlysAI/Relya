import { expect, test } from '@playwright/test';
import type { Job, StationState } from '../src/api';
import { signIn } from './session';

/** 0.8.0 操作台精修与规格缺口补齐：状态条、过期保护、确认面板、候选清单与动效偏好。 */

test('connection strip reports device, upstream and the last successful update', async ({ page }) => {
  await signIn(page);
  const strip = page.locator('.scope-line');
  await expect(strip.getByText('在线', { exact: true })).toBeVisible();
  await expect(strip.getByText('就绪')).toBeVisible();
  await expect(strip.getByText(/同步/)).toContainText('模拟');
  await expect(strip.getByText('最近更新')).toBeVisible();
  await expect(strip.getByRole('button', { name: '刷新站点' })).toBeVisible();
  const health = await page.request.get('/api/v1/health');
  expect(health.ok()).toBeTruthy();
  await expect(page.locator('.sidebar-footer')).toHaveText(`Relya ${(await health.json()).version}`);
});

test('stale station data freezes write actions until a retry succeeds', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: '出库', exact: true }).click();
  await page.getByLabel('领用单').fill('OUT-1001');
  await page.getByLabel('物料条码').fill('MAT-0001');
  const submit = page.getByRole('button', { name: '开始出库' });
  await expect(submit).toBeEnabled();
  let blocked = true;
  await page.route('**/api/v1/stations/demo/state', (route) => (blocked ? route.abort() : route.continue()));
  const banner = page.locator('.stale-banner');
  await expect(banner).toBeVisible({ timeout: 15_000 });
  await expect(banner).toContainText('写操作已暂停');
  await expect(banner).toContainText('最后更新');
  await expect(submit).toBeDisabled();
  await page.getByRole('link', { name: '站端总览' }).click();
  await expect(page.getByRole('button', { name: '暂停', exact: true })).toBeDisabled();
  blocked = false;
  await banner.getByRole('button', { name: '重试' }).click();
  await expect(banner).toHaveCount(0);
  await expect(page.getByRole('button', { name: '暂停', exact: true })).toBeEnabled();
});

test('stopping dispatch confirms station scope with undispatched and in-transit counts', async ({ page }) => {
  await signIn(page);
  await page.getByRole('button', { name: '停止', exact: true }).click();
  const panel = page.getByRole('group', { name: '确认停止派发' });
  await expect(panel.getByRole('heading', { name: /停止 .* 的设备派发/ })).toBeVisible();
  await expect(panel.getByText('未派发', { exact: true })).toBeVisible();
  await expect(panel.getByText('在途搬运', { exact: true })).toBeVisible();
  await expect(panel.getByText('已到交接位', { exact: true })).toBeVisible();
  await expect(panel.getByText('重新初始化')).toBeVisible();
  await panel.getByRole('button', { name: '取消', exact: true }).click();
  await expect(panel).toHaveCount(0);
  await expect(page.locator('.scope-line').getByText('就绪')).toBeVisible();
});

test('control commands confirm with a polite toast that disappears automatically', async ({ page }) => {
  await signIn(page);
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  const toast = page.getByRole('status').filter({ hasText: '已暂停派发' });
  await expect(toast).toBeVisible();
  await expect(page.locator('.scope-line')).toContainText('已暂停派发');
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(toast).toHaveCount(0, { timeout: 6_000 });
  await page.getByRole('button', { name: '继续', exact: true }).click();
  await expect(page.locator('.scope-line')).toContainText('就绪');
});

test('outbound lists per-barcode candidates and blocks submission when nothing is ready', async ({ page }) => {
  await signIn(page);
  await page.goto('/stations/demo/outbound');
  const reference = page.getByLabel('领用单');
  const barcodes = page.getByLabel('物料条码');
  await reference.fill('OUT-NOT-ISSUED');
  await barcodes.fill('MAT-0001');
  await expect(page.getByText('该领用单尚未发放或不在当前站点的有效意图中。')).toBeVisible();
  const candidates = page.locator('.candidates');
  await expect(candidates.locator('li')).toHaveCount(1);
  await expect(candidates.locator('li').first()).toContainText('不在已发放领用单');
  await expect(page.getByText('没有可出库的条码')).toBeVisible();
  await expect(page.getByRole('button', { name: '开始出库' })).toBeDisabled();
  await reference.fill('OUT-1001');
  await barcodes.fill('MAT-0001\nE2E-TERM-1');
  await expect(candidates.locator('li')).toHaveCount(2);
  await expect(candidates.locator('li').first()).toContainText('可出库');
  await expect(candidates.locator('li').nth(1)).toContainText('不在已发放领用单');
  const submit = page.getByRole('button', { name: '开始出库' });
  await expect(submit).toBeEnabled();
  await expect(candidates.locator('.candidates-summary')).toContainText('可出库 1');
  await expect(candidates.getByText('仅提交可出库条码')).toBeVisible();
  const action = '**/api/v1/stations/demo/actions/outbound.start';
  await page.route(action, (route) => route.fulfill({
    status: 409, json: { code: 'SLOT_UNAVAILABLE', message: '所选库位当前无法使用。' },
  }));
  const request = page.waitForRequest(action);
  await submit.click();
  expect((await request).postDataJSON()).toEqual({ reference: 'OUT-1001', barcodes: ['MAT-0001'] });
  await expect(page.getByRole('alert')).toContainText('所选库位当前无法使用');
  await expect(barcodes).toHaveValue('MAT-0001\nE2E-TERM-1');
});

test('outbound tables filter jobs and withdrawal intents by status', async ({ page }) => {
  await signIn(page);
  await page.goto('/stations/demo/outbound');
  const jobs = page.getByRole('region', { name: '出库任务' });
  const filters = page.getByRole('group', { name: '出库任务筛选' });
  await filters.getByRole('button', { name: '已完成' }).click();
  await expect(jobs).toContainText('没有符合条件的出库任务');
  await filters.getByRole('button', { name: '全部', exact: true }).click();
  await expect(filters.getByRole('button', { name: '全部', exact: true })).toHaveAttribute('aria-pressed', 'true');
  const intentFilters = page.getByRole('group', { name: '领用意图筛选' });
  const intents = page.getByRole('region', { name: '领用意图' });
  await intentFilters.getByRole('button', { name: '已撤销' }).click();
  await expect(intents).toContainText('没有符合条件的领用意图');
  await intentFilters.getByRole('button', { name: '已发放' }).click();
  await expect(intents).toContainText('OUT-1001');
});

test('reduced motion disables entrance and pulse animations', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await signIn(page);
  for (const [selector, pseudo] of [['.page', null], ['.section', null], ['.status-online', '::before']]) {
    const duration = await page.locator(selector!).first().evaluate((element, part) =>
      getComputedStyle(element, part).animationDuration, pseudo);
    expect(parseFloat(duration)).toBeLessThan(0.01);
  }
});

test('first load keeps the shell and shows a skeleton before station data arrives', async ({ page }) => {
  await signIn(page);
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/v1/stations/demo/state', async (route) => {
    await held;
    await route.continue();
  });
  await page.goto('/stations/demo/storage');
  await expect(page.locator('aside.sidebar')).toBeVisible();
  const skeleton = page.getByRole('status', { name: '正在加载站点数据' });
  await expect(skeleton).toBeVisible();
  release();
  await expect(skeleton).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '库位与库存', exact: true })).toBeVisible();
});

test('a failed first station request leaves a visible retry action', async ({ page }) => {
  await signIn(page);
  await page.route('**/api/v1/stations/demo/state', (route) => route.abort(), { times: 1 });
  await page.goto('/stations/demo/storage');
  const error = page.getByRole('alert').filter({ hasText: '无法连接服务' });
  await expect(error).toBeVisible();
  await error.getByRole('button', { name: '重试' }).click();
  await expect(page.getByRole('heading', { name: '库位与库存', exact: true })).toBeVisible();
});

test('the latest scheduled count can be opened and reloaded from its URL', async ({ page }) => {
  await signIn(page);
  const now = new Date().toISOString();
  const job: Job = {
    id: 'scheduled-count', kind: 'stocktake', status: 'completed', reference: '', created_at: now,
    scope: 'A', lines: [], observations: [],
  };
  await page.route('**/api/v1/stations/demo/state', async (route) => {
    const response = await route.fetch();
    const state: StationState = await response.json();
    state.jobs.push({ ...job, id: 'recent-count', scope: 'B' }, job);
    state.schedules = [{
      id: 'scheduled-A', scope: 'A', interval_minutes: 5, enabled: false, next_run_at: now,
      last_attempt_at: now, last_result: 'started', last_job_id: job.id,
    }];
    await route.fulfill({ response, json: state });
  });
  await page.goto('/stations/demo/stocktake');
  const picker = page.getByLabel('盘点记录');
  const schedule = page.getByRole('region', { name: '定时盘点' });
  await expect(picker).toHaveValue('recent-count');
  await expect(schedule.getByText('已启动', { exact: true })).toBeVisible();
  await schedule.getByRole('button', { name: '查看作业' }).click();
  await expect(picker).toBeFocused();
  await expect(picker).toHaveValue(job.id);
  await expect(page).toHaveURL(/\?job=scheduled-count$/);
  await page.reload();
  await expect(picker).toHaveValue(job.id);
});

test('a CSRF rejection on login asks to refresh instead of reporting a permission error', async ({ page }) => {
  await page.goto('/');
  await page.route('**/api/v1/session', (route) => route.request().method() === 'POST'
    ? route.fulfill({ status: 403, contentType: 'text/html', body: '<h1>Forbidden</h1>' })
    : route.continue());
  await page.getByLabel('用户名').fill('operator');
  await page.getByLabel('密码').fill('irrelevant');
  await page.getByLabel('密码').press('Enter');
  await expect(page.getByRole('alert')).toContainText('安全校验失败，请刷新页面后重试');
  await expect(page.getByLabel('用户名')).toHaveValue('operator');
});

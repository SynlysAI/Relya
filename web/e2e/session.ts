import { expect, type Page } from '@playwright/test';

/** 通过独立演示站的实际登录表单建立测试会话。 */
export async function signIn(page: Page, username = process.env.RELYA_DEMO_USER || 'operator') {
  const password = process.env.RELYA_DEMO_PASSWORD;
  if (!password) throw new Error('Set RELYA_DEMO_PASSWORD and seed the dedicated test station.');
  await page.goto('/');
  await page.getByLabel('用户名').fill(username);
  await page.getByLabel('密码').fill(password);
  await page.getByLabel('密码').press('Enter');
  await expect(page.getByRole('heading', { name: '站端总览', exact: true })).toBeVisible();
}

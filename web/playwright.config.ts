import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  fullyParallel: false,
  workers: 1,
  use: {
    baseURL: process.env.RELYA_E2E_URL || 'http://127.0.0.1:3310',
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
  },
});

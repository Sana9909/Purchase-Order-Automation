import { defineConfig } from '@playwright/test'

export const PORT = Number(process.env.E2E_PORT ?? 8031)
export const URL = `http://127.0.0.1:${PORT}`
const ci = !!process.env.CI

export default defineConfig({
  testDir: 'e2e',
  globalSetup: './e2e/setup.ts',
  timeout: 45_000,
  expect: { timeout: 15_000 },
  fullyParallel: true,
  workers: 3,
  forbidOnly: ci,
  retries: 0, // an order can be approved only once, so a second try would start from another state
  reporter: ci ? [['list'], ['github'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: URL, locale: 'en-GB', timezoneId: 'Europe/Berlin', viewport: { width: 1440, height: 900 },
    channel: process.env.E2E_CHANNEL ?? (process.platform === 'win32' ? 'msedge' : 'chrome'), // the installed browser; nothing is downloaded
    actionTimeout: 15_000, trace: 'retain-on-failure', screenshot: 'only-on-failure',
  },
  // The admin tests change switches that hold for everybody, so they run alone, after the others.
  projects: [{ name: 'people', testIgnore: /admin/ }, { name: 'admin', testMatch: /admin/, dependencies: ['people'], fullyParallel: false }],
})

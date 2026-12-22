import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  reporter: [['list'], ['html', { outputFolder: 'playwright-report', open: 'never' }]],
  use: { baseURL: 'http://127.0.0.1:5173' },
  projects: [
    { name: 'iphone-14', use: { ...devices['iPhone 14'], browserName: 'webkit' } },
    { name: 'pixel-7', use: { ...devices['Pixel 7'], browserName: 'chromium' } },
  ],
  webServer: [
    { command: 'node mock/server.mjs', url: 'http://127.0.0.1:8001/healthz', reuseExistingServer: !process.env.CI },
    { command: 'PFH_HUB=http://127.0.0.1:8001 npm run dev -- --host 127.0.0.1', url: 'http://127.0.0.1:5173', reuseExistingServer: !process.env.CI },
  ],
});

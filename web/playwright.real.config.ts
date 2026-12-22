import { defineConfig, devices } from '@playwright/test';

// Real hub + real agent + fake Brother hardware, brought up by scripts/e2e-real.sh (docker-compose.e2e.yml).
// No webServer here: the hub serves the built web itself on 127.0.0.1:18950 (print) and :18951 (admin).
const printUrl = process.env.PFH_E2E_PRINT_URL ?? 'http://127.0.0.1:18950';
const adminUrl = process.env.PFH_E2E_ADMIN_URL ?? 'http://127.0.0.1:18951';

const iphone = { ...devices['iPhone 14'], browserName: 'webkit' as const };
const pixel = { ...devices['Pixel 7'], browserName: 'chromium' as const };

export default defineConfig({
  testDir: './e2e-real',
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: [['list'], ['html', { outputFolder: 'playwright-report-real', open: 'never' }]],
  projects: [
    { name: 'real-hub-user-iphone-14', testMatch: 'user.real.spec.ts', use: { ...iphone, baseURL: printUrl } },
    { name: 'real-hub-user-pixel-7', testMatch: 'user.real.spec.ts', use: { ...pixel, baseURL: printUrl } },
    { name: 'real-hub-admin-chromium', testMatch: 'admin.real.spec.ts', use: { ...devices['Desktop Chrome'], baseURL: adminUrl } },
    { name: 'real-hub-admin-iphone-14', testMatch: 'admin.real.spec.ts', use: { ...iphone, baseURL: adminUrl } },
  ],
});

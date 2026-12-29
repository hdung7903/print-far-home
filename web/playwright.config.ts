import { defineConfig, devices } from '@playwright/test';

// Ports are fixed and deliberately away from 8000/8001 (the real hub / mock defaults).
const adminPort = 18900; // mock admin channel
const printPort = 18901; // mock print channel
const userWeb = 18902; // vite dev server proxied to the print channel
const adminWeb = 18903; // vite dev server proxied to the admin channel
// Separate mock instance with passkeys on, for the passkey project only.
const pkAdminPort = 18910;
const pkPrintPort = 18911;
const pkWeb = 18912;

const iphone = { ...devices['iPhone 14'], browserName: 'webkit' as const };
const desktop = { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } };
const pixel = { ...devices['Pixel 7'], browserName: 'chromium' as const };

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  reporter: [['list'], ['html', { outputFolder: 'playwright-report', open: 'never' }]],
  projects: [
    { name: 'user-iphone-14', testMatch: 'user.spec.ts', use: { ...iphone, baseURL: `http://127.0.0.1:${userWeb}` } },
    { name: 'user-pixel-7', testMatch: 'user.spec.ts', use: { ...pixel, baseURL: `http://127.0.0.1:${userWeb}` } },
    { name: 'desktop-chromium', testMatch: 'user.spec.ts', use: { ...desktop, baseURL: `http://127.0.0.1:${userWeb}` } },
    // Clipboard (Dán button) needs read permission, so it runs in its own Chromium project.
    { name: 'paste-chromium', testMatch: 'paste.spec.ts', use: { ...pixel, permissions: ['clipboard-read', 'clipboard-write'], baseURL: `http://127.0.0.1:${userWeb}` } },
    // Passkeys need a real RP ID, so this project opens the site as http://localhost (a secure context) instead of 127.0.0.1. Chromium only: virtual authenticator over CDP.
    { name: 'passkey-chromium', testMatch: 'passkey.spec.ts', use: { ...pixel, baseURL: `http://localhost:${pkWeb}` } },
    { name: 'admin-iphone-14', testMatch: 'admin.spec.ts', use: { ...iphone, baseURL: `http://127.0.0.1:${adminWeb}` } },
    { name: 'admin-pixel-7', testMatch: 'admin.spec.ts', use: { ...pixel, baseURL: `http://127.0.0.1:${adminWeb}` } },
  ],
  webServer: [
    { command: `SETUP_DONE=1 MOCK_PASSKEYS=1 MOCK_GUEST_LIMIT=500 MOCK_ADMIN_PORT=${pkAdminPort} MOCK_PORT=${pkPrintPort} node mock/server.mjs`, url: `http://127.0.0.1:${pkPrintPort}/healthz`, reuseExistingServer: !process.env.CI },
    { command: `PFH_HUB=http://127.0.0.1:${pkPrintPort} npx vite --bypass-lock --host 127.0.0.1 --port ${pkWeb} --strictPort`, url: `http://127.0.0.1:${pkWeb}`, reuseExistingServer: !process.env.CI },
    { command: `SETUP_DONE=1 MOCK_GUEST_LIMIT=500 MOCK_ADMIN_PORT=${adminPort} MOCK_PORT=${printPort} node mock/server.mjs`, url: `http://127.0.0.1:${printPort}/healthz`, reuseExistingServer: !process.env.CI },
    { command: `PFH_HUB=http://127.0.0.1:${printPort} npx vite --bypass-lock --host 127.0.0.1 --port ${userWeb} --strictPort`, url: `http://127.0.0.1:${userWeb}`, reuseExistingServer: !process.env.CI },
    { command: `PFH_HUB=http://127.0.0.1:${adminPort} npx vite --bypass-lock --host 127.0.0.1 --port ${adminWeb} --strictPort`, url: `http://127.0.0.1:${adminWeb}`, reuseExistingServer: !process.env.CI },
  ],
});

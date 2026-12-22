import { test, expect, type Page } from '@playwright/test';

async function adminLogin(page: Page) {
  await page.goto('/');
  await page.getByLabel('Mật khẩu quản trị').fill('demo');
  await page.getByRole('button', { name: 'Đăng nhập' }).click();
  await expect(page.getByRole('heading', { name: 'Tổng quan', level: 1 })).toBeVisible();
}

test('devices page shows printer supply meters', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/devices');
  await expect(page.getByRole('heading', { name: /Máy in & thiết bị/ })).toBeVisible();
  const meters = page.getByRole('meter');
  await expect(meters.first()).toBeVisible();
  await expect(page.getByRole('meter', { name: /Mực/ }).first()).toHaveAttribute('aria-valuenow', '18');
});

test('devices page: generic-driver warning and failed test print shown in red', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/devices');
  await expect(page.getByText('Driver chung', { exact: true })).toBeVisible();
  await expect(page.getByText(/support\.brother\.com, agent tự nhận lại/)).toBeVisible();
  const row = page.getByRole('listitem').filter({ hasText: 'Brother DCP-L2540DW' }).last();
  await row.getByRole('button', { name: /In thử/ }).click();
  await expect(row.getByRole('alert')).toContainText('SumatraPDF không gửi được trang nào', { timeout: 15000 });
});

test('settings: backup section and push toggle', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/settings?s=backup');
  await expect(page.getByRole('heading', { name: 'Sao lưu và khôi phục' })).toBeVisible();
  await page.goto('/#/settings?s=push');
  await expect(page.getByRole('heading', { name: 'Thông báo', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Thông báo', exact: true }).locator('xpath=..').getByText(/Đang (bật|tắt)/)).toBeVisible();
});

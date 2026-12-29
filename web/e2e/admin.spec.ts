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

test('devices page shows antivirus status', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/devices');
  const av = page.getByRole('region', { name: 'Quét virus' });
  await expect(av).toContainText('Quét virus: bật');
  await expect(av).toContainText('ClamAV 1.4.1');
  await expect(av).toContainText('cơ sở dữ liệu');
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

test('settings: two iCloud shortcut links reach the iPhone page', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/settings?s=iphone');
  const file = page.getByLabel(/Link iCloud phím tắt In file/);
  const link = page.getByLabel(/Link iCloud phím tắt In link/);
  await expect(file).toBeVisible();
  await expect(link).toBeVisible();
  expect(await link.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(16);
  await link.fill('https://evil.example/x');
  await expect(page.getByRole('alert')).toContainText('https://www.icloud.com/shortcuts/');
  await file.fill('https://www.icloud.com/shortcuts/aaaaaaaa1111');
  await file.press('Enter');
  await expect(page.getByText('Đã lưu link phím tắt')).toBeVisible();
  await link.fill('https://www.icloud.com/shortcuts/bbbbbbbb2222');
  await link.press('Enter');
  await expect(page.getByText('Đã lưu link phím tắt').last()).toBeVisible();
  await page.goto('/#/iphone');
  await page.getByRole('radio', { name: 'iPhone' }).click();
  await expect(page.getByRole('link', { name: /Cài phím tắt In file/ })).toHaveAttribute('href', 'https://www.icloud.com/shortcuts/aaaaaaaa1111');
  await expect(page.getByRole('link', { name: /Cài phím tắt In link/ })).toHaveAttribute('href', 'https://www.icloud.com/shortcuts/bbbbbbbb2222');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  // clean up so the self-build guide test (shared mock state) still sees no link
  await page.goto('/#/settings?s=iphone');
  await file.fill('');
  await file.press('Enter');
  await link.fill('');
  await link.press('Enter');
  await page.goto('/#/iphone');
  await page.getByRole('radio', { name: 'iPhone' }).click();
  await expect(page.getByRole('link', { name: /Cài phím tắt/ })).toHaveCount(0);
});

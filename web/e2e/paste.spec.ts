import { test, expect, type Page } from '@playwright/test';

// The Dán button reads the clipboard. Needs clipboard permissions, so this runs in the paste-chromium project.
async function open(page: Page, clip: string) {
  await page.goto('/');
  await page.getByLabel('Mật khẩu', { exact: true }).fill('share1234');
  await page.getByRole('button', { name: 'Đăng nhập' }).click();
  await expect(page.getByRole('heading', { name: /Chọn file để in/ })).toBeVisible();
  await page.evaluate((t) => navigator.clipboard.writeText(t), clip);
}
const list = (page: Page) => page.getByRole('list', { name: 'Danh sách file' });

test('Dán: a URL on the clipboard is fetched at once', async ({ page }) => {
  await open(page, 'https://example.com/tai-lieu.pdf');
  await page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' }).click();
  await expect(list(page).getByText('tai-lieu.pdf')).toBeVisible();
});

test('Dán: text that contains a URL fetches that URL', async ({ page }) => {
  await open(page, 'xem giúp mình nhé https://example.com/bai-tap-ve-nha.pdf cảm ơn');
  await page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' }).click();
  await expect(list(page).getByText('bai-tap-ve-nha.pdf')).toBeVisible();
});

test('Dán: text without a link is not put in the field', async ({ page }) => {
  await open(page, 'xin chào, không có link ở đây');
  await page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' }).click();
  await expect(page.getByText('Bộ nhớ tạm không có link')).toBeVisible();
  await expect(page.getByLabel(/Dán link/)).toHaveValue('');
  await expect(page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' })).toBeVisible();
});

test('Dán: an over-length link is rejected without fetching', async ({ page }) => {
  await open(page, 'https://example.com/' + 'a'.repeat(2100) + '.pdf');
  let fetched = false;
  await page.route('**/api/uploads/url', (route) => { fetched = true; return route.continue(); });
  await page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' }).click();
  await expect(page.getByText('Link quá dài')).toBeVisible();
  await expect(page.getByLabel(/Dán link/)).toHaveValue('');
  expect(fetched).toBe(false);
});

test('Dán: trailing punctuation and brackets are not part of the link', async ({ page }) => {
  await open(page, '(xem https://example.com/de-cuong.pdf).');
  let sent = '';
  await page.route('**/api/uploads/url', (route) => { sent = route.request().postData() || ''; return route.continue(); });
  await page.getByRole('button', { name: 'Dán từ bộ nhớ tạm' }).click();
  await expect(list(page).getByText('de-cuong.pdf')).toBeVisible();
  expect(sent).toContain('https://example.com/de-cuong.pdf');
  expect(sent).not.toContain('pdf)');
});

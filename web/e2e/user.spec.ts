import { test, expect, type Page } from '@playwright/test';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';

const pdf = fileURLToPath(new URL('./fixtures/sample.pdf', import.meta.url));

async function login(page: Page) {
  await page.goto('/');
  await page.getByLabel('Mật khẩu', { exact: true }).fill('share1234');
  await page.getByRole('button', { name: 'Đăng nhập' }).click();
  await expect(page.getByRole('heading', { name: /Thả file|Chọn file để in/ })).toBeVisible();
}

test('print page: upload PDF, preview, options, copies, print', async ({ page }) => {
  await login(page);
  await page.locator('input[type=file]').first().setInputFiles(pdf);
  await expect(page.getByRole('list', { name: 'Danh sách file' }).getByText('sample.pdf')).toBeVisible();
  // preview rendered by the mock page image endpoint
  await expect(page.getByRole('img', { name: 'Trang 1' }).first()).toBeVisible();
  await expect(page.getByText(/Tờ 1\//)).toBeVisible();

  if ((page.viewportSize()?.width ?? 0) >= 1024) {
    // Desktop: the options are an inline form in the side panel, no dialog.
    await page.getByRole('button', { name: 'Tăng số bản' }).click();
    await expect(page.getByLabel('Số bản', { exact: true })).toHaveValue('2');
  } else {
    await page.getByRole('button', { name: 'Tùy chọn in' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Tăng số bản' }).click();
    await expect(dialog.getByLabel('Số bản', { exact: true })).toHaveValue('2');
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  }

  const printBtn = page.getByRole('main').getByRole('button', { name: 'In', exact: true });
  await expect(printBtn).toBeEnabled();
  await printBtn.click();
  await expect(page.getByRole('heading', { name: 'Đang in' })).toBeVisible();
  await expect(page.getByText('sample.pdf')).toBeVisible();
});

test('link import: success and error messages', async ({ page }) => {
  await login(page);
  await page.getByLabel(/Dán link/).fill('blob:https://www.facebook.com/4cef8a93-99c6-4c53-86c7-c5f6cd2a4f9c');
  await expect(page.getByRole('alert').filter({ hasText: 'chỉ tồn tại trong trình duyệt' })).toBeVisible();
  await expect(page.getByRole('button', { name: /Lấy file/ })).toBeDisabled();
  await page.getByLabel(/Dán link/).fill(' DATA:image/png;base64,AA');
  await expect(page.getByRole('alert').filter({ hasText: 'chỉ tồn tại trong trình duyệt' })).toBeVisible();
  await page.getByLabel(/Dán link/).fill('ftp://blob.example/x');
  await expect(page.getByText('Link phải bắt đầu bằng http:// hoặc https://')).toBeVisible();

  await page.getByLabel(/Dán link/).fill('https://example.com/page.html');
  await page.getByRole('button', { name: /Lấy file/ }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'Link này là trang web, không phải file' })).toBeVisible();

  await page.getByLabel(/Dán link/).fill('https://example.com/bai-tap.pdf');
  await page.getByRole('button', { name: /Lấy file/ }).click();
  await expect(page.getByRole('list', { name: 'Danh sách file' }).getByText('bai-tap.pdf')).toBeVisible();
});

test('invite page: name and start button', async ({ page }) => {
  await page.goto('/#/invite?t=demo');
  await expect(page.getByRole('heading', { name: 'Xin chào, Lan' })).toBeVisible();
  await page.getByRole('button', { name: 'Bắt đầu in' }).click();
  await expect(page.getByText('Chào Lan')).toBeVisible();
});

test('share target: confirm chip before importing a link', async ({ page }) => {
  await login(page);
  await page.evaluate(() => new Promise<void>((resolve, reject) => {
    const r = indexedDB.open('pfh-share', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('inbox');
    r.onerror = () => reject(r.error);
    r.onsuccess = () => {
      const tx = r.result.transaction('inbox', 'readwrite');
      tx.objectStore('inbox').put({ files: [], url: 'https://example.com/chia-se.pdf', text: '', title: '', ts: Date.now() }, 'latest');
      tx.oncomplete = () => { r.result.close(); resolve(); };
    };
  }));
  await page.goto('/#/print?shared=1');
  const chip = page.getByRole('alertdialog', { name: 'Nhập link này?' });
  await expect(chip).toBeVisible();
  await expect(chip.getByText('https://example.com/chia-se.pdf')).toBeVisible();
  await chip.getByRole('button', { name: 'Nhập link' }).click();
  await expect(page.getByRole('list', { name: 'Danh sách file' }).getByText('chia-se.pdf')).toBeVisible();
});

test('no horizontal overflow at 320px (print + history)', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await login(page);
  const fits = () => page.evaluate(() => {
    // Measure without the overflow-x: clip safety net so it can't mask a real overflow.
    for (const el of [document.documentElement, document.body]) el.style.overflowX = 'visible';
    return document.documentElement.scrollWidth <= window.innerWidth;
  });
  expect(await fits()).toBe(true);
  await page.locator('input[type=file]').first().setInputFiles({ name: 'bai-tap-ve-nha-mon-toan-lop-chin-hoc-ky-mot-ban-cuoi-cung-da-sua.pdf', mimeType: 'application/pdf', buffer: readFileSync(pdf) });
  await expect(page.getByRole('list', { name: 'Danh sách file' })).toBeVisible();
  await expect(page.getByRole('img', { name: 'Trang 1' }).first()).toBeVisible();
  expect(await fits()).toBe(true);
  await page.getByRole('button', { name: 'Lịch sử' }).click();
  await expect(page.getByRole('heading', { name: 'Lịch sử của tôi' })).toBeVisible();
  expect(await fits()).toBe(true);
});

test('iPhone page: self-build shortcut guide when no iCloud link is set', async ({ page, browserName }) => {
  test.skip(browserName !== 'webkit', 'iOS guide only');
  await login(page);
  await page.goto('/#/iphone');
  await expect(page.getByText('Chưa có link phím tắt dựng sẵn')).toBeVisible();
  await expect(page.getByRole('link', { name: /Mở app Phím tắt/ })).toHaveAttribute('href', 'shortcuts://create-shortcut');
  await expect(page.getByText('https://print.example.com/api/share')).toBeVisible();
  await page.getByRole('button', { name: 'Tạo mã cá nhân' }).click();
  const token = (await page.getByTestId('token').textContent())!.trim();
  await expect(page.getByText(`Bearer ${token}`)).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Dùng thử' })).toBeVisible();
});

test('archive upload: unpacked files become items and a toast reports skips', async ({ page }) => {
  await login(page);
  await page.locator('input[type=file]').first().setInputFiles({ name: 'bai-tap.rar', mimeType: 'application/octet-stream', buffer: Buffer.from('Rar!\x1a\x07\x01\x00fake') });
  const toast = page.getByText('Đã giải nén 3 file từ bai-tap.rar, bỏ qua 2 (không in được)');
  await expect(toast).toBeVisible();
  // Regression: toasts once used removed CSS variables and rendered transparent.
  const bg = await page.locator('[data-sonner-toast]').first().evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(bg).toBe('rgb(255, 255, 255)');
  const list = page.getByRole('list', { name: 'Danh sách file' });
  await expect(list.getByText('Bai-tap-1.pdf')).toBeVisible();
  await expect(list.getByText('Bai-tap-3.pdf')).toBeVisible();
});

test('share handoff: #/print?upload=a,b adds both files', async ({ page }) => {
  await login(page);
  const ids: string[] = [];
  for (const name of ['mot.pdf', 'hai.pdf']) {
    const r = await page.request.post('/api/uploads/url', { data: { url: `https://example.com/${name}` } });
    expect(r.ok()).toBeTruthy();
    ids.push((await r.json()).upload.id);
  }
  await page.goto(`/#/print?upload=${ids.join(',')}`);
  const list = page.getByRole('list', { name: 'Danh sách file' });
  await expect(list.getByText('mot.pdf')).toBeVisible();
  await expect(list.getByText('hai.pdf')).toBeVisible();
});

test('infected files and an unavailable scanner are reported with a Vietnamese message', async ({ page }) => {
  await login(page);
  // The mock treats names containing "eicar" as infected; no real test signature is stored in the repo.
  await page.locator('input[type=file]').first().setInputFiles({ name: 'eicar-test.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4 x') });
  await expect(page.getByText('File bị chặn vì có mã độc (Win.Test.EICAR_HDB-1). Không in file này.').first()).toBeVisible();
  await page.locator('input[type=file]').first().setInputFiles({ name: 'noscan.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4 x') });
  await expect(page.getByText('Chưa quét virus được, thử lại sau ít phút.').first()).toBeVisible();
});

import { test, expect, type Page } from '@playwright/test';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import { ADMIN_PASSWORD, adminApi, firstPrinter, printed, waitJob } from './helpers';

const pdf = fileURLToPath(new URL('./fixtures/sample.pdf', import.meta.url));

async function adminLogin(page: Page) {
  await page.goto('/');
  await page.getByLabel('Mật khẩu quản trị').fill(ADMIN_PASSWORD);
  await page.getByRole('button', { name: 'Đăng nhập' }).click();
  await expect(page.getByRole('heading', { name: 'Tổng quan', level: 1 })).toBeVisible();
}

test('devices: the paired agent is online with the Brother printer and its status', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/devices');
  await expect(page.getByRole('heading', { name: /Máy in & thiết bị/ })).toBeVisible();
  await expect(page.getByText('May in E2E').first()).toBeVisible();
  await expect(page.getByText('Brother_HL_L2350DW').first()).toBeVisible();
  const agents = await (await page.request.get('/api/agents')).json();
  const a = agents.find((x: any) => x.name === 'May in E2E');
  expect(a.online).toBe(true);
  expect(a.printers[0].status.state).toBe('idle');
  expect(a.printers[0].capabilities.duplex).toBe(true);
});

test('scan: flatbed scan through the fake Brother scanner, result downloads as PDF', async ({ page }) => {
  await adminLogin(page);
  await page.goto('/#/scan');
  await expect(page.getByRole('heading', { name: 'Quét tài liệu' })).toBeVisible();
  await page.getByRole('radio', { name: /^150/ }).click();
  const link = page.getByRole('link', { name: 'Tải về' });
  // The hub allows 6 scans a minute per owner; back-to-back projects can hit that, so retry once the window moves on.
  for (let attempt = 0; attempt < 6 && !(await link.isVisible()); attempt++) {
    await page.getByRole('region', { name: 'Cài đặt quét' }).getByRole('button', { name: 'Quét', exact: true }).click();
    const limited = page.getByText(/quét quá nhanh/);
    await Promise.race([link.waitFor({ timeout: 90_000 }), limited.waitFor({ timeout: 90_000 }).then(() => page.waitForTimeout(15_000))]);
  }
  await expect(link).toBeVisible();
  const href = (await link.getAttribute('href'))!;
  const r = await page.request.get(href);
  expect(r.ok()).toBeTruthy();
  const body = await r.body();
  expect(body.subarray(0, 5).toString()).toBe('%PDF-');
  expect(body.length).toBeGreaterThan(5_000);
  expect(r.headers()['content-type']).toContain('application/pdf');
});

test('scan: ADF scans every sheet (SANE ends the batch with exit 7), gray and JPEG variants', async ({ page }) => {
  await adminLogin(page);
  const api = page.request;
  const sc = (await (await api.get('/api/scanners')).json()).scanners[0];
  expect(sc.sources).toEqual(['Flatbed', 'ADF']);
  expect(sc.modes).toEqual(['Color', 'Gray', 'Lineart']);
  const run = async (options: object) => {
    let created: any;
    for (let attempt = 0; attempt < 6; attempt++) { // 6 scans/minute/owner rate limit
      const r = await api.post('/api/scans', { data: { agent_id: sc.agent_id, scanner: sc.id, options } });
      if (r.status() !== 429) { created = await r.json(); break; }
      await page.waitForTimeout(15_000);
    }
    expect(created?.scan, JSON.stringify(created)).toBeTruthy();
    let scan = created.scan;
    await expect.poll(async () => (scan = (await (await api.get(`/api/scans/${scan.id}`)).json()).scan).state, { timeout: 90_000 }).not.toMatch(/^(queued|scanning|running)$/);
    return scan;
  };
  const adf = await run({ resolution: 100, mode: 'Gray', source: 'ADF', format: 'pdf' });
  expect(adf.state, JSON.stringify(adf)).toBe('done');
  const pdfBytes = (await (await api.get(`/api/scans/${adf.id}/file`)).body()).toString('latin1');
  expect(pdfBytes.match(/\/Type \/Page /g)?.length).toBe(2);
  const jpg = await run({ resolution: 100, mode: 'Lineart', source: 'Flatbed', format: 'jpeg' });
  expect(jpg.state, JSON.stringify(jpg)).toBe('done');
  const jb = await (await api.get(`/api/scans/${jpg.id}/file`)).body();
  expect(jb[0]).toBe(0xff);
  expect(jb[1]).toBe(0xd8);
});

test('history: finished job appears in the CSV export', async ({ page }) => {
  await adminLogin(page);
  const admin = await adminApi();
  const pr = await firstPrinter(admin);
  const before = printed().length;
  const up = await admin.post('/api/uploads', { multipart: { file: { name: 'csv-check.pdf', mimeType: 'application/pdf', buffer: readFileSync(pdf) } } });
  expect(up.ok(), await up.text()).toBeTruthy();
  const upload = (await up.json()).upload ?? (await up.json());
  const job = await admin.post('/api/jobs', { data: { upload_id: upload.id, agent_id: pr.agent_id, printer_id: pr.id } });
  expect(job.ok(), await job.text()).toBeTruthy();
  await waitJob(admin, (j) => j.filename === 'csv-check.pdf', 'completed');
  await expect.poll(() => printed().length, { timeout: 60_000 }).toBeGreaterThan(before);

  await page.goto('/#/history');
  await page.getByRole('radio', { name: 'Tìm và xuất' }).click();
  const [dl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('link', { name: /CSV|Xuất/ }).or(page.getByRole('button', { name: /CSV|Xuất/ })).first().click(),
  ]);
  expect(dl.suggestedFilename()).toMatch(/\.csv$/);
  const csv = readFileSync((await dl.path())!, 'utf8');
  expect(csv).toContain('csv-check.pdf');
  expect(csv).toContain('Brother_HL_L2350DW');
  await admin.dispose();
});

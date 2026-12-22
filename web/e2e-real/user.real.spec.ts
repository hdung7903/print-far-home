import { test, expect, type Page } from '@playwright/test';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { adminApi, firstPrinter, printed, userLogin, waitJob } from './helpers';

const fx = (n: string) => fileURLToPath(new URL(`./fixtures/${n}`, import.meta.url));

async function uploadAndPrint(page: Page, file: string, name: string) {
  await userLogin(page);
  await page.locator('input[type=file]').first().setInputFiles(file);
  await expect(page.getByRole('list', { name: 'Danh sách file' }).getByText(name)).toBeVisible();
  const printBtn = page.getByRole('main').getByRole('button', { name: 'In', exact: true });
  await expect(printBtn).toBeEnabled({ timeout: 60_000 });
  await printBtn.click();
  await expect(page.getByRole('heading', { name: 'Đang in' })).toBeVisible();
}

const named = (n: string) => (j: any) => j.filename === n;

async function expectPrintedAfter(before: number, title: string) {
  await expect.poll(() => printed().length, { timeout: 60_000, message: 'a new file reached the fake printer' }).toBeGreaterThan(before);
  const f = printed().find((p) => p.title.includes(title));
  expect(f, `output for ${title} in ${JSON.stringify(printed())}`).toBeTruthy();
  expect(f!.bytes).toBeGreaterThan(100);
}

test.describe.configure({ mode: 'serial' });

test('PDF: upload, print, job completes and output reaches the printer', async ({ page }) => {
  const before = printed().length;
  await uploadAndPrint(page, fx('sample.pdf'), 'sample.pdf');
  const j = await waitJob(page.request, named('sample.pdf'), 'completed');
  expect(j.printer_id).toBe('Brother_HL_L2350DW');
  await expect(page.getByText(/Đã in xong\. Lấy giấy/)).toBeVisible();
  await expectPrintedAfter(before, 'sample.pdf');
});

test('DOCX: LibreOffice conversion in the hub, then print', async ({ page }) => {
  const before = printed().length;
  await uploadAndPrint(page, fx('sample.docx'), 'sample.docx');
  const j = await waitJob(page.request, named('sample.docx'), 'completed');
  expect(j.pages).toBeGreaterThanOrEqual(1);
  await expectPrintedAfter(before, 'sample.docx');
});

test('Excel: sheet selection re-renders the preview and the print uses it', async ({ page }) => {
  await userLogin(page);
  await page.locator('input[type=file]').first().setInputFiles(fx('two-sheets.xlsx'));
  await expect(page.getByRole('list', { name: 'Danh sách file' }).getByText('two-sheets.xlsx')).toBeVisible();
  const list = async () => (await (await page.request.get('/api/uploads')).json().catch(() => null));
  void list;
  await page.getByRole('button', { name: 'Tùy chọn in' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Sheet cần in')).toBeVisible();
  const both = page.getByRole('main').getByText(/\d+ trang/).first();
  void both;
  // Deselect the second sheet and apply
  await dialog.getByRole('checkbox', { name: /Chi phí/ }).uncheck();
  const reRender = page.waitForResponse((r) => /\/api\/uploads\/[^/]+\/office$/.test(r.url()) && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: 'Cập nhật bản xem trước' }).click();
  const res = await reRender;
  expect(res.ok(), await res.text()).toBeTruthy();
  const body = await res.json();
  expect(body.upload.office.selected).toEqual(['Doanh thu']);
  const pagesOne = body.upload.pages;
  // and back to both sheets: more pages
  await dialog.getByRole('checkbox', { name: /Chi phí/ }).check();
  const reRender2 = page.waitForResponse((r) => /\/api\/uploads\/[^/]+\/office$/.test(r.url()) && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: 'Cập nhật bản xem trước' }).click();
  const body2 = await (await reRender2).json();
  expect(body2.upload.office.selected).toEqual(['Doanh thu', 'Chi phí']);
  expect(body2.upload.pages).toBeGreaterThan(pagesOne);
  // print only the first sheet
  await dialog.getByRole('checkbox', { name: /Chi phí/ }).uncheck();
  const reRender3 = page.waitForResponse((r) => /\/api\/uploads\/[^/]+\/office$/.test(r.url()) && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: 'Cập nhật bản xem trước' }).click();
  await reRender3;
  await page.keyboard.press('Escape');
  const before = printed().length;
  await page.getByRole('main').getByRole('button', { name: 'In', exact: true }).click();
  const j = await waitJob(page.request, named('two-sheets.xlsx'), 'completed');
  expect(j.pages).toBe(pagesOne);
  await expectPrintedAfter(before, 'two-sheets.xlsx');
});

test('queue: a paused printer holds the job, resume dispatches it', async ({ page }) => {
  const admin = await adminApi();
  const pr = await firstPrinter(admin);
  const body = { agent_id: pr.agent_id, printer_id: pr.id };
  expect((await admin.post('/api/queue/pause', { data: body })).ok()).toBeTruthy();
  try {
    const before = printed().length;
    await uploadAndPrint(page, fx('sample.pdf'), 'sample.pdf');
    // newest sample.pdf job is the one we just created
    const held = await waitJob(page.request, (j) => j.filename === 'sample.pdf' && j.status === 'queued', 'queued');
    await page.waitForTimeout(4000);
    const again = (await (await page.request.get('/api/jobs?limit=50')).json()).find((j: any) => j.id === held.id);
    expect(again.status).toBe('queued');
    expect(printed().length).toBe(before);
    const q = await (await admin.get('/api/queue')).json();
    expect(q.printers.find((p: any) => p.printer_id === pr.id).paused).toBe(true);
    expect((await admin.post('/api/queue/resume', { data: body })).ok()).toBeTruthy();
    await waitJob(page.request, (j) => j.id === held.id, 'completed');
    await expect.poll(() => printed().length, { timeout: 60_000 }).toBeGreaterThan(before);
  } finally {
    await admin.post('/api/queue/resume', { data: body });
    await admin.dispose();
  }
});

test('print options (copies, duplex, media) reach CUPS for the Brother queue', async ({ page }) => {
  await userLogin(page);
  const pr = (await (await page.request.get('/api/printers')).json())[0];
  const up = await page.request.post('/api/uploads', { multipart: { file: { name: 'opts.pdf', mimeType: 'application/pdf', buffer: readFileSync(fx('sample.pdf')) } } });
  expect(up.ok(), await up.text()).toBeTruthy();
  const upload = (await up.json()).upload;
  const before = printed().length;
  const r = await page.request.post('/api/jobs', { data: { upload_id: upload.id, agent_id: pr.agent_id, printer_id: pr.id,
    options: { copies: 2, duplex: 'two-sided-long-edge', media: 'A4' } } });
  expect(r.ok(), await r.text()).toBeTruthy();
  await waitJob(page.request, named('opts.pdf'), 'completed');
  await expectPrintedAfter(before, 'opts.pdf');
  const f = printed().find((p) => p.title.includes('opts.pdf'))!;
  const meta = JSON.parse(execFileSync('docker', ['exec', process.env.PFH_E2E_AGENT_CONTAINER ?? 'pfh-e2e-agent-1', 'cat', `/var/spool/pfh-out/${f.name.replace(/\.prn$/, '.json')}`], { encoding: 'utf8' }));
  expect(meta.options).toMatch(/sides=two-sided-long-edge/);
  expect(meta.options).toMatch(/media=A4/);
});

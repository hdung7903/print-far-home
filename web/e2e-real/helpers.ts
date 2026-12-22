import { execFileSync } from 'node:child_process';
import { expect, request, type APIRequestContext, type Page } from '@playwright/test';

export const PRINT_URL = process.env.PFH_E2E_PRINT_URL ?? 'http://127.0.0.1:18950';
export const ADMIN_URL = process.env.PFH_E2E_ADMIN_URL ?? 'http://127.0.0.1:18951';
export const ADMIN_PASSWORD = process.env.PFH_E2E_ADMIN_PASSWORD ?? 'e2e-admin-password-1234';
export const SHARE_PASSWORD = process.env.PFH_E2E_SHARE_PASSWORD ?? 'e2e-share-1234';
const CONTAINER = process.env.PFH_E2E_AGENT_CONTAINER ?? 'pfh-e2e-agent-1';

/** Logged-in admin API client (admin channel). */
export async function adminApi(): Promise<APIRequestContext> {
  const ctx = await request.newContext({ baseURL: ADMIN_URL, extraHTTPHeaders: { Origin: ADMIN_URL } });
  const r = await ctx.post('/api/login', { data: { password: ADMIN_PASSWORD } });
  expect(r.ok(), 'admin login').toBeTruthy();
  return ctx;
}

export async function firstPrinter(api: APIRequestContext): Promise<{ agent_id: string; id: string }> {
  const agents = await (await api.get('/api/agents')).json();
  const a = agents.find((x: any) => x.online && x.printers?.length);
  expect(a, 'an online agent with a printer').toBeTruthy();
  return { agent_id: a.id, id: a.printers[0].id };
}

/** Files the fake CUPS backend wrote in the print PC container ("paper"), with their job sidecar. */
export function printed(): { name: string; title: string; copies: string; bytes: number }[] {
  const out = execFileSync('docker', ['exec', CONTAINER, 'sh', '-c',
    'cd /var/spool/pfh-out && for f in *.prn; do [ -e "$f" ] || continue; echo "$f|$(stat -c %s "$f")|$(cat "${f%.prn}.json" 2>/dev/null)"; done'],
    { encoding: 'utf8' });
  return out.split('\n').filter(Boolean).map((l) => {
    const [name, bytes, ...rest] = l.split('|');
    let meta: any = {};
    try { meta = JSON.parse(rest.join('|')); } catch { /* sidecar not written yet */ }
    return { name, bytes: Number(bytes), title: meta.title ?? '', copies: meta.copies ?? '' };
  });
}

export async function userLogin(page: Page) {
  await page.goto('/');
  await page.getByLabel('Mật khẩu', { exact: true }).fill(SHARE_PASSWORD);
  await page.getByRole('button', { name: 'Đăng nhập' }).click();
  await expect(page.getByRole('heading', { name: /Thả file/ })).toBeVisible();
}

export async function waitJob(api: APIRequestContext, match: (j: any) => boolean, want: string, timeoutMs = 90_000) {
  let last: any;
  await expect.poll(async () => {
    const jobs = await (await api.get('/api/jobs?limit=50')).json();
    last = jobs.find(match);
    return last?.status ?? 'none';
  }, { timeout: timeoutMs, message: () => `job status, last=${JSON.stringify(last)}` }).toBe(want);
  return last;
}

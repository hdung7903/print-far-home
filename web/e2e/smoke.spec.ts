import { test, expect } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const pdf = join(tmpdir(), 'pfh-e2e.pdf'); writeFileSync(pdf, '%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n%%EOF');
async function login(page: any) { await page.goto('/'); await page.getByLabel('Mật khẩu').fill('share1234'); await page.getByRole('button', { name: 'Đăng nhập' }).click(); }
test('user print page upload and options', async ({ page }) => { await login(page); await page.locator('input[type=file]').first().setInputFiles(pdf); await expect(page.getByText('pfh-e2e.pdf')).toBeVisible(); await page.getByRole('button', { name: 'Tùy chọn in' }).click(); await expect(page.getByRole('dialog')).toBeVisible(); await expect(page.getByRole('button', { name: /In/ })).toBeVisible(); });
test('invite and shared confirmation', async ({ page }) => { await page.goto('/#/invite?t=demo'); await expect(page.getByText('Lan')).toBeVisible(); await expect(page.getByRole('button', { name: 'Bắt đầu in' })).toBeVisible(); await login(page); await page.goto('/?shared=https%3A%2F%2Fexample.com%2Fx'); await expect(page.getByText('Nhập link này?')).toBeVisible(); });
test('admin devices and settings', async ({ page }) => { await page.goto('/'); await page.getByLabel('Mật khẩu quản trị').fill('demo'); await page.getByRole('button', { name: 'Đăng nhập' }).click(); await page.goto('/#/devices'); await expect(page.getByText(/mực|Toner/i).first()).toBeVisible(); await page.goto('/#/settings'); await expect(page.getByText('Sao lưu và khôi phục')).toBeVisible(); await expect(page.getByText('Thông báo')).toBeVisible(); });

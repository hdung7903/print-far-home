import { test, expect } from '@playwright/test';

// Passkey round trip against the mock hub (which only round-trips the credential id) using a CDP virtual authenticator.
test('passkey: save after password login, sign out, sign in with passkey', async ({ page, context, browserName }) => {
  test.skip(browserName !== 'chromium', 'CDP virtual authenticator is Chromium only');
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true },
  });

  await page.goto('/');
  await page.getByLabel('Mật khẩu', { exact: true }).fill('share1234');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: /Thả file|Chọn file để in/ })).toBeVisible();

  await page.getByRole('region', { name: 'Lưu passkey' }).getByRole('button', { name: 'Lưu passkey' }).click();
  await expect(page.getByText(/Đã lưu passkey/)).toBeVisible();
  const { credentials } = await cdp.send('WebAuthn.getCredentials', { authenticatorId });
  expect(credentials).toHaveLength(1);

  // No presence simulation while the login page is up: otherwise the autofill (conditional) request signs in on its own
  // before the button is pressed. Turn it on again right when the button starts the modal request.
  await cdp.send('WebAuthn.setAutomaticPresenceSimulation', { authenticatorId, enabled: false });
  await page.getByRole('button', { name: 'Đăng xuất' }).click();
  const btn = page.getByRole('button', { name: /Đăng nhập bằng passkey/ });
  await expect(btn).toBeVisible();
  await btn.click();
  await cdp.send('WebAuthn.setAutomaticPresenceSimulation', { authenticatorId, enabled: true });
  await expect(page.getByRole('heading', { name: /Thả file|Chọn file để in/ })).toBeVisible();
});

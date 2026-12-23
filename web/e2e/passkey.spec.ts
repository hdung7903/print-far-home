import { test, expect } from '@playwright/test';

// Passkey round trip against a separate mock hub instance (MOCK_PASSKEYS=1). The mock does NOT verify signatures: it only
// round-trips the credential id, which is all the UI flow needs. Uses a CDP virtual authenticator.
test('passkey: save after password login, sign out, sign in with passkey', async ({ page, context, browserName }) => {
  test.skip(browserName !== 'chromium', 'CDP virtual authenticator is Chromium only');
  // Conditional mediation (autofill) would sign in on its own as soon as the login page is up, since the virtual
  // authenticator answers instantly. Report it as unavailable so only the button flow is exercised (no CDP toggling races).
  await page.addInitScript(() => { PublicKeyCredential.isConditionalMediationAvailable = async () => false; });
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

  await page.getByRole('button', { name: 'Đăng xuất' }).click();
  const btn = page.getByRole('button', { name: /Đăng nhập bằng passkey/ });
  await expect(btn).toBeVisible();
  await btn.click();
  await expect(page.getByRole('heading', { name: /Thả file|Chọn file để in/ })).toBeVisible();
});

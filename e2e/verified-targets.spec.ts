/**
 * Verified targets, browser-verified.
 *
 * Phase "add": a DNS target on a domain that has no token (the check fails
 * and says why), and a web-file target on a local file server, proved by
 * writing the token the panel shows into `/.well-known/tamtree-verify.txt`.
 * Phase "lapse": the file is removed, two checks lapse the target, the
 * intrusive flag is turned on, and both targets are removed.
 *
 * Needs a running dev stack and a static file server on port 8765 serving
 * `TARGETS_SITE_DIR` (`python3 -m http.server 8765` in that folder), reached
 * as `127-0-0-1.sslip.io`, which public DNS points at 127.0.0.1 only (a name with an IPv6 record too, such as localtest.me, is dialled at ::1). Egress to private
 * addresses must be allowed (`TAMTREE_EGRESS_BLOCK_PRIVATE=false`, the dev
 * default). `SHOT_DIR` saves screenshots.
 */

import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { expect, test, type Page } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const SITE = process.env.TARGETS_SITE_DIR ?? '';
const SHOTS = process.env.SHOT_DIR;
const DOMAIN = 'example.com';
const ADDRESS = 'http://127-0-0-1.sslip.io:8765/app';
const FILE = join(SITE, '.well-known', 'tamtree-verify.txt');

async function login(page: Page) {
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
}

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: join(SHOTS, `${name}.png`), fullPage: true });
}

async function add(page: Page, address: string, method: 'DNS record' | 'Web file') {
  await page.getByRole('button', { name: 'Add target' }).first().click();
  await page.getByLabel('Domain or address').fill(address);
  await page.getByRole('radio', { name: new RegExp(method) }).check();
  await page.locator('form').getByRole('button', { name: 'Add target' }).click();
  return page.getByRole('dialog');
}

test.describe.configure({ mode: 'serial' });

test('add: a DNS target fails with a reason, a web-file target verifies', async ({ page }) => {
  expect(SITE, 'set TARGETS_SITE_DIR').not.toBe('');
  rmSync(FILE, { force: true });
  await login(page);
  await page.goto('/targets');
  await expect(page.getByRole('heading', { level: 1, name: 'Targets' })).toBeVisible();

  const dns = await add(page, DOMAIN, 'DNS record');
  await expect(dns.getByText('Add this TXT record')).toBeVisible();
  await expect(dns.getByText(/^tamtree-verify=/)).toBeVisible();
  await dns.getByRole('button', { name: 'Verify' }).click();
  await expect(dns.getByText('The last check did not pass.')).toBeVisible();
  await expect(dns.getByText(/None of the TXT records on example\.com/)).toBeVisible();
  await shot(page, 'targets-dns-failed');
  await page.keyboard.press('Escape');

  const web = await add(page, ADDRESS, 'Web file');
  await expect(web.getByText('Serve this file')).toBeVisible();
  await expect(
    web.getByText('http://127-0-0-1.sslip.io:8765/.well-known/tamtree-verify.txt'),
  ).toBeVisible();
  const token = (await web.locator('code, [class*="font-mono"]').last().innerText()).trim();
  expect(token.length).toBeGreaterThan(20);
  mkdirSync(join(SITE, '.well-known'), { recursive: true });
  writeFileSync(FILE, `${token}\n`);
  await web.getByRole('button', { name: 'Verify' }).click();
  await expect(web.getByText('Verified', { exact: true })).toBeVisible();
  await expect(web.getByRole('button', { name: 'Check again' })).toBeVisible();
  await shot(page, 'targets-web-verified');
  await page.keyboard.press('Escape');

  const table = page.getByRole('table');
  await expect(table.getByRole('row').filter({ hasText: DOMAIN })).toContainText('Not verified');
  await expect(table.getByRole('row').filter({ hasText: ADDRESS })).toContainText('Verified');
  await shot(page, 'targets-list');
});

test('lapse: two failed checks lapse it; intrusive flag; remove', async ({ page }) => {
  rmSync(FILE, { force: true });
  await login(page);
  await page.goto('/targets');
  await page.getByRole('table').getByText(ADDRESS).click();
  const panel = page.getByRole('dialog');

  await panel.getByRole('button', { name: 'Check again' }).click();
  await expect(panel.getByText('The last check did not pass.')).toBeVisible();
  await expect(panel.getByText('Verified', { exact: true })).toBeVisible();
  await panel.getByRole('button', { name: 'Check again' }).click();
  await expect(panel.getByText('Steps refuse this target until it is verified again.')).toBeVisible();
  await expect(panel.getByText('Lapsed', { exact: true })).toBeVisible();
  await expect(panel.getByText(/answered 404/)).toBeVisible();
  await shot(page, 'targets-lapsed');

  const intrusive = panel.getByRole('switch', { name: /Allow intrusive scans/ });
  await intrusive.click();
  await expect(intrusive).toBeChecked();
  await page.reload();
  await page.getByRole('table').getByText(ADDRESS).click();
  await expect(
    page.getByRole('dialog').getByRole('switch', { name: /Allow intrusive scans/ }),
  ).toBeChecked();
  await page.keyboard.press('Escape');

  for (const value of [ADDRESS, DOMAIN]) {
    await page.getByRole('button', { name: `Remove ${value}` }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Remove target' }).click();
    await expect(page.getByRole('button', { name: `Remove ${value}` })).toHaveCount(0);
  }
  await expect(page.getByText('No targets yet.')).toBeVisible();
  await shot(page, 'targets-empty');
});

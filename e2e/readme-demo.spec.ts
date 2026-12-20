/**
 * Records the README's demo clip: a refund workflow runs from the editor,
 * stops at an approval step, a person approves it, and the run finishes.
 *
 * Not a test of behaviour (`approval-gate.spec.ts` is); it drives the same
 * shipped example so the clip cannot drift from the product. Use a clean
 * workspace so nothing personal shows in the sidebar:
 *
 *   TAMTREE_E2E_EMAIL=demo@tamtree.local TAMTREE_E2E_PASSWORD='…' \
 *     pnpm exec playwright test readme-demo --config playwright.config.ts
 *
 * The video lands in `test-results/`; `scripts/readme_gif.sh` turns it into
 * `.github/assets/readme/demo.gif`.
 */

import { readFileSync } from 'node:fs';
import { expect, type Page, test } from '@playwright/test';
import { runDraft } from './run-draft';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'demo@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree demo sandbox';
const STUDIO = { 'X-Tamtree-Client': 'studio' };
const SIZE = { width: 1280, height: 760 };

/** The shipped example, with step names that read well in a clip. */
const RENAMES: Record<string, string> = {
  start: 'new_request',
  refund: 'refund_request',
  gate: 'approve_refund',
  pay: 'issue_refund',
  decline: 'decline',
};
const DEFINITION = JSON.parse(
  readFileSync(new URL('../examples/flows/approval-gate.flow.json', import.meta.url), 'utf8'),
  (key, value) =>
    ['id', 'from_node', 'to_node'].includes(key) && typeof value === 'string' && value in RENAMES
      ? RENAMES[value]
      : value,
);
DEFINITION.nodes_in_order = DEFINITION.nodes_in_order?.map((id: string) => RENAMES[id] ?? id);

async function fit(page: Page) {
  await page.getByRole('button', { name: 'Fit' }).click();
  await page.waitForTimeout(500);
}

test.use({ viewport: SIZE, video: { mode: 'on', size: SIZE }, colorScheme: 'light' });

test('readme demo: run, park for approval, approve, finish', async ({ page }) => {
  test.setTimeout(180_000);

  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  // A re-take replaces the flow the last take left behind.
  const listed = await page.request.get('/api/flows?limit=500');
  for (const flow of (await listed.json()).items as { id: string; name: string }[]) {
    if (flow.name === 'Refund approval') {
      await page.request.delete(`/api/flows/${flow.id}`, { headers: STUDIO });
    }
  }

  const created = await page.request.post('/api/flows', {
    headers: STUDIO,
    data: { name: 'Refund approval', definition: DEFINITION },
  });
  expect(created.status(), await created.text()).toBe(201);
  const flowId = (await created.json()).id;

  await page.goto(`/flows/${flowId}/edit`);
  await page.waitForURL('**/flows/*/edit');
  // The clip has no model, so the Composer would only say "No models yet".
  await page.getByRole('button', { name: 'Hide the panel' }).click();
  await fit(page);
  await page.waitForTimeout(1_500);

  await runDraft(page);

  const banner = page.getByRole('heading', { name: /^Refund 240 to ada@example\.com\?$/ });
  await expect(banner).toBeVisible({ timeout: 60_000 });
  await fit(page);
  await page.waitForTimeout(2_000);

  await page.getByPlaceholder(/Add a note/).pressSequentially('Duplicate charge confirmed', { delay: 45 });
  await page.waitForTimeout(600);
  await page.getByRole('button', { name: 'Yes, approve', exact: true }).click();

  await expect(banner).toBeHidden({ timeout: 60_000 });
  await fit(page);
  await page.waitForTimeout(3_500);
});

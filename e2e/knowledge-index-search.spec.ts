/**
 * Knowledge indexing 4.9: indexing → search, end to end, against a real Qdrant.
 *
 * Upload a small markdown file on the Documents tab, wait for it to be Ready,
 * search for a phrase only that file contains on the Test tab, and open the
 * passage. The earlier wizard spec stops at "queued"; this one proves a
 * document actually becomes findable.
 *
 * Needs the dev stack running (`make infra`, `make dev`, `make worker`), a
 * Qdrant the API can reach at `TAMTREE_E2E_QDRANT_URL` (default
 * `http://127.0.0.1:6333` — Compose's `qdrant` profile), and an embedding
 * model in the dev workspace. The connection is made through the API until
 * Settings › Vector stores (plan task 3.4) exists to make it in the UI.
 * Unique per-run names keep it re-runnable against the persistent dev DB.
 */

import { expect, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const QDRANT = process.env.TAMTREE_E2E_QDRANT_URL ?? 'http://127.0.0.1:6333';
const SHOTS = process.env.SHOT_DIR;
const STUDIO = { 'X-Tamtree-Client': 'studio' };

test('a document indexed into Qdrant is found from the Test tab', async ({ page }) => {
  test.setTimeout(180_000);
  const stamp = Date.now();
  const phrase = `quokka lantern ${stamp}`;
  const fileName = `field-notes-${stamp}.md`;
  const shot = async (label: string) => {
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/${label}.png`, fullPage: true });
  };

  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  // -- a Qdrant connection, and proof it answers --------------------------------
  const created = await page.request.post('/api/vector-store-connections', {
    headers: STUDIO,
    data: { name: `E2E Qdrant ${stamp}`, provider: 'qdrant', params: { url: QDRANT } },
  });
  expect(created.status(), await created.text()).toBe(201);
  const connection = (await created.json()) as { id: string };
  const health = await page.request.post(
    `/api/vector-store-connections/${connection.id}/health?refresh=true`,
    { headers: STUDIO },
  );
  expect((await health.json()).ok, 'Qdrant must be reachable from the API').toBe(true);

  // -- a knowledge base on it -----------------------------------------------------
  const kbResponse = await page.request.post('/api/knowledge-bases', {
    headers: STUDIO,
    data: {
      name: `E2E search ${stamp}`,
      backing: 'vector_store',
      vector_store: 'qdrant',
      vector_store_connection_id: connection.id,
    },
  });
  expect(kbResponse.status(), await kbResponse.text()).toBe(201);
  const kb = (await kbResponse.json()) as { id: string };

  // -- upload through the Documents tab ------------------------------------------
  await page.goto(`/knowledge/${kb.id}`);
  await page.getByRole('button', { name: 'Add documents' }).first().click();
  await page.getByLabel('Choose documents').setInputFiles({
    name: fileName,
    mimeType: 'text/markdown',
    buffer: Buffer.from(
      `# Field notes\n\nThe ${phrase} hangs by the river gate.\n\nNothing else here mentions it.\n`,
    ),
  });
  await page.getByRole('button', { name: 'Add document', exact: true }).click();

  // -- wait for Ready, in the table ------------------------------------------------
  const row = page.getByRole('row', { name: new RegExp(fileName) });
  await expect(row).toBeVisible();
  await expect(row.getByText('Ready', { exact: true })).toBeVisible({ timeout: 120_000 });
  await shot('01-ready');

  // -- search on the Test tab ------------------------------------------------------
  await page.getByRole('tab', { name: 'Test' }).click();
  await expect(page).toHaveURL(/tab=test/);
  // Untouched: it searches as an agent would (4.5).
  await expect(page.getByText('Searches use this knowledge base’s own settings')).toBeVisible();
  await page.getByLabel('Question', { exact: true }).fill(phrase);
  await page.getByRole('button', { name: 'Search', exact: true }).click();

  const passage = page.getByRole('listitem').filter({ hasText: phrase }).first();
  await expect(passage).toBeVisible({ timeout: 30_000 });
  // Journey review #1: the verdict leads, not "% of top".
  await expect(page.getByTestId('match-strong').or(page.getByTestId('match-unknown'))).toBeVisible();

  // -- and open it ------------------------------------------------------------------
  await passage.getByRole('button', { name: 'Show more' }).click();
  await expect(passage.getByRole('button', { name: 'Show less' })).toBeVisible();
  await expect(passage).toContainText('river gate');
  await shot('02-found');
});

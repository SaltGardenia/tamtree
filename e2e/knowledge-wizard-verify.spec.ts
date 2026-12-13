/**
 * knowledge-plugins Batch H, end to end against the running dev stack: the
 * numbered create wizard (draft from the name, locked steps, uploads to
 * Assets › knowledge, resume, Finish), the Draft badge on /knowledge, drafts
 * refused by agents, and the Assets folder + "Deletes in" labels.
 *
 * Needs a vector-store connection in the dev workspace (any provider — the
 * wizard only binds to it; indexing is not awaited). Unique per-run names keep
 * it re-runnable against the persistent dev DB.
 */

import { expect, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const SHOTS = process.env.SHOT_DIR;
const STUDIO = { 'X-Tamtree-Client': 'studio' };

test('create a knowledge base through the wizard, as a draft first', async ({ page }) => {
  const stamp = Date.now();
  const name = `Batch H verify ${stamp}`;
  const fileName = `handbook-${stamp}.md`;
  const shot = async (label: string) => {
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/${label}.png`, fullPage: true });
  };

  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  // -- 1: the name is a plain field; every later step is visible and locked ----
  await page.goto('/knowledge/new');
  const nameField = page.getByLabel('Name', { exact: true });
  await expect(nameField).toHaveValue('');
  for (const n of [2, 3, 4, 5]) await expect(page.getByTestId(`step-${n}`)).toBeDisabled();
  await expect(page.getByText('Finish step 1 to continue here.').first()).toBeVisible();
  await shot('01-locked-steps');

  await nameField.fill(name);
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await expect(page.getByText('Draft', { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/knowledge\/new\?draft=/);
  const draftId = new URL(page.url()).searchParams.get('draft')!;
  await expect(page.getByTestId('step-2')).toBeEnabled();
  await expect(page.getByTestId('step-3')).toBeDisabled();

  // -- 2, 3 -------------------------------------------------------------------
  await page.getByRole('button', { name: /Start from the defaults/ }).click();
  await expect(page.getByTestId('step-3')).toBeEnabled();
  const connections = await page.request.get('/api/vector-store-connections');
  const [connection] = (await connections.json()).items as { name: string }[];
  await page.getByRole('button', { name: connection.name }).first().click();
  await expect(page.getByTestId('step-4')).toBeEnabled();

  // -- 4: uploads go to Assets › knowledge before the step counts --------------
  await page.getByText('Upload files', { exact: true }).click();
  await expect(page.getByText('Uploads are kept for 24 hours')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Finish' }).first()).toBeDisabled();
  await page.getByLabel('Choose documents').setInputFiles({
    name: fileName,
    mimeType: 'text/markdown',
    buffer: Buffer.from('# Leave\n\nStaff get twenty days of annual leave.\n'),
  });
  await expect(page.getByText('In Assets')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Finish' }).first()).toBeEnabled();
  await expect(page.getByText('Draft saved')).toBeVisible();
  await shot('02-uploaded-to-assets');

  // Nothing may use a draft: attaching it to an agent is refused.
  const attach = await page.request.post('/api/agents', {
    headers: STUDIO,
    data: { name: `draft attach ${stamp}`, knowledge_base_ids: [draftId] },
  });
  expect(attach.status()).toBe(409);
  expect(await attach.text()).toContain('draft');

  // -- the listing flags it and opens it back in the wizard --------------------
  await page.goto('/knowledge');
  const card = page.getByRole('link', { name: new RegExp(name) }).first();
  await expect(card).toBeVisible();
  await expect(card).toHaveAttribute('href', `/knowledge/new?draft=${draftId}`);
  await expect(page.getByText(/Setup \d of 5 steps done/).first()).toBeVisible();
  await shot('03-listing-draft-badge');
  await card.click();
  await expect(page.getByLabel('Name', { exact: true })).toHaveValue(name);
  await expect(page.getByText(fileName)).toBeVisible();
  for (const n of [1, 2, 3, 4]) {
    await expect(page.getByTestId(`step-${n}-marker`)).toHaveAttribute('data-state', 'done');
  }

  // -- Assets: the knowledge folder and its clock ------------------------------
  await page.goto('/assets');
  const tile = page.getByRole('button', { name: /^knowledge/ });
  await expect(tile).toBeVisible();
  await expect(tile).toContainText('Deleted 24 hours after upload');
  await shot('04-assets-folders');
  await page.goto('/assets?folder=knowledge');
  await expect(page.getByText('Files here are deleted 24 hours after upload')).toBeVisible();
  await expect(page.getByText(fileName).first()).toBeVisible();
  await expect(page.getByText(/Deletes in 2[34] hours/)).not.toHaveCount(0);
  await shot('05-assets-knowledge-folder');

  // -- Finish: published, then the document is queued --------------------------
  await page.goto(`/knowledge/new?draft=${draftId}`);
  await expect(page.getByText(fileName)).toBeVisible();
  await page.getByRole('button', { name: 'Finish' }).first().click();
  await page.waitForURL(`**/knowledge/${draftId}`);
  const kb = await (await page.request.get(`/api/knowledge-bases/${draftId}`)).json();
  expect(kb.status).toBe('active');
  expect(kb.draft).toEqual({});
  const docs = await (await page.request.get(`/api/knowledge-bases/${draftId}/documents`)).json();
  expect(docs.items.map((d: { uri: string }) => d.uri)).toContain(fileName);
  await shot('06-finished');

  // Clean up: the base (its documents go with it). The asset expires on its own.
  await page.request.delete(`/api/knowledge-bases/${draftId}`, { headers: STUDIO });
});

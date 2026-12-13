/**
 * Knowledge journey review, part 2 (2026-12-13): the edit-and-retest loop on an
 * existing knowledge base (KB_URL), at a normal viewport so what a person sees
 * above the fold is what gets captured. Checks the journey-review fixes: Save
 * says why it is refused, a saved split change offers to reach the documents
 * already here, highlights mark whole words, answers render their markdown, and
 * pasted markdown keeps its heading as its title. Writes to SHOT_DIR.
 */

import { expect, type Page, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const SHOTS = process.env.SHOT_DIR ?? '/tmp/kb-journey';
const KB_URL = process.env.KB_URL ?? '';

test.use({ actionTimeout: 10_000, viewport: { width: 1440, height: 900 } });

async function shot(page: Page, label: string) {
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${SHOTS}/F-${label}.png` });
}

test('knowledge journey: edit and retest', async ({ page }) => {
  test.skip(!KB_URL, 'KB_URL names an existing knowledge base with documents');
  test.setTimeout(300_000);
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
  const main = page.locator('main');

  // -- Save says why it is refused, and takes you to the field ------------------
  await page.goto(`${KB_URL}?tab=settings`);
  // Preparation is folded (journey review #4): open it as a person would.
  await main.getByText('Preparation', { exact: true }).click();
  const size = main.getByLabel('Piece size (tokens)');
  await size.scrollIntoViewIfNeeded();
  const original = await size.inputValue();
  await size.fill('40');
  await expect(main.getByText('Between 64 and 4,000 tokens.').first()).toBeVisible();
  const blocked = page.getByTestId('save-blocked');
  await expect(blocked).toContainText('Piece size: Between 64 and 4,000 tokens.');
  await shot(page, '01-save-blocked');
  await main.getByRole('tab', { name: 'Test' }).click();
  await blocked.getByRole('button', { name: 'Fix it' }).click();
  await expect(main.getByLabel('Piece size (tokens)')).toBeFocused();
  await shot(page, '02-fix-it-took-me-there');

  // -- a saved split change offers to reach what is already indexed --------------
  const next = original === '400' ? '350' : '400';
  await main.getByLabel('Piece size (tokens)').fill(next);
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  const prompt = page.getByTestId('apply-prompt');
  await expect(prompt).toContainText('were prepared with the old splitting');
  await shot(page, '03-apply-prompt');
  await page.getByRole('button', { name: /^Apply to/ }).click();
  await expect(page.getByRole('dialog')).toContainText('Rebuild the index');
  await shot(page, '04-apply-opens-rebuild');
  await page.getByRole('dialog').getByRole('button', { name: 'Rebuild' }).click();
  await expect(prompt).toHaveCount(0);

  // -- highlights mark whole words; the answer reads as prose -------------------
  await page.goto(`${KB_URL}?tab=test`);
  await main.getByRole('textbox', { name: /search|question/i }).first().fill('how many holiday days do I get?');
  await main.getByRole('button', { name: /^Search$/ }).click();
  const marks = main.locator('mark');
  await expect(marks.first()).toBeVisible();
  const marked = (await marks.allInnerTexts()).map((t) => t.toLowerCase());
  expect(marked).not.toContain('do');
  expect(marked).not.toContain('get');
  await shot(page, '05-highlights');
  await main.getByRole('button', { name: 'Answer', exact: true }).click();
  const answer = page.getByTestId('answer');
  await expect(answer).toBeVisible({ timeout: 60_000 });
  await expect(answer).not.toContainText('**');
  await expect(answer).not.toContainText('## ');
  await answer.scrollIntoViewIfNeeded();
  await shot(page, '06-answer');

  // -- pasted markdown keeps its heading as its title ---------------------------
  await page.goto(KB_URL);
  await page.getByRole('button', { name: /^Add documents/ }).first().click();
  await main.getByRole('tab', { name: 'Paste' }).click();
  const stamp = Date.now();
  await main.getByLabel(/Text to index/i).fill(`# Bike scheme ${stamp}\n\nStaff can lease a bike through payroll.`);
  await expect(main.getByPlaceholder('pasted.md')).toBeVisible();
  await main.getByRole('button', { name: /^Add \d* ?documents?$/ }).last().click();
  await expect(main.getByRole('button', { name: `Bike scheme ${stamp}`, exact: true })).toBeVisible({ timeout: 30_000 });
  await shot(page, '07-pasted-title');

  // -- the filename under a title opens the document too ------------------------
  await main.getByRole('button', { name: `Bike scheme ${stamp}`, exact: true }).locator('xpath=../..').getByText('pasted.md')
    // The name's click area is stretched over the cell, so the filename sits
    // under it: force sends the click to the point a person would press.
    .click({ force: true });
  await expect(page.getByRole('dialog')).toBeVisible();
  await shot(page, '08-filename-opens-drawer');
});

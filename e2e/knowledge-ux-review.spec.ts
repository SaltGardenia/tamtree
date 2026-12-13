/**
 * Knowledge UI/UX review crawl (fix/kb-indexing). Screenshot-first: each step
 * is soft, so one broken control does not hide the rest of the surface. Writes
 * to SHOT_DIR and prints console errors and failed steps at the end.
 */

import { expect, type Page, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const QDRANT = process.env.TAMTREE_E2E_QDRANT_URL ?? 'http://127.0.0.1:6333';
const SHOTS = process.env.SHOT_DIR ?? '/tmp/kb-ux';
const STUDIO = { 'X-Tamtree-Client': 'studio' };

const problems: string[] = [];

test.use({ actionTimeout: 15_000, viewport: { width: 1440, height: 1700 } });

async function login(page: Page) {
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
}

function harness(page: Page, prefix: string) {
  page.on('response', (r) => {
    if (r.status() === 404) problems.push(`[${prefix}] 404 ${r.request().method()} ${r.url()}`);
  });
  page.on('console', (m) => {
    if (m.type() === 'error') problems.push(`[${prefix}] console: ${m.text().slice(0, 300)}`);
  });
  page.on('pageerror', (e) => problems.push(`[${prefix}] pageerror: ${e.message.slice(0, 300)}`));
  const shot = async (label: string, full = true) => {
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${SHOTS}/${prefix}-${label}.png`, fullPage: full });
  };
  const step = async (label: string, fn: () => Promise<void>) => {
    try {
      await fn();
    } catch (error) {
      problems.push(`[${prefix}] step "${label}" failed: ${String(error).split('\n')[0].slice(0, 300)}`);
      await page.screenshot({ path: `${SHOTS}/${prefix}-FAIL-${label}.png`, fullPage: true }).catch(() => {});
    }
  };
  return { shot, step };
}

test.afterAll(() => {
  console.log(`\n==== ${problems.length} problems ====\n${problems.join('\n')}`);
});

test('desktop crawl', async ({ page }) => {
  test.setTimeout(420_000);
  const { shot, step } = harness(page, 'd');
  const stamp = Date.now();
  await login(page);

  // -- listing -------------------------------------------------------------------
  await step('listing', async () => {
    await page.goto('/knowledge');
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await shot('01-listing');
    const cards = page.getByRole('radio', { name: /Cards/ }).or(page.getByRole('button', { name: /Cards/ }));
    if (await cards.count()) {
      await cards.first().click();
      await shot('02-listing-cards');
      await page.getByRole('radio', { name: /Table/ }).or(page.getByRole('button', { name: /Table/ })).first().click();
    }
    await page.getByRole('textbox', { name: /Search/ }).first().fill('zzzz-no-match');
    await shot('03-listing-no-match', false);
    await page.getByRole('textbox', { name: /Search/ }).first().fill('');
  });

  // -- a fresh, small KB with a document we can find -----------------------------
  const phrase = `heron lantern ${stamp}`;
  let kbId = '';
  let connectionId = '';
  await step('seed kb', async () => {
    const created = await page.request.post('/api/vector-store-connections', {
      headers: STUDIO,
      data: { name: `UX review Qdrant ${stamp}`, provider: 'qdrant', params: { url: QDRANT } },
    });
    expect(created.status(), await created.text()).toBe(201);
    connectionId = ((await created.json()) as { id: string }).id;
    const kb = await page.request.post('/api/knowledge-bases', {
      headers: STUDIO,
      data: {
        name: `UX review ${stamp}`,
        description: 'Handbook passages used to review the knowledge screens.',
        backing: 'vector_store',
        vector_store: 'qdrant',
        vector_store_connection_id: connectionId,
      },
    });
    expect(kb.status(), await kb.text()).toBe(201);
    kbId = ((await kb.json()) as { id: string }).id;
  });

  await step('detail empty', async () => {
    await page.goto(`/knowledge/${kbId}`);
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await shot('10-detail-empty');
  });

  await step('add documents form', async () => {
    await page.getByRole('button', { name: 'Add documents' }).first().click();
    await shot('11-add-docs-upload');
    for (const tab of ['Link', 'Paste', 'Folder', 'Service']) {
      const t = page.getByRole('tab', { name: new RegExp(`^${tab}`) });
      if (await t.count()) {
        await t.first().click();
        await shot(`12-add-docs-${tab.toLowerCase()}`, false);
      }
    }
    const upload = page.getByRole('tab', { name: /^Upload/ });
    if (await upload.count()) await upload.first().click();
    await page.getByLabel('Choose documents').setInputFiles([
      {
        name: `leave-policy-${stamp}.md`,
        mimeType: 'text/markdown',
        buffer: Buffer.from(
          `# Leave policy\n\nStaff get twenty days of annual leave. The ${phrase} marks the HR office.\n\n## Carry-over\n\nUp to five unused days carry into the next year, and must be used by March.\n\n## Sick leave\n\nSick leave is separate and needs a note after three days.\n`,
        ),
      },
      {
        name: `expenses-${stamp}.md`,
        mimeType: 'text/markdown',
        buffer: Buffer.from(
          `# Expenses\n\nClaim travel within thirty days. Meals are capped at forty dollars a day.\n\nReceipts are required above ten dollars.\n`,
        ),
      },
    ]);
    await shot('13-add-docs-chosen', false);
    await page.getByRole('button', { name: /^Add (document|\d+ documents)$/ }).click();
    await shot('14-after-add', false);
    const row = page.getByRole('row', { name: new RegExp(`leave-policy-${stamp}`) });
    await expect(row.getByText('Ready', { exact: true })).toBeVisible({ timeout: 120_000 });
    await page.waitForTimeout(3000);
    await shot('15-documents-ready');
  });

  await step('test tab search', async () => {
    await page.getByRole('tab', { name: 'Test' }).click();
    await shot('20-test-tab-initial');
    await page.getByLabel('Question', { exact: true }).fill('How many leave days carry over?');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(page.getByRole('listitem').filter({ hasText: /carry/i }).first()).toBeVisible({ timeout: 30_000 });
    await shot('21-test-results');
  });

  await step('test tab compare', async () => {
    await page.getByRole('combobox', { name: 'Compare with' }).click();
    await shot('22-compare-menu', false);
    const opts = page.getByRole('option');
    const n = await opts.count();
    // pick the first option that is not "off"
    for (let i = 0; i < n; i += 1) {
      const text = (await opts.nth(i).innerText()).trim();
      if (!/^(off|no|none|don)/i.test(text)) {
        await opts.nth(i).click();
        break;
      }
    }
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await page.waitForTimeout(4000);
    await shot('23-compare-results');
  });

  await step('test tab tuning', async () => {
    const tuning = page.getByRole('button', { name: /Tuning|Tune|Search settings/ });
    if (await tuning.count()) await tuning.first().click();
    await shot('24-tuning');
  });

  await step('answer preview', async () => {
    const answer = page.getByRole('combobox', { name: 'Answer as' });
    if (await answer.count()) await answer.scrollIntoViewIfNeeded();
    else problems.push('[d] no "Answer as" control on the Test tab');
    await shot('25-answer-preview', false);
  });

  await step('settings tab', async () => {
    await page.getByRole('tab', { name: 'Settings' }).click();
    await shot('30-settings');
  });

  await step('documents row menu', async () => {
    await page.getByRole('tab', { name: 'Documents' }).click();
    const more = page.getByRole('button', { name: /More actions|Actions for/ });
    if (await more.count()) {
      await more.nth(1).click().catch(async () => more.first().click());
      await shot('16-doc-row-menu', false);
      await page.keyboard.press('Escape');
    }
    const docLink = page.getByRole('row', { name: new RegExp(`leave-policy-${stamp}`) }).getByRole('button').first();
    await docLink.click().catch(() => {});
    await shot('17-doc-open', false);
    await page.keyboard.press('Escape');
  });

  // -- big existing KB ------------------------------------------------------------
  await step('existing large kb', async () => {
    const list = await page.request.get('/api/knowledge-bases');
    const items = ((await list.json()) as { items: { id: string; name: string; chunk_count: number }[] }).items;
    const big = [...items].sort((a, b) => b.chunk_count - a.chunk_count)[0];
    await page.goto(`/knowledge/${big.id}`);
    await shot('40-large-kb');
    await page.getByRole('tab', { name: 'Test' }).click();
    await page.getByLabel('Question', { exact: true }).fill('What is retrieval augmented generation?');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await page.waitForTimeout(6000);
    await shot('41-large-kb-results');
  });

  // -- wizard -----------------------------------------------------------------------
  await step('wizard', async () => {
    await page.goto('/knowledge/new');
    await shot('50-wizard-start');
    await page.getByLabel('Name', { exact: true }).fill(`UX wizard ${stamp}`);
    await page.getByRole('button', { name: 'Save and continue' }).click();
    await expect(page.getByTestId('step-2')).toBeEnabled();
    await shot('51-wizard-step2');
    await page.getByRole('button', { name: /Start from the defaults/ }).click();
    await shot('52-wizard-step3');
    await page.getByRole('button', { name: `UX review Qdrant ${stamp}` }).first().click();
    await shot('53-wizard-step4');
  });

  // -- attach ---------------------------------------------------------------------
  // A collection Tamtree did not make, with a nested metadata payload, so the
  // attach picker has something to offer and the chips get an object.
  const foreign = `ux-foreign-${stamp}`;
  await step('foreign collection', async () => {
    const made = await page.request.put(`${QDRANT}/collections/${foreign}`, {
      data: { vectors: { size: 768, distance: 'Cosine' } },
    });
    expect(made.ok(), await made.text()).toBe(true);
    const vector = Array.from({ length: 768 }, (_, i) => Math.sin(i + 1));
    const put = await page.request.put(`${QDRANT}/collections/${foreign}/points?wait=true`, {
      data: {
        points: [
          {
            id: 1,
            vector,
            payload: {
              text: 'Annual leave carries over up to five days.',
              title: 'Leave handbook',
              doc_id: 'handbook',
              metadata: { source: 'wiki', team: 'people' },
            },
          },
        ],
      },
    });
    expect(put.ok(), await put.text()).toBe(true);
  });

  await step('attach', async () => {
    await page.goto('/knowledge/attach');
    await shot('60-attach-start');
    await page.locator('#attach-name').fill(`UX attached ${stamp}`);
    await page.locator('#attach-connection').click();
    await page.getByRole('option', { name: `UX review Qdrant ${stamp}` }).click();
    await page.locator('#attach-collection').waitFor({ timeout: 15_000 });
    await shot('61-attach-collections', false);
    await page.locator('#attach-collection').click();
    await shot('62-attach-collection-menu', false);
    const listed = await page.getByRole('option').allInnerTexts();
    if (listed.some((name) => name.startsWith('tt-')))
      problems.push(`[d] attach lists Tamtree collections: ${listed.join(', ')}`);
    await page.getByRole('option', { name: foreign }).click();
    await page.waitForTimeout(2500);
    await shot('63-attach-mapping');
    const create = page.getByRole('button', { name: /^(Attach|Create|Attach collection)/ }).first();
    if (await create.isEnabled()) {
      await create.click();
      await page.waitForURL(/\/knowledge\/[0-9a-f-]{36}/, { timeout: 15_000 });
      await page.waitForTimeout(1500);
      await shot('64-attached-detail');
      const passages = page.getByRole('tab', { name: /Passages|Points|Browse/ });
      if (await passages.count()) {
        await passages.first().click();
        await shot('65-attached-passages');
      }
      await page.getByRole('tab', { name: 'Test' }).click().catch(() => {});
      await page.getByLabel('Question', { exact: true }).fill('leave carry over').catch(() => {});
      await page.getByRole('button', { name: 'Search', exact: true }).click().catch(() => {});
      await page.waitForTimeout(4000);
      await shot('66-attached-search');
      await page.getByRole('tab', { name: 'Settings' }).click().catch(() => {});
      await shot('67-attached-settings');
    } else {
      problems.push('[d] attach button disabled after choosing a collection');
    }
  });

  // -- vector stores ---------------------------------------------------------------
  await step('vector stores', async () => {
    await page.goto('/settings/vector-stores');
    await shot('70-vector-stores');
    const add = page.getByRole('button', { name: /Add|New|Connect/ }).first();
    await add.click();
    await shot('71-vector-store-new');
  });

  // -- template ---------------------------------------------------------------------
  await step('template', async () => {
    await page.goto('/templates');
    const search = page.getByRole('textbox', { name: /Search/ }).first();
    await search.fill('Answer questions');
    await shot('80-templates-knowledge');
    await page.getByText('Answer questions from your documents').first().click();
    await page.waitForTimeout(1500);
    await shot('81-template-knowledge-chat');
  });
});

test('mobile + dark', async ({ browser }) => {
  test.setTimeout(180_000);
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, colorScheme: 'dark' });
  const page = await ctx.newPage();
  const { shot, step } = harness(page, 'm');
  await login(page);
  await step('mobile listing', async () => {
    await page.goto('/knowledge');
    await shot('01-listing');
  });
  await step('mobile detail', async () => {
    const list = await page.request.get('/api/knowledge-bases');
    const items = ((await list.json()) as { items: { id: string; chunk_count: number }[] }).items;
    const big = [...items].sort((a, b) => b.chunk_count - a.chunk_count)[0];
    await page.goto(`/knowledge/${big.id}`);
    await shot('02-detail');
    await page.getByRole('tab', { name: 'Test' }).click();
    await page.getByLabel('Question', { exact: true }).fill('prompt engineering');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await page.waitForTimeout(6000);
    await shot('03-test');
    await page.getByRole('tab', { name: 'Settings' }).click();
    await shot('04-settings');
  });
  await step('mobile wizard', async () => {
    await page.goto('/knowledge/new');
    await shot('05-wizard');
  });
  await step('mobile attach', async () => {
    await page.goto('/knowledge/attach');
    await shot('06-attach');
  });
  await ctx.close();
});

/**
 * Knowledge user-journey review (fix/kb-indexing, 2026-12-13). Walks create →
 * wait → test → edit → re-test the way a person would — through the UI only, no
 * API seeding — and at every stage writes a screenshot, the page's text and an
 * inventory of its controls to SHOT_DIR, so the journey can be read afterwards.
 * Every step is soft: a step that fails is recorded and the walk goes on.
 */

import { writeFileSync } from 'node:fs';

import { expect, type Page, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const SHOTS = process.env.SHOT_DIR ?? '/tmp/kb-journey';
const CONNECTION = process.env.KB_CONNECTION ?? 'Local Qdrant';

const log: string[] = [];
const note = (line: string) => {
  log.push(line);
  console.log(line);
};

test.use({ actionTimeout: 10_000, viewport: { width: 1440, height: 2600 } });

const DOCS = [
  {
    name: 'leave-policy.md',
    body: `# Leave policy

## Annual leave
Full-time staff get 25 days of annual leave a year, plus public holidays. Part-time staff get the same, pro rata.
Up to 5 unused days carry over into the next year; anything above that is lost on 31 March.

## Sick leave
Tell your manager before 10am on the first day. From the fourth day in a row you need a doctor's note.

## Parental leave
Primary carers get 26 weeks at full pay. Secondary carers get 6 weeks at full pay.
`,
  },
  {
    name: 'expenses.md',
    body: `# Expenses

## What you can claim
Travel for client work, meals when travelling overnight (up to 45 EUR a day), and one taxi home when you work past 10pm.

## How to claim
Submit the receipt in the finance portal within 30 days. Claims over 500 EUR need your manager's approval first.

## What you cannot claim
Alcohol, fines, and first-class travel.
`,
  },
  {
    name: 'onboarding.md',
    body: `# Onboarding checklist

## Week one
Collect your laptop from IT on day one. Set up two-factor authentication before you get access to email.
Your buddy will book a coffee with you in the first three days.

## Month one
Finish the security training within 30 days. Book a 1:1 with your manager every week.
`,
  },
];

async function inventory(page: Page, label: string) {
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${SHOTS}/${label}.png`, fullPage: true });
  const text = await page.locator('main').first().innerText().catch(() => page.locator('body').innerText());
  const controls = await page.evaluate(() => {
    const out: string[] = [];
    const nameOf = (el: Element) =>
      (el.getAttribute('aria-label') || (el as HTMLElement).innerText || el.getAttribute('placeholder') || '')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 80);
    for (const el of Array.from(
      document.querySelectorAll('main button, main a[href], main input, main textarea, main [role=tab], main [role=radio], main select'),
    )) {
      const rect = (el as HTMLElement).getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) continue;
      const tag = el.tagName.toLowerCase();
      const type = el.getAttribute('type') ?? el.getAttribute('role') ?? '';
      const dis = (el as HTMLButtonElement).disabled || el.getAttribute('aria-disabled') === 'true' ? ' [disabled]' : '';
      out.push(`${tag}${type ? `:${type}` : ''} "${nameOf(el)}"${dis}`);
    }
    return out;
  });
  writeFileSync(`${SHOTS}/${label}.txt`, `${text}\n\n==== CONTROLS ====\n${controls.join('\n')}\n`);
}

function harness(page: Page) {
  page.on('response', (r) => {
    if (r.status() >= 400 && r.url().includes('/api/'))
      note(`  http ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
  });
  page.on('console', (m) => {
    if (m.type() === 'error') note(`  console: ${m.text().slice(0, 200)}`);
  });
  page.on('pageerror', (e) => note(`  pageerror: ${e.message.slice(0, 200)}`));
  return async (label: string, fn: () => Promise<void>) => {
    const started = Date.now();
    try {
      await fn();
      note(`ok   ${label} (${((Date.now() - started) / 1000).toFixed(1)}s)`);
    } catch (error) {
      note(`FAIL ${label}: ${String(error).split('\n')[0].slice(0, 240)}`);
      await page.screenshot({ path: `${SHOTS}/FAIL-${label.replace(/\W+/g, '-')}.png`, fullPage: true }).catch(() => {});
    }
  };
}

test.afterAll(() => {
  writeFileSync(`${SHOTS}/journey-log.txt`, log.join('\n'));
});

test('knowledge journey: create, wait, test, edit, re-test', async ({ page }) => {
  test.setTimeout(600_000);
  const step = harness(page);
  const stamp = Date.now();
  const name = `Staff handbook ${stamp}`;

  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  // ---- A. find where knowledge lives, and start one ------------------------------
  await step('A1 sidebar to knowledge', async () => {
    // Knowledge sits in the folded "Library" group: unfold it the way a person would.
    const link = page.getByRole('link', { name: /^Knowledge/ }).first();
    if (!(await link.isVisible())) await page.getByRole('button', { name: /^Library/ }).click();
    await link.click();
    await page.waitForURL('**/knowledge');
    await inventory(page, 'A1-listing');
  });
  await step('A2 new knowledge base', async () => {
    await page.getByRole('button', { name: /New knowledge/ }).or(page.getByRole('link', { name: /New knowledge/ })).first().click();
    await page.waitForURL('**/knowledge/new**');
    await inventory(page, 'A2-wizard-empty');
  });
  await step('A3 step 1 name', async () => {
    await page.getByLabel('Name', { exact: true }).fill(name);
    await page.getByLabel(/Description/).fill('What staff can and cannot do: leave, expenses, onboarding.');
    await page.getByRole('button', { name: 'Save and continue' }).click();
    await expect(page).toHaveURL(/draft=/, { timeout: 15_000 });
    await inventory(page, 'A3-step2-use-case');
  });
  await step('A4 step 2 use case', async () => {
    const cards = page.getByTestId('use-cases').getByRole('button');
    note(`  use-case cards: ${(await cards.allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').slice(0, 70)).join(' | ')}`);
    const enabled = cards.and(page.locator(':not([disabled])'));
    await (await enabled.count() ? enabled.first() : page.getByRole('button', { name: /Start from the defaults/ })).click();
    await inventory(page, 'A4-step3-storage');
  });
  await step('A5 step 3 storage', async () => {
    const pick = page.getByRole('button', { name: new RegExp(CONNECTION) }).first();
    if (await pick.count()) await pick.click();
    else await page.getByRole('radio').first().click();
    await inventory(page, 'A5-step4-documents');
  });
  await step('A6 step 4 upload', async () => {
    await page.getByText('Upload files', { exact: true }).click();
    await page.getByLabel('Choose documents').setInputFiles(
      DOCS.map((d) => ({ name: d.name, mimeType: 'text/markdown', buffer: Buffer.from(d.body) })),
    );
    await expect(page.getByText('In Assets').first()).toBeVisible({ timeout: 20_000 });
    await inventory(page, 'A6-step4-uploaded');
  });
  await step('A7 step 5 prepare', async () => {
    const step5 = page.getByTestId('step-5');
    if (await step5.isEnabled()) await step5.click();
    await inventory(page, 'A7-step5-prepare');
  });
  let kbUrl = '';
  await step('A8 finish', async () => {
    await page.getByRole('button', { name: 'Finish' }).first().click();
    await page.waitForURL(/\/knowledge\/[0-9a-f-]{36}$/);
    kbUrl = page.url();
    await inventory(page, 'A8-detail-just-created');
  });

  // ---- B. waiting for it to be ready ----------------------------------------------
  await step('B1 wait until searchable', async () => {
    const started = Date.now();
    let shots = 0;
    for (;;) {
      const text = await page.locator('main').innerText();
      if (/3 documents?|3 of 3/.test(text) && !/Indexing|Queued|Processing|Pending/i.test(text)) break;
      if (Date.now() - started > 120_000) throw new Error('not ready after 120s');
      if (shots < 3 && Date.now() - started > shots * 6000) {
        await inventory(page, `B1-waiting-${shots}`);
        shots += 1;
      }
      await page.waitForTimeout(2000);
    }
    note(`  ready after ${((Date.now() - started) / 1000).toFixed(0)}s without reload`);
    await inventory(page, 'B1-ready');
  });

  // ---- C. testing it --------------------------------------------------------------
  const ask = async (label: string, question: string) => {
    const main = page.locator('main');
    const box = main.getByRole('textbox', { name: /search|question|query|ask/i }).first();
    await box.scrollIntoViewIfNeeded();
    await box.fill(question);
    await main.getByRole('button', { name: /^Search$/ }).first().click();
    await page.waitForTimeout(3000);
    await inventory(page, label);
  };
  await step('C1 find the test area', async () => {
    const tabs = await page.getByRole('tab').allInnerTexts();
    note(`  tabs on detail: ${tabs.join(' | ')}`);
    const testTab = page.getByRole('tab', { name: /Test|Search|Try/ });
    if (await testTab.count()) await testTab.first().click();
    await inventory(page, 'C1-test-area');
  });
  await step('C2 ask a plain question', () => ask('C2-q-leave', 'how many holiday days do I get?'));
  await step('C3 ask a paraphrase', () => ask('C3-q-taxi', 'can I get a cab home if I stay late?'));
  await step('C4 ask what it does not know', () => ask('C4-q-parking', 'where can I park my car?'));
  await step('C5 compare', async () => {
    await page.locator('main').getByRole('button', { name: /Compare with/ }).or(page.locator('main').getByRole('combobox', { name: /Compare/ })).first().click();
    await inventory(page, 'C5-compare-menu');
    await page.getByRole('option').or(page.getByRole('menuitem')).first().click();
    await ask('C5-compare-result', 'how many holiday days do I get?');
  });
  await step('C6 test questions', async () => {
    const draft = page.locator('main').getByRole('button', { name: /Draft questions/ });
    await draft.scrollIntoViewIfNeeded();
    await draft.click();
    await page.waitForTimeout(10000);
    await inventory(page, 'C6-drafted-questions');
  });
  await step('C7 answer preview', async () => {
    const answer = page.locator('main').getByRole('button', { name: /answer|generate/i }).first();
    if (!(await answer.count())) throw new Error('no answer-preview control');
    await answer.click();
    await page.waitForTimeout(8000);
    await inventory(page, 'C5-answer');
  });

  // ---- D. editing it --------------------------------------------------------------
  await step('D1 open a document', async () => {
    await page.goto(kbUrl);
    const doc = page.locator('main').getByRole('button', { name: 'Leave policy', exact: true });
    await doc.scrollIntoViewIfNeeded();
    await doc.click();
    await inventory(page, 'D1-document-drawer');
    await page.keyboard.press('Escape');
  });
  await step('D2 add a document by pasting', async () => {
    await page.getByRole('button', { name: /^Add documents/ }).first().click();
    await inventory(page, 'D2-add-form');
    const paste = page.getByRole('tab', { name: /Paste|Text|Write/ });
    if (await paste.count()) await paste.first().click();
    const content = page.getByLabel(/Content|Text/).first();
    await content.fill('# Remote work\n\nStaff may work from home up to three days a week, agreed with their manager.');
    const title = page.getByLabel(/Title|Name/).first();
    if (await title.count()) await title.fill('remote-work');
    await inventory(page, 'D2-add-form-filled');
    await page.getByRole('button', { name: /^Add \d? ?documents?/ }).last().click();
    await page.waitForTimeout(6000);
    await inventory(page, 'D2-after-add');
  });
  await step('D3 settings surface', async () => {
    for (const label of ['Settings', 'Pipeline', 'Retrieval', 'Advanced']) {
      const t = page.getByRole('tab', { name: new RegExp(label) }).or(page.getByRole('button', { name: new RegExp(`^${label}`) }));
      if (await t.count()) {
        await t.first().click();
        await inventory(page, `D3-${label.toLowerCase()}`);
      }
    }
  });
  await step('D4 change chunk size', async () => {
    const fold = page.locator('main').getByText('Preparation', { exact: true });
    if (await fold.count()) await fold.click();
    const size = page.getByLabel(/Piece size/i).first();
    await size.scrollIntoViewIfNeeded();
    await size.fill('300');
    await inventory(page, 'D4-chunk-changed');
    const save = page.locator('main').getByRole('button', { name: /^Save/ }).first();
    note(`  save control: ${await save.innerText()}`);
    await save.click();
    await page.waitForTimeout(1500);
    await inventory(page, 'D4-after-save');
    // Does the split change reach the documents already there? Look for the way to apply it.
    await page.getByRole('button', { name: /More actions/ }).first().click();
    await inventory(page, 'D4-more-menu');
    await page.keyboard.press('Escape');
  });
  await step('D5 rename', async () => {
    await page.goto(kbUrl);
    const heading = page.getByRole('heading', { level: 1 });
    await heading.click();
    await inventory(page, 'D5-rename-click');
  });

  // ---- E. re-test after editing ---------------------------------------------------
  await step('E1 retest new doc', async () => {
    await page.goto(`${kbUrl}?tab=test`);
    await page.waitForTimeout(8000);
    await ask('E1-q-remote', 'can I work from home?');
  });

  // ---- F. using it ---------------------------------------------------------------
  await step('F1 where is it used / next step', async () => {
    await page.goto(kbUrl);
    const text = await page.locator('main').innerText();
    note(`  mentions agents: ${/agent/i.test(text)}; mentions workflow: ${/workflow/i.test(text)}`);
  });
  note(`kb: ${kbUrl}`);
});

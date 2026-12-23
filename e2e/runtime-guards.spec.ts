/**
 * Runtime guards, browser-verified (PR #126).
 *
 * - Loop guard: the seeded "Status Checker (crew, loop guard demo)" runs on a
 *   scripted `fake` profile that keeps calling `dev.fail`, a status check that
 *   always fails the same way. The guard refuses the third call and the fourth
 *   ends the turn with `workflow.tool_loop`, naming the tool.
 * - Stopped by: a HiL demo run parked on its approval gate is stopped from the
 *   run page, and the header says who stopped it.
 *
 * Drives a running dev stack (API + Vite + `tamtree worker`). `SHOT_DIR` saves
 * screenshots.
 */

import { expect, test, type Page } from '@playwright/test';
import { openFlowByName } from './open-flow';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const LOOP_CREW = 'Status Checker (crew, loop guard demo)';
const HIL_CREW = 'Refund Assistant (crew, HiL demo)';
const SHOTS = process.env.SHOT_DIR;

async function login(page: Page) {
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
}

async function openTryIt(page: Page, crew: string) {
  await openFlowByName(page, crew);
  await expect(page.getByRole('button', { name: 'Try your crew' })).toBeVisible();
  const publish = page.getByRole('button', { name: 'Publish', exact: true });
  if ((await publish.count()) > 0 && (await publish.isEnabled())) {
    await publish.click();
    await page.getByTestId('publish-confirm').click();
    await expect(page.getByRole('button', { name: 'Publishing…' })).toHaveCount(0);
  }
  await page.getByRole('button', { name: 'Try your crew' }).click();
  const panel = page.getByRole('complementary', { name: 'Try your crew' });
  await expect(panel).toBeVisible();
  return panel;
}

type Run = { id: string; flow_name: string; status: string; error: Record<string, string> | null };

async function runsOf(page: Page, flowName: string): Promise<Run[]> {
  const response = await page.request.get('/api/runs?limit=100');
  const { items } = (await response.json()) as { items: Run[] };
  return items.filter((run) => run.flow_name === flowName);
}

/** The run of `flowName` that is not in `before`, once it reaches one of `statuses`. */
async function newRun(page: Page, flowName: string, before: Set<string>, statuses: string[]) {
  let found: Run | undefined;
  await expect
    .poll(
      async () => {
        found = (await runsOf(page, flowName)).find((run) => !before.has(run.id));
        return found?.status;
      },
      { timeout: 60_000 },
    )
    .toMatch(new RegExp(`^(${statuses.join('|')})$`));
  return found!;
}

async function existing(page: Page, flowName: string) {
  return new Set((await runsOf(page, flowName)).map((run) => run.id));
}

test('loop guard: a call that keeps failing is refused, then ends the turn', async ({ page }) => {
  await login(page);
  const panel = await openTryIt(page, LOOP_CREW);
  const before = await existing(page, LOOP_CREW);
  await panel.getByRole('button', { name: 'Say hello' }).click();

  const run = await newRun(page, LOOP_CREW, before, ['failed']);
  expect(run.error?.code).toBe('workflow.tool_loop');
  expect(run.error?.message).toMatch(/kept calling .* with the same input/);

  await page.goto(`/runs/${run.id}`);
  await expect(page.getByText(/kept calling/).first()).toBeVisible({ timeout: 30_000 });
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/loop-guard-run.png`, fullPage: true });

  // The refusal is in the trace as the third call's result.
  const events = await page.request.get(`/api/runs/${run.id}/events?limit=500`);
  expect(JSON.stringify(await events.json())).toContain('was not run again');
});

test('stopped by: stopping a parked run names the person in the header', async ({ page }) => {
  await login(page);
  const panel = await openTryIt(page, HIL_CREW);
  const before = await existing(page, HIL_CREW);
  await panel.getByRole('switch', { name: 'Chat as a customer' }).click();
  await panel.getByRole('button', { name: 'Say hello' }).click();
  await expect(panel.getByRole('button', { name: 'Approve', exact: true })).toBeVisible({
    timeout: 30_000,
  });

  const parked = await newRun(page, HIL_CREW, before, ['running', 'awaiting_human']);
  await page.goto(`/runs/${parked.id}`);
  await page.getByRole('button', { name: 'Stop run' }).first().click();
  await page
    .getByRole('dialog', { name: 'Stop this run?' })
    .getByRole('button', { name: 'Stop', exact: true })
    .click();

  await newRun(page, HIL_CREW, before, ['cancelled']);
  await page.reload();
  await expect(page.getByText('Stopped by Tamtree Dev')).toBeVisible({ timeout: 30_000 });
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/stopped-by.png` });
});

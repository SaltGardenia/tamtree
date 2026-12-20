/**
 * Ask: the corner bubble opens the drawer on any page but the canvas, a
 * message starts a topic named after it, `@` offers the published agents, and
 * the topic is still there after a reload.
 *
 * Needs the dev stack with a worker and a model profile (`make dev`,
 * `make worker`), signed in as the seeded member.
 */
import { expect, test } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const SHOTS = process.env.SHOT_DIR ?? 'test-results';

test('Ask opens from the corner and keeps its topics', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  const bubble = page.getByRole('button', { name: 'Open Ask' });
  await expect(bubble).toBeVisible();
  await bubble.click();
  const drawer = page.getByRole('dialog', { name: 'Ask about Tamtree' });
  await expect(drawer).toBeVisible();
  await expect(bubble).toBeHidden(); // steps aside while the drawer is open

  // Opening picks the latest topic back up; Enter waits until it has loaded.
  await expect(drawer.getByRole('button', { name: /^Topic:/ })).toBeEnabled({ timeout: 15_000 });
  // A fresh topic, whatever was open before, so its title comes from this message.
  await drawer.getByRole('button', { name: 'New chat', exact: true }).click();
  const box = drawer.getByRole('textbox', { name: 'Your question' });
  await box.fill('@');
  const agents = drawer.getByRole('option');
  if ((await agents.count()) > 0) {
    await expect(agents.first()).toContainText('@');
  }

  const topic = `What can you do? ${Date.now()}`;
  await box.fill(topic);
  await box.press('Enter');
  await expect(drawer.locator('.ask-msg').getByText(topic)).toBeVisible();
  await expect(drawer.getByRole('button', { name: /^Topic:/ })).toContainText(topic.slice(0, 20), {
    timeout: 30_000,
  });
  await page.screenshot({ path: `${SHOTS}/ask-drawer.png` });

  await page.reload();
  await page.getByRole('button', { name: 'Open Ask' }).click();
  await expect(
    page.getByRole('dialog', { name: 'Ask about Tamtree' }).locator('.ask-msg').getByText(topic),
  ).toBeVisible({
    timeout: 30_000,
  });

  // The canvas keeps its corner.
  await page.goto('/flows');
  const first = page.locator('a[href^="/flows/"][href$="/edit"]').first();
  if ((await first.count()) > 0) {
    await first.click();
    await page.waitForURL('**/edit');
    await expect(page.getByRole('button', { name: 'Open Ask' })).toHaveCount(0);
  }
});

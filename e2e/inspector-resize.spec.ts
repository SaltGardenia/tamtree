/**
 * Dragging the step panel wider, and it staying that way.
 *
 * Almost nothing here is answerable outside a browser. The width is a CSS
 * custom property declared on the editor grid and read by five different
 * consumers; the unit tests pin the number the grip reports upward, and every
 * question that follows from it is geometry:
 *
 * - **The panel is actually the width it was dragged to.** jsdom computes no
 *   layout, so a property published but never read — a typo in the variable
 *   name, a consumer that hard-codes the clamp — passes every unit test in the
 *   suite and is visible here in one `boundingBox`.
 * - **The canvas gives up exactly that width.** The panel floats over the
 *   canvas and the framing arithmetic subtracts `inspectorWidthPx` from the
 *   grid's right edge. If the drag and the fit disagree, the step being
 *   configured ends up under the panel — which is the failure the whole
 *   floating layout exists to avoid, and it needs a laid-out canvas to see.
 * - **The bounds hold against a pointer that keeps going.** A clamp is unit
 *   tested; a clamp wired to a real pointer stream, through pointer capture,
 *   is not.
 * - **It survives a reload**, which is the only part of "persisted per user"
 *   that a storage test cannot reach.
 *
 * Two measurement traps, both of which cost time here and both of which
 * *passed* while measuring the wrong thing:
 *
 * - **The panel opens as a 200ms drawer**, so a width read the instant it is
 *   `data-open` is a frame of the animation (157px of an eventual 432). Every
 *   read in this spec waits the element's own animations out first.
 * - **`page.viewportSize()` is what was asked for, not what the window got.**
 *   Chrome may hand back less, and the bounds are `vw`-derived — so the
 *   expectations come from the page's own `innerWidth`.
 */

import { expect, test, type Page } from '@playwright/test';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const CSRF = { 'X-Tamtree-Client': 'studio' };

/** The bounds under test, from `editor/steppanel/inspector-layout.ts`. Repeated rather
 *  than imported: this spec is the check that the numbers in that module are
 *  the numbers on the screen, and importing them would make it agree with
 *  itself. */
const FLOOR_PX = 384; // 360px of form + 12px of gutter either side
const CEILING_PX = 724; // 700px of form + the same gutter
const CANVAS_MIN_PX = 480;

/** `DEFAULT_NODE_SETTINGS`, verbatim — the server rejects extra keys. */
const SETTINGS = {
  retry_on_fail: false,
  max_retries: 3,
  on_error: 'stop',
  timeout_s: null,
};

function step(id: string, type: string, params: Record<string, unknown>, x: number, y: number) {
  return {
    id,
    type,
    type_version: 1,
    params,
    position: [x, y],
    settings: SETTINGS,
    credentials: {},
  };
}

/** A trigger and one step — the panel needs a step to hold, and nothing here
 *  is about the graph. `alpha` sits well right of centre, so "the canvas
 *  reframed it clear of the panel" is a claim with somewhere to fail. */
const DEFINITION = {
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes: [
    step('trigger', 'tamtree.manual_trigger', {}, 40, 160),
    step('alpha', 'tamtree.set', { fields: { a: 1 } }, 760, 160),
  ],
  connections: [{ from_node: 'trigger', from_port: 'main', to_node: 'alpha', to_port: 'main' }],
  nodes_in_order: ['trigger', 'alpha'],
};

const tile = (page: Page, id: string) => page.locator(`.react-flow__node[data-id="${id}"]`);
const grip = (page: Page) => page.getByTestId('inspector-grip');
const panel = (page: Page) => page.getByTestId('inspector-panel');

async function openFlow(page: Page) {
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');

  await page.goto('/flows');
  await page.getByRole('button', { name: 'New workflow' }).click();
  await page.getByRole('button', { name: 'Create & open canvas' }).click();
  await page.waitForURL('**/flows/*/edit');
  const flowId = page.url().match(/flows\/([^/]+)\/edit/)![1];

  const put = await page.request.put(`/api/flows/${flowId}`, {
    headers: CSRF,
    data: { definition: DEFINITION },
  });
  expect(put.ok(), await put.text()).toBeTruthy();
  await page.reload();
  await expect(tile(page, 'alpha')).toBeVisible();
  return flowId;
}

/** Select the step and wait for the panel to have finished arriving. */
async function selectStep(page: Page) {
  await tile(page, 'alpha').click();
  await expect(panel(page)).toHaveAttribute('data-open', 'true');
  return panelWidth(page);
}

/** The panel's width once nothing about it is still moving — the 200ms drawer
 *  on arrival, or the `transition-[width]` on any later change. */
async function panelWidth(page: Page) {
  const box = panel(page);
  await box.evaluate((el) =>
    Promise.all(el.getAnimations().map((animation) => animation.finished.catch(() => undefined))),
  );
  return (await box.boundingBox())!.width;
}

/** Drag the grip to an absolute x, in real pointer events. Leftwards is wider
 *  — the panel is anchored right. Stepped, so the move is a stream rather than
 *  a jump: a handler that only ever sees one `pointermove` is not the thing
 *  that ships.
 *
 *  Absolute rather than a delta, and every caller stays inside the window: a
 *  `mouse.move` past its edge is not delivered, so "drag 2000px right to prove
 *  the floor holds" is a drag that never happened — and it passes, because a
 *  panel that did not move is inside every bound. */
async function dragGripTo(page: Page, x: number) {
  const box = (await grip(page).boundingBox())!;
  const from = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  await page.mouse.move(from, y);
  await page.mouse.down();
  for (let i = 1; i <= 6; i += 1) {
    await page.mouse.move(from + ((x - from) * i) / 6, y);
  }
  await page.mouse.up();
}

async function dragBy(page: Page, dx: number) {
  const box = (await grip(page).boundingBox())!;
  await dragGripTo(page, box.x + box.width / 2 + dx);
}

/** Re-select the step from the panel's own nav, so the canvas re-frames it
 *  against the width it now has. Clicking the tile would do the same, but a
 *  canvas mid-pan is a moving target and Playwright will not click one. */
async function reselectFromNav(page: Page) {
  await page.getByRole('button', { name: /go to the previous step, trigger/i }).click();
  await page.getByRole('button', { name: /go to the next step, alpha/i }).click();
}

test('the grip drags the panel wider, and the canvas gives up the width', async ({ page }) => {
  await openFlow(page);
  const settled = await selectStep(page);
  await expect(grip(page)).toBeVisible();

  await dragBy(page, -160);
  const widened = await panelWidth(page);
  // Within a pixel or two of the ask — the grip is 7px wide and the pointer
  // lands mid-grip, so this is about the drag arithmetic, not about rounding.
  expect(widened - settled).toBeGreaterThan(155);
  expect(widened - settled).toBeLessThan(165);

  /* The step being configured is not underneath the thing configuring it.
     This is the claim the floating panel makes, and the one the fit arithmetic
     has to keep once a dragged width is in play: the framing subtracts the
     panel's width from the grid's right edge, so a fit still reading the
     `clamp` would leave the tile under the card by exactly the drag. Polled,
     because the canvas pans to get there. */
  await reselectFromNav(page);
  await expect
    .poll(async () => {
      const tileBox = (await tile(page, 'alpha').boundingBox())!;
      const panelBox = (await panel(page).boundingBox())!;
      return tileBox.x + tileBox.width - panelBox.x;
    })
    .toBeLessThanOrEqual(0);

  // …and narrower again, which is the same code with the other sign.
  await dragBy(page, 120);
  expect(await panelWidth(page)).toBeLessThan(widened - 100);
});

test('the width holds at the bounds, survives a reload, and lets go on a double-click', async ({
  page,
}) => {
  await openFlow(page);
  const settled = await selectStep(page);
  const windowWidth = await page.evaluate(() => window.innerWidth);

  // -- the ceiling: 700px of form plus its gutter either side -----------------
  await dragGripTo(page, 4);
  const widest = await panelWidth(page);
  expect(widest).toBeGreaterThan(settled); // the drag happened at all
  expect(widest).toBe(Math.min(CEILING_PX, windowWidth - CANVAS_MIN_PX));
  // …and the canvas is still a canvas, which is what caps this on a screen
  // narrower than the ceiling plus that minimum.
  expect(windowWidth - widest).toBeGreaterThanOrEqual(CANVAS_MIN_PX);

  // -- the floor: a form narrower than 360px is not a form --------------------
  await dragGripTo(page, windowWidth - 4);
  expect(await panelWidth(page)).toBe(FLOOR_PX);

  // -- remembered, per user ---------------------------------------------------
  await dragBy(page, -180);
  const chosen = await panelWidth(page);
  expect(chosen).toBe(FLOOR_PX + 180);

  await page.reload();
  await expect(tile(page, 'alpha')).toBeVisible();
  expect(await selectStep(page)).toBe(chosen);

  // -- and double-click puts it back to the width nobody chose ----------------
  await grip(page).dblclick();
  expect(await panelWidth(page)).toBe(settled);

  /* Back to "never dragged" rather than to that number written down: a reload
     has to find the `clamp` in charge again, which is the whole reason the
     reset clears the key instead of storing the default. */
  await page.reload();
  await expect(tile(page, 'alpha')).toBeVisible();
  expect(await selectStep(page)).toBe(settled);
});

/**
 * The **Reset layout** is one button for every dock, and this is the fifth
 * key on its list — the one it was planned for and shipped without. A dock
 * that persists a size and is *not* on that list is the failure the button
 * exists to prevent: a layout you cannot undo, dragged by the thinnest target
 * on the screen.
 *
 * `editor-prefs.test.ts` proves the key is cleared. What only the browser can
 * say is that the panel on screen lets go of it *without a reload* — the
 * `useLayoutReset` half, which a component holding the old value in state
 * would fail while the storage assertion still passed.
 */
test('Reset layout gives the panel width back, on the press and not on the reload', async ({
  page,
}) => {
  await openFlow(page);
  const settled = await selectStep(page);

  await dragBy(page, -200);
  expect(await panelWidth(page)).toBe(settled + 200);

  // Exact: the open panel has a "More actions for field 1" of its own, and
  // the toolbar's is the one carrying Reset layout.
  await page.getByRole('button', { name: 'More actions', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Reset layout' }).click();

  // Polled: the panel settles into its old width on the width transition, so
  // the reset lands a frame or two after the click.
  await expect.poll(() => panelWidth(page)).toBe(settled);
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('tamtree.editor.inspector-w')))
    .toBeNull();
});

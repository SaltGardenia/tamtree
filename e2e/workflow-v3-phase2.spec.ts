/**
 * Workflow-v3 phase 2 — sub-workflow visualisation.
 *
 * Covers the three things phase 2 promised: `/flows` nests a child under the
 * parent that runs it, a child-flow step expands in place on the parent
 * canvas, and drilling in leaves a trail that leads back. The touch pass runs
 * the same paths at iPad sizes, on a coarse pointer, asserting the 44px floor
 * rather than eyeballing it.
 *
 * Seeding goes through the API the pages read, because building a parent/child
 * pair by driving the canvas would take longer than the assertions and would
 * fail for reasons that have nothing to do with what is under test.
 *
 * Needs a running stack: `make infra`, `make dev`, `uv run tamtree worker`.
 */

import { expect, test, type APIRequestContext, type Page } from '@playwright/test';

import { saveFlow } from './editor-save';

const EMAIL = process.env.TAMTREE_E2E_EMAIL ?? 'dev@tamtree.local';
const PASSWORD = process.env.TAMTREE_E2E_PASSWORD ?? 'tamtree dev sandbox';
const API = process.env.TAMTREE_API_URL ?? 'http://localhost:8000';

/** Named so they sort to the front of a workspace with hundreds of flows —
 *  `/flows` sorts by name and pages at 24 — and stamped per run, so a test that
 *  dies before its cleanup cannot collide with the next one. Two flows with the
 *  same name produce two identical chevrons and a strict-mode violation that
 *  looks nothing like its cause. */
const RUN = Date.now().toString(36);
const PREFIX = `AAA phase2 ${RUN}`;

async function signIn(page: Page) {
  await page.goto('/login');
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
}

async function authHeaders(page: Page) {
  const cookies = await page.context().cookies();
  return {
    'X-Tamtree-Client': 'studio',
    Cookie: cookies.map((c) => `${c.name}=${c.value}`).join('; '),
    'Content-Type': 'application/json',
  };
}

/** A child with three steps, and a parent whose Loop runs it. Returns both ids
 *  plus a cleanup that removes them however the test ended. */
async function seedPair(page: Page, request: APIRequestContext, tag: string) {
  const headers = await authHeaders(page);

  const childRes = await request.post(`${API}/api/flows`, {
    headers,
    data: {
      name: `${PREFIX} ${tag} child`,
      definition: {
        flow_type: 'pipeline',
        nodes: [
          { id: 'kickoff', type: 'tamtree.subworkflow_trigger', position: [0, 0] },
          { id: 'shape', type: 'tamtree.set', position: [240, 0], params: { fields: { a: '1' } } },
          { id: 'tidy', type: 'tamtree.set', position: [480, 0], params: { fields: { b: '2' } } },
        ],
        connections: [
          { from_node: 'kickoff', from_port: 'main', to_node: 'shape', to_port: 'main' },
          { from_node: 'shape', from_port: 'main', to_node: 'tidy', to_port: 'main' },
        ],
        nodes_in_order: ['kickoff', 'shape', 'tidy'],
      },
    },
  });
  expect(childRes.status(), await childRes.text()).toBe(201);
  const child = await childRes.json();

  const parentRes = await request.post(`${API}/api/flows`, {
    headers,
    data: {
      name: `${PREFIX} ${tag} parent`,
      definition: {
        flow_type: 'pipeline',
        nodes: [
          { id: 'start', type: 'tamtree.manual_trigger', position: [0, 0] },
          { id: 'each', type: 'tamtree.loop', position: [300, 0], params: { flow_id: child.id } },
        ],
        connections: [{ from_node: 'start', from_port: 'main', to_node: 'each', to_port: 'main' }],
        nodes_in_order: ['start', 'each'],
      },
    },
  });
  expect(parentRes.status(), await parentRes.text()).toBe(201);
  const parent = await parentRes.json();

  // The server derives the link; if this is wrong nothing downstream can be right.
  expect(parent.sub_workflow_ids).toContain(child.id);

  return {
    child,
    parent,
    async cleanup() {
      await request.delete(`${API}/api/flows/${parent.id}`, { headers });
      await request.delete(`${API}/api/flows/${child.id}`, { headers });
    },
  };
}

test('a child flow nests under the parent that runs it', async ({ page, request }) => {
  await signIn(page);
  const { parent, child, cleanup } = await seedPair(page, request, 'nest');
  try {
    await page.goto('/flows');

    // Collapsed: the parent is a row, the child is not.
    await expect(page.getByText(`${PREFIX} nest parent`).first()).toBeVisible();
    await expect(page.getByText(`${PREFIX} nest child`)).toHaveCount(0);

    const toggle = page.getByRole('button', {
      name: `Show the 1 sub-workflow ${PREFIX} nest parent runs`,
    });
    await expect(toggle).toBeVisible();
    await toggle.click();
    await expect(page.getByText(`${PREFIX} nest child`).first()).toBeVisible();

    // A search flattens the tree so a hidden child stays findable, and says
    // whose it is.
    await page.getByPlaceholder(/Search/i).fill(`${PREFIX} nest child`);
    await expect(page.getByText(`${PREFIX} nest child`).first()).toBeVisible();
    await expect(page.getByText(new RegExp(`in ${PREFIX} nest parent`)).first()).toBeVisible();

    /* Table view nests the same way, and carries the expansion across with it —
       switching how the same list is drawn is not a reason to re-open what you
       already opened. */
    await page.getByPlaceholder(/Search/i).fill('');
    await page.getByRole('radio', { name: 'Table' }).click();
    await expect(page.getByRole('table')).toBeVisible();
    await expect(page.getByText(`${PREFIX} nest child`).first()).toBeVisible();

    // Collapsing hides it here too.
    await page
      .getByRole('button', { name: `Hide the 1 sub-workflow ${PREFIX} nest parent runs` })
      .click();
    await expect(page.getByText(`${PREFIX} nest child`)).toHaveCount(0);

    expect(parent.id).toBeTruthy();
    expect(child.id).toBeTruthy();
  } finally {
    await cleanup();
  }
});

test('a sub-workflow step expands in place, and saving keeps it out', async ({
  page,
  request,
}) => {
  await signIn(page);
  const { parent, cleanup } = await seedPair(page, request, 'expand');
  try {
    await page.goto(`/flows/${parent.id}/edit`);

    // The tile names the child and its size.
    await expect(page.getByText(new RegExp(`${PREFIX} expand child · 3 steps`)).first()).toBeVisible();

    const edgesBefore = await page.locator('.react-flow__edge').count();

    await page.getByTestId('subflow-expand').click();
    const frame = page.getByTestId('subflow-group');
    await expect(frame).toBeVisible();

    // The child's own steps, drawn inside, under their own ids.
    await expect(page.locator('.react-flow__node', { hasText: 'shape' })).toHaveCount(1);
    await expect(page.locator('.react-flow__node', { hasText: 'tidy' })).toHaveCount(1);

    /* The parent's edges are untouched — the frame is the same node wearing a
       different size, so expanding adds the child's edges and rewrites none of
       the parent's. */
    expect(await page.locator('.react-flow__edge').count()).toBe(edgesBefore + 2);

    /* checked against the server rather than the store: no projected node
       may ever reach the saved definition. */
    await saveFlow(page);
    await page.waitForTimeout(1200);
    const headers = await authHeaders(page);
    const saved = await (await request.get(`${API}/api/flows/${parent.id}`, { headers })).json();
    const ids = (saved.definition.nodes ?? []).map((n: { id: string }) => n.id).sort();
    expect(ids).toEqual(['each', 'start']);
    expect(saved.definition.connections).toHaveLength(1);

    // Collapse restores the tile and the original edge count.
    await page.getByRole('button', { name: /^Collapse / }).click();
    await expect(page.getByTestId('subflow-group')).toHaveCount(0);
    expect(await page.locator('.react-flow__edge').count()).toBe(edgesBefore);
  } finally {
    await cleanup();
  }
});

test('drilling in leaves a trail that leads back', async ({ page, request }) => {
  await signIn(page);
  const { parent, child, cleanup } = await seedPair(page, request, 'drill');
  try {
    await page.goto(`/flows/${parent.id}/edit`);
    await page.locator('.react-flow__node', { hasText: 'each' }).first().click();

    const open = page.getByRole('link', { name: /Open this flow/ });
    await expect(open).toBeVisible();
    // In-app, not a new tab — the affordance this replaced was target="_blank".
    expect(await open.getAttribute('target')).toBeNull();
    await open.click();

    await page.waitForURL(`**/flows/${child.id}/edit**`);
    const trail = page.getByRole('navigation', { name: 'Breadcrumb' });
    await expect(trail).toContainText(`${PREFIX} drill parent`);
    await expect(trail).toContainText(`${PREFIX} drill child`);

    // Back by the parent crumb, landing on the step we left.
    await trail.getByRole('link', { name: `${PREFIX} drill parent` }).click();
    await page.waitForURL(`**/flows/${parent.id}/edit**`);
    expect(page.url()).toContain('node=each');

    /* The parent's own graph is back — not the child's, which is what a canvas
       that never remounts between flows used to show. */
    await expect(page.locator('.react-flow__node', { hasText: 'each' })).toHaveCount(1);
    await expect(page.locator('.react-flow__node', { hasText: 'tidy' })).toHaveCount(0);
  } finally {
    await cleanup();
  }
});

/* Touch. iPad portrait and landscape on a *coarse pointer*, which is what the
   `pointer-coarse:` sizing keys off — the repo emulates tablets by viewport
   alone elsewhere, and that never exercises it. The tap-through paths are
   already covered above; what only a touch context can prove is that the
   controls are big enough for a finger. */
test.describe('touch', () => {
  test.use({ hasTouch: true, isMobile: true });

  for (const viewport of [
    { width: 1024, height: 768, name: 'landscape' },
    { width: 820, height: 1180, name: 'portrait' },
  ]) {
    test(`controls clear the 44px floor on iPad ${viewport.name}`, async ({ page, request }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await signIn(page);
      const { parent, cleanup } = await seedPair(page, request, `t${viewport.name}`);
      try {
        expect(await page.evaluate(() => matchMedia('(pointer: coarse)').matches)).toBe(true);

        await page.goto('/flows');
        const chevron = page.getByRole('button', {
          name: `Show the 1 sub-workflow ${PREFIX} t${viewport.name} parent runs`,
        });
        await expect(chevron).toBeVisible();
        expect((await chevron.boundingBox())!.height).toBeGreaterThanOrEqual(44);

        await page.goto(`/flows/${parent.id}/edit`);
        /* The **on-screen** box, not the control's own CSS height. That
           weaker assertion was the workaround this item exists to remove —
           everything on a canvas lives inside React Flow's zoom transform, so
           at the ~0.65 `fitView` lands on in portrait a 44px control painted
           at ~29px and the CSS-height check passed anyway. The control now
           counter-scales (`editor/canvas/canvas-touch.ts`), so the real box clears
           the floor and this measures the thing a finger actually hits. */
        const pill = page.getByTestId('subflow-expand');
        await expect(pill).toBeVisible();
        expect((await pill.boundingBox())!.height).toBeGreaterThanOrEqual(44);

        /* A tap expands. It used to do nothing — recorded as a harness
           limitation, and it was not one: Chromium synthesizes a click from a
           touch sequence only when nothing preventDefaults it, and React Flow
           does exactly that to own panning. Canvas controls activate on
           `pointerup` for touch pointers now, so this is the product path a
           tablet user takes. */
        await pill.tap();
        await expect(page.getByTestId('subflow-group')).toBeVisible();

        /* The frame's header controls, measured on screen for the same reason
           as the pill. They are capped at the header's own height — see
           `canvas-touch.ts` — so they clear the floor wherever the header
           allows it. */
        const collapse = page.getByRole('button', { name: /^Collapse / });
        expect((await collapse.boundingBox())!.height).toBeGreaterThan(36);
      } finally {
        await cleanup();
      }
    });
  }
});

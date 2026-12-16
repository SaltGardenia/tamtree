import { describe, expect, it } from 'vitest';

import type { StepOut } from '../../../lib/api/flows';
import {
  ancestorIds,
  buildRunTree,
  deepestFailure,
  parseSegment,
  humaniseNodeId,
  nodeName,
  outputPreviewLine,
  settleRunningRows,
  siblingsOf,
  worstStatus,
  type RunNode,
} from './run-tree';
import { visibleRows } from './tree-state';

function step(node_id: string, overrides: Partial<StepOut> = {}): StepOut {
  return {
    step_index: 0,
    node_id,
    node_type: 'tamtree.set_fields',
    status: 'succeeded',
    output_ref: null,
    duration_ms: 10,
    error: null,
    tokens_in: 0,
    tokens_out: 0,
    cost_usd: 0,
    cost_source: null,
    model: null,
    provider: null,
    started_at: null,
    finished_at: null,
    iteration: null,
    items_in: null,
    items_out: null,
    ports: null,
    variables: null,
    logs: null,
    ...overrides,
  };
}

/** The flow on the canvas. Only its node ids matter: they decide which tree
 *  rows are allowed to claim a canvas selection. */
const FLOW = { nodes: [{ id: 'fetch' }, { id: 'enrich' }, { id: 'batch' }] } as Parameters<
  typeof buildRunTree
>[1];

/** The rows of a fully expanded tree, as `id` strings — what the drawer draws.
 *  Loops are collapsed by default (`tree-state`), so this forces every group
 *  open: these tests are about the tree's shape, not the reader's view of it. */
function rows(root: RunNode): string[] {
  const overrides: Record<string, boolean> = {};
  const openAll = (node: RunNode): void => {
    overrides[node.id] = true;
    (node.children ?? []).forEach(openAll);
  };
  openAll(root);
  return visibleRows(root, { overrides }).map((row) =>
    row.kind === 'node' ? `${'  '.repeat(row.level)}${row.node.id}` : `${'  '.repeat(row.level)}…`,
  );
}

describe('parseSegment', () => {
  it('reads a loop pass as a node and an index', () => {
    expect(parseSegment('batch:3')).toEqual({ nodeId: 'batch', iteration: 3 });
  });

  it('leaves a colon that is not a pass marker inside the name', () => {
    // The engine can never emit this (`_LOOP_ID_RE` forbids `:` in a loop id),
    // but an imported flow is not bound by that rule, and inventing a pass that
    // never ran is worse than printing an odd name.
    expect(parseSegment('ns:lookup')).toEqual({ nodeId: 'ns:lookup' });
    expect(parseSegment('batch:-1')).toEqual({ nodeId: 'batch:-1' });
  });
});

describe('worstStatus', () => {
  it('lets a failure beat everything, including a run still going', () => {
    expect(worstStatus(['succeeded', 'running', 'failed'])).toBe('failed');
    expect(worstStatus(['succeeded', 'skipped', 'running'])).toBe('running');
    expect(worstStatus(['succeeded', 'skipped'])).toBe('skipped');
    expect(worstStatus([])).toBe('idle');
  });
});

describe('buildRunTree', () => {
  it('carries where a stand-in’s output came from', () => {
    const tree = buildRunTree(
      [
        step('fetch', { origin: 'pinned', source: 'recorded', source_run_id: 'run-e8f61d', stale: true }),
        step('enrich', { step_index: 1, origin: 'pinned', source: 'pinned', source_run_id: null }),
        step('batch', { step_index: 2 }),
      ],
      FLOW,
    );
    const [fetch, enrich, batch] = tree.children ?? [];
    expect(fetch.reuse).toEqual({ source: 'recorded', fromRunId: 'run-e8f61d', stale: true });
    expect(enrich.reuse).toEqual({ source: 'pinned' });
    expect(batch.reuse).toBeUndefined();
  });

  it('nests a sub-flow’s steps under the step that invoked it', () => {
    const tree = buildRunTree(
      [
        step('fetch', { step_index: 0 }),
        step('enrich.format', { step_index: 0 }),
        step('enrich.send', { step_index: 1 }),
        step('enrich', { step_index: 1 }),
      ],
      FLOW,
    );
    expect(rows(tree)).toEqual(['', '  fetch', '  enrich', '    enrich.format', '    enrich.send']);
  });

  it('calls a step with steps under it a sub-flow, whichever row arrived first', () => {
    // A sub-flow's invoking step writes its own row *after* the steps inside
    // it, so the builder meets the same node twice in either order. Both must
    // land on one node, and it must keep the kind that describes it best.
    const childFirst = buildRunTree([step('enrich.format'), step('enrich')], FLOW);
    const parentFirst = buildRunTree([step('enrich'), step('enrich.format')], FLOW);
    for (const tree of [childFirst, parentFirst]) {
      const enrich = tree.children?.[0];
      expect(enrich?.kind).toBe('subrun');
      expect(enrich?.children).toHaveLength(1);
    }
  });

  it('collapses loop passes under one loop row', () => {
    const tree = buildRunTree(
      [
        step('batch:0.send', { step_index: 0 }),
        step('batch:1.send', { step_index: 0 }),
        step('batch', { step_index: 2 }),
      ],
      FLOW,
    );
    expect(rows(tree)).toEqual([
      '',
      '  batch',
      '    batch:0',
      '      batch:0.send',
      '    batch:1',
      '      batch:1.send',
    ]);
    const loop = tree.children?.[0];
    expect(loop?.kind).toBe('loop');
    expect(loop?.children?.map((pass) => pass.label)).toEqual(['Pass 1', 'Pass 2']);
    expect(loop?.children?.map((pass) => pass.iterationIndex)).toEqual([0, 1]);
  });

  it('shows a failure deep in a sub-flow at every ancestor without expanding', () => {
    const tree = buildRunTree(
      [
        step('fetch'),
        step('enrich.inner.boom', { status: 'failed', error: { message: 'boom' } }),
        step('enrich'),
      ],
      FLOW,
    );
    expect(tree.status).toBe('failed');
    expect(tree.children?.find((node) => node.id === 'enrich')?.status).toBe('failed');
    // …and the jump lands on the step that actually threw, not the sub-flow row
    // that merely contains it.
    expect(deepestFailure(tree)?.id).toBe('enrich.inner.boom');
  });

  it('claims a canvas node only for a step of this flow', () => {
    const tree = buildRunTree([step('fetch'), step('enrich.fetch')], FLOW);
    const [fetch, enrich] = tree.children ?? [];
    expect(fetch.stepId).toBe('fetch');
    // `enrich.fetch` shares a name with a node on this canvas and is not it.
    // Selecting it must not select the unrelated tile.
    expect(enrich.children?.[0].stepId).toBeUndefined();
  });

  it('keeps unmeasured counts distinct from measured zeroes', () => {
    const tree = buildRunTree(
      [
        step('fetch', { items_in: 0, items_out: 5 }),
        step('enrich', { items_in: null, items_out: null }),
      ],
      FLOW,
    );
    const [fetch, enrich] = tree.children ?? [];
    expect([fetch.itemsIn, fetch.itemsOut]).toEqual([0, 5]);
    // An earlier row reports nothing rather than reporting nothing *happened*.
    expect([enrich.itemsIn, enrich.itemsOut]).toEqual([undefined, undefined]);
  });

  it('reports a sub-flow’s own handback, not the sum of its internals', () => {
    // Summing the children would count items moving *between* the child flow's
    // steps as though they had all arrived here.
    const tree = buildRunTree(
      [
        step('enrich.a', { items_in: 5, items_out: 5 }),
        step('enrich.b', { items_in: 5, items_out: 2 }),
        step('enrich', { items_in: 5, items_out: 2 }),
      ],
      FLOW,
    );
    expect(tree.children?.[0].itemsOut).toBe(2);
  });

  it('rolls counts up only into a group that measured none of its own', () => {
    const tree = buildRunTree(
      [step('batch:0.send', { items_out: 1 }), step('batch:1.send', { items_out: 1 })],
      FLOW,
    );
    // No row exists for `batch` itself yet — mid-run, the loop has not
    // collected — so the loop row answers from what its passes did.
    expect(tree.children?.[0].itemsOut).toBe(2);
  });

  it('orders siblings by their own index, never by an index from another scope', () => {
    /* The rule this replaces ordered a group by the smallest `step_index`
       beneath it, and a real loop run disproved it in the browser:
       `step_index` **restarts at 0 inside every sub-run and every loop pass**,
       so a loop whose first pass ran a step at index 0 sorted ahead of the
       flow's own first step. The run read as though it had begun in the
       middle. Only rows of one scope are comparable. */
    const tree = buildRunTree(
      [
        step('revisions:0.start', { step_index: 0 }),
        step('start', { step_index: 0 }),
        step('revisions:0.revise', { step_index: 1 }),
        step('revisions', { step_index: 1 }),
        step('publish', { step_index: 2 }),
      ],
      { nodes: [{ id: 'start' }, { id: 'revisions' }, { id: 'publish' }] },
    );
    expect(tree.children?.map((node) => node.id)).toEqual(['start', 'revisions', 'publish']);
  });

  it('keeps a group with no row of its own where it was met', () => {
    // Mid-run: the sub-flow is still going, so its collecting row has not
    // landed and it has no index to be placed by. Last among its siblings is
    // the honest answer — the steps after it have not run either.
    const tree = buildRunTree(
      [step('fetch', { step_index: 0 }), step('enrich.first', { step_index: 0 })],
      FLOW,
    );
    expect(tree.children?.map((node) => node.id)).toEqual(['fetch', 'enrich']);
  });

  it('orders loop passes by pass number, whatever order their rows arrive in', () => {
    const tree = buildRunTree(
      [
        step('batch:2.send', { step_index: 0 }),
        step('batch:0.send', { step_index: 0 }),
        step('batch:1.send', { step_index: 0 }),
      ],
      FLOW,
    );
    expect(tree.children?.[0].children?.map((pass) => pass.label)).toEqual([
      'Pass 1',
      'Pass 2',
      'Pass 3',
    ]);
  });

  it('renders a run recorded before the counts shipped, degraded not broken', () => {
    const tree = buildRunTree([step('fetch'), step('enrich.format')], FLOW);
    expect(rows(tree)).toEqual(['', '  fetch', '  enrich', '    enrich.format']);
    expect(tree.children?.[0].itemsIn).toBeUndefined();
  });

  it('skips a row with no coordinates rather than dropping the tree', () => {
    const tree = buildRunTree([step('fetch'), step(null as unknown as string)], FLOW);
    expect(tree.children?.map((node) => node.id)).toEqual(['fetch']);
  });
});

describe('ancestorIds', () => {
  it('names every row that has to be open for a step to be visible', () => {
    expect(ancestorIds('enrich.inner.boom')).toEqual(['', 'enrich', 'enrich.inner']);
  });

  it('counts a loop and its pass as two ancestors, not one', () => {
    // Slicing on dots alone would skip the loop row and leave the pass hidden
    // under a collapsed parent.
    expect(ancestorIds('batch:3.send')).toEqual(['', 'batch', 'batch:3']);
    expect(ancestorIds('batch:3')).toEqual(['', 'batch']);
  });

  it('gives a top-level step just the root', () => {
    expect(ancestorIds('fetch')).toEqual(['']);
  });
});

describe('the step window', () => {
  it('carries the row’s own clock, for the Logs transcript', () => {
    const tree = buildRunTree(
      [step('fetch', { started_at: '2026-08-16T10:24:31.402Z', finished_at: null })],
      FLOW,
    );
    expect(tree.children?.[0].startedAt).toBe('2026-08-16T10:24:31.402Z');
    // Never measured stays absent rather than becoming a zero timestamp.
    expect(tree.children?.[0].finishedAt).toBeUndefined();
  });
});

/* The fields `run-tree.ts` used to drop on the floor. `StepOut` has
   carried model, tokens and cost since; the drawer fetched them on every
   run and the tree had nowhere to put them, so the editor could say a step took
   4.2 s and nothing about what it spent. */
describe('what a row spent', () => {
  it('carries the row’s own model, tokens and cost', () => {
    const tree = buildRunTree(
      [
        step('fetch', {
          tokens_in: 900,
          tokens_out: 120,
          cost_usd: 0.0042,
          model: 'claude-opus-5',
          provider: 'anthropic',
        }),
      ],
      FLOW,
    );
    expect(tree.children?.[0]).toMatchObject({
      tokensIn: 900,
      tokensOut: 120,
      costUsd: 0.0042,
      model: 'claude-opus-5',
      provider: 'anthropic',
    });
  });

  it('sums a sub-flow’s cost onto the row that invoked it', () => {
    // The invoking row spent nothing itself — the money went inside — so a
    // group that reported only its own `cost_usd` would report a certain zero.
    const tree = buildRunTree(
      [
        step('enrich.one', { tokens_in: 100, tokens_out: 10, cost_usd: 0.001 }),
        step('enrich.two', { tokens_in: 200, tokens_out: 20, cost_usd: 0.002 }),
        step('enrich', { step_index: 1 }),
      ],
      FLOW,
    );
    const enrich = tree.children?.find((child) => child.id === 'enrich');
    expect(enrich).toMatchObject({ tokensIn: 300, tokensOut: 30 });
    expect(enrich?.costUsd).toBeCloseTo(0.003, 6);
    // And the run's own row is the whole run's bill.
    expect(tree.costUsd).toBeCloseTo(0.003, 6);
  });

  it('rolls a group’s cost source up to the weakest rung under it', () => {
    // Unlike the model name, disagreement here has an answer worth reporting:
    // a sub-flow that priced one call from the provider's own bill and one
    // from a public rate card is not an exactly-priced sub-flow.
    const tree = buildRunTree(
      [
        step('enrich.one', { cost_usd: 0.001, cost_source: 'billed' }),
        step('enrich.two', { cost_usd: 0.002, cost_source: 'catalog' }),
        step('enrich', { step_index: 1 }),
      ],
      FLOW,
    );
    expect(tree.children?.find((child) => child.id === 'enrich')?.costSource).toBe('catalog');
  });

  it('keeps an unpriced step out of the sum while still flagging the group', () => {
    // The pair of facts the reader needs: the total is short by whatever that
    // step cost, and the group is marked so nobody reads the total as final.
    const tree = buildRunTree(
      [
        step('enrich.one', { tokens_in: 100, cost_usd: 0.001, cost_source: 'billed' }),
        step('enrich.two', { tokens_in: 900, cost_usd: null, cost_source: 'unpriced' }),
        step('enrich', { step_index: 1 }),
      ],
      FLOW,
    );
    const enrich = tree.children?.find((child) => child.id === 'enrich');
    expect(enrich?.costUsd).toBeCloseTo(0.001, 6);
    expect(enrich?.costSource).toBe('unpriced');
    expect(enrich?.tokensIn).toBe(1000);
  });

  it('names a group’s model only where its whole subtree agrees', () => {
    const agreed = buildRunTree(
      [
        step('enrich.one', { model: 'claude-opus-5' }),
        step('enrich.two', { model: 'claude-opus-5' }),
      ],
      FLOW,
    );
    expect(agreed.children?.[0].model).toBe('claude-opus-5');

    const mixed = buildRunTree(
      [
        step('enrich.one', { model: 'claude-opus-5' }),
        step('enrich.two', { model: 'claude-haiku-4-5' }),
      ],
      FLOW,
    );
    // Nothing, not the first one: a wrong model name looks exactly like a right
    // one, so a guess here is a claim the reader cannot check.
    expect(mixed.children?.[0].model).toBeUndefined();
  });

  it('leaves a step that spent nothing at a measured zero', () => {
    const tree = buildRunTree([step('fetch')], FLOW);
    expect(tree.children?.[0]).toMatchObject({ tokensIn: 0, tokensOut: 0, costUsd: 0 });
    expect(tree.children?.[0].model).toBeUndefined();
  });
});

/* found in the browser: a run that died inside a step left that step's row
   reading "running…" underneath a chip reading "Run failed", indefinitely. Only
   two engine paths publish `step_complete`, so a run killed mid-step never
   closes the row it opened — and a tree asserting a step is in flight beneath a
   run that ended two minutes ago is worse than one that says nothing. */
describe('settleRunningRows', () => {
  const tree = (): RunNode => ({
    id: '',
    kind: 'run',
    label: 'Run',
    path: '',
    status: 'running',
    children: [
      { id: 'a', kind: 'step', label: 'a', path: 'a', status: 'succeeded' },
      { id: 'b', kind: 'step', label: 'b', path: 'b', status: 'running' },
      {
        id: 'sub',
        kind: 'subrun',
        label: 'sub',
        path: 'sub',
        status: 'running',
        children: [{ id: 'sub.x', kind: 'step', label: 'x', path: 'sub.x', status: 'running' }],
      },
    ],
  });

  it('leaves a live run entirely alone', () => {
    expect(settleRunningRows(tree(), false)).toEqual(tree());
  });

  /* `stale` — the last state we were told, which the run has since moved past.
     Deliberately not `failed`: the step is not *known* to have failed, and a
     cancelled run would be blamed on whichever step it happened to interrupt. */
  it('settles every running row, at every depth, once the run is over', () => {
    const settled = settleRunningRows(tree(), true);
    expect(settled.status).toBe('stale');
    expect(settled.children![1].status).toBe('stale');
    expect(settled.children![2].status).toBe('stale');
    expect(settled.children![2].children![0].status).toBe('stale');
  });

  it('touches nothing that already reached a terminal state', () => {
    const settled = settleRunningRows(tree(), true);
    expect(settled.children![0].status).toBe('succeeded');
  });
});

describe('describe — plain language', () => {
  const NAMES: Record<string, { name: string; description: string }> = {
    'tamtree.http': { name: 'Fetch orders', description: 'Reads new orders from the store' },
  };
  const describeStep = ({ nodeType }: { nodeId: string; nodeType: string }) => NAMES[nodeType];

  it('names a step in the workflow\u2019s words and keeps its id', () => {
    const root = buildRunTree(
      [step('fetch', { node_type: 'tamtree.http' })],
      FLOW,
      { describe: describeStep },
    );
    const fetch = root.children?.[0] as RunNode;
    expect(fetch.label).toBe('fetch');
    expect(fetch.displayName).toBe('Fetch orders');
    expect(fetch.description).toBe('Reads new orders from the store');
    expect(nodeName(fetch)).toBe('Fetch orders');
  });

  it('says nothing where the caller cannot, rather than guessing', () => {
    // No `describe` at all is the drawer; an unknown node type is a manifest
    // that has not loaded or a plugin the workspace no longer has. Both leave
    // the row technically named, which is the honest fallback.
    const bare = buildRunTree([step('enrich', { node_type: 'tamtree.http' })], FLOW);
    expect(bare.children?.[0].displayName).toBeUndefined();
    expect(nodeName(bare.children?.[0] as RunNode)).toBe('enrich');

    const unknown = buildRunTree(
      [step('enrich', { node_type: 'acme.mystery' })],
      FLOW,
      { describe: describeStep },
    );
    expect(unknown.children?.[0].displayName).toBeUndefined();
  });

  it('names a step inside a sub-flow, which has a row and so has a type', () => {
    const root = buildRunTree(
      [step('sub.inner', { node_type: 'tamtree.http' })],
      FLOW,
      { describe: describeStep },
    );
    const sub = root.children?.[0] as RunNode;
    // The sub-flow row itself was only ever reached as an ancestor — no row,
    // no `node_type`, nothing to look up \u2014 so it stays technically named.
    expect(sub.displayName).toBeUndefined();
    expect(nodeName(sub.children?.[0] as RunNode)).toBe('Fetch orders');
  });
});

describe('humaniseNodeId', () => {
  it('turns an id into the name a person would have written', () => {
    expect(humaniseNodeId('fetch_orders')).toBe('Fetch orders');
    expect(humaniseNodeId('flag-high-value')).toBe('Flag high value');
    expect(humaniseNodeId('refund')).toBe('Refund');
  });

  it('leaves an id nobody made readable barely touched, rather than inventing one', () => {
    // The canvas pill beside this tree prints the raw id. A tree that renamed
    // `n1` to something friendlier would be disagreeing with it about which
    // step this is, which costs more than the nicer word buys.
    expect(humaniseNodeId('n1')).toBe('N1');
    expect(humaniseNodeId('')).toBe('');
  });
});

describe('siblingsOf — the walk', () => {
  /* fetch, then a two-pass loop, then enrich. The loop is the case: a pass’s
     neighbour is the next pass, not the step after the loop. */
  const root = buildRunTree(
    [
      step('fetch', { step_index: 0 }),
      step('batch:0.inner', { step_index: 0 }),
      step('batch:1.inner', { step_index: 1 }),
      step('batch', { step_index: 1 }),
      step('enrich', { step_index: 2 }),
    ],
    FLOW,
  );
  const at = (id: string): RunNode => {
    let hit: RunNode | undefined;
    const walk = (node: RunNode) => {
      if (node.id === id) hit = node;
      (node.children ?? []).forEach(walk);
    };
    walk(root);
    return hit as RunNode;
  };

  it('gives a top-level step the run’s steps, and the run as its parent', () => {
    const nav = siblingsOf(root, at('batch'));
    expect(nav?.list.map((node) => node.id)).toEqual(['fetch', 'batch', 'enrich']);
    expect(nav?.index).toBe(1);
    expect(nav?.parent?.kind).toBe('run');
  });

  it('walks a loop pass within its loop, not within the run', () => {
    // The bug this function exists to not have: told Pass 1 it was the last
    // step of the run, because the walk looked at the top level.
    const nav = siblingsOf(root, at('batch:0'));
    expect(nav?.list.map((node) => node.label)).toEqual(['Pass 1', 'Pass 2']);
    expect(nav?.index).toBe(0);
    expect(nav?.parent?.id).toBe('batch');
    expect(nav?.parent?.kind).toBe('loop');
  });

  it('has no siblings for the run root — the root is the level, not a row', () => {
    const nav = siblingsOf(root, root);
    expect(nav?.index).toBe(-1);
    expect(nav?.parent).toBeNull();
    expect(nav?.list).toHaveLength(3);
  });

  it('returns null for a row this tree does not have', () => {
    // A focus held across a refetch that dropped the row. Better no walk than
    // a walk through somebody else’s neighbours.
    expect(siblingsOf(root, { ...at('fetch'), id: 'gone' })).toBeNull();
  });
});

describe('the captured output on a row', () => {
  it('carries the lines onto the row, and absence as absence', () => {
    const root = buildRunTree(
      [
        step('fetch', { step_index: 0, logs: ['fetched 3 rows'] }),
        step('enrich', { step_index: 1, logs: [] }),
        step('batch', { step_index: 2, logs: null }),
      ],
      FLOW,
    );
    const [fetch, enrich, batch] = root.children as RunNode[];
    expect(fetch.logs).toEqual(['fetched 3 rows']);
    // `[]` survives as `[]`: a Code step that ran and printed nothing is a
    // fact the pane states, not an absence it apologises for.
    expect(enrich.logs).toEqual([]);
    // …and `null` survives as absent, which is the Set node's answer.
    expect(batch.logs).toBeUndefined();
  });
});

describe('the $vars snapshot on a row', () => {
  it('carries the snapshot, and the one before it, onto each row', () => {
    const root = buildRunTree(
      [
        step('fetch', { step_index: 0, variables: { retries: 0 } }),
        step('enrich', { step_index: 1, variables: { retries: 1 } }),
      ],
      FLOW,
    );
    const [fetch, enrich] = root.children as RunNode[];
    expect(fetch.variables).toEqual({ retries: 0 });
    // Nothing ran before the first row, so it has no predecessor — which is
    // what stops the pane marking every variable as changed there.
    expect(fetch.variablesBefore).toBeUndefined();
    expect(enrich.variables).toEqual({ retries: 1 });
    expect(enrich.variablesBefore).toEqual({ retries: 0 });
  });

  it('lets a row that captured nothing hand the real predecessor on', () => {
    /* A row still in its opening `running` write has no snapshot. It must not
       claim to be the predecessor of the row after it — that would compare a
       step against nothing and mark every variable as changed. */
    const root = buildRunTree(
      [
        step('fetch', { step_index: 0, variables: { retries: 0 } }),
        step('enrich', { step_index: 1, status: 'running', variables: null }),
        step('batch', { step_index: 2, variables: { retries: 0 } }),
      ],
      FLOW,
    );
    const [, enrich, batch] = root.children as RunNode[];
    expect(enrich.variables).toBeUndefined();
    expect(enrich.variablesBefore).toBeUndefined();
    expect(batch.variablesBefore).toEqual({ retries: 0 });
  });

  it('gives the run root where its variables ended up', () => {
    const root = buildRunTree(
      [
        step('fetch', { step_index: 0, variables: { retries: 0 } }),
        step('enrich', { step_index: 1, variables: { retries: 2 } }),
      ],
      FLOW,
    );
    // The last snapshot any step recorded *is* the run's final state — nothing
    // runs after the last step.
    expect(root.variables).toEqual({ retries: 2 });
    // No predecessor on the root: a final state has nothing after it to differ
    // from, so the pane draws no changed markers there.
    expect(root.variablesBefore).toBeUndefined();
  });

  it('leaves the root alone when no step recorded anything', () => {
    const root = buildRunTree([step('fetch', { step_index: 0 })], FLOW);
    expect(root.variables).toBeUndefined();
  });

  it('keeps an empty snapshot rather than reading it as absent', () => {
    // `{}` is "this flow declares no variables" and `undefined` is "nobody
    // measured" — the pane has a different sentence for each.
    const root = buildRunTree([step('fetch', { step_index: 0, variables: {} })], FLOW);
    expect((root.children as RunNode[])[0].variables).toEqual({});
    expect(root.variables).toEqual({});
  });
});


describe('a step’s output preview', () => {
  it('prints the first item’s fields on one line, text as written', () => {
    expect(outputPreviewLine({ name: 'Ada', total: 3, tags: ['a'], ok: null })).toBe(
      'name: Ada · total: 3 · tags: ["a"] · ok: null',
    );
  });

  it('is empty for no preview, so the row falls back to the blurb', () => {
    expect(outputPreviewLine(null)).toBe('');
    expect(outputPreviewLine(undefined)).toBe('');
    expect(outputPreviewLine({})).toBe('');
  });

  it('lands on the node from the step row', () => {
    const tree = buildRunTree([step('fetch', { output_preview: { order: 'A-17' } }), step('send')], {
      nodes: [{ id: 'fetch' }, { id: 'send' }],
    });
    const [fetch, send] = tree.children ?? [];
    expect(fetch.outputPreview).toBe('order: A-17');
    expect(send.outputPreview).toBeUndefined();
  });
});

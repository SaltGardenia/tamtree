/**
 * The half of jump-to-failure: the tree can name a failure the canvas cannot
 * select, and the two answers are allowed to differ.
 *
 * The rest of `useRunTree` is covered where it is drawn (`RunDrawer`,
 * `RunTree`) and where its logic is pure (`run-tree`, `tree-state`); what needs
 * a hook test is exactly the part that coordinates the two surfaces.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { StepOut } from '../../lib/api/flows';
import { openingView, useRunTree } from './useRunTree';
import type { RunNode } from '../../components/runs/runtree/run-tree';

/* Only the fetch is faked. `run-tree.ts` reads the real path separators from
   the same module, and a wholesale mock would have the tree parse `enrich.inner`
   as one flat name — the exact nesting these tests are about. */
const getRunSteps = vi.hoisted(() => vi.fn());
vi.mock('../../lib/api/flows', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/flows')>()),
  getRunSteps,
}));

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

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const CANVAS = ['fetch', 'enrich'];

function mount(items: StepOut[], onSelectStep = vi.fn()) {
  getRunSteps.mockResolvedValue({ items });
  const view = renderHook(
    ({ selectedId }: { selectedId: string | null }) =>
      useRunTree({
        runId: 'run-1',
        live: null,
        canvasNodeIds: CANVAS,
        selectedId,
        onSelectStep,
        finished: true,
      }),
    { wrapper, initialProps: { selectedId: null as string | null } },
  );
  return { ...view, onSelectStep };
}

afterEach(() => {
  vi.clearAllMocks();
});

describe('openingView', () => {
  const row = (status: RunNode['status']) => ({ status }) as RunNode;

  it('opens a running step, a held gate among them, on what it was given', () => {
    expect(openingView(row('running'))).toBe('input');
  });

  it('opens every other step on what it produced', () => {
    for (const status of ['succeeded', 'failed', 'skipped', 'idle', 'stale'] as const) {
      expect(openingView(row(status))).toBe('output');
    }
  });
});

describe('useRunTree — jump to failure', () => {
  it('has nothing to jump to when the run did not fail', async () => {
    const { result } = mount([step('fetch'), step('enrich')]);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.failure).toBeNull();
    expect(result.current.revealFailure()).toBeNull();
  });

  /* Opening a failed run lands *on* the failure, without a click.
     `revealFailure` (below) is the way back after scrolling off; this is
     arrival. Before it, a failed run auto-*expanded* to the row that threw and
     then left the detail pane answering about the run root — so "open the step
     that failed" delivered the reader to a tree scrolled to their answer, with
     the pane showing something else. */
  it('opens on the failure without being asked', async () => {
    const { result } = mount([
      step('fetch'),
      step('enrich', { status: 'failed', error: { message: 'boom' } }),
    ]);
    await waitFor(() => expect(result.current.focused?.id).toBe('enrich'));
    expect(result.current.view).toBe('output');
  });

  it('leaves a row the reader chose afterwards alone', async () => {
    const { result } = mount([
      step('fetch'),
      step('enrich', { status: 'failed', error: { message: 'boom' } }),
    ]);
    await waitFor(() => expect(result.current.focused?.id).toBe('enrich'));

    // Once per failure, not once per render: reading a different row must not
    // be undone by the next poll of the same failed run.
    const fetchRow = result.current.rows.find(
      (row) => row.kind === 'node' && row.node.id === 'fetch',
    );
    act(() => result.current.select((fetchRow as { node: typeof result.current.root }).node!));
    expect(result.current.focused?.id).toBe('fetch');
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(result.current.focused?.id).toBe('fetch');
  });

  it('focuses the step that actually threw and pans to its own tile', async () => {
    const { result } = mount([
      step('fetch'),
      step('enrich', { status: 'failed', error: { message: 'boom' } }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    let panTo: string | null = null;
    act(() => {
      panTo = result.current.revealFailure();
    });
    expect(panTo).toBe('enrich');
    expect(result.current.focused?.id).toBe('enrich');
  });

  /* The case the whole thing exists for: the step that threw is inside a
     sub-flow, so the canvas has no tile for it. The tree gets the real row and
     the canvas gets the outermost step standing in for it — a jump that
     selected the sub-flow row in *both* surfaces would throw away the only
     answer either of them has to "which step". */
  it('stands the nearest ancestor in when the failure has no tile', async () => {
    const { result } = mount([
      step('fetch'),
      step('enrich.inner.boom', { status: 'failed', error: { message: 'boom' } }),
      step('enrich', { status: 'failed' }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    let panTo: string | null = null;
    act(() => {
      panTo = result.current.revealFailure();
    });
    // The canvas selects what it can…
    expect(panTo).toBe('enrich');
    // …and the drawer keeps the row that actually threw.
    expect(result.current.failure?.id).toBe('enrich.inner.boom');
    expect(result.current.focused?.id).toBe('enrich.inner.boom');
  });

  /* And it survives the selection that follows. Selecting `enrich` normally
     pulls the detail pane onto `enrich`'s own row (the canvas half); when
     the focus is already *inside* `enrich`, that would undo the jump one render
     after it landed. */
  it('keeps a deeper focus when the canvas selection catches up', async () => {
    const { result, rerender } = mount([
      step('fetch'),
      step('enrich.inner.boom', { status: 'failed', error: { message: 'boom' } }),
      step('enrich', { status: 'failed' }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    act(() => {
      result.current.revealFailure();
    });

    rerender({ selectedId: 'enrich' });
    expect(result.current.focused?.id).toBe('enrich.inner.boom');

    // A different step still moves it — the rule is "already inside", not
    // "never follow the canvas".
    rerender({ selectedId: 'fetch' });
    expect(result.current.focused?.id).toBe('fetch');
  });
});

/* The steps a branch decision went around, which `run_steps` records
   nothing at all for.

   Before this the tree simply omitted them and silently disagreed with the
   canvas, which *does* paint them. The verdict is not recomputed here: it is
   `run-graph`'s, the same one the tiles render, so the two surfaces cannot
   reach different conclusions about one run. */
describe('useRunTree — steps that never ran', () => {
  /** A parity branch: `check` sends everything down `true`, so `send_b` — wired
   *  to `false` — never runs and has no row. */
  const BRANCH_CANVAS = ['check', 'send_a', 'send_b', 'report'];
  const BRANCH_EDGES = [
    { id: 'e1', source: 'check', target: 'send_a', sourceHandle: 'out-true' },
    { id: 'e2', source: 'check', target: 'send_b', sourceHandle: 'out-false' },
    { id: 'e3', source: 'send_b', target: 'report' },
  ];

  function mountGraph(
    items: StepOut[],
    options: {
      canvasNodeIds?: string[];
      edges?: typeof BRANCH_EDGES;
      versionMatches?: boolean;
    } = {},
  ) {
    getRunSteps.mockResolvedValue({ items });
    return renderHook(
      () =>
        useRunTree({
          runId: 'run-1',
          live: null,
          canvasNodeIds: options.canvasNodeIds ?? BRANCH_CANVAS,
          selectedId: null,
          onSelectStep: vi.fn(),
          finished: true,
          edges: options.edges ?? BRANCH_EDGES,
          inFlight: false,
          versionMatches: options.versionMatches ?? true,
        }),
      { wrapper },
    );
  }

  /** The step rows a decided branch leaves behind: `check` succeeded and
   *  measured 2 items down `true`, 0 down `false`; `send_a` ran. */
  const DECIDED = [
    step('check', { step_index: 0, ports: { true: 2, false: 0 } }),
    step('send_a', { step_index: 1 }),
  ];

  function topLevel(result: { current: { root: unknown } }) {
    return ((result.current.root as { children?: { id: string }[] }).children ?? []).map(
      (child) => child.id,
    );
  }

  it('draws the step the branch went around, right after the step that decided', async () => {
    const { result } = mountGraph(DECIDED);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    /* Placement is deterministic and it has to be: a synthesised row has no
       `step_index`, so it cannot be left to a sort over a key it lacks. Both
       dead rows hang off `check` — it is the nearest step that actually ran
       above either of them — and they keep the canvas's own order between
       themselves. */
    expect(topLevel(result)).toEqual(['check', 'send_b', 'report', 'send_a']);
  });

  it('says which step decided against it, from the same walk the canvas paints', async () => {
    const { result } = mountGraph(DECIDED);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    const row = result.current.rows.find((visible) => visible.id === 'send_b');
    const node = (row as { node: { kind: string; skippedBecause?: string[] } }).node;
    // A separate kind, not a `step` with empty fields — nothing downstream can
    // mistake it for something that executed.
    expect(node.kind).toBe('never-ran');
    expect(node.skippedBecause).toEqual(['check']);
  });

  it('carries the verdict down a chain, so the whole dead branch is drawn', async () => {
    const { result } = mountGraph(DECIDED);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    // `report` is fed only by `send_b`, which the flow decided against.
    expect(topLevel(result)).toContain('report');
  });

  it('leaves a step stranded by a failure alone', async () => {
    /* The distinction `run-graph`'s header is about: a branch decision is the
       flow choosing, a failure downstream is a casualty. Calling the casualty
       "skipped" says the flow chose to go around it, which is the misreading
       the whole module exists to prevent. */
    const { result } = mountGraph([
      step('check', { step_index: 0, status: 'failed', error: { message: 'boom' } }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(topLevel(result)).toEqual(['check']);
  });

  it('says nothing about a step added to the draft since the run', async () => {
    // It was not skipped — it did not exist. Nothing decided against it, so
    // `run-graph` calls it idle and no row is drawn.
    const { result } = mountGraph(DECIDED, {
      canvasNodeIds: [...BRANCH_CANVAS, 'added_later'],
    });
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(topLevel(result)).not.toContain('added_later');
  });

  it('draws nothing when the run went through a different version', async () => {
    // A synthesised row describes the graph *on the canvas*; this run executed
    // something else. Omitting is honest — the header chip explains why.
    const { result } = mountGraph(DECIDED, { versionMatches: false });
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(topLevel(result)).toEqual(['check', 'send_a']);
  });

  it('draws nothing when the run contains a step this canvas has never heard of', async () => {
    // Same graph version by the numbers, a different graph in fact.
    const { result } = mountGraph([...DECIDED, step('gone', { step_index: 2 })]);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(topLevel(result)).toEqual(['check', 'send_a', 'gone']);
  });

  it('does not feed its own synthesised rows back as facts', async () => {
    /* The loop this would otherwise be: a synthesised row looks like a measured
       one, the graph drops it from the skipped set, the row vanishes, the graph
       puts it back. `canvasFacts` reads the measured tree only. */
    const { result } = mountGraph(DECIDED);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.canvasFacts.has('send_b')).toBe(false);
    expect(result.current.graph.nodes.send_b).toBe('skipped');
    // Stable across a re-render rather than oscillating.
    expect(topLevel(result)).toEqual(['check', 'send_b', 'report', 'send_a']);
  });
});

describe('useRunTree — the run\u2019s own state, on a surface with no stream', () => {
  /** `/runs/:id` renders the tree with `live: null` and the record's own truth. */
  function mountRecord(status: string, finished: boolean) {
    getRunSteps.mockResolvedValue({
      items: [step('fetch'), step('gate', { status: 'running' })],
    });
    return renderHook(
      () =>
        useRunTree({
          runId: 'run-1',
          live: null,
          canvasNodeIds: [],
          selectedId: null,
          onSelectStep: vi.fn(),
          finished,
          status: status as never,
          waitingStepId: 'gate',
        }),
      { wrapper },
    );
  }

  it('does not call a parked run finished just because nothing is streaming', async () => {
    /* Found in a browser: the page opens no stream, so the context fell to its
       `live ? … : true` branch and told a run waiting at a gate that it was a
       permanent record. "No live stream" is not "the run is over". */
    const { result } = mountRecord('awaiting_human', false);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.context.runFinished).toBe(false);
    // And the run's own word, not the tree's rollup \u2014 no row is ever
    // `awaiting_human`, so the rollup of this run says `running`.
    expect(result.current.context.runStatus).toBe('awaiting_human');
  });

  it('still reads a finished run as finished', async () => {
    const { result } = mountRecord('succeeded', true);
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.context.runFinished).toBe(true);
    expect(result.current.context.runStatus).toBe('succeeded');
  });
});

/**
 * The step panel's source, for a run this browser never streamed.
 *
 * `mount` passes `live: null` throughout this file, which is exactly the case:
 * a run reached by `?run=<id>` in a fresh tab. Before `nodeStates` the panel
 * had only `live?.nodes[…]` to read, so its status chip and run banner were
 * blank on every such run while the tiles beside them painted correctly off
 * `canvasFacts`.
 */
describe('useRunTree — nodeStates', () => {
  it('describes a step of this canvas with no stream open', async () => {
    const { result } = mount([
      step('fetch', { status: 'succeeded', duration_ms: 180, output_ref: 'ref-1' }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    const state = result.current.nodeStates.get('fetch');
    expect(state).toMatchObject({
      status: 'succeeded',
      durationMs: 180,
      outputRef: 'ref-1',
      error: null,
    });
    /* Never invented: it is a clock this browser did not run. See the memo. */
    expect(state?.startedAt).toBeNull();
  });

  it('flattens a failed step to the message the pane and the banner print', async () => {
    const { result } = mount([
      step('fetch', { status: 'failed', error: { message: 'Connection refused' } }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    expect(result.current.nodeStates.get('fetch')).toMatchObject({
      status: 'failed',
      error: 'Connection refused',
    });
  });

  it('reads where a stored failure broke off its bag, as the stream would have said it', async () => {
    const { result } = mount([
      step('fetch', {
        status: 'failed',
        error: { message: 'KeyError', line: '12', code_hash: '0a1b2c3d', field: 'code' },
      }),
    ]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    expect(result.current.nodeStates.get('fetch')).toMatchObject({
      errorLine: 12,
      errorCodeHash: '0a1b2c3d',
      errorField: 'code',
    });
  });

  it('leaves out a step that is not on this canvas', async () => {
    /* Same rule `canvasFacts` follows: a row inside a sub-flow has a path but
       no `stepId`, and the panel is only ever asked about canvas nodes. */
    const { result } = mount([step('fetch'), step('enrich.inner')]);
    await waitFor(() => expect(result.current.root).not.toBeNull());

    expect(result.current.nodeStates.has('fetch')).toBe(true);
    expect(result.current.nodeStates.has('enrich.inner')).toBe(false);
  });
});

describe('useRunTree — a crew run’s tiles', () => {
  /* A crew run writes only bookkeeping rows, none with the lead's or a
     member's id, so the tiles take their state from the crew facts. */
  it('does not leave a finished crew run’s lead and asked member idle', async () => {
    getRunSteps.mockResolvedValue({
      items: [step('crew-usage:0', { node_type: 'crew.usage' })],
    });
    const crewFacts = new Map([
      ['lead', 'succeeded' as const],
      ['member:lead:0', 'succeeded' as const],
    ]);
    const { result } = renderHook(
      () =>
        useRunTree({
          runId: 'run-1',
          live: null,
          canvasNodeIds: ['lead'],
          selectedId: null,
          onSelectStep: vi.fn(),
          finished: true,
          crewFacts,
        }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.graph.nodes.lead).toBe('succeeded');
    expect(result.current.graph.nodes['member:lead:0']).toBe('succeeded');
    // A member nobody asked stays out of the graph, and reads idle.
    expect(result.current.graph.nodes['member:lead:1']).toBeUndefined();
  });

  it('lets a step row win over a crew fact for the same tile', async () => {
    getRunSteps.mockResolvedValue({ items: [step('lead', { status: 'failed' })] });
    const { result } = renderHook(
      () =>
        useRunTree({
          runId: 'run-1',
          live: null,
          canvasNodeIds: ['lead'],
          selectedId: null,
          onSelectStep: vi.fn(),
          finished: true,
          crewFacts: new Map([['lead', 'succeeded' as const]]),
        }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.root).not.toBeNull());
    expect(result.current.graph.nodes.lead).toBe('failed');
  });
});

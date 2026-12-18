/**
 * The tile's contract, pinned. Three groups matter most, because all three are
 * rules a later change could quietly break while everything still *looks*
 * fine: constant geometry, the badge-corner assignment, and state precedence.
 *
 * jsdom computes no layout, so "constant geometry" is asserted on the declared
 * box (inline width/height) and on the absence of size-changing classes in any
 * state — the browser-side check lives in `e2e/canvas-v4-pr2.spec.ts`.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ReactFlow, ReactFlowProvider } from '@xyflow/react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CanvasActionsProvider, type CanvasActions } from './canvas-actions';
import type { CanvasNode, TamtreeNodeData } from '../convert';
import { TamtreeNode } from './TamtreeNode';
import { LABEL_COLLAPSE_ZOOM, TILE_SIZE } from './tiles';
import { DEFAULT_NODE_SETTINGS, type NodeManifest } from '../types';

const LOOP_MANIFEST: NodeManifest = {
  name: 'tamtree.loop',
  display_name: 'Loop',
  description: 'Runs another flow repeatedly.',
  category: 'Flow',
  kind: 'action',
  inputs: [{ name: 'main', type: 'main', required: true }],
  outputs: [
    { name: 'main', type: 'main', required: false },
    { name: 'failed', type: 'error', required: false },
  ],
  params: [],
};

function nodeData(overrides: Partial<TamtreeNodeData> = {}): TamtreeNodeData {
  return {
    instance: {
      id: 'each_ticket',
      type: 'tamtree.loop',
      type_version: 1,
      params: {},
      position: [0, 0],
      settings: DEFAULT_NODE_SETTINGS,
      credentials: {},
    },
    manifest: LOOP_MANIFEST,
    runStatus: 'idle',
    ...overrides,
  };
}

/** Flows to seed the `['flows']` cache with, as the listing ships them: the
 *  card reads the child's name and step count straight off the draft
 *  definition. `undefined` leaves the query unresolved, which is the
 *  "still loading" state the subtitle deliberately stays quiet through. */
type SeedFlow = { id: string; name: string; steps: number };

function renderNode(
  data: Partial<TamtreeNodeData> = {},
  selected = false,
  zoom = 1,
  seedFlows?: SeedFlow[],
  actions?: CanvasActions,
  edges: Array<{ id: string; source: string; sourceHandle: string; target: string; targetHandle: string }> = [],
) {
  const node: CanvasNode = {
    id: 'each_ticket',
    type: 'tamtree',
    position: { x: 0, y: 0 },
    width: TILE_SIZE,
    height: TILE_SIZE,
    selected,
    data: nodeData(data),
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (seedFlows) {
    client.setQueryData(['flows'], {
      items: seedFlows.map((flow) => ({
        id: flow.id,
        name: flow.name,
        step_count: flow.steps,
      })),
    });
  }
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ReactFlowProvider>
          <CanvasActionsProvider value={actions ?? {}}>
          <ReactFlow
            nodes={[node]}
            edges={edges}
            nodeTypes={{ tamtree: TamtreeNode }}
            defaultViewport={{ x: 0, y: 0, zoom }}
            minZoom={0.1}
          />
          </CanvasActionsProvider>
        </ReactFlowProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return result;
}

/** The tile itself — the element carrying `data-state`. */
const tile = (container: HTMLElement) => container.querySelector<HTMLElement>('[data-state]')!;

describe('tile geometry', () => {
  it('declares a constant 60×60 box', () => {
    const { container } = renderNode();
    const wrapper = tile(container).parentElement!;
    expect(wrapper.style.width).toBe('60px');
    expect(wrapper.style.height).toBe('60px');
  });

  /* Selection is a ring and a shadow — never a size change (also drops
     the GPU `scale()` selection used to carry). If size ever moved, every
     label line below would reflow and a whole row of tiles would shift the
     moment you clicked one. */
  it('never changes its declared box across states', () => {
    const states: Partial<TamtreeNodeData>[] = [
      {},
      { runStatus: 'running' },
      { runStatus: 'succeeded' },
      { runStatus: 'failed' },
      { lintMessage: 'a dead step' },
    ];
    for (const state of states) {
      const { container, unmount } = renderNode(state);
      const wrapper = tile(container).parentElement!;
      expect(wrapper.style.width).toBe('60px');
      expect(wrapper.style.height).toBe('60px');
      unmount();
    }
    const { container } = renderNode({}, true);
    const wrapper = tile(container).parentElement!;
    expect(wrapper.style.width).toBe('60px');
    expect(wrapper.style.height).toBe('60px');
    /* That the selected variant is the one rendered — its ring is an outline,
       which is exactly why the box does not move: an outline takes no layout
       and the border it used to repaint is still the category's. */
    expect(tile(container).className).toContain('outline:3px_solid_var(--brand)');
    expect(tile(container).className).not.toContain('scale-[1.06]');
  });

  /* Every state is a 2px edge at a low alpha — the run detail design's
     `.mn-tile`, adopted for both surfaces once the canvas prototype's literal
     1px turned out to disappear at map zoom (see `STATE_CLASS`). **Colour
     tells the states apart, never thickness**, and that is what this pins: one
     width everywhere, and nothing heavier than 2px, which is where a border
     starts competing with the glyph's own stroke. */
  it('keeps one 2px border in every state', () => {
    const states: Partial<TamtreeNodeData>[] = [
      {},
      { runStatus: 'running' },
      { runStatus: 'succeeded' },
      { runStatus: 'failed' },
      // The two absences reach the tile through the run graph, not the wire.
      { runState: 'queued' },
      { runState: 'skipped' },
    ];
    for (const state of states) {
      const { container, unmount } = renderNode(state);
      const classes = tile(container).className.split(' ');
      expect(classes, JSON.stringify(state)).toContain('border-2');
      for (const heavy of ['border-[3px]', 'border-4']) {
        expect(classes, JSON.stringify(state)).not.toContain(heavy);
      }
      unmount();
    }
    const { container } = renderNode({}, true);
    expect(tile(container).className.split(' ')).toContain('border-2');
  });
});

describe('badge corners', () => {
  /* The corner law changed — status moved to top-right (a small dot,
     per the mock) and lint moved down to bottom-right to make room for it.
     Pinned stays top-left, now at the mock's 22px/radius-7 geometry. */
  it('puts pinned top-left, run status top-right and lint bottom-right', () => {
    const { container } = renderNode({
      pinned: true,
      lintMessage: 'this step is unreachable',
      runStatus: 'succeeded',
    });
    const pin = screen.getByLabelText('Pinned');
    const lint = screen.getByRole('alert');
    const status = screen.getByLabelText('Done');
    expect(pin.className).toContain('-left-[9px]');
    expect(pin.className).toContain('-top-[9px]');
    // 19px with a glyph, so it sits 6px out rather than 4 — same corner.
    expect(status.className).toContain('-right-[6px]');
    expect(status.className).toContain('-top-[6px]');
    expect(lint.className.split(' ')).toContain('right-[4px]');
    expect(lint.className.split(' ')).toContain('bottom-[4px]');
    expect(lint.className).not.toContain('border-page');
    expect(lint.className).not.toContain('rounded-full');
    expect(lint.className).not.toContain('bg-warn');
    // No note on this instance, so bottom-left stays empty.
    expect(within(tile(container)).queryByLabelText(/^Note:/)).toBeNull();
  });

  /* Status dots keep a native `title` because their label is one word
     (Ready / Done / Failed). Lint copy is a sentence, so the rich
     bubble is the only hover surface — a native `title` on the same
     element would fire a second OS tooltip on top of it. */
  it('opens a tooltip bubble with the lint message on hover and focus', () => {
    renderNode({ lintMessage: 'this step is unreachable' });
    const lint = screen.getByRole('alert');
    expect(lint).not.toHaveAttribute('title');
    const bubble = screen.getByRole('tooltip');
    expect(bubble.textContent).toBe('this step is unreachable');
    expect(bubble.className).toContain('opacity-0');

    fireEvent.mouseEnter(lint);
    expect(bubble.className).toContain('opacity-100');
    fireEvent.mouseLeave(lint);
    expect(bubble.className).toContain('opacity-0');

    fireEvent.focus(lint);
    expect(bubble.className).toContain('opacity-100');
    fireEvent.blur(lint);
    expect(bubble.className).toContain('opacity-0');
  });

  /* The run panel's hovered row rings its step. */
  it('rings the step whose run-plan row is hovered', () => {
    const ringed = renderNode({ planHover: true });
    expect(screen.getByTestId('plan-hover-ring')).toBeInTheDocument();
    ringed.unmount();

    renderNode();
    expect(screen.queryByTestId('plan-hover-ring')).toBeNull();
  });

  /* The note badge fills the bottom-left corner the header long reserved
     for it — only when `instance.note` is non-empty. */
  it('shows a note badge bottom-left when the step has a note', () => {
    const withNote = renderNode({
      instance: { ...nodeData().instance, note: 'ask finance before changing the threshold' },
    });
    const note = screen.getByLabelText('Note: ask finance before changing the threshold');
    expect(note.className).toContain('-left-[9px]');
    expect(note.className).toContain('-bottom-[7px]');
    withNote.unmount();

    renderNode({ instance: { ...nodeData().instance, note: null } });
    expect(screen.queryByLabelText(/^Note:/)).toBeNull();
  });

  it('shows exactly one run-status badge at a time', () => {
    const { container, unmount } = renderNode({ runStatus: 'running' });
    expect(screen.getByLabelText('Running')).toBeInTheDocument();
    expect(screen.queryByLabelText('Done')).toBeNull();
    expect(screen.queryByLabelText('Failed')).toBeNull();
    expect(container).toBeTruthy();
    unmount();

    renderNode({ runStatus: 'failed' });
    expect(screen.getByLabelText('Failed')).toBeInTheDocument();
    expect(screen.queryByLabelText('Running')).toBeNull();
  });
});

describe('state precedence', () => {
  /* running > errored > selected > succeeded > hover > idle.
     The ordering is the point: a step that failed while selected reads as
     failed, because selection is information you already have. Lint never
     owns the border — green/red run outcomes still override the category
     ink; an idle flagged tile stays idle. */
  it('resolves each conflict in favour of the more urgent state', () => {
    const cases: [Partial<TamtreeNodeData>, boolean, string][] = [
      [{ runStatus: 'running', lintMessage: 'x' }, true, 'running'],
      [{ runStatus: 'failed', lintMessage: 'x' }, true, 'errored'],
      [{ runStatus: 'succeeded', lintMessage: 'x' }, false, 'succeeded'],
      [{ lintMessage: 'x' }, true, 'selected'],
      [{ lintMessage: 'x' }, false, 'idle'],
      [{ runStatus: 'succeeded' }, true, 'selected'],
      [{ runStatus: 'succeeded' }, false, 'succeeded'],
      [{}, false, 'idle'],
    ];
    for (const [data, selected, expected] of cases) {
      const { container, unmount } = renderNode(data, selected);
      expect(tile(container).dataset.state, expected).toBe(expected);
      unmount();
    }
  });

  /* answered 2026-08-17. The bug this closes: brand meant *running* and
     *selected* at once, so clicking the step that was running — the one moment
     you most need the two apart — was the one moment the tile could not tell
     you. Running took the blue `RunChip` already uses for it; brand stayed with
     selection, which is the closest thing on a canvas to an action. */
  it('tells running and selected apart', () => {
    const running = renderNode({ runState: 'running' }, true);
    expect(tile(running.container).dataset.state).toBe('running');
    expect(tile(running.container).className).toContain('border-running');
    expect(tile(running.container).className).not.toContain('border-brand');
    running.unmount();

    /* Selection is a ring *outside* the tile now, not a repaint of its border
       — both prototypes draw it that way, and a selected Trigger that stopped
       being green was the tell. */
    const selected = renderNode({}, true);
    expect(tile(selected.container).dataset.state).toBe('selected');
    expect(tile(selected.container).className).toContain('outline:3px_solid_var(--brand)');
    expect(tile(selected.container).className).not.toContain('border-brand');
    selected.unmount();
  });

  /* The two states no single step can report about itself. `queued` and
     `skipped` come from `run-graph.ts`'s whole-graph verdict, which is why
     they arrive as `runState` rather than `runStatus`. Both sit *below*
     selection — they are exactly the states you click a tile to ask about, so
     the selection ring has to survive them, whereas an outcome is a fact worth
     interrupting a selection to show. */
  it('draws queued and skipped, and lets selection outrank both', () => {
    const queued = renderNode({ runState: 'queued' });
    expect(tile(queued.container).dataset.state).toBe('queued');
    expect(tile(queued.container).className).toContain('border-dashed');
    queued.unmount();

    const skipped = renderNode({ runState: 'skipped' });
    expect(tile(skipped.container).dataset.state).toBe('skipped');
    expect(tile(skipped.container).className).toContain('border-dashed');
    expect(screen.getByLabelText(/^Skipped/)).toBeInTheDocument();
    skipped.unmount();

    const both = renderNode({ runState: 'skipped' }, true);
    expect(tile(both.container).dataset.state).toBe('selected');
    both.unmount();
  });

  /* The badge's job is to carry the outcome as a *glyph*, so the
     three run outcomes are not separated by hue alone. An earlier design dropped the glyph
     because a stroked lucide icon stopped reading at 11px; text does not. */
  it('spells each outcome out rather than relying on colour', () => {
    const succeeded = renderNode({ runState: 'succeeded' });
    expect(screen.getByLabelText('Done').textContent).toBe('✓');
    succeeded.unmount();

    const failed = renderNode({ runState: 'failed' });
    expect(screen.getByLabelText('Failed').textContent).toBe('!');
    failed.unmount();

    // Queued is the one run state with no badge: the dashed tile already says
    // "not yet", and a marker on every step ahead of the frontier would turn a
    // running canvas into a wall of them.
    const queued = renderNode({ runState: 'queued' });
    expect(within(tile(queued.container)).queryByRole('status')).toBeNull();
    queued.unmount();
  });

  /* The fallback that keeps every other caller working: no graph verdict (a
     synthetic node, a test, a canvas with no run) means the tile reads the
     wire's own status, which is exactly what it did before. */
  it('falls back to the wire when the graph has said nothing', () => {
    const { container } = renderNode({ runStatus: 'failed' });
    expect(tile(container).dataset.state).toBe('errored');
  });

  /* A tile whose stream is gone keeps what it knows and stops animating
     it. The border still says "this was running" — that is the last honest
     thing we were told — but the halo and the elapsed clock are both claims
     about *right now*, and a clock counting up off a dead connection is stale
     state literally generating new numbers. */
  it('freezes a running tile when the stream is gone, without forgetting it', () => {
    const live = renderNode({ runState: 'running', runStatus: 'running', startedAt: Date.now() });
    expect(tile(live.container).className).toContain('tamtree-tile-running');
    live.unmount();

    const stale = renderNode({
      runState: 'running',
      runStatus: 'running',
      startedAt: Date.now(),
      runStale: true,
    });
    expect(tile(stale.container).dataset.state).toBe('running');
    expect(tile(stale.container).className).toContain('border-running');
    expect(tile(stale.container).className).not.toContain('tamtree-tile-running');
    expect(screen.queryByLabelText(/^Running for/)).toBeNull();
    stale.unmount();
  });

  it('says a step ran as a dry run with a glowing shield, and only then', () => {
    const real = renderNode({ runState: 'succeeded', runStatus: 'succeeded' });
    expect(screen.queryByTestId('tile-dry-run')).toBeNull();
    real.unmount();

    renderNode({ runState: 'succeeded', runStatus: 'succeeded', runDryRun: true });
    const chip = screen.getByTestId('tile-dry-run');
    expect(chip).toHaveAccessibleName('Ran as a dry run: nothing was sent');
    expect(chip).toHaveTextContent('Dry run');
    expect(chip.querySelector('svg')!.getAttribute('class')).toContain('tamtree-dry-run-glow');
  });

  it('keeps the category border when linted, and still paints run outcomes', () => {
    const idle = renderNode({ lintMessage: 'x' });
    // The hairline is the category ink at 30%, so `currentColor` is what the
    // assertion has to look for — `border-current` was the 2px full-ink era.
    expect(tile(idle.container).className).toContain('currentColor_30%');
    expect(tile(idle.container).className).not.toContain('border-warn');
    idle.unmount();

    const failed = renderNode({ runStatus: 'failed', lintMessage: 'x' });
    expect(tile(failed.container).className).toContain('border-danger');
    failed.unmount();

    const succeeded = renderNode({ runStatus: 'succeeded', lintMessage: 'x' });
    expect(tile(succeeded.container).className).toContain('var(--good)_38%');
    succeeded.unmount();
  });
});

describe('the label pill', () => {
  /* Three "Set Fields" steps are told apart only by their ids, and ids are
     what expressions reference — so the pill names the instance and the icon
     carries the type. */
  it('names the instance, and the tooltip names the type', () => {
    const { container } = renderNode();
    expect(screen.getByText('each_ticket')).toBeInTheDocument();
    expect(tile(container).title).toBe('Loop · each_ticket');
  });

  it('falls back to the raw type when the manifest is missing', () => {
    const { container } = renderNode({ manifest: undefined });
    expect(tile(container).title).toBe('tamtree.loop · each_ticket');
  });
});

describe('tags', () => {
  function loopWith(params: Record<string, unknown>) {
    return renderNode({
      instance: { ...nodeData().instance, params },
    });
  }

  /* Tags no longer render as separate chips — they fold into the one
     quiet meta line under the name, joined ' · '. */
  it('renders derived tags under the name, joined into the meta line', () => {
    loopWith({ mode: 'batch', batch_size: 25 });
    expect(screen.getByText('batch · batch 25')).toBeInTheDocument();
  });

  it('folds the remainder into a trailing +N, listing the rest in the title', () => {
    loopWith({ mode: 'batch', batch_size: 25, max_iterations: 100 });
    const meta = screen.getByText('batch · batch 25 · +1');
    expect(meta.title).toBe('batch · batch 25 · max 100');
  });

  it('renders no tag strip at all when nothing is derived', () => {
    loopWith({});
    expect(screen.queryByText('batch')).toBeNull();
  });
});

describe('the failure surface', () => {
  /* A red tile that won't say what went wrong is the worst version of an
     error state, and a tooltip is the worst place to say it. */
  it('states the reason on the canvas and links to the trace', () => {
    renderNode({ runStatus: 'failed', runError: 'Missing field: ticket.email', runId: 'run-9' });
    expect(screen.getByText('Missing field: ticket.email')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Open trace/ })).toHaveAttribute('href', '/runs/run-9');
  });

  it('shows no chip when the worker blamed no node', () => {
    renderNode({ runStatus: 'failed', runId: 'run-9' });
    expect(screen.queryByRole('link', { name: /Open trace/ })).toBeNull();
    // The tile still reads as failed — the badge and border carry that.
    expect(screen.getByLabelText('Failed')).toBeInTheDocument();
  });
});

describe('signals carried over from the old card', () => {
  it('keeps the knowledge subtitle, the lint message and the trigger dot', () => {
    renderNode({
      lintMessage: 'this step is unreachable',
      health: {
        trigger_id: 't1',
        kind: 'schedule',
        node_id: 'each_ticket',
        enabled: true,
        last_fire_at: new Date().toISOString(),
        last_status: 'error',
        last_error: 'the endpoint could not be reached',
        fired_count: 1,
        filtered_count: 0,
        next_fire_at: null,
        last_sample: null,
      },
    });
    expect(screen.getByRole('alert')).toHaveAttribute(
      'aria-label',
      'this step is unreachable',
    );
    expect(screen.getByRole('alert')).not.toHaveAttribute('title');
    expect(screen.getByLabelText(/^Trigger:/)).toBeInTheDocument();
  });

  it('does not label multi-output data ports near the tile', () => {
    const { container } = renderNode();
    // Loop declares two outputs (main/failed). An earlier design named both beside the
    // tile; the current one removes that — the mid-edge chip (DataEdge's `portLabel`)
    // already carries the same text once the port is wired, so the near-tile
    // copy was a duplicate. Multi-output data ports render unlabeled now.
    expect(within(container).queryByText('main')).not.toBeInTheDocument();
    expect(within(container).queryByText('failed')).not.toBeInTheDocument();
  });

  /* The prototype draws no ports and starts every connection at the tile's own
     edge. Both halves matter and they are separate mechanisms: the dot is
     hidden by class, and the *anchor* is moved by the inline offset — an edge
     drawn from a hidden-but-still-standing-off port would leave a 10px gap
     between the step and its own connection, which is the visible half of the
     complaint this answers. */
  it('sits its data ports flush with the tile edge, and hides them at rest', () => {
    const { container } = renderNode();
    const left = container.querySelector<HTMLElement>('.react-flow__handle-left')!;
    const right = container.querySelector<HTMLElement>('.react-flow__handle-right')!;
    for (const port of [left, right]) {
      expect(port.classList.contains('tamtree-port')).toBe(true);
      // Half of the 11px dot on each side of the border, so its centre — which
      // is where React Flow anchors the edge — lands exactly on the tile edge.
      expect(port.style.width).toBe('11px');
    }
    expect(left.style.left).toBe('-5.5px');
    expect(right.style.right).toBe('-5.5px');
  });
});

describe('zoomed out', () => {
  /* Below the threshold the pill's 12px text is unreadable, and a canvas of
     unreadable pills is worse than a canvas of icons — at that zoom you are
     looking at the *shape* of the workflow, which the tiles carry alone. */
  it('collapses the pill to a single letter and drops the trimmings', () => {
    renderNode({ instance: { ...nodeData().instance, params: { mode: 'batch', batch_size: 25 } } }, false, 0.4);
    expect(screen.getByText('e')).toBeInTheDocument();
    expect(screen.queryByText('each_ticket')).toBeNull();
    expect(screen.queryByText('batch')).toBeNull();
  });

  it('keeps the full name just above the threshold', () => {
    renderNode({}, false, LABEL_COLLAPSE_ZOOM + 0.01);
    expect(screen.getByText('each_ticket')).toBeInTheDocument();
  });
});

describe('child-flow subtitle (workflow-v3)', () => {
  const loop = (params: Record<string, unknown>) => nodeData({
    instance: { ...nodeData().instance, params },
  });

  it('names the flow a Loop runs, and how big it is', async () => {
    // Until phase 2 the child's name was not on the canvas at all — a Loop was
    // an anonymous tile whose only tell was its own step id.
    renderNode(loop({ flow_id: 'flow-1' }), false, 1, [
      { id: 'flow-1', name: 'Enrich leads', steps: 7 },
    ]);
    expect(await screen.findByText('Enrich leads · 7 steps')).toBeTruthy();
  });

  it('flags a dangling reference in danger tone', async () => {
    // The flow is gone and the step will fail when it runs; the canvas is
    // where somebody notices before it does.
    renderNode(loop({ flow_id: 'deleted' }), false, 1, [
      { id: 'flow-1', name: 'Enrich leads', steps: 7 },
    ]);
    const pill = await screen.findByText('missing flow');
    expect(pill.className).toContain('text-danger-ink');
  });

  it('says nothing while the listing is still loading', () => {
    // No seed — the query never resolves, and a placeholder that flickers on
    // every open costs more than the category it replaced.
    renderNode(loop({ flow_id: 'flow-1' }));
    expect(screen.queryByText(/Enrich leads/)).toBeNull();
    expect(screen.queryByText('missing flow')).toBeNull();
  });

  it('hides the pill below the label-collapse zoom, like the others', async () => {
    const { container } = renderNode(loop({ flow_id: 'flow-1' }), false, LABEL_COLLAPSE_ZOOM - 0.05, [
      { id: 'flow-1', name: 'Enrich leads', steps: 7 },
    ]);
    expect(within(container).queryByText('Enrich leads · 7 steps')).toBeNull();
  });
});

/* The trailing `+` (phase 4 follow-on). Adding a step is `+`-driven since,
   but every `+` was a *global* one whose anchor was whatever happened to
   be selected — a guess on a canvas with a branch. */
describe('the trailing +', () => {
  it('adds after the step it belongs to, not after the selection', () => {
    const onAddAfter = vi.fn();
    renderNode({}, true, 1, undefined, { onAddAfter });
    fireEvent.click(screen.getByRole('button', { name: /Add a step after each_ticket/ }));
    expect(onAddAfter).toHaveBeenCalledWith('each_ticket');
  });

  it('is absent when the canvas offers no add action (a read-only render)', () => {
    renderNode({}, true);
    expect(screen.queryByTestId('add-after')).toBeNull();
  });

  it('is absent on a step with no main output — every choice would fail to wire', () => {
    const noOutputs = { ...LOOP_MANIFEST, outputs: [] };
    renderNode({ manifest: noOutputs }, true, 1, undefined, { onAddAfter: vi.fn() });
    expect(screen.queryByTestId('add-after')).toBeNull();
  });

  it('carries the counter-scale so it stays tappable at low zoom', () => {
    renderNode({}, true, 0.65, undefined, { onAddAfter: vi.fn() });
    const plus = screen.getByTestId('add-after');
    expect(plus.className).toContain('canvas-counter');
    expect(plus.style.getPropertyValue('--canvas-counter')).toBe(String(1 / 0.65));
  });

  it('stands off the output port on a stub, so the two read as two controls', () => {
    renderNode({}, true, 1, undefined, { onAddAfter: vi.fn() });
    const stub = screen.getByTestId('add-after-stub');
    const plus = screen.getByTestId('add-after');
    // Decoration only: never announced, and never in the way of a port drag.
    expect(stub.getAttribute('aria-hidden')).toBe('true');
    expect(stub.className).toContain('pointer-events-none');
    // The stub ends exactly where the `+` begins.
    const stubEnd = parseFloat(stub.style.left) + parseFloat(stub.style.width);
    expect(stubEnd).toBe(parseFloat(plus.style.left));
  });

  it('draws no stub where there is no trailing +', () => {
    renderNode({}, true);
    expect(screen.queryByTestId('add-after-stub')).toBeNull();
  });

  it('is absent once the step already has somewhere to go', () => {
    // `appendAfter` (what this button calls) always *adds* an edge from
    // `main` rather than rerouting an existing one — so once a `main`
    // connection exists, this button and the mid-edge insert `+` on that
    // same connection would imply the same "continue the chain" action while
    // doing two different ones (fan out vs. splice). Gated to true dead ends.
    renderNode({}, true, 1, undefined, { onAddAfter: vi.fn() }, [
      {
        id: 'e1',
        source: 'each_ticket',
        sourceHandle: 'out-main',
        target: 'downstream',
        targetHandle: 'in-main',
      },
    ]);
    expect(screen.queryByTestId('add-after')).toBeNull();
  });
});

/* The per-step last-run telemetry pill. Read-only history, so it must
   never appear while the session's own run owns this tile, must respect the
   same zoom threshold as every other label-stack element, and is
   selection-driven first — a mouse hover is only ever an accelerator. */
describe('last-run telemetry', () => {
  const lastRun = { label: 'ran 2m ago · 180 ms · $0.002', tone: 'normal' as const };

  it('shows at full opacity once selected', () => {
    renderNode({ lastRun }, true);
    const pill = screen.getByText(lastRun.label);
    expect(pill.className).toContain('opacity-100');
  });

  it('is present but only a hover accelerator away when not selected', () => {
    renderNode({ lastRun }, false);
    const pill = screen.getByText(lastRun.label);
    expect(pill.className).toContain('opacity-0');
    expect(pill.className).toContain('group-hover:opacity-100');
  });

  it('renders nothing for a node the run never reached', () => {
    renderNode({ lastRun: null }, true);
    expect(screen.queryByText(/ago/)).toBeNull();
  });

  it('collapses below the label-collapse zoom, like the others', () => {
    renderNode({ lastRun }, true, LABEL_COLLAPSE_ZOOM - 0.05);
    expect(screen.queryByText(lastRun.label)).toBeNull();
  });

  it('is suppressed while this session is actively running the step', () => {
    renderNode({ lastRun, runStatus: 'running' }, true);
    expect(screen.queryByText(lastRun.label)).toBeNull();
  });

  it('returns once the step is no longer running', () => {
    renderNode({ lastRun, runStatus: 'succeeded' }, true);
    expect(screen.getByText(lastRun.label)).toBeInTheDocument();
  });

  it('reads a failed last step in danger tone', () => {
    renderNode({ lastRun: { label: 'failed 2m ago · 180 ms', tone: 'danger' } }, true);
    const pill = screen.getByText('failed 2m ago · 180 ms');
    expect(pill.className).toContain('text-danger-ink');
  });
});

/* The ticking elapsed pill — "1.2 s", live, while the step actually runs.
   Unlike the history pill this one is not selection-gated: a run in
   progress is the moment the canvas is meant to be watched. */
describe('ticking elapsed', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('ticks once a second while the step is running', () => {
    const t0 = Date.now();
    renderNode({ runStatus: 'running', startedAt: t0 });
    expect(screen.getByText('0 ms')).toBeInTheDocument();

    // The interval fires *at* each 1s mark, not continuously — one tick
    // inside an 1800ms window lands the clock at the 1000ms mark it fired on.
    act(() => vi.advanceTimersByTime(1_800));
    expect(screen.getByText('1.0 s')).toBeInTheDocument();

    act(() => vi.advanceTimersByTime(1_000));
    expect(screen.getByText('2.0 s')).toBeInTheDocument();
  });

  it('renders nothing when the step has no startedAt', () => {
    renderNode({ runStatus: 'running', startedAt: null });
    expect(screen.queryByLabelText(/^Running for/)).toBeNull();
  });

  it('is absent once the step is no longer running', () => {
    renderNode({ runStatus: 'succeeded', startedAt: Date.now() - 5_000 });
    expect(screen.queryByLabelText(/^Running for/)).toBeNull();
  });

  it('collapses below the label-collapse zoom, like the others', () => {
    renderNode({ runStatus: 'running', startedAt: Date.now() }, false, LABEL_COLLAPSE_ZOOM - 0.05);
    expect(screen.queryByLabelText(/^Running for/)).toBeNull();
  });
});

/* The two affordances that answer "how do I open this step?" without
   knowing about double-click, and the rename that only edit mode offers. */
describe('the edit affordances', () => {
  it('draws no pencil when the canvas offers no way to open a panel', () => {
    // A tile outside a canvas — a member preview, a test — must not sprout a
    // button that goes nowhere.
    renderNode();
    expect(screen.queryByTestId('node-edit')).toBeNull();
  });

  it('opens the step it is drawn on, not the selection', () => {
    const onEditNode = vi.fn();
    renderNode({}, false, 1, undefined, { onEditNode });
    fireEvent.click(screen.getByTestId('node-edit'));
    expect(onEditNode).toHaveBeenCalledWith('each_ticket');
  });

  it('is quiet until hovered, and lit while selected', () => {
    const { unmount } = renderNode({}, false, 1, undefined, { onEditNode: vi.fn() });
    // The same reveal the last-run line uses: a tablet's tap selects, a mouse
    // can also just hover.
    expect(screen.getByTestId('node-edit').className).toContain('group-hover:opacity-100');
    expect(screen.getByTestId('node-edit').className).toContain('opacity-0');
    unmount();

    renderNode({}, true, 1, undefined, { onEditNode: vi.fn() });
    expect(screen.getByTestId('node-edit').className).toContain('opacity-100');
    expect(screen.getByTestId('node-edit').className).not.toContain('opacity-0');
  });

  it('hangs off the tile’s outer top-left corner', () => {
    /* Moved there 2026-08-22. In the meta row it read as part of the *label*,
       and on a child-flow step it shared the row with the Expand pill and had
       to be pulled out of the flow to stop shoving that pill 15px off centre.
       On the corner it belongs to the tile, which is what it acts on. */
    renderNode({}, false, 1, undefined, { onEditNode: vi.fn() });
    const pencil = screen.getByTestId('node-edit');
    expect(pencil.className).toContain('absolute');
    expect(pencil.className).toContain('rounded-full');
    expect(pencil.style.left).toBe('-10px');
    expect(pencil.style.top).toBe('-10px');
  });

  it('steps along the top edge when the pinned badge has that corner', () => {
    /* A control must not cover a state. The pinned badge sits at
       `-left-[9px] -top-[9px]`, so on a pinned step the pencil moves along
       rather than sitting on top of it. */
    renderNode({ pinned: true }, false, 1, undefined, { onEditNode: vi.fn() });
    const pencil = screen.getByTestId('node-edit');
    expect(pencil.style.left).toBe('16px');
    expect(pencil.style.top).toBe('-10px');
  });

  it('leaves the Expand pill alone in the meta row, dead centre', () => {
    // The pill was the reason the old placement needed an escape hatch; with
    // the pencil gone from that row it is simply the only thing in it.
    renderNode(
      { instance: { ...nodeData().instance, params: { flow_id: 'child-1' } },
        expansion: { expanded: false, onToggle: () => {} } },
      false,
      1,
      [{ id: 'child-1', name: 'Enrich', steps: 7 }],
      { onEditNode: vi.fn() },
    );
    expect(screen.getByTestId('subflow-expand').className).not.toContain('absolute');
  });

  it('hides with every other label below the collapse zoom', () => {
    renderNode({}, true, LABEL_COLLAPSE_ZOOM - 0.05, undefined, { onEditNode: vi.fn() });
    expect(screen.queryByTestId('node-edit')).toBeNull();
  });

  it('draws the name as plain text, with no way to start a rename from it', () => {
    /* The tile's inline rename went with edit mode (2026-08-22). It was that
       mode's only real content, and it was only ever safe *because* of the
       mode: a name that turns into an input under a click makes every mis-aimed
       click on a busy canvas start a rename. Renaming lives in the step panel's
       header, which is where you are when you are naming a step. */
    renderNode({}, false, 1, undefined, { onEditNode: vi.fn() });
    fireEvent.click(screen.getByText('each_ticket'));
    expect(screen.queryByLabelText('Rename each_ticket')).toBeNull();
    expect(screen.getByText('each_ticket').tagName).toBe('SPAN');
  });
});

/* The layered frame. It is what a child-flow step gains in exchange for
   double-click, which now opens its panel like every other node's: "there is a
   workflow inside me" is said by the shape instead of by a gesture. */
describe('the child-flow layered frame', () => {
  const CHILD = [{ id: 'child-1', name: 'Enrich', steps: 7 }];

  function withChild(type: string, params: Record<string, unknown>) {
    return nodeData({ instance: { ...nodeData().instance, type, params } });
  }

  it.each([
    ['tamtree.loop', { flow_id: 'child-1' }],
    ['tamtree.subworkflow', { flow_id: 'child-1' }],
    // Crew keeps its reference under a different param name; the rule has to
    // fire on all three or it reads as a bug on whichever two it skips.
    ['tamtree.crew', { crew_flow_id: 'child-1' }],
  ])('draws the stack on a %s step', async (type, params) => {
    renderNode(withChild(type, params), false, 1, CHILD);
    expect(await screen.findByTestId('child-flow-stack')).toBeInTheDocument();
  });

  it('draws nothing on a plain step', () => {
    renderNode(withChild('tamtree.set', {}), false, 1, CHILD);
    expect(screen.queryByTestId('child-flow-stack')).toBeNull();
  });

  it('draws nothing on a step with no child chosen yet', () => {
    renderNode(withChild('tamtree.loop', {}), false, 1, CHILD);
    expect(screen.queryByTestId('child-flow-stack')).toBeNull();
  });

  it('draws nothing around a dangling reference', async () => {
    /* The missing flow already speaks up in danger tone. Drawing a container
       around nothing would contradict it. */
    renderNode(withChild('tamtree.loop', { flow_id: 'gone' }), false, 1, CHILD);
    expect(await screen.findByText(/missing flow/)).toBeInTheDocument();
    expect(screen.queryByTestId('child-flow-stack')).toBeNull();
  });

  it('survives the label-collapse zoom, unlike every other adornment', async () => {
    /* Down there you are reading the *shape* of the workflow, which is exactly
       where a loop must not look like a plain step. */
    renderNode(withChild('tamtree.loop', { flow_id: 'child-1' }), false, LABEL_COLLAPSE_ZOOM - 0.05, CHILD);
    expect(await screen.findByTestId('child-flow-stack')).toBeInTheDocument();
    expect(screen.queryByTestId('subflow-expand')).toBeNull();
  });

  it('never takes a click meant for the tile', async () => {
    renderNode(withChild('tamtree.loop', { flow_id: 'child-1' }), false, 1, CHILD);
    const stack = await screen.findByTestId('child-flow-stack');
    expect(stack.className).toContain('pointer-events-none');
    expect(stack).toHaveAttribute('aria-hidden');
  });
});

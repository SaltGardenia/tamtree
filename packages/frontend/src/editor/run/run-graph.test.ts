import { describe, expect, it } from 'vitest';

import { portOf, runGraph, type NodeRunFact, type RunGraphEdge } from './run-graph';
import type { RunStatus } from '../types';

const fact = (status: RunStatus, ports?: Record<string, number>): NodeRunFact => ({ status, ports });

const facts = (entries: Record<string, NodeRunFact>) => new Map(Object.entries(entries));

/** `a → b → c`, plus an If at `b` with two branches when `branched`. */
const chain: RunGraphEdge[] = [
  { id: 'a-b', source: 'a', target: 'b' },
  { id: 'b-c', source: 'b', target: 'c' },
];

const branch: RunGraphEdge[] = [
  { id: 'a-if', source: 'a', target: 'if' },
  { id: 'if-yes', source: 'if', target: 'yes', sourceHandle: 'out-true' },
  { id: 'if-no', source: 'if', target: 'no', sourceHandle: 'out-false' },
  { id: 'yes-end', source: 'yes', target: 'end' },
  { id: 'no-end', source: 'no', target: 'end' },
];

describe('portOf', () => {
  it('strips the handle prefix and defaults to main', () => {
    expect(portOf('out-true')).toBe('true');
    expect(portOf('true')).toBe('true');
    expect(portOf(null)).toBe('main');
    expect(portOf(undefined)).toBe('main');
  });
});

describe('runGraph — a gate is parked', () => {
  it('paints the parked node waiting, and only that node', () => {
    // The engine records the gate's step as `running` for the whole wait, so
    // without this the tile that has stopped is the one that spins.
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded'), b: fact('running'), c: fact('running') }),
      inFlight: true,
      waitingNodeId: 'b',
    });
    expect(graph.nodes).toEqual({ a: 'succeeded', b: 'waiting', c: 'running' });
  });

  it('says nothing new when no gate is parked', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b'],
      edges: chain,
      facts: facts({ a: fact('succeeded'), b: fact('running') }),
      inFlight: true,
    });
    expect(graph.nodes.b).toBe('running');
  });
});

describe('runGraph — no run', () => {
  it('is idle everywhere when there are no facts at all', () => {
    const graph = runGraph({ nodeIds: ['a', 'b', 'c'], edges: chain, facts: undefined, inFlight: false });
    expect(graph.nodes).toEqual({ a: 'idle', b: 'idle', c: 'idle' });
    expect(graph.edges['a-b']).toEqual({ state: 'idle' });
  });

  /* An empty map is not the same as no map only while a run is in flight: a
     run that has started but emitted nothing yet has everything queued. */
  it('queues every step of a run that has started but reported nothing', () => {
    const graph = runGraph({ nodeIds: ['a', 'b', 'c'], edges: chain, facts: facts({}), inFlight: true });
    expect(graph.nodes).toEqual({ a: 'queued', b: 'queued', c: 'queued' });
  });

  it('treats an empty map as no run once nothing is in flight', () => {
    const graph = runGraph({ nodeIds: ['a', 'b'], edges: chain, facts: facts({}), inFlight: false });
    expect(graph.nodes).toEqual({ a: 'idle', b: 'idle' });
  });
});

describe('runGraph — measured steps', () => {
  it('reports what the wire said', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded'), b: fact('running'), c: fact('failed') }),
      inFlight: true,
    });
    expect(graph.nodes).toEqual({ a: 'succeeded', b: 'running', c: 'failed' });
  });

  it('reads stale as saying nothing about a run', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b'],
      edges: chain,
      facts: facts({ a: fact('stale') }),
      inFlight: false,
    });
    expect(graph.nodes.a).toBe('idle');
  });
});

describe('runGraph — queued', () => {
  it('queues the steps ahead of a running frontier', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded', { main: 3 }), b: fact('running') }),
      inFlight: true,
    });
    expect(graph.nodes.c).toBe('queued');
  });

  /* "Will run, hasn't" is a claim only a live run can make. Once the run is
     over, a step that never ran is not queued — it is simply a step with no
     run to report, which is exactly what idle means. */
  it('does not queue anything once the run is over', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded', { main: 3 }), b: fact('succeeded', { main: 3 }) }),
      inFlight: false,
    });
    // `c`'s only feed carried 3 items and it still never ran — nothing decided
    // against it, so there is nothing to say.
    expect(graph.nodes.c).toBe('idle');
  });
});

describe('runGraph — the branch not taken, measured', () => {
  const measured = facts({
    a: fact('succeeded', { main: 5 }),
    if: fact('succeeded', { true: 2, false: 0 }),
    yes: fact('succeeded', { main: 2 }),
  });

  it('skips the tile a zero-count port feeds', () => {
    const graph = runGraph({ nodeIds: ['a', 'if', 'yes', 'no', 'end'], edges: branch, facts: measured, inFlight: false });
    expect(graph.nodes.no).toBe('skipped');
    expect(graph.nodes.yes).toBe('succeeded');
  });

  it('names the edges: taken, skipped, and the counts behind both', () => {
    const graph = runGraph({ nodeIds: ['a', 'if', 'yes', 'no', 'end'], edges: branch, facts: measured, inFlight: false });
    expect(graph.edges['if-yes']).toEqual({ state: 'taken', count: 2 });
    expect(graph.edges['if-no']).toEqual({ state: 'skipped', count: 0 });
  });

  /* The port is measured the moment the source finishes, so a branch is known
     to be dead before the step it feeds would have run — no waiting for the
     run to end to draw it. */
  it('knows a branch is dead mid-run', () => {
    const graph = runGraph({
      nodeIds: ['a', 'if', 'yes', 'no', 'end'],
      edges: branch,
      facts: facts({ a: fact('succeeded', { main: 5 }), if: fact('succeeded', { true: 2, false: 0 }) }),
      inFlight: true,
    });
    expect(graph.nodes.no).toBe('skipped');
    expect(graph.nodes.yes).toBe('queued');
  });

  it('propagates a pruned branch downstream', () => {
    const graph = runGraph({
      nodeIds: ['a', 'if', 'yes', 'no', 'tail'],
      edges: [...branch.slice(0, 3), { id: 'no-tail', source: 'no', target: 'tail' }],
      facts: measured,
      inFlight: false,
    });
    expect(graph.nodes.tail).toBe('skipped');
    expect(graph.edges['no-tail']).toEqual({ state: 'skipped' });
  });

  /* A merge is not skipped just because one of its two feeds was. `end` is
     reached by the branch that *was* taken, so it stays a live step. */
  it('leaves a join alone when any feed survives', () => {
    const graph = runGraph({ nodeIds: ['a', 'if', 'yes', 'no', 'end'], edges: branch, facts: measured, inFlight: true });
    expect(graph.nodes.end).toBe('queued');
  });

  /* A port present in the map with a count is measured; a port *missing* from
     a present map is a measured zero, because the engine derives `ports` from
     the same dict it prunes with. */
  it('reads a missing port in a present map as a measured zero', () => {
    const graph = runGraph({
      nodeIds: ['a', 'if', 'yes', 'no', 'end'],
      edges: branch,
      facts: facts({ a: fact('succeeded', { main: 1 }), if: fact('succeeded', { true: 2 }) }),
      inFlight: false,
    });
    expect(graph.edges['if-no']).toEqual({ state: 'skipped', count: 0 });
  });
});

describe('runGraph — a failure strands what is downstream', () => {
  const failed = facts({ a: fact('succeeded', { main: 5 }), b: fact('failed', { main: 0 }) });

  /* The distinction this exists to draw: the edge says nothing ever reached it,
     the *tile* does not claim the flow chose to go around it. Calling `c`
     skipped here would blame a decision nobody made. */
  it('blocks the edge but leaves the tile idle', () => {
    const graph = runGraph({ nodeIds: ['a', 'b', 'c'], edges: chain, facts: failed, inFlight: false });
    expect(graph.edges['b-c']).toEqual({ state: 'blocked' });
    expect(graph.nodes.c).toBe('idle');
  });

  it('keeps stranding past the first hop', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c', 'd'],
      edges: [...chain, { id: 'c-d', source: 'c', target: 'd' }],
      facts: failed,
      inFlight: false,
    });
    expect(graph.edges['c-d']).toEqual({ state: 'blocked' });
    expect(graph.nodes.d).toBe('idle');
  });

  /* Mixed feeds: one route was decided against, the other never got there.
     A decision was still made about this step, and that is the more useful of
     the two things to say. */
  it('calls a step pruned when any dead feed was a decision', () => {
    const graph = runGraph({
      nodeIds: ['if', 'yes', 'no', 'end'],
      edges: [
        { id: 'if-yes', source: 'if', target: 'yes', sourceHandle: 'out-true' },
        { id: 'if-no', source: 'if', target: 'no', sourceHandle: 'out-false' },
        { id: 'yes-end', source: 'yes', target: 'end' },
        { id: 'no-end', source: 'no', target: 'end' },
      ],
      facts: facts({ if: fact('succeeded', { true: 0, false: 2 }), no: fact('failed', { main: 0 }) }),
      inFlight: false,
    });
    expect(graph.nodes.yes).toBe('skipped');
    expect(graph.nodes.end).toBe('skipped');
  });
});

describe('runGraph — hot', () => {
  it('outranks whatever the edge already was', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded', { main: 4 }), b: fact('running') }),
      inFlight: true,
    });
    expect(graph.edges['a-b']).toEqual({ state: 'hot', count: 4 });
  });

  it('is hot even before the source has reported — the run is clearly here', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b'],
      edges: chain,
      facts: facts({ b: fact('running') }),
      inFlight: true,
    });
    expect(graph.edges['a-b']).toEqual({ state: 'hot', count: undefined });
  });
});

describe('runGraph — a source still running claims nothing', () => {
  it('leaves its outgoing edge idle', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ b: fact('running') }),
      inFlight: true,
    });
    expect(graph.edges['b-c']).toEqual({ state: 'idle', count: undefined });
  });
});

describe('runGraph — earlier runs degrade rather than break', () => {
  const noPorts = facts({ a: fact('succeeded'), b: fact('succeeded') });

  it('says done, not taken, when there is no count to prove it', () => {
    const graph = runGraph({ nodeIds: ['a', 'b', 'c'], edges: chain, facts: noPorts, inFlight: false });
    expect(graph.edges['a-b']).toEqual({ state: 'done' });
  });

  it('falls back to the old heuristic for the branch not taken', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded'), b: fact('succeeded') }),
      inFlight: false,
    });
    // `c` never started and the run is over: the earlier read of "went
    // elsewhere", and the only one available.
    expect(graph.edges['b-c']).toEqual({ state: 'skipped', count: undefined });
    expect(graph.nodes.c).toBe('skipped');
  });

  /* The heuristic's one rule: it may not speak while the run is live. During a
     run every step ahead of the frontier "never started", and dimming them all
     would call the entire remaining flow a dead branch. */
  it('stays silent while the run is still going', () => {
    const graph = runGraph({
      nodeIds: ['a', 'b', 'c'],
      edges: chain,
      facts: facts({ a: fact('succeeded'), b: fact('succeeded') }),
      inFlight: true,
    });
    expect(graph.edges['b-c']).toEqual({ state: 'idle', count: undefined });
    expect(graph.nodes.c).toBe('queued');
  });
});

describe('runGraph — cycles', () => {
  /* A loop step wired back on itself. Nothing measured these and nothing
     decided against them, so the honest answer is to conclude nothing — which
     is what a fixpoint does and a topological sort could not. */
  it('concludes nothing about a node inside a cycle', () => {
    const graph = runGraph({
      nodeIds: ['a', 'x', 'y'],
      edges: [
        { id: 'a-x', source: 'a', target: 'x' },
        { id: 'x-y', source: 'x', target: 'y' },
        { id: 'y-x', source: 'y', target: 'x' },
      ],
      facts: facts({ a: fact('succeeded', { main: 0 }) }),
      inFlight: false,
    });
    expect(graph.edges['a-x']).toEqual({ state: 'skipped', count: 0 });
    // `x` is fed by `y` as well, and `y` is never resolved, so `x` is not
    // claimed either way.
    expect(graph.nodes.x).toBe('idle');
    expect(graph.nodes.y).toBe('idle');
  });
});

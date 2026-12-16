import type { Edge } from '@xyflow/react';
import { describe, expect, it } from 'vitest';

import {
  downstreamOf,
  insertEligibility,
  insertLayout,
  insertPorts,
  isInsertableEdge,
  spliceEdges,
  type EdgeInsertTarget,
} from './edge-insert';
import { NODE_SLOT_W } from './tiles';
import type { NodeManifest } from '../types';

function manifest(over: Partial<NodeManifest> = {}): NodeManifest {
  return {
    name: 'tamtree.set',
    display_name: 'Set Fields',
    description: '',
    category: 'Data',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [],
    ...over,
  };
}

function edge(source: string, target: string, port = 'main'): Edge {
  return {
    id: `${source}.${port}->${target}.main`,
    type: 'data',
    source,
    sourceHandle: `out-${port}`,
    target,
    targetHandle: 'in-main',
  };
}

const TARGET: EdgeInsertTarget = {
  edgeId: 'a.main->b.main',
  source: 'a',
  sourcePort: 'main',
  target: 'b',
  targetPort: 'main',
};

describe('isInsertableEdge', () => {
  it('accepts main data flow', () => {
    expect(isInsertableEdge('main', 'main')).toBe(true);
  });

  /* An error output still carries items, and a step between "if this fails"
     and the handler is an ordinary thing to want. */
  it('accepts an error branch', () => {
    expect(isInsertableEdge('error', 'main')).toBe(true);
  });

  /* An Agent and its model are a 1:1 reference, not a chain — there is no
     "between" to insert into, so the affordance must never appear there. */
  it('refuses cluster attachments', () => {
    expect(isInsertableEdge('ai_model', 'ai_model')).toBe(false);
    expect(isInsertableEdge('ai_tool', 'ai_tool')).toBe(false);
  });

  it('refuses an edge whose ports it cannot resolve', () => {
    expect(isInsertableEdge(undefined, 'main')).toBe(false);
    expect(isInsertableEdge('main', undefined)).toBe(false);
  });
});

describe('insertEligibility', () => {
  it('lets an ordinary step in', () => {
    expect(insertEligibility(manifest())).toBeNull();
  });

  it('refuses a trigger, and says why in those words', () => {
    const reason = insertEligibility(manifest({ kind: 'trigger', inputs: [] }));
    expect(reason).toMatch(/trigger starts a flow/);
  });

  /* Structural, not by kind: a plugin action with no main input is refused for
     the same reason a trigger is, without the rule having to name it. */
  it('refuses anything with no main input', () => {
    expect(insertEligibility(manifest({ inputs: [] }))).toMatch(/No main input/);
  });

  /* The one case worth arguing about. An If has `true`/`false` and no `main`,
     so the splice can only wire its upstream half — but inserting a branch
     into a chain is one of the most common edits there is, and refusing it
     would be a much bigger loss than the half-wire is a cost. */
  it('lets a branching step in even though it has no main output', () => {
    const branch = manifest({
      name: 'tamtree.if',
      outputs: [
        { name: 'true', type: 'main', required: false },
        { name: 'false', type: 'main', required: false },
      ],
    });
    expect(insertEligibility(branch)).toBeNull();
    expect(insertPorts(branch)).toEqual({ in: 'main', out: null });
  });

  it('ignores a main-named cluster port', () => {
    const odd = manifest({ inputs: [{ name: 'main', type: 'ai_tool', required: false }] });
    expect(insertEligibility(odd)).not.toBeNull();
  });
});

describe('insertLayout', () => {
  /* The usual case: `appendAfter` places steps exactly one slot apart, which
     has no room for a third. The new tile takes the slot after the source and
     the rest of the flow makes way. */
  it('opens a slot when the pair is too tight', () => {
    const { position, shift } = insertLayout({ x: 0, y: 100 }, { x: NODE_SLOT_W, y: 100 });
    expect(position).toEqual({ x: NODE_SLOT_W, y: 100 });
    expect(shift).toBe(NODE_SLOT_W);
  });

  it('drops straight into a gap that is already big enough', () => {
    const { position, shift } = insertLayout({ x: 0, y: 100 }, { x: 600, y: 200 });
    expect(position).toEqual({ x: 300, y: 150 });
    expect(shift).toBe(0);
  });

  /* A loop back to an earlier step has no "between" on the x axis, and
     shifting its downstream would walk the whole flow round the cycle. */
  it('drops below the line on a backward edge, moving nothing', () => {
    const { position, shift } = insertLayout({ x: 400, y: 100 }, { x: 0, y: 100 });
    expect(position.x).toBe(200);
    expect(position.y).toBeGreaterThan(100);
    expect(shift).toBe(0);
  });
});

describe('downstreamOf', () => {
  const chain = [edge('a', 'b'), edge('b', 'c'), edge('c', 'd')];

  it('takes the root and everything after it', () => {
    expect([...downstreamOf('b', chain, new Set(['a']))].sort()).toEqual(['b', 'c', 'd']);
  });

  it('follows every branch', () => {
    const forked = [...chain, edge('b', 'e', 'error')];
    expect([...downstreamOf('b', forked, new Set(['a']))].sort()).toEqual(['b', 'c', 'd', 'e']);
  });

  /* Without the visited set this never returns; without `stopAt` it drags the
     upstream step along and the whole canvas moves instead of opening a gap. */
  it('terminates on a cycle and never crosses back over the source', () => {
    const loop = [edge('a', 'b'), edge('b', 'c'), edge('c', 'a')];
    expect([...downstreamOf('b', loop, new Set(['a']))].sort()).toEqual(['b', 'c']);
  });
});

describe('spliceEdges', () => {
  const before = [edge('a', 'b'), edge('x', 'y')];

  it('replaces the connection with two, leaving the rest alone', () => {
    const after = spliceEdges(before, TARGET, 'set_1', { in: 'main', out: 'main' });
    expect(after.map((e) => e.id)).toEqual([
      'x.main->y.main',
      'a.main->set_1.main',
      'set_1.main->b.main',
    ]);
    expect(after.every((e) => e.type === 'data')).toBe(true);
  });

  it('keeps the source port the edge was actually using', () => {
    const target = { ...TARGET, edgeId: 'a.error->b.main', sourcePort: 'error' };
    const after = spliceEdges([edge('a', 'b', 'error')], target, 'set_1', {
      in: 'main',
      out: 'main',
    });
    expect(after[0].sourceHandle).toBe('out-error');
    expect(after[0].id).toBe('a.error->set_1.main');
  });

  /* An If in the middle: wire what we know, and leave the branch choice to the
     person who knows which branch they meant. */
  it('wires only the upstream half when the step has no main output', () => {
    const after = spliceEdges(before, TARGET, 'if_1', { in: 'main', out: null });
    expect(after.map((e) => e.id)).toEqual(['x.main->y.main', 'a.main->if_1.main']);
  });

  it('marks the new connections so they draw themselves on', () => {
    const after = spliceEdges(before, TARGET, 'set_1', { in: 'main', out: 'main' });
    expect(after.at(-1)!.data).toEqual({ entering: true });
    expect(after[0].data).toBeUndefined(); // the untouched edge is untouched
  });

  /* React calls state updaters twice under StrictMode; a splice that appended
     unconditionally would produce the connection twice on the second pass. */
  it('is idempotent', () => {
    const once = spliceEdges(before, TARGET, 'set_1', { in: 'main', out: 'main' });
    const twice = spliceEdges(once, TARGET, 'set_1', { in: 'main', out: 'main' });
    expect(twice.map((e) => e.id)).toEqual(once.map((e) => e.id));
  });

  it('refuses to touch the graph for a step it cannot wire', () => {
    expect(spliceEdges(before, TARGET, 'trigger_1', { in: null, out: 'main' })).toBe(before);
  });
});

import { describe, expect, it } from 'vitest';

import {
  addStepToChild,
  applyChildChanges,
  connectInChild,
  deleteEdgesInChild,
  reconnectInChild,
} from './subflow-edit';
import { FRAME_INSET_X, FRAME_INSET_Y } from './subflow-projection';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition } from '../types';

function instance(id: string, x: number, y: number) {
  return {
    id,
    type: 'tamtree.set',
    type_version: 1,
    params: {},
    position: [x, y] as [number, number],
    settings: DEFAULT_NODE_SETTINGS,
    credentials: {},
  };
}

function child(): FlowDefinition {
  return {
    api_version: 'tamtree.dev/v1',
    flow_type: 'pipeline',
    nodes: [instance('fetch', 100, 100), instance('shape', 340, 100)],
    connections: [{ from_node: 'fetch', from_port: 'main', to_node: 'shape', to_port: 'main' }],
    nodes_in_order: ['fetch', 'shape'],
  } as unknown as FlowDefinition;
}

const ORIGIN = { x: 100, y: 100 };
/** Where a child node at `(x, y)` sits inside the frame. */
const relative = (x: number, y: number) => ({
  x: x - ORIGIN.x + FRAME_INSET_X,
  y: y - ORIGIN.y + FRAME_INSET_Y,
});

describe('applyChildChanges', () => {
  it('moves a step and writes back the child’s own coordinates', () => {
    const moved = applyChildChanges(
      child(),
      [{ id: 'fetch', type: 'position', position: relative(220, 260) }],
      ORIGIN,
    );
    expect(moved.nodes.find((n) => n.id === 'fetch')!.position).toEqual([220, 260]);
    // The step nobody dragged keeps its object, which is what makes the history
    // snapshot shallow.
    const before = child();
    expect(moved.nodes.find((n) => n.id === 'shape')!.position).toEqual(
      before.nodes[1].position,
    );
  });

  it('round-trips a drag to a negative frame position', () => {
    /* Dragging above or left of the pinned origin puts the frame-relative
       position below zero. The conversion has to survive that — it is exactly
       the case the pinned origin exists to allow. */
    const moved = applyChildChanges(
      child(),
      [{ id: 'fetch', type: 'position', position: { x: 0, y: 0 } }],
      ORIGIN,
    );
    expect(moved.nodes.find((n) => n.id === 'fetch')!.position).toEqual([
      ORIGIN.x - FRAME_INSET_X,
      ORIGIN.y - FRAME_INSET_Y,
    ]);
  });

  it('returns the same definition when nothing the document cares about changed', () => {
    /* Dimensions are a measurement React Flow made about the DOM and selection
       is view state the canvas owns. Treating either as an edit would mark a
       child dirty for being looked at, and would fill the undo stack with
       entries nobody made. */
    const before = child();
    expect(
      applyChildChanges(
        before,
        [
          { id: 'fetch', type: 'dimensions', dimensions: { width: 60, height: 60 } },
          { id: 'fetch', type: 'select', selected: true },
        ],
        ORIGIN,
      ),
    ).toBe(before);
    // And a position change that lands where the step already is.
    expect(
      applyChildChanges(before, [{ id: 'fetch', type: 'position', position: relative(100, 100) }], ORIGIN),
    ).toBe(before);
    expect(applyChildChanges(before, [], ORIGIN)).toBe(before);
  });

  it('takes a removed step’s wiring with it', () => {
    /* Left behind, a connection naming a node that is gone saves cleanly and
       fails at run time with "unknown node" — the failure the parent's rename
       path is written to avoid, and there is no reason for the child's to be
       any more forgiving. */
    const after = applyChildChanges(child(), [{ id: 'shape', type: 'remove' }], ORIGIN);
    expect(after.nodes.map((n) => n.id)).toEqual(['fetch']);
    expect(after.connections).toEqual([]);
    expect(after.nodes_in_order).toEqual(['fetch']);
  });

  it('leaves an empty child alone', () => {
    const empty = { ...child(), nodes: [] } as unknown as FlowDefinition;
    expect(applyChildChanges(empty, [{ id: 'x', type: 'remove' }], ORIGIN)).toBe(empty);
  });
});

describe('editing a child’s wiring', () => {
  const conn = (from: string, to: string) => ({
    fromNode: from,
    fromHandle: 'out-main',
    toNode: to,
    toHandle: 'in-main',
  });

  it('adds a connection in the child’s own shape', () => {
    const bare = { ...child(), connections: [] } as unknown as FlowDefinition;
    const wired = connectInChild(bare, conn('fetch', 'shape'));
    expect(wired.connections).toEqual([
      { from_node: 'fetch', from_port: 'main', to_node: 'shape', to_port: 'main' },
    ]);
  });

  it('is idempotent, so a repeated gesture cannot double-wire a step', () => {
    /* Two identical rows draw one edge over the other and run the step twice —
       a difference you cannot see on the canvas and can only find in a run. */
    const before = child();
    expect(connectInChild(before, conn('fetch', 'shape'))).toBe(before);
  });

  it('names ports from the handles, defaulting to main', () => {
    const bare = { ...child(), connections: [] } as unknown as FlowDefinition;
    const wired = connectInChild(bare, {
      fromNode: 'fetch',
      fromHandle: 'out-failed',
      toNode: 'shape',
      toHandle: null,
    });
    expect(wired.connections[0]).toMatchObject({ from_port: 'failed', to_port: 'main' });
  });

  it('re-aims an existing connection', () => {
    const moved = reconnectInChild(child(), 'fetch.main->shape.main', conn('shape', 'fetch'));
    expect(moved.connections).toEqual([
      { from_node: 'shape', from_port: 'main', to_node: 'fetch', to_port: 'main' },
    ]);
  });

  it('leaves the child alone when the edge being re-aimed is not its own', () => {
    const before = child();
    expect(reconnectInChild(before, 'nope.main->nope.main', conn('shape', 'fetch'))).toBe(before);
  });

  it('drops an endpoint back where it came from without deleting the edge', () => {
    // The no-op reconnect: `edge-reconnect.ts` protects the parent from this
    // and the child is owed the same.
    const same = reconnectInChild(child(), 'fetch.main->shape.main', conn('fetch', 'shape'));
    expect(same.connections).toHaveLength(1);
  });

  it('deletes connections by the id the projection minted them under', () => {
    const cut = deleteEdgesInChild(child(), ['fetch.main->shape.main']);
    expect(cut.connections).toEqual([]);
    // And returns the same definition when it removed nothing.
    const before = child();
    expect(deleteEdgesInChild(before, ['nope'])).toBe(before);
  });
});

describe('adding a step to a child', () => {
  const manifest = {
    name: 'tamtree.set',
    display_name: 'Set Fields',
    description: '',
    category: 'Core',
    kind: 'action',
    inputs: [{ name: 'main', type: 'main', required: false }],
    outputs: [{ name: 'main', type: 'main', required: false }],
    params: [],
  } as unknown as Parameters<typeof addStepToChild>[1];

  it('appends the step and its order entry', () => {
    const { definition, instance } = addStepToChild(child(), manifest, [500, 300]);
    expect(definition.nodes.map((n) => n.id)).toEqual(['fetch', 'shape', instance.id]);
    expect(definition.nodes_in_order.at(-1)).toBe(instance.id);
    expect(instance.position).toEqual([500, 300]);
  });

  it('mints the id against the child’s own ids, not the parent’s', () => {
    /* Ids only have to be unique *within* the child — `sub:{stepId}:`
       namespaces them on the canvas. Minting against the parent would put
       parent-derived ids into somebody else's stored flow. */
    const taken = {
      ...child(),
      nodes: [instance('set_1', 0, 0)],
      nodes_in_order: ['set_1'],
    } as unknown as FlowDefinition;
    const { instance: added } = addStepToChild(taken, manifest, [0, 0]);
    expect(added.id).not.toBe('set_1');
    expect(added.id).toMatch(/^set_/);
  });
});

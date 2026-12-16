import { describe, expect, it } from 'vitest';

import { graphToFlow } from '../convert';
import { isProjectedId } from '../projection-ids';
import {
  childPositionFor,
  frameOriginFor,
  parseSubflowEdgeId,
  subflowEdgeId,
  isSubflowProjectionId,
  parseSubflowNodeId,
  projectSubflow,
  subflowNodeId,
  FRAME_INSET_X,
  FRAME_INSET_Y,
} from './subflow-projection';
import { TILE_BLEED, TILE_SIZE } from '../canvas/tiles';
import { DEFAULT_NODE_SETTINGS, type FlowDefinition, type NodeManifest } from '../types';

const MANIFESTS = new Map<string, NodeManifest>();

function node(id: string, x: number, y: number) {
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

function child(nodes: ReturnType<typeof node>[], connections: FlowDefinition['connections'] = []) {
  return {
    flow_type: 'pipeline',
    nodes,
    connections,
    nodes_in_order: nodes.map((n) => n.id),
  } as FlowDefinition;
}

const project = (
  definition: FlowDefinition,
  ancestors: string[] = [],
  origin?: { x: number; y: number },
) =>
  projectSubflow({
    stepId: 'each',
    childFlowId: 'child-1',
    child: definition,
    manifests: MANIFESTS,
    ancestors: new Set(ancestors),
    origin,
  });

/** A projected node's position inside the frame, by the child's own node id. */
function atFor(result: ReturnType<typeof project>) {
  if (result.kind !== 'expanded') throw new Error(`expected expanded, got ${result.kind}`);
  return (childId: string) => result.nodes.find((n) => n.id === subflowNodeId('each', childId))!.position;
}

describe('projectSubflow geometry', () => {
  it('normalises the child to the frame and keeps the author’s layout', () => {
    // A preview that arranges the steps differently from the editor it opens
    // is a preview of a flow that does not exist.
    const result = project(child([node('a', 400, 200), node('b', 640, 200)]));
    expect(result.kind).toBe('expanded');
    if (result.kind !== 'expanded') return;

    const [a, b] = result.nodes;
    // `FRAME_INSET_X`, not the bare padding: the leftmost tile's name hangs off
    // its own box and the frame has to hold it (`TILE_BLEED`).
    expect(a.position).toEqual({ x: FRAME_INSET_X, y: FRAME_INSET_Y });
    expect(b.position.x - a.position.x).toBe(240); // the gap they were saved with
    expect(a.parentId).toBe('each');
    expect(a.extent).toBe('parent');
  });

  it('holds the edge tiles’ names and the last step’s `+` inside the frame', () => {
    /* Reported 2026-08-21 with a screenshot: the frame was measured on the
       60×60 tile box, so the first step's name hung off the left edge and the
       last step's add-after `+` sat outside the frame entirely. */
    const result = project(child([node('a', 400, 200), node('b', 640, 200)]));
    if (result.kind !== 'expanded') throw new Error('expected an expanded frame');

    const [a, b] = result.nodes;
    // Room to the left of the first tile for its name.
    expect(a.position.x).toBeGreaterThanOrEqual(TILE_BLEED.left);
    // Room to the right of the last tile for its name and its `+`.
    expect(result.width - (b.position.x + TILE_SIZE)).toBeGreaterThanOrEqual(TILE_BLEED.right);
    // Room below for the names, which sit under the tiles.
    expect(result.height - (b.position.y + TILE_SIZE)).toBeGreaterThanOrEqual(TILE_BLEED.bottom);
  });

  it('seeds first-paint dimensions, or React Flow never shows the frame', () => {
    // Hides a node until it has dimensions and cannot retain
    // measured ones for re-projected objects.
    const result = project(child([node('a', 0, 0)]));
    if (result.kind !== 'expanded') return;
    // TILE_SIZE moved 72 → 60.
    expect(result.nodes[0].initialWidth).toBe(60);
    expect(result.nodes[0].initialHeight).toBe(60);
  });

  it('makes a child’s steps fully editable in place', () => {
    /* Reverses the phase-2 rule this test used to encode ("editing always
       drills in", everything inside read-only). Rewritten rather than deleted —
       a test asserting a decision nobody holds is worse than no test, and one
       simply removed leaves the new decision unchecked. */
    const result = project(child([node('a', 0, 0), node('b', 240, 0)], [
      { from_node: 'a', from_port: 'main', to_node: 'b', to_port: 'main' },
    ]));
    if (result.kind !== 'expanded') return;
    const [a] = result.nodes;
    expect(a.draggable).toBe(true);
    expect(a.selectable).toBe(true);
    expect(a.connectable).toBe(true);
    expect(a.deletable).toBe(true);
    // A step cannot leave its frame: that would be a move between documents,
    // and there is no such gesture. What crosses is refused, not by this.
    expect(a.extent).toBe('parent');

    // The child's own wiring is editable too — it was drawn read-only on the
    // same rule inline subflows reverse.
    const [edge] = result.edges;
    expect(edge.selectable).toBe(true);
    expect(edge.deletable).toBe(true);
    expect(edge.reconnectable).toBe(true);
  });

  it('prefixes edges and rewires them to the projected ids', () => {
    const result = project(
      child([node('a', 0, 0), node('b', 240, 0)], [{ from_node: 'a', from_port: 'main', to_node: 'b', to_port: 'main' }]),
    );
    if (result.kind !== 'expanded') return;
    expect(result.edges[0].source).toBe(subflowNodeId('each', 'a'));
    expect(result.edges[0].target).toBe(subflowNodeId('each', 'b'));
    expect(isSubflowProjectionId(result.edges[0].id)).toBe(true);
  });
});

describe('projectSubflow refusals', () => {
  it('refuses a child that runs the flow being expanded', () => {
    // A cycle would recurse until the browser gave up.
    expect(project(child([node('a', 0, 0)]), ['child-1'])).toEqual({
      kind: 'refused',
      reason: 'cycle',
    });
  });

  it('projects the sizes the old 12-node cap refused', () => {
    /* The cap was 12 with the reason "above this the frame stops being a
       preview and starts being a second canvas"; under the frame *is* a
       second canvas, deliberately, so what is left is a render-cost ceiling.
       12 refused most real workflows — a flow of twenty steps is ordinary. */
    const many = Array.from({ length: 40 }, (_, i) => node(`n${i}`, i * 40, 0));
    expect(project(child(many)).kind).toBe('expanded');
  });

  it('still refuses a child past the render-cost ceiling', () => {
    const tooMany = Array.from({ length: 101 }, (_, i) => node(`n${i}`, i * 40, 0));
    expect(project(child(tooMany))).toEqual({ kind: 'refused', reason: 'too-large' });
    const atTheCap = Array.from({ length: 100 }, (_, i) => node(`n${i}`, i * 40, 0));
    expect(project(child(atTheCap)).kind).toBe('expanded');
  });

  it('no longer refuses on the child’s pixel span at all', () => {
    /* The geometry caps (900×700) are deleted rather than re-thresholded: a
       child laid out sparsely is not a child that is too big, and with auto-fit
       on expand the frame's span stopped being a reason to refuse anything —
       the viewport moves to meet it. */
    const sparse = child([node('a', 0, 0), node('b', 6000, 4000)]);
    expect(project(sparse).kind).toBe('expanded');
  });

  it('refuses a child with nothing in it', () => {
    expect(project(child([]))).toEqual({ kind: 'refused', reason: 'empty' });
  });
});

describe('the invariant: projections never serialize', () => {
  it('strips projected nodes and edges out of graphToFlow', () => {
    // Non-negotiable: any path where these reach the draft corrupts somebody's
    // flow. Stripped unconditionally, however the canvas wires the merge.
    const result = project(
      child([node('a', 0, 0), node('b', 240, 0)], [{ from_node: 'a', from_port: 'main', to_node: 'b', to_port: 'main' }]),
    );
    if (result.kind !== 'expanded') return;

    const real = {
      id: 'each',
      type: 'tamtree' as const,
      position: { x: 0, y: 0 },
      data: {
        instance: node('each', 0, 0),
        manifest: undefined,
        runStatus: 'idle' as const,
      },
    };
    const previous: FlowDefinition = child([node('each', 0, 0)]);

    const saved = graphToFlow(
      [real, ...result.nodes],
      result.edges,
      previous,
      {},
    );

    expect(saved.nodes.map((n) => n.id)).toEqual(['each']);
    expect(saved.nodes.some((n) => isProjectedId(n.id))).toBe(false);
    expect(saved.connections).toEqual([]);
  });
});

describe('parseSubflowNodeId', () => {
  it('round-trips the id a tapped child node carries', () => {
    // The click handler has only the id, and needs both halves to open the
    // right child on the right step.
    expect(parseSubflowNodeId(subflowNodeId('each', 'shape'))).toEqual({
      stepId: 'each',
      childNodeId: 'shape',
    });
  });

  it('keeps a child id that contains a colon intact', () => {
    // Step ids are `{base}_{n}` and cannot contain a colon, so the split is
    // unambiguous however exotic the child's own id gets.
    expect(parseSubflowNodeId('sub:each:member:0')).toEqual({
      stepId: 'each',
      childNodeId: 'member:0',
    });
  });

  it('ignores anything that is not a projected node', () => {
    expect(parseSubflowNodeId('each')).toBeNull();
    expect(parseSubflowNodeId('member:agent:0')).toBeNull();
    expect(parseSubflowNodeId('sub:')).toBeNull();
  });
});

/**
 * The pinned frame origin (phase 4).
 *
 * The origin used to be derived on every render as the child's bounding-box
 * minimum, which is correct exactly as long as nothing inside the frame can
 * move. These tests exist because phase 5 makes things move: they fail against
 * a derived origin, which is the whole point of writing them before the drag
 * lands rather than after somebody reports the jump.
 */
describe('the pinned frame origin', () => {
  const laidOut = () => child([node('a', 100, 100), node('b', 340, 100), node('c', 580, 100)]);

  it('captures the origin as the child’s bounding-box minimum', () => {
    expect(frameOriginFor(laidOut())).toEqual({ x: 100, y: 100 });
    // An empty child has no minimum to take; the frame is refused anyway.
    expect(frameOriginFor(child([]))).toEqual({ x: 0, y: 0 });
  });

  it('holds every other node still when one is dragged past the old minimum', () => {
    /* The failure this pins: drag `a` left of the origin and a *derived* origin
       becomes `a`'s new position mid-drag, so `b` and `c` — which nobody
       touched — lurch right by the same amount. */
    const origin = frameOriginFor(laidOut());
    const before = atFor(project(laidOut(), [], origin));

    const moved = child([node('a', -200, -50), node('b', 340, 100), node('c', 580, 100)]);
    const after = atFor(project(moved, [], origin));

    expect(after('b')).toEqual(before('b'));
    expect(after('c')).toEqual(before('c'));
    // And the dragged node itself moved by exactly what the drag was.
    expect(after('a').x).toBe(before('a').x - 300);
    expect(after('a').y).toBe(before('a').y - 150);
  });

  it('grows the frame instead of moving it when a node leaves the original box', () => {
    const origin = frameOriginFor(laidOut());
    const base = project(laidOut(), [], origin);
    const moved = project(
      child([node('a', -200, -50), node('b', 340, 100), node('c', 580, 100)]),
      [],
      origin,
    );
    if (base.kind !== 'expanded' || moved.kind !== 'expanded') throw new Error('expected expanded');
    // Same extent to the right and below, so the frame is unchanged in size —
    // the escaping node is outside it, which is what a growing frame is for.
    expect(moved.width).toBe(base.width);

    const wider = project(child([node('a', 100, 100), node('b', 1200, 900)]), [], origin);
    if (wider.kind !== 'expanded') throw new Error('expected expanded');
    expect(wider.width).toBeGreaterThan(base.width);
    expect(wider.height).toBeGreaterThan(base.height);
  });

  it('derives the origin when none is given, matching the old behaviour exactly', () => {
    // The expand-this-instant case, where "now" and "on expand" are the same.
    const derived = atFor(project(laidOut()));
    const explicit = atFor(project(laidOut(), [], frameOriginFor(laidOut())));
    for (const id of ['a', 'b', 'c']) expect(derived(id)).toEqual(explicit(id));
  });

  it('round-trips a projected position back to the child’s own coordinates', () => {
    /* The two transforms have to be exact inverses: a drag that saves at an
       offset reads as "the canvas moved my steps a bit", not as a bug. */
    const origin = { x: 100, y: 100 };
    const at = atFor(project(laidOut(), [], origin));
    for (const [id, expected] of [
      ['a', [100, 100]],
      ['b', [340, 100]],
      ['c', [580, 100]],
    ] as const) {
      expect(childPositionFor(at(id), origin)).toEqual([...expected]);
    }
    // Including a node dragged above and left of the origin, where the
    // frame-relative position goes negative.
    expect(childPositionFor({ x: 0, y: 0 }, origin)).toEqual([
      100 - FRAME_INSET_X,
      100 - FRAME_INSET_Y,
    ]);
  });
});

describe('projected edge ids round-trip', () => {
  it('parses back to the step and the child’s own edge id', () => {
    /* A child edge id is `{from}.{port}->{to}.{port}`, built from node ids that
       cannot contain a colon — which is what makes splitting on the first one
       after the prefix safe, exactly as it is for node ids. */
    const id = subflowEdgeId('each_ticket', 'fetch.main->shape.main');
    expect(parseSubflowEdgeId(id)).toEqual({
      stepId: 'each_ticket',
      childEdgeId: 'fetch.main->shape.main',
    });
  });

  it('refuses anything that is not one', () => {
    expect(parseSubflowEdgeId('fetch.main->shape.main')).toBeNull();
    expect(parseSubflowEdgeId('sub:each:fetch')).toBeNull();
    expect(parseSubflowEdgeId('subedge:')).toBeNull();
    expect(parseSubflowEdgeId('subedge::x')).toBeNull();
  });

  it('is stripped from a saved definition like every other projection', () => {
    // Re-asserted here because phase 6 is the one that mints projected ids at
    // *runtime* — the highest-risk moment for the strip.
    expect(isProjectedId(subflowEdgeId('each', 'a.main->b.main'))).toBe(true);
    expect(isProjectedId(subflowNodeId('each', 'a'))).toBe(true);
  });
});

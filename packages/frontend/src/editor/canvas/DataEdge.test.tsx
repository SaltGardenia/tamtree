/**
 * `DataEdge` is exercised directly rather than through `<ReactFlow>`: React
 * Flow only renders an edge once it knows where both handles are, and jsdom
 * measures nothing, so a mounted flow renders zero edges. The component's own
 * contract — tokens per run state, the animation as a *class*, the arrowhead,
 * the port chip, the insert affordance — is what matters here; that it is
 * wired up at all is covered by `FlowCanvas.test.tsx` and the e2e spec.
 *
 * The label layer used to be out of reach here, which is why PR 3 pushed the
 * port chip out to e2e. It isn't: `EdgeLabelRenderer` looks its portal target
 * up through the store's `domNode`, so mounting an empty `<ReactFlow>` beside
 * the edge (see `renderEdge`) is enough — no nodes, no measurement, no edges of
 * its own. Everything in the label layer is testable from here.
 */

import { Position, ReactFlow, ReactFlowProvider } from '@xyflow/react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { DataEdge, EDGE_TYPES, type DataEdgeData } from './DataEdge';
import { EdgeInsertContext, type EdgeInsertTarget } from './edge-insert';

const BASE = {
  id: 'a->b',
  source: 'a',
  target: 'b',
  sourceX: 0,
  sourceY: 0,
  targetX: 200,
  targetY: 0,
  sourcePosition: Position.Right,
  targetPosition: Position.Left,
} as const;

/**
 * An empty `<ReactFlow>` alongside the edge under test.
 *
 * `EdgeLabelRenderer` portals into `.react-flow__edgelabel-renderer`, which it
 * finds through the store's `domNode` — a hand-rolled div of that class is
 * invisible to it, because the lookup is scoped to the mounted flow. Mounting
 * one with no nodes costs nothing and makes the whole label layer (the port
 * chip, the insert "+") reachable, which had been e2e-only.
 */
function renderEdge(
  data: DataEdgeData = {},
  selected = false,
  onInsert: ((target: EdgeInsertTarget) => void) | null = null,
) {
  return render(
    <ReactFlowProvider>
      <ReactFlow nodes={[]} edges={[]} />
      <EdgeInsertContext.Provider value={onInsert}>
        <svg>
          {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
          <DataEdge {...(BASE as any)} data={data} selected={selected} />
        </svg>
      </EdgeInsertContext.Provider>
    </ReactFlowProvider>,
  );
}

const path = (container: HTMLElement) =>
  container.querySelector<SVGPathElement>('.react-flow__edge-path')!;

describe('DataEdge', () => {
  it('is registered under the type every edge is tagged with', () => {
    expect(EDGE_TYPES.data).toBe(DataEdge);
  });

  /* The prototype's `.ehead`: a filled 7×9 triangle in the edge's own colour,
     pinned to that size by `userSpaceOnUse` so it stays put when the stroke
     thickens on hover or during a run. */
  it('points a fixed-size arrowhead at the target, in the edge colour', () => {
    const { container } = renderEdge();
    const marker = container.querySelector('marker')!;
    expect(marker).not.toBeNull();
    expect(marker.getAttribute('markerUnits')).toBe('userSpaceOnUse');
    expect(marker.getAttribute('markerWidth')).toBe('7');
    expect(marker.getAttribute('markerHeight')).toBe('9');
    expect(marker.querySelector('path')!.getAttribute('fill')).toBe('var(--edge)');
    expect(path(container).getAttribute('marker-end')).toBe(`url(#${marker.id})`);
  });

  /* The head takes whatever the line takes — including the two overrides that
     are not run states at all (selection and the insert hover), which is the
     case a shared `<defs>` could not have served. */
  it('recolours the arrowhead with the line', () => {
    const { container } = renderEdge({}, true);
    expect(container.querySelector('marker path')!.getAttribute('fill')).toBe('var(--brand)');
  });

  it('reads the resting edge tokens by default', () => {
    const { container } = renderEdge();
    expect(path(container).style.stroke).toBe('var(--edge)');
    expect(path(container).style.strokeWidth).toBe('var(--edge-w)');
  });

  it('darkens and thickens once a run has traversed it', () => {
    const { container } = renderEdge({ runState: 'done' });
    expect(path(container).style.stroke).toBe('var(--edge-done)');
    expect(path(container).style.strokeWidth).toBe('var(--edge-w-done)');
  });

  /* The animation is a class, not an inline style, so `prefers-reduced-motion`
     in tokens.css can switch it off — an inline `animation` would win over the
     media query and there would be no way to stop it. */
  it('marks the live edge with a class the reduced-motion rule can reach', () => {
    const { container } = renderEdge({ runState: 'hot' });
    expect(path(container).classList.contains('tamtree-edge-flowing')).toBe(true);
    // The live edge moved off brand with the running tile.
    expect(path(container).style.stroke).toBe('var(--running)');
    expect(path(container).style.strokeWidth).toBe('var(--edge-w-hot)');
    expect(path(container).style.animation).toBe('');
  });

  /* `untaken` split in two. Both recede, but not by the same amount and
     not for the same reason — a decision the flow made stays readable, a part
     of the graph nothing ever reached does not need to be. */
  it('dims the branch not taken without hiding it', () => {
    const { container } = renderEdge({ runState: 'skipped' });
    expect(Number(path(container).style.opacity)).toBeLessThan(1);
    expect(Number(path(container).style.opacity)).toBeGreaterThan(0);
    expect(path(container).style.strokeDasharray).not.toBe('');
  });

  it('fades a blocked edge further than a skipped one', () => {
    const skipped = Number(path(renderEdge({ runState: 'skipped' }).container).style.opacity);
    const blocked = Number(path(renderEdge({ runState: 'blocked' }).container).style.opacity);
    expect(blocked).toBeLessThan(skipped);
    expect(blocked).toBeGreaterThan(0);
  });

  /* The state port counts exist to make possible: a measured count, not an inference
     from whether the target happened to start.

     Neutral, not green (2026-08-23): on a finished run nearly every edge is
     taken, so green marked nothing and made the one failed branch compete with
     forty successes. What says "taken" is the weight and the count — the parts
     that were never colour. */
  it('marks a measured branch as taken and prints its count', () => {
    const { container } = renderEdge({ runState: 'taken', count: 5 });
    expect(path(container).style.stroke).toBe('var(--edge-done)');
    expect(path(container).style.strokeWidth).toBe('var(--edge-w-done)');
    expect(screen.getByText('5 items')).toBeInTheDocument();
  });

  /* `null` is not `0` (the rule, carried all the way to the pixel): an
     unmeasured earlier run draws no pill at all, while a measured nothing draws
     "0 items" — which is the most useful count on a canvas, because it is the
     one that explains a branch. */
  it('prints a measured zero', () => {
    renderEdge({ runState: 'skipped', count: 0 });
    expect(screen.getByText('0 items')).toBeInTheDocument();
  });

  it('stays silent when nothing was measured', () => {
    renderEdge({ runState: 'done' });
    expect(screen.queryByText(/item/)).toBeNull();
  });

  /* A blocked edge's source never finished, so whatever count is attached to
     it is not a measurement of this run. */
  it('suppresses the pill on a blocked edge', () => {
    renderEdge({ runState: 'blocked', count: 3 });
    expect(screen.queryByText(/item/)).toBeNull();
  });

  it('says "1 item", not "1 items"', () => {
    renderEdge({ runState: 'taken', count: 1 });
    expect(screen.getByText('1 item')).toBeInTheDocument();
  });

  it('takes the brand colour when selected, whatever the run said', () => {
    const { container } = renderEdge({ runState: 'done' }, true);
    expect(path(container).style.stroke).toBe('var(--brand)');
  });

  it('names the source port when it is not the default', () => {
    renderEdge({ portLabel: 'true' });
    expect(screen.getByText('true')).toBeInTheDocument();
  });

  describe('the insert affordance', () => {
    const insertable: DataEdgeData = { insertable: true };
    const plus = () => screen.queryByRole('button', { name: /Insert a step/ });
    /* The hover is armed on the group wrapping the edge, because the thing
       actually under the pointer is the fat invisible interaction path. */
    const hoverPath = (container: HTMLElement, over: boolean) =>
      fireEvent[over ? 'mouseEnter' : 'mouseLeave'](container.querySelector('g')!);

    it('offers nothing on an edge that cannot host one', () => {
      renderEdge({}, false, vi.fn());
      expect(plus()).toBeNull();
    });

    /* No canvas listening means no insert to request — a "+" that opens
       nothing is worse than no "+". */
    it('offers nothing with no handler in context', () => {
      renderEdge(insertable, false, null);
      expect(plus()).toBeNull();
    });

    it('is present but inert until the edge is hovered', () => {
      const { container } = renderEdge(insertable, false, vi.fn());
      // Inert matters: a live 24px target at every edge midpoint would eat the
      // blank-canvas clicks the inspector's empty state depends on.
      expect(plus()).toHaveClass('pointer-events-none', 'opacity-0');
      hoverPath(container, true);
      expect(plus()).toHaveClass('pointer-events-auto', 'opacity-100');
    });

    it('thickens and tints the line while it is hovered', () => {
      const { container } = renderEdge(insertable, false, vi.fn());
      hoverPath(container, true);
      expect(path(container).style.stroke).toBe('var(--brand)');
      expect(path(container).style.strokeWidth).toBe('var(--edge-w-hot)');
      hoverPath(container, false);
      expect(path(container).style.stroke).toBe('var(--edge)');
    });

    /* The "+" lives in the label layer, *above* the edge svg, so reaching for
       it fires the line's mouseleave. One shared hover flag and the pill would
       vanish from under the cursor. */
    it('survives the pointer moving from the line onto the pill', () => {
      const { container } = renderEdge(insertable, false, vi.fn());
      hoverPath(container, true);
      fireEvent.mouseEnter(plus()!);
      hoverPath(container, false);
      expect(plus()).toHaveClass('opacity-100');
      fireEvent.mouseLeave(plus()!);
      expect(plus()).toHaveClass('opacity-0');
    });

    it('asks for the connection it is on, ports and all', () => {
      const onInsert = vi.fn();
      const { container } = renderEdge(insertable, false, onInsert);
      hoverPath(container, true);
      fireEvent.click(plus()!);
      expect(onInsert).toHaveBeenCalledWith({
        edgeId: 'a->b',
        source: 'a',
        sourcePort: 'main',
        target: 'b',
        targetPort: 'main',
      });
    });

    /* Both sit at the path midpoint: the name at rest, the action on hover.
       Offsetting one would put the affordance somewhere different depending on
       whether the edge happened to be labelled. */
    it('hides the port chip while the "+" is showing', () => {
      const { container } = renderEdge({ ...insertable, portLabel: 'true' }, false, vi.fn());
      expect(screen.getByText('true')).not.toHaveClass('opacity-0');
      hoverPath(container, true);
      expect(screen.getByText('true')).toHaveClass('opacity-0');
    });
  });

  /* A newly spliced connection draws itself on. `pathLength` is what lets one
     dash length mean "however long this edge is"; it is set only while
     revealing, because it would also rescale the run's dash-flow pattern. */
  it('reveals a just-spliced connection, and only then normalises pathLength', () => {
    const { container } = renderEdge({ entering: true });
    expect(path(container).classList.contains('tamtree-edge-entering')).toBe(true);
    expect(path(container).getAttribute('pathLength')).toBe('1');
    expect(path(renderEdge().container).getAttribute('pathLength')).toBeNull();
  });

  it('never reveals and runs at the same time', () => {
    const { container } = renderEdge({ entering: true, runState: 'hot' });
    expect(path(container).classList.contains('tamtree-edge-entering')).toBe(false);
    expect(path(container).classList.contains('tamtree-edge-flowing')).toBe(true);
  });

  /* Right angles, not a curve — the prototype's own routing, reversing the
     bezier decision this file used to document (see the header). Straight on
     the axis, and the only curvature is the 12px corner. */
  it('routes orthogonally', () => {
    const { container } = renderEdge();
    const d = path(container).getAttribute('d')!;
    expect(d).toContain('L'); // straight runs
    expect(d).not.toContain('C'); // no cubic bezier
  });

  /* A corner only exists where the path actually turns; a straight left-to-right
     hop has none, which is why this asserts on an edge whose ports are offset. */
  it('turns through the prototype’s 12px corner', () => {
    const { container } = render(
      <ReactFlowProvider>
        <ReactFlow nodes={[]} edges={[]} />
        <svg>
          {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
          <DataEdge {...({ ...BASE, targetY: 120 } as any)} data={{}} />
        </svg>
      </ReactFlowProvider>,
    );
    /* `getSmoothStepPath` emits each corner as a quadratic that leaves the
       straight run 12 units before the elbow and rejoins 12 units after it —
       here the elbow is (100,0), so the turn runs 88→100 and lands at y=12.
       Asserting the literal is what makes this a test of the *radius* rather
       than of "there is a corner somewhere". */
    expect(path(container).getAttribute('d')).toContain('Q 100,0 100,12');
  });
});

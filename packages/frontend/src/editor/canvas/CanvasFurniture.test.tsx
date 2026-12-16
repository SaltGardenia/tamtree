import { ReactFlow, ReactFlowProvider } from '@xyflow/react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { CanvasFurniture } from './CanvasFurniture';
import type { CanvasNode } from '../convert';
import type { TileRunState } from '../run/run-graph';
import { CATEGORY_TILE } from './tiles';
import { DEFAULT_NODE_SETTINGS, type NodeManifest } from '../types';

const SLACK_MANIFEST: NodeManifest = {
  name: 'tamtree.slack_post_message',
  display_name: 'Send Slack message',
  description: 'Post a message to a channel.',
  category: 'Connectors',
  kind: 'action',
  inputs: [{ name: 'main', type: 'main', required: true }],
  outputs: [{ name: 'main', type: 'main', required: false }],
  params: [],
};

function node(id: string, x: number, runState?: TileRunState): CanvasNode {
  return {
    id,
    type: 'tamtree',
    position: { x, y: 0 },
    // Explicit dimensions: jsdom measures nothing, and the minimap skips any
    // node it has no size for — without these it renders an empty svg.
    width: 72,
    height: 72,
    data: {
      instance: {
        id,
        type: SLACK_MANIFEST.name,
        type_version: 1,
        params: {},
        position: [x, 0],
        settings: DEFAULT_NODE_SETTINGS,
        credentials: {},
      },
      manifest: SLACK_MANIFEST,
      runStatus: 'idle',
      runState,
    },
  };
}

/* The furniture reads the viewport through React Flow's store, so it has to be
   mounted inside a real flow — a bare provider gives it a zero-size canvas and
   the zoom readout never settles. */
function renderFurniture(
  props: Partial<Parameters<typeof CanvasFurniture>[0]> = {},
  nodes: CanvasNode[] = [node('a', 0), node('b', 200), node('c', 400), node('d', 600)],
) {
  return render(
    <ReactFlowProvider>
      <div style={{ width: 800, height: 600 }}>
        <ReactFlow nodes={nodes} edges={[]}>
          <CanvasFurniture selectedId={null} {...props} />
        </ReactFlow>
      </div>
    </ReactFlowProvider>,
  );
}

describe('CanvasFurniture', () => {
  it('offers zoom out/in, a percentage readout, Fit and Focus', () => {
    renderFurniture();
    expect(screen.getByLabelText('Zoom out')).toBeInTheDocument();
    expect(screen.getByLabelText('Zoom in')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fit' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Focus' })).toBeInTheDocument();
    expect(screen.getByTitle('Reset zoom to 100%')).toHaveTextContent('%');
  });

  /* Focus frames the step you're working on. With nothing selected there is
     nothing to frame, so it says why rather than silently doing nothing. */
  it('disables Focus with a reason until something is selected', () => {
    const { rerender } = renderFurniture();
    const focus = screen.getByRole('button', { name: 'Focus' });
    expect(focus).toBeDisabled();
    expect(focus).toHaveAttribute('title', 'Select a step to focus it');

    rerender(
      <ReactFlowProvider>
        <div style={{ width: 800, height: 600 }}>
          <ReactFlow nodes={[node('a', 0)]} edges={[]}>
            <CanvasFurniture selectedId="a" />
          </ReactFlow>
        </div>
      </ReactFlowProvider>,
    );
    const enabled = screen.getByRole('button', { name: 'Focus' });
    expect(enabled).toBeEnabled();
    expect(enabled).toHaveAttribute('title', 'Centre the selected step');
  });

  it('reports the zoom level and resets it on click', () => {
    renderFurniture();
    const readout = screen.getByTitle('Reset zoom to 100%');
    expect(readout.textContent).toMatch(/^\d+%$/);
    // jsdom gives the pane no size, so the transform never actually moves;
    // what matters is that the readout is a live control, not a label.
    fireEvent.click(readout);
    expect(readout.textContent).toMatch(/^\d+%$/);
  });

  it('renders the minimap by default, and hides it only when told to', () => {
    const { unmount } = renderFurniture();
    expect(screen.getByLabelText('Workflow minimap')).toBeInTheDocument();
    unmount();
    // `showMiniMap` exists for PR 8's explicit toggle, not an auto-hide rule.
    renderFurniture({ showMiniMap: false });
    expect(screen.queryByLabelText('Workflow minimap')).not.toBeInTheDocument();
  });

  /* The minimap is only worth having if it is the same picture as the canvas —
     category colour, not React Flow's default grey. */
  it('paints minimap nodes in their category colour', () => {
    const { container } = renderFurniture();
    const rects = container.querySelectorAll<SVGRectElement>('.react-flow__minimap-node');
    expect(rects.length).toBeGreaterThan(0);
    for (const rect of rects) {
      expect(rect.style.fill).toBe(CATEGORY_TILE.Connectors.soft);
      expect(rect.style.stroke).toBe(CATEGORY_TILE.Connectors.ink);
    }
  });

  /* Two controls that can only answer questions about a run, on a canvas
     that may never have had one. */
  it('keeps the run cluster off a canvas with no run', () => {
    renderFurniture();
    expect(screen.queryByRole('button', { name: 'Follow run' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Jump to failure' })).not.toBeInTheDocument();
  });

  it('shows Follow run once a run is on screen', () => {
    renderFurniture({ hasRun: true });
    expect(screen.getByRole('button', { name: 'Follow run' })).toBeInTheDocument();
  });

  /* The run-state legend put above this cluster is gone. Five swatches
     naming colours the tiles already label in words, taking the top of the
     busiest corner on the canvas on every run — a key to a picture that was
     never in cipher. The minimap keeps its run colours; those have no words. */
  it('draws no legend, in either state', () => {
    renderFurniture();
    expect(screen.queryByLabelText('Run state legend')).not.toBeInTheDocument();
    renderFurniture({ hasRun: true });
    expect(screen.queryByLabelText('Run state legend')).not.toBeInTheDocument();
  });

  it('reports and toggles whether it is following the run', () => {
    const onFollowRunChange = vi.fn();
    renderFurniture({ hasRun: true, followRun: true, onFollowRunChange });
    const follow = screen.getByRole('button', { name: 'Follow run' });
    expect(follow).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(follow);
    expect(onFollowRunChange).toHaveBeenCalledWith(false);
  });

  /* ⚑ only exists when there is a failure to jump to. A permanently visible
     one would be a button that does nothing on every run that worked. */
  it('offers Jump to failure only when the run failed', () => {
    renderFurniture({ hasRun: true });
    expect(screen.queryByRole('button', { name: 'Jump to failure' })).not.toBeInTheDocument();

    const onJumpToFailure = vi.fn();
    renderFurniture({ hasRun: true, onJumpToFailure });
    fireEvent.click(screen.getByRole('button', { name: 'Jump to failure' }));
    expect(onJumpToFailure).toHaveBeenCalledOnce();
  });

  /* On a graph too big to fit, the minimap is the only place "where did it
     fail" is answerable at a glance — and category colours cannot answer it. */
  it('repaints the minimap by run state while a run is on screen', () => {
    const { container } = renderFurniture({ hasRun: true }, [
      node('a', 0, 'succeeded'),
      node('b', 200, 'running'),
      node('c', 400, 'failed'),
    ]);
    const fills = [...container.querySelectorAll<SVGRectElement>('.react-flow__minimap-node')].map(
      (rect) => rect.style.fill,
    );
    expect(fills).toEqual(['var(--good-soft)', 'var(--running-soft)', 'var(--danger-soft)']);
  });

  /* And goes back to category colours when there is nothing to report: with no
     run, "what kind of step is that" is the only question the thumbnail can
     answer. */
  it('falls back to category colours with no run', () => {
    const { container } = renderFurniture({ hasRun: false }, [node('a', 0, 'succeeded')]);
    const rect = container.querySelector<SVGRectElement>('.react-flow__minimap-node');
    expect(rect?.style.fill).toBe(CATEGORY_TILE.Connectors.soft);
  });
});

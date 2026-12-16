import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { actionTitle, nodeDocsHref, RunStatusChip, StepPanelHeader } from './StepPanelHeader';
import type { NodeRunState } from '../run/run';
import type { RunStatus } from '../types';
import { tileFor, tileWash } from '../canvas/tiles';
import type { NodeManifest } from '../types';

function manifest(overrides: Partial<NodeManifest> & { name: string }): NodeManifest {
  return {
    display_name: overrides.name,
    description: '',
    category: 'Logic',
    kind: 'action',
    inputs: [],
    outputs: [],
    params: [],
    ...overrides,
  };
}

function mount(category: string) {
  const node = manifest({ name: 'tamtree.set', display_name: 'Set Fields', category });
  render(
    <StepPanelHeader
      tile={tileFor(node)}
      manifest={node}
      instanceId="odd"
      nodeIds={['odd']}
    />,
  );
  return { node, band: screen.getByRole('banner') };
}

describe('StepPanelHeader', () => {
  /* The identity band is the colour of the tile you just clicked — the whole
     point of a category colour is that the canvas and the panel are one
     picture. It used to read `Tile.soft`, which was left on the `--identity-*`
     ramp while `ink` moved to `--node-*`: a Logic step was an indigo tile with
     a *pink* header, and Data's header was plain white. */
  it('washes the band with the same hue as the node’s tile', () => {
    const { band } = mount('Logic');
    expect(band.style.background).toBe(tileWash('var(--node-logic)'));
    // The wash meets the body's white below it, so it needs an edge of its own.
    expect(band.style.borderBottomColor).toContain('var(--node-logic)');
  });

  it('gives a plugin category the wash of the kind it fell back to', () => {
    const { node, band } = mount('Acme CRM');
    // Not a `CATEGORY_TILE` entry, so `tileFor` degrades to the kind — and the
    // band applies the construction rule to whatever ink it got, which is what
    // keeps it matching the canvas tile for plugin nodes too.
    expect(band.style.background).toBe(tileWash(tileFor(node).ink));
  });
});

/** Design spec: "Code · Runs your Python in a sandbox" replaces the
 *  generic manifest description, but only for the caller that opts in — every
 *  other step keeps reading `manifest.display_name`/`description` exactly as
 *  it always has. */
describe('StepPanelHeader — subtitle', () => {
  const node = manifest({
    name: 'tamtree.set',
    display_name: 'Set Fields',
    description: 'Add or change values on each item.',
  });

  it('prints the manifest description by default', () => {
    render(<StepPanelHeader tile={tileFor(node)} manifest={node} instanceId="s1" nodeIds={['s1']} />);
    expect(screen.getByText('Set Fields · Add or change values on each item.')).toBeInTheDocument();
  });

  it('an explicit subtitle overrides the manifest description', () => {
    render(
      <StepPanelHeader
        tile={tileFor(node)}
        manifest={node}
        instanceId="s1"
        nodeIds={['s1']}
        subtitle="Code · Runs your Python in a sandbox"
      />,
    );
    expect(screen.getByText('Code · Runs your Python in a sandbox')).toBeInTheDocument();
    expect(screen.queryByText(/Add or change values/)).not.toBeInTheDocument();
  });
});

function runState(status: RunStatus): NodeRunState {
  return {
    status,
    outputRef: null,
    durationMs: null,
    stepStatus: null,
    error: null,
    startedAt: null,
  };
}

/* The chip's own ladder named three of `RunStatus`'s five members and
   sent the rest to *Done*, under a comment claiming it printed "the same word
   the run surfaces use". These are that claim, as tests: every word here is
   `run-detail.ts`'s `statusWord`, which is what `/runs/:id` and the run drawer
   print for the same status. */
describe('RunStatusChip', () => {
  it.each([
    ['succeeded', 'Done'],
    ['running', 'Running'],
    ['failed', 'Failed'],
    // The two that used to read "Done". A skipped step did not succeed, and a
    // stale one is a step the run has since moved past.
    ['skipped', 'Skipped'],
    ['stale', 'Stale'],
  ] as const)('says %s is “%s”', (status, word) => {
    render(<RunStatusChip state={runState(status)} runFinished />);
    expect(screen.getByText(word)).toBeInTheDocument();
  });

  /* The distinction a status-to-word map cannot carry: the same absence of a
     row means two different things either side of the run ending. */
  it('calls an unreached step Queued while the run is in flight', () => {
    render(<RunStatusChip runFinished={false} />);
    expect(screen.getByText('Queued')).toBeInTheDocument();
  });

  it('calls an unreached step “Didn’t run” once the run is over', () => {
    render(<RunStatusChip runFinished />);
    expect(screen.getByText('Didn’t run')).toBeInTheDocument();
  });

  /* The editor's resting state: no run in view, so neither word applies and
     the chip answers the question actually being asked. */
  it('says “Not run yet” when there is no run in view', () => {
    render(<RunStatusChip />);
    expect(screen.getByText('Not run yet')).toBeInTheDocument();
  });

  /* A skipped step used to print its (wrong) word against the success dot.
     Fixing the word alone would have left the same untruth in colour. */
  it('does not colour a skipped step as a success', () => {
    const { container } = render(<RunStatusChip state={runState('skipped')} runFinished />);
    expect(container.firstElementChild?.className).not.toContain('good-ink');
  });
});

describe('the workbench identity', () => {
  it('says the action in the user’s words', () => {
    expect(
      actionTitle({ display_name: 'Google Sheets — Find records', name: 'tamtree.records_find' }),
    ).toBe('Google Sheets · Find records');
    expect(actionTitle({ display_name: 'Code', name: 'tamtree.code' })).toBe('Code');
    expect(actionTitle({ display_name: '', name: 'acme.thing' })).toBe('acme.thing');
  });

  it('links to the node type’s heading in the generated reference', () => {
    expect(nodeDocsHref('tamtree.records_find')).toMatch(
      /\/reference\/node-types\/#tamtreerecords_find$/,
    );
  });
});

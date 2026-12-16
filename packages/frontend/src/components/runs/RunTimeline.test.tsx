import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { StepOut } from '../../lib/api/flows';
import { CrewTimeline, RunTimeline, crewTimelineSpan } from './RunTimeline';
import type { TimelineBar } from './step-tree';

const bar = (overrides: Partial<TimelineBar> & Pick<TimelineBar, 'id' | 'label'>): TimelineBar => ({
  kind: 'call',
  depth: 1,
  offset: 0,
  width: 0.25,
  ms: 2000,
  open: false,
  ...overrides,
});

/* A turn of 8 s: a lead call, a delegation with a member's call inside it, a
   step too quick to draw, and a tool nothing answered. */
const BARS: TimelineBar[] = [
  bar({ id: '2', label: 'Model call · lead' }),
  bar({ id: '3', label: 'Asked Researcher', kind: 'delegation', offset: 0.25, width: 0.5, ms: 4000 }),
  bar({ id: '4', label: 'Model call · Researcher', depth: 2, offset: 0.25, width: 0.375, ms: 3000 }),
  bar({ id: '5', label: 'ls', kind: 'tool', depth: 2, offset: 0.6, width: 0.001, ms: 8 }),
  bar({ id: '9', label: 'web_fetch', kind: 'tool', offset: 0.75, width: 0.25, ms: 2000, open: true }),
];

describe('CrewTimeline', () => {
  it('draws one row per step worth a sliver of the turn, and says how many it left out', () => {
    render(<CrewTimeline bars={BARS} />);
    const rows = screen.getAllByRole('button');
    expect(rows.map((row) => row.getAttribute('aria-label'))).toEqual([
      'Model call · lead, 2.0 s',
      'Asked Researcher, 4.0 s',
      'Model call · Researcher, 3.0 s',
      'web_fetch, no answer, 2.0 s+',
    ]);
    expect(screen.getByText('And 1 shorter step, each under 1% of the turn.')).toBeInTheDocument();
  });

  it('indents a member’s own step under its delegation', () => {
    render(<CrewTimeline bars={BARS} />);
    expect(screen.getByText('Model call · Researcher')).toHaveClass('pl-4');
    expect(screen.getByText('Model call · lead')).not.toHaveClass('pl-4');
  });

  it('names the turn’s span on the axis', () => {
    expect(crewTimelineSpan(BARS)).toBe(8000);
    render(<CrewTimeline bars={BARS} />);
    expect(screen.getByText('8.0 s')).toBeInTheDocument();
  });

  it('picks a step when given somewhere to send it', () => {
    const onSelect = vi.fn();
    render(<CrewTimeline bars={BARS} onSelect={onSelect} />);
    fireEvent.click(screen.getByRole('button', { name: /^Asked Researcher/ }));
    expect(onSelect).toHaveBeenCalledWith('3');
  });

  it('says so when no step recorded a time', () => {
    render(<CrewTimeline bars={[]} />);
    expect(screen.getByText('This turn’s steps recorded no timings.')).toBeInTheDocument();
    expect(screen.getByTestId('run-timeline')).toBeInTheDocument();
  });
});

describe('RunTimeline', () => {
  const step = (overrides: Partial<StepOut>): StepOut =>
    ({
      step_index: 0,
      node_id: 'fetch',
      node_type: 'tamtree.http',
      status: 'succeeded',
      started_at: '2026-11-14T10:00:00Z',
      finished_at: '2026-11-14T10:00:02Z',
      duration_ms: 2000,
      ...overrides,
    }) as StepOut;

  it('still draws a row per step and picks it by node id', () => {
    const onSelect = vi.fn();
    render(
      <RunTimeline
        steps={[step({}), step({ step_index: 1, node_id: null, node_type: 'tamtree.set' })]}
        label={(each) => each.node_id ?? each.node_type}
        selectedNodeId="fetch"
        onSelect={onSelect}
      />,
    );
    const [fetch, orphan] = screen.getAllByRole('button');
    expect(fetch).toHaveAccessibleName('fetch, succeeded, 2.0 s');
    expect(fetch).toHaveClass('bg-surface-2');
    expect(orphan).toBeDisabled();
    fireEvent.click(fetch);
    expect(onSelect).toHaveBeenCalledWith('fetch');
  });
});

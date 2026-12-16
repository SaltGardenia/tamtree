/**
 * The collapsed drawer's one-line answer — see `RunsSummary.tsx`. Three
 * states only: still loading (nothing), known-empty, and a real run.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { StudioRun } from '../../lib/api/flows';
import { RunsSummary } from './RunsSummary';

const NOW = Date.parse('2026-08-17T12:00:00Z');

function run(overrides: Partial<StudioRun> = {}): StudioRun {
  return {
    id: 'run-1',
    flow_id: 'flow-1',
    flow_version: 0,
    status: 'succeeded',
    error: null,
    created_at: '2026-08-17T11:00:00Z',
    started_at: '2026-08-17T11:00:00Z',
    completed_at: '2026-08-17T11:00:02Z',
    flow_name: 'Nightly sync',
    trigger_type: 'manual',
    step_count: 2,
    tokens_in: 0,
    tokens_out: 0,
    total_cost_usd: 0,
    trust_status: 'clean',
    trace_id: 'trace-1',
    output_ref: null,
    ...overrides,
  };
}

describe('RunsSummary', () => {
  it('says nothing while the latest run is still loading', () => {
    const { container } = render(<RunsSummary latest={undefined} now={NOW} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says there are no runs once that is known, not merely unloaded', () => {
    render(<RunsSummary latest={null} now={NOW} />);
    expect(screen.getByText('No runs yet')).toBeInTheDocument();
  });

  it('gives the last run\'s status and how long ago it was, in a glance', () => {
    render(<RunsSummary latest={run({ status: 'failed', created_at: '2026-08-17T11:55:00Z' })} now={NOW} />);
    expect(screen.getByText('Last run')).toBeInTheDocument();
    expect(screen.getByText('Failed')).toBeInTheDocument();
    expect(screen.getByText('5m ago')).toBeInTheDocument();
  });
});

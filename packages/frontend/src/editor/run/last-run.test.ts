import { describe, expect, it } from 'vitest';

import {
  formatCostUsd,
  formatRelativeTime,
  formatStepDuration,
  lastRunTelemetry,
} from './last-run';
import type { StepOut } from '../../lib/api/flows';

const T0 = 1_700_000_000_000;

function step(overrides: Partial<StepOut> = {}): StepOut {
  return {
    step_index: 0,
    node_id: 'seed',
    node_type: 'tamtree.set_fields',
    status: 'succeeded',
    output_ref: null,
    duration_ms: 180,
    error: null,
    tokens_in: 0,
    tokens_out: 0,
    cost_usd: 0,
    cost_source: null,
    model: null,
    provider: null,
    started_at: null,
    finished_at: new Date(T0 - 120_000).toISOString(),
    iteration: null,
    items_in: null,
    items_out: null,
    ports: null,
    variables: null,
    logs: null,
    ...overrides,
  };
}

describe('formatRelativeTime', () => {
  it('reads "just now" under a minute', () => {
    expect(formatRelativeTime(new Date(T0 - 30_000).toISOString(), T0)).toBe('just now');
    expect(formatRelativeTime(new Date(T0).toISOString(), T0)).toBe('just now');
  });

  it('steps through minutes, hours, days', () => {
    expect(formatRelativeTime(new Date(T0 - 120_000).toISOString(), T0)).toBe('2m ago');
    expect(formatRelativeTime(new Date(T0 - 2 * 3_600_000).toISOString(), T0)).toBe('2h ago');
    expect(formatRelativeTime(new Date(T0 - 3 * 86_400_000).toISOString(), T0)).toBe('3d ago');
  });

  it('never goes negative on clock skew', () => {
    expect(formatRelativeTime(new Date(T0 + 5_000).toISOString(), T0)).toBe('just now');
  });
});

describe('formatStepDuration', () => {
  it('reports sub-second durations in ms', () => {
    expect(formatStepDuration(0)).toBe('0 ms');
    expect(formatStepDuration(180)).toBe('180 ms');
    expect(formatStepDuration(999)).toBe('999 ms');
  });

  it('reports a second or more with one decimal', () => {
    expect(formatStepDuration(1000)).toBe('1.0 s');
    expect(formatStepDuration(1800)).toBe('1.8 s');
    expect(formatStepDuration(12_340)).toBe('12.3 s');
  });
});

describe('formatCostUsd', () => {
  it('omits a step that spent nothing', () => {
    expect(formatCostUsd(0)).toBeNull();
  });

  it('floors to <$0.001 below the smallest printable amount', () => {
    expect(formatCostUsd(0.0002)).toBe('<$0.001');
  });

  it('prints three decimals otherwise', () => {
    expect(formatCostUsd(0.002)).toBe('$0.002');
    expect(formatCostUsd(1.5)).toBe('$1.500');
  });
});

describe('lastRunTelemetry', () => {
  it('renders relative time, duration and cost for a succeeded step', () => {
    const steps = [step({ node_id: 'seed', duration_ms: 180, cost_usd: 0.002 })];
    expect(lastRunTelemetry(steps, 'seed', T0)).toEqual({
      label: 'ran 2m ago · 180 ms · $0.002',
      tone: 'normal',
    });
  });

  it('omits the cost segment for a step that spent nothing', () => {
    const steps = [step({ node_id: 'seed', duration_ms: 180, cost_usd: 0 })];
    expect(lastRunTelemetry(steps, 'seed', T0)).toEqual({
      label: 'ran 2m ago · 180 ms',
      tone: 'normal',
    });
  });

  it('reads "failed" in danger tone for a failed last step', () => {
    const steps = [step({ node_id: 'seed', status: 'failed', duration_ms: 180 })];
    expect(lastRunTelemetry(steps, 'seed', T0)).toEqual({
      label: 'failed 2m ago · 180 ms',
      tone: 'danger',
    });
  });

  it('returns null for a node the run never reached', () => {
    const steps = [step({ node_id: 'seed' })];
    expect(lastRunTelemetry(steps, 'other', T0)).toBeNull();
  });

  it('returns null for a step with no finished_at', () => {
    const steps = [step({ node_id: 'seed', finished_at: null })];
    expect(lastRunTelemetry(steps, 'seed', T0)).toBeNull();
  });

  it('omits the duration segment when duration_ms is null', () => {
    const steps = [step({ node_id: 'seed', duration_ms: null })];
    expect(lastRunTelemetry(steps, 'seed', T0)).toEqual({
      label: 'ran 2m ago',
      tone: 'normal',
    });
  });
});

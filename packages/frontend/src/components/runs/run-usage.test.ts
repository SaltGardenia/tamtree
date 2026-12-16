import { describe, expect, it } from 'vitest';

import type { StepOut } from '../../lib/api/flows';
import { costLabel, costNote, runUsage } from './run-usage';

/* Moved here with the function itself (Bucket 2). It used to live in
   `RunDetailPage.test.tsx`, which is where it was written and where it would
   have stayed pinning the arithmetic to one of the two surfaces that now share
   it. */

const step = (overrides: Partial<StepOut>): StepOut => ({
  step_index: 0,
  node_id: 'start',
  node_type: 'tamtree.manual_trigger',
  status: 'succeeded',
  output_ref: null,
  duration_ms: 12,
  error: null,
  tokens_in: 0,
  tokens_out: 0,
  cost_usd: 0,
  cost_source: null,
  model: null,
  provider: null,
  started_at: null,
  finished_at: null,
  iteration: null,
  items_in: null,
  items_out: null,
  ports: null,
  variables: null,
  logs: null,
  ...overrides,
});

describe('runUsage', () => {
  const run = (over: Partial<Parameters<typeof runUsage>[0]> = {}) => ({
    status: 'succeeded',
    tokens_in: 0,
    tokens_out: 0,
    total_cost_usd: 0,
    ...over,
  });

  it('prefers the run row rollup once the run has ended', () => {
    const steps = [step({ tokens_in: 1, tokens_out: 1, cost_usd: 0.5 })];
    // The rollup disagrees with the steps on purpose: the server wins.
    expect(runUsage(run({ tokens_in: 120, tokens_out: 45, total_cost_usd: 0.31 }), steps)).toEqual({
      tokens: 165,
      cost: 0.31,
      // The run row stores a total and not the sources behind it, so there is
      // nothing honest to say about provenance here.
      source: null,
      unpricedSteps: 0,
      meteredSteps: 0,
      pinnedSteps: 0,
      reusedSteps: 0,
    });
  });

  it('sums the steps while the run is still going', () => {
    // `record_run_status` only rolls up in the terminal transition, so a
    // running run's row reads zero — trusting it would show "free" mid-flight.
    const steps = [
      step({ tokens_in: 100, tokens_out: 20, cost_usd: 0.02 }),
      step({ step_index: 1, node_id: 'b', tokens_in: 30, tokens_out: 10, cost_usd: 0.01 }),
    ];
    expect(runUsage(run({ status: 'running' }), steps)).toEqual({
      tokens: 160,
      cost: 0.03,
      source: null,
      unpricedSteps: 0,
      meteredSteps: 0,
      pinnedSteps: 0,
      reusedSteps: 0,
    });
  });

  it('falls back to the steps when a finished run never rolled up', () => {
    const steps = [step({ tokens_in: 5, tokens_out: 5, cost_usd: 0.1 })];
    expect(runUsage(run(), steps)).toEqual({
      tokens: 10,
      cost: 0.1,
      source: null,
      unpricedSteps: 0,
      meteredSteps: 0,
      pinnedSteps: 0,
      reusedSteps: 0,
    });
  });

  it('reports the weakest source in a summed run, not the best one', () => {
    const steps = [
      step({ tokens_in: 100, tokens_out: 20, cost_usd: 0.02, cost_source: 'billed' }),
      step({
        step_index: 1,
        node_id: 'b',
        tokens_in: 30,
        tokens_out: 10,
        cost_usd: 0.01,
        cost_source: 'catalog',
      }),
    ];
    expect(runUsage(run({ status: 'running' }), steps)).toMatchObject({
      cost: 0.03,
      source: 'catalog',
      unpricedSteps: 0,
      meteredSteps: 2,
      pinnedSteps: 0,
      reusedSteps: 0,
    });
  });

  it('counts the steps whose spend is in no total at all', () => {
    // The unpriced step's tokens are real and its cost is null. Summing it as
    // zero and saying nothing is the original bug; the count is the "saying".
    const steps = [
      step({ tokens_in: 100, tokens_out: 20, cost_usd: 0.02, cost_source: 'billed' }),
      step({
        step_index: 1,
        node_id: 'b',
        tokens_in: 900,
        tokens_out: 400,
        cost_usd: null,
        cost_source: 'unpriced',
      }),
    ];
    expect(runUsage(run({ status: 'running' }), steps)).toEqual({
      tokens: 1420,
      cost: 0.02,
      source: 'unpriced',
      unpricedSteps: 1,
      meteredSteps: 2,
      pinnedSteps: 0,
      reusedSteps: 0,
    });
  });

  it('counts pinned steps, and keeps counting after the run has rolled up', () => {
    // Run 01a0d34d: eight steps replayed pins and nothing metered ran. The run
    // row's total is zero, so the steps are the only place the reason lives.
    const steps = [
      step({ node_id: 'script', origin: 'pinned' }),
      step({ step_index: 1, node_id: 'narrate', origin: 'pinned' }),
      step({ step_index: 2, node_id: 'draft', origin: 'executed' }),
    ];
    expect(runUsage(run(), steps)).toMatchObject({
      cost: 0,
      meteredSteps: 0,
      pinnedSteps: 2,
      reusedSteps: 0,
    });
  });

  it('counts the stand-ins that reused a past run’s output apart', () => {
    const steps = [
      step({ node_id: 'topic', origin: 'pinned', source: 'recorded', source_run_id: 'run-e8f61d' }),
      step({ step_index: 1, node_id: 'script', origin: 'pinned', source: 'recorded', stale: true }),
      step({ step_index: 2, node_id: 'settings', origin: 'pinned', source: 'pinned' }),
    ];
    expect(runUsage(run(), steps)).toMatchObject({ pinnedSteps: 3, reusedSteps: 2 });
  });

  it('still reports an unpriced step beside a finished run total', () => {
    // Run 01a0d310: $2.88 on the run row, narration unpriced on its step.
    const steps = [
      step({ node_id: 'clip', cost_usd: 2.88, cost_source: 'billed' }),
      step({ step_index: 1, node_id: 'narrate', cost_usd: null, cost_source: 'unpriced' }),
    ];
    expect(runUsage(run({ total_cost_usd: 2.88 }), steps)).toMatchObject({
      cost: 2.88,
      unpricedSteps: 1,
      meteredSteps: 2,
    });
  });
});

describe('costLabel', () => {
  const zero = { total_cost_usd: 0, tokens_in: 0, tokens_out: 0 };

  it('never says free for a total nothing could price', () => {
    const chat = { ...zero, tokens_in: 900, metered_steps: 4, unpriced_steps: 4, pinned_steps: 0 };
    expect(costLabel(chat)).toBe('—');
    expect(costNote(chat)).toBe('4 steps made calls that could not be priced');
  });

  it('says No spend where nothing metered ran', () => {
    expect(costLabel({ ...zero, metered_steps: 0, pinned_steps: 0, unpriced_steps: 0 })).toBe(
      'No spend',
    );
  });

  it('marks a known total with unpriced calls beside it as a floor', () => {
    const row = { ...zero, total_cost_usd: 0.25, metered_steps: 3, unpriced_steps: 1 };
    expect(costLabel(row)).toMatch(/\+$/);
  });

  it('falls back to the bare figure from a server that sent no counts', () => {
    expect(costLabel(zero)).toBe('Free');
    expect(costNote(zero)).toBeUndefined();
  });
});

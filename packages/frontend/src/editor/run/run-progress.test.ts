import { describe, expect, it } from 'vitest';

import { newRunProgress, type RunProgress } from './run';
import { formatElapsed, runSummary } from './run-progress';
import type { NodeRunState } from './run';
import type { RunStatus } from '../types';

const T0 = 1_700_000_000_000;

const node = (status: RunStatus): NodeRunState => ({
  status,
  outputRef: null,
  durationMs: null,
  stepStatus: null,
  error: null,
  startedAt: null,
});

function progress(
  nodes: Record<string, RunStatus>,
  overrides: Partial<RunProgress> = {},
): RunProgress {
  return {
    ...newRunProgress('run-1', 5, T0),
    nodes: Object.fromEntries(Object.entries(nodes).map(([id, s]) => [id, node(s)])),
    ...overrides,
  };
}

describe('formatElapsed', () => {
  it('always carries a unit', () => {
    expect(formatElapsed(0)).toBe('0s');
    // A sub-second run reading "0s" claims it took no time at all.
    expect(formatElapsed(400)).toBe('<1s');
    expect(formatElapsed(4_400)).toBe('4s');
    expect(formatElapsed(59_999)).toBe('59s');
    expect(formatElapsed(72_000)).toBe('1m 12s');
    expect(formatElapsed(7_500_000)).toBe('2h 5m');
  });

  it('never goes negative on a clock that jumped', () => {
    expect(formatElapsed(-5_000)).toBe('0s');
  });
});

describe('runSummary', () => {
  it('counts terminal steps, not started ones', () => {
    const summary = runSummary(
      progress({ a: 'succeeded', b: 'failed', c: 'running' }),
      5,
      T0,
      T0 + 12_000,
    );
    expect(summary.completed).toBe(2);
    expect(summary.total).toBe(5);
    expect(summary.fraction).toBeCloseTo(0.4);
  });

  it('states elapsed and steps, and never a percentage of time', () => {
    const summary = runSummary(progress({ a: 'succeeded' }), 5, T0, T0 + 12_000);
    expect(summary.label).toBe('12s · 1 of 5 steps');
    expect(summary.label).not.toMatch(/%/);
  });

  it('names a finished run in two layers — a short headline and the facts', () => {
    const done = progress(
      { a: 'succeeded', b: 'succeeded' },
      { status: 'succeeded', endedAt: T0 + 8_000 },
    );
    const summary = runSummary(done, 2, T0, T0 + 999_999);
    expect(summary.headline).toBe('Run finished');
    expect(summary.detail).toBe('8s · 2 of 2 steps');
    expect(summary.label).toBe('Ran in 8s · 2 of 2 steps');
  });

  /* The headline names the step it failed at — "where" is the question
     that always follows "it failed" — but the failure *message* still stays in
     the dropdown, which is what this test has always been about. */
  it('names the failing step in the headline and keeps the reason off it', () => {
    const failed = progress(
      { a: 'succeeded', b: 'failed' },
      { status: 'failed', endedAt: T0 + 5_000, error: 'division by zero' },
    );
    const summary = runSummary(failed, 5, T0);
    expect(summary.headline).toBe('Failed at "b"');
    expect(summary.headline).not.toContain('division by zero');
    expect(summary.failedStep).toBe('b');
    expect(summary.detail).toBe('5s · 2 of 5 steps');
    // The hairline's `aria-valuetext` is about the run, not about one step.
    expect(summary.label).toBe('Run failed · 5s');
  });

  /* A run can fail with no step having failed — a trigger error, a worker that
     died before the first step. Naming a step then would be inventing one. */
  it('falls back to "Run failed" when no step reported a failure', () => {
    const failed = progress({ a: 'succeeded' }, { status: 'failed', endedAt: T0 + 5_000 });
    const summary = runSummary(failed, 5, T0);
    expect(summary.headline).toBe('Run failed');
    expect(summary.failedStep).toBeNull();
  });

  /* The first failure, not the last: `nodes` is in the order the stream
     reported them, and anything that failed after the step which stopped the
     run failed because of it. */
  it('blames the first step to fail, not the last', () => {
    const failed = progress(
      { a: 'failed', b: 'failed' },
      { status: 'failed', endedAt: T0 + 5_000 },
    );
    expect(runSummary(failed, 5, T0).failedStep).toBe('a');
  });

  /* The headline sits on the toolbar rail beside Save and Publish. A step id
     long enough to push them off it is clipped here rather than in CSS, so
     every consumer of the headline is clipped the same way. */
  it('clips a step name too long for the rail', () => {
    const failed = progress(
      { fetch_customer_invoices_for_reconciliation: 'failed' },
      { status: 'failed', endedAt: T0 + 5_000 },
    );
    const summary = runSummary(failed, 5, T0);
    expect(summary.headline).toBe('Failed at "fetch_customer_invoices…"');
    // The full id is still there for anything that needs to match on it.
    expect(summary.failedStep).toBe('fetch_customer_invoices_for_reconciliation');
  });

  /* A finished run's elapsed time is a fixed number. Without `endedAt` the
     readout would keep climbing every time anything re-rendered it. */
  it('freezes elapsed at the moment the run ended', () => {
    const done = progress({ a: 'succeeded' }, { status: 'succeeded', endedAt: T0 + 3_000 });
    expect(runSummary(done, 1, T0, T0 + 60_000).elapsedMs).toBe(3_000);
    expect(runSummary(done, 1, T0, T0 + 600_000).elapsedMs).toBe(3_000);
  });

  it('stops and reports the failure', () => {
    const failed = progress(
      { a: 'succeeded', b: 'failed' },
      { status: 'failed', endedAt: T0 + 5_000 },
    );
    const summary = runSummary(failed, 5, T0);
    expect(summary.failed).toBe(true);
    expect(summary.label).toBe('Run failed · 5s');
    // The bar stops where the run stopped — it does not race to full.
    expect(summary.fraction).toBeCloseTo(0.4);
  });

  it('flags a failure the run status has not caught up with yet', () => {
    // `step_complete` with a failure arrives before `run_failed`.
    expect(runSummary(progress({ a: 'failed' }), 5, T0).failed).toBe(true);
  });

  /* A loop's inner steps can report more ids than the flow has nodes; the bar
     must not overshoot, and the count must not read "7 of 5". */
  it('clamps a run that reports more steps than the flow has', () => {
    const summary = runSummary(
      progress({ a: 'succeeded', b: 'succeeded', c: 'succeeded' }),
      2,
      T0,
      T0 + 1_000,
    );
    expect(summary.fraction).toBe(1);
    expect(summary.label).toBe('1s · 2 of 2 steps');
  });

  it('degrades sanely when the step total is unknown', () => {
    const summary = runSummary(progress({ a: 'succeeded' }), 0, T0, T0 + 1_000);
    expect(summary.fraction).toBe(0);
    expect(summary.label).toBe('1s · 1 steps');
  });

  it('is at zero before anything has reported', () => {
    const summary = runSummary(progress({}), 5, T0, T0);
    expect(summary).toMatchObject({ completed: 0, fraction: 0, failed: false, elapsed: '0s' });
  });
});

/* The header chip appends spend once the run has actually stopped — a
   mid-run number would imply a precision the event stream doesn't guarantee
   (cost arrives via `usage`, not per-step). */
describe('runSummary — cost', () => {
  it('never appends cost while the run is still in flight', () => {
    const running = progress(
      { a: 'succeeded' },
      { usage: { tokensIn: 10, tokensOut: 5, costUsd: 0.012 } },
    );
    expect(runSummary(running, 5, T0, T0 + 12_000).label).toBe('12s · 1 of 5 steps');
  });

  it('appends cost on a succeeded run that spent something', () => {
    const done = progress(
      { a: 'succeeded', b: 'succeeded' },
      { status: 'succeeded', endedAt: T0 + 12_000, usage: { tokensIn: 10, tokensOut: 5, costUsd: 0.012 } },
    );
    expect(runSummary(done, 2, T0, T0 + 999_999).label).toBe('Ran in 12s · 2 of 2 steps · $0.012');
  });

  it('omits the cost segment when the run spent nothing', () => {
    const done = progress(
      { a: 'succeeded' },
      { status: 'succeeded', endedAt: T0 + 8_000, usage: { tokensIn: 0, tokensOut: 0, costUsd: 0 } },
    );
    expect(runSummary(done, 1, T0, T0 + 999_999).label).toBe('Ran in 8s · 1 of 1 steps');
  });

  it('omits the cost segment when no usage event ever arrived', () => {
    const done = progress({ a: 'succeeded' }, { status: 'succeeded', endedAt: T0 + 8_000 });
    expect(runSummary(done, 1, T0, T0 + 999_999).label).toBe('Ran in 8s · 1 of 1 steps');
  });

  it('appends cost on a failed run too', () => {
    const failed = progress(
      { a: 'failed' },
      { status: 'failed', endedAt: T0 + 5_000, usage: { tokensIn: 3, tokensOut: 2, costUsd: 0.0002 } },
    );
    expect(runSummary(failed, 1, T0).label).toBe('Run failed · 5s · <$0.001');
  });
});

describe('runSummary — a run parked on a gate', () => {
  it('says where it is waiting, and stops claiming it is running', () => {
    const parked = progress(
      { fetch: 'succeeded', gate: 'running' },
      {
        status: 'awaiting_human',
        awaitingHuman: {
          kind: 'approval',
          prompt: 'Refund 240?',
          pendingTool: null,
          nodeId: 'approve_refund',
        },
      },
    );
    const summary = runSummary(parked, 5, T0, T0 + 12_000);

    expect(summary.status).toBe('awaiting_human');
    expect(summary.headline).toBe('Waiting for you at "approve_refund"');
    /* No elapsed in the label: the chip's clock only ticks while the status is
       `running`, so on a parked run it would freeze at the moment of parking
       and then jump on the next unrelated re-render. */
    expect(summary.label).toBe('Waiting for you · 1 of 5 steps');
    // And no cost — the run has not stopped, it is waiting.
    expect(summary.label).not.toContain('$');
  });

  it('falls back to the bare ask when the gate named no node', () => {
    const parked = progress(
      { gate: 'running' },
      {
        status: 'awaiting_human',
        awaitingHuman: { kind: 'approval', prompt: 'Ship it?', pendingTool: null, nodeId: null },
      },
    );
    expect(runSummary(parked, 5, T0, T0 + 1_000).headline).toBe('Waiting for you');
  });
});

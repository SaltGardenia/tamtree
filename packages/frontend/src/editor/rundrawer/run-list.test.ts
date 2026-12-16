import { describe, expect, it } from 'vitest';

import type { StudioRun } from '../../lib/api/flows';
import { DRAWER_DEFAULT_PX, DRAWER_MIN_PX } from './drawer-layout';
import {
  RUN_LIST_DEFAULT_ROWS,
  RUN_LIST_MIN_ROWS,
  runDetailText,
  runListPageSize,
  runRowTone,
} from './run-list';

function run(overrides: Partial<StudioRun> = {}): StudioRun {
  return {
    id: '01a00f00-0000-0000-0000-000000000000',
    flow_id: 'flow-1',
    flow_version: 0,
    status: 'succeeded',
    error: null,
    created_at: '2026-08-17T09:00:00Z',
    started_at: '2026-08-17T09:00:00Z',
    completed_at: '2026-08-17T09:00:02Z',
    flow_name: 'Nightly sync',
    trigger_type: 'manual',
    step_count: 4,
    tokens_in: 0,
    tokens_out: 0,
    total_cost_usd: 0,
    trust_status: 'clean',
    ...overrides,
  } as StudioRun;
}

/* One drawer height, the user's, and the list fits itself to it. The
   drawer never resizes itself to suit a page size, because its height is
   dragged and persisted and a per-mode height cannot say which height a drag
   in list mode writes. */
describe('runListPageSize', () => {
  it('asks for what the drawer can actually show, not a round number', () => {
    // 270px of drawer is a header, five rows and a pager — so the default
    // height lands on the floor. The design leaves raising `DRAWER_DEFAULT_PX` open if
    // that proves too tight; it must not become a second, list-only height.
    expect(runListPageSize(DRAWER_DEFAULT_PX)).toBe(RUN_LIST_MIN_ROWS);
    // A drawer dragged to half a laptop screen shows what it has room for.
    expect(runListPageSize(600)).toBe(11);
  });

  it('never drops below a page worth having, however short the drawer', () => {
    // Paging a flow's history five at a time is already worse than the link
    // out to /runs; below that it is not a list at all.
    expect(runListPageSize(DRAWER_MIN_PX)).toBe(RUN_LIST_MIN_ROWS);
    expect(runListPageSize(0)).toBe(RUN_LIST_MIN_ROWS);
  });

  it('caps a very tall drawer rather than asking for everything', () => {
    expect(runListPageSize(4_000)).toBe(25);
  });

  it('answers with the default when there is no height to measure', () => {
    expect(runListPageSize(Number.NaN)).toBe(RUN_LIST_DEFAULT_ROWS);
  });
});

/* Rule 05 — status is an edge. Only the states worth finding at a glance get
   one; a tone on every row is forty badges wearing a different hat. */
describe('runRowTone', () => {
  it('marks the rows a reader is scanning for', () => {
    expect(runRowTone('failed')).toBe('danger');
    expect(runRowTone('running')).toBe('running');
    expect(runRowTone('queued')).toBe('running');
    expect(runRowTone('awaiting_human')).toBe('warn');
  });

  it('leaves a settled run unmarked', () => {
    expect(runRowTone('succeeded')).toBeUndefined();
    expect(runRowTone('cancelled')).toBeUndefined();
  });
});

/* The Detail column is why this list is worth having in the drawer. A page of
   `Failed · 4 steps · 1.2 s` makes you open runs one at a time to find out
   which broke where; this answers it in the list. */
describe('runDetailText', () => {
  it('names the failing step and the worker’s own sentence', () => {
    const detail = runDetailText(
      run({
        status: 'failed',
        error: {
          code: 'workflow.invalid_expression',
          message: 'The vendor refused the request.',
          node_id: 'enrich',
          attempt: '1',
        },
      }),
    );
    expect(detail).toEqual({
      step: 'enrich',
      text: 'The vendor refused the request.',
      tone: 'danger',
    });
  });

  it('still says a failure failed when this build cannot classify it', () => {
    // An unlabelled row beats a wrong label — the run detail explains in full.
    const detail = runDetailText(run({ status: 'failed', error: {} }));
    expect(detail).toEqual({ step: null, text: 'This run failed.', tone: 'danger' });
  });

  it('says how far a run still going has got', () => {
    expect(runDetailText(run({ status: 'running', step_count: 2 })).text).toBe('2 steps so far');
    expect(runDetailText(run({ status: 'queued', step_count: 0 })).text).toBe('0 steps so far');
  });

  it('says how much a finished run did, and counts one step as one', () => {
    expect(runDetailText(run()).text).toBe('4 steps');
    expect(runDetailText(run({ step_count: 1 })).text).toBe('1 step');
  });
});

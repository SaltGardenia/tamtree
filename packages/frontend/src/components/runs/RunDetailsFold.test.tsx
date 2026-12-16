import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import { RunDetailsFold } from './RunDetailsFold';
import type { RunEventOut, StepOut, StudioRun } from '../../lib/api/flows';
import type { RunUsage } from './run-usage';

const RUN: StudioRun = {
  id: '01980000-0000-7000-8000-00000000000a',
  flow_id: 'flow-1',
  flow_version: 3,
  status: 'succeeded',
  error: null,
  created_at: '2026-07-06T10:00:00',
  started_at: '2026-07-06T10:00:02',
  completed_at: '2026-07-06T10:00:10',
  flow_name: 'Support Assistant',
  trigger_type: 'api',
  step_count: 2,
  tokens_in: 100,
  tokens_out: 40,
  total_cost_usd: 0.42,
  trust_status: 'clean',
  trace_id: 'abc',
  output_ref: null,
};

const step = (overrides: Partial<StepOut> = {}): StepOut => ({
  step_index: 0,
  node_id: 'greet',
  node_type: 'tamtree.llm_chat',
  status: 'succeeded',
  output_ref: null,
  duration_ms: 10,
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

function mount(
  run: Partial<StudioRun> = {},
  steps: StepOut[] = [],
  usage: RunUsage = { tokens: 140, cost: 0.42, source: 'billed', unpricedSteps: 0, meteredSteps: 1, pinnedSteps: 0, reusedSteps: 0 },
  events?: RunEventOut[],
) {
  return render(
    <MemoryRouter>
      <RunDetailsFold
        run={{ ...RUN, ...run }}
        steps={steps}
        usage={usage}
        traceLinks={[]}
        events={events}
      />
    </MemoryRouter>,
  );
}

describe('RunDetailsFold', () => {
  it('opens by default, because every field in it was on the page before', () => {
    // A disclosure that starts closed *removes* information in the change that
    // was supposed to reorganise it.
    mount();
    // Lower case, as the design's summary caption is drawn — it is an aside
    // to the title beside it, not a heading of its own.
    expect(screen.getByText('cost, checks, version, timing')).toBeInTheDocument();
    expect(screen.getByText('What it cost')).toBeVisible();
  });

  it('breaks the cost down by model, which a total cannot', () => {
    mount({}, [
      step({ model: 'claude-opus-5', cost_usd: 0.3 }),
      step({ step_index: 1, model: 'claude-haiku-4-5', cost_usd: 0.02 }),
      step({ step_index: 2, model: 'claude-opus-5', cost_usd: 0.1 }),
    ]);
    // Summed per model, biggest first — two steps on one model is one row.
    const rows = screen.getAllByText(/claude-/).map((el) => el.textContent);
    expect(rows).toEqual(['claude-opus-5', 'claude-haiku-4-5']);
  });

  it('tells a run that cost nothing apart from one that has not finished', () => {
    mount({ status: 'succeeded' }, [], { tokens: 0, cost: 0, source: null, unpricedSteps: 0, meteredSteps: 0, pinnedSteps: 0, reusedSteps: 0 });
    expect(screen.getByText('Nothing in this run reports usage, so it spent nothing.')).toBeInTheDocument();

    mount({ status: 'running' }, [], { tokens: 0, cost: 0, source: null, unpricedSteps: 0, meteredSteps: 0, pinnedSteps: 0, reusedSteps: 0 });
    expect(
      screen.getByText('Nothing totalled yet — the cost is written when the run ends.'),
    ).toBeInTheDocument();
  });

  it('says what the checks did, not how the run went', () => {
    // `trust_status` is independent of `status`: this run succeeded *and*
    // something in it was blocked.
    mount({ trust_status: 'blocked' });
    expect(screen.getByText('A guardrail blocked content on this run.')).toBeInTheDocument();
  });

  it('prints a sub-second wait at a scale that has digits for it', () => {
    // "0.0 s waiting" beside a meter showing 14% reads as a contradiction.
    mount({ created_at: '2026-07-06T10:00:00.000', started_at: '2026-07-06T10:00:00.030' });
    expect(screen.getByText('30 ms')).toBeInTheDocument();
  });

  it('splits the wall clock into waiting and working', () => {
    // Two different problems with two different fixes: queueing is capacity,
    // working is the workflow.
    mount();
    expect(screen.getByText('Waiting to start')).toBeInTheDocument();
    expect(screen.getByText('2.0 s')).toBeInTheDocument();
    expect(screen.getByText('8.0 s')).toBeInTheDocument();
    expect(screen.getByText('20% of the time was spent waiting, before any work began.')).toBeInTheDocument();
  });

  it('says a run that has not started has spent nothing', () => {
    mount({ started_at: null, completed_at: null, status: 'queued' });
    expect(screen.getByText('It has not started yet — nothing has been spent.')).toBeInTheDocument();
  });

  it('links the version history at an address it actually has', () => {
    // The dialog lives inside the editor behind local state; `?history=1` is
    // what gives it a URL, the same way `?node=` gives a step one.
    mount();
    expect(screen.getByRole('link', { name: /See version history/ })).toHaveAttribute(
      'href',
      '/flows/flow-1/edit?history=1',
    );
  });

  it('says a draft run ran the draft, and a published one may be stale', () => {
    mount({ flow_version: 0 });
    expect(screen.getByText('Draft')).toBeInTheDocument();
    expect(screen.getByText(/the draft itself has probably moved on/)).toBeInTheDocument();
  });

  it('says tokens were used but not costed, not that an old crew run spent nothing', () => {
    // Crew usage rows before 2026-11-06 carry no cost_source: no metered step.
    const NONE = { cost: 0, source: null, unpricedSteps: 0, meteredSteps: 0, pinnedSteps: 0, reusedSteps: 0 };
    mount({ status: 'succeeded' }, [], { ...NONE, tokens: 5321 });
    expect(screen.getByText('This run used tokens, but what they cost was not recorded.')).toBeInTheDocument();
    expect(screen.getByText('5.3k')).toBeInTheDocument();
    expect(screen.queryByText(/spent nothing/)).not.toBeInTheDocument();
  });
});

describe('RunDetailsFold — checks that couldn’t run', () => {
  const NO_JUDGE =
    'detector error (RuntimeError): no guardrail judge model configured (guardrail_model_profile)';
  const check = (seq: number, detail: string | null): RunEventOut => ({
    seq,
    event: 'guardrail',
    member: null,
    iteration: null,
    step_id: 'crew',
    created_at: '2026-11-13T10:00:00Z',
    payload: { event: 'guardrail', rule: 'llm_judge', action: 'allow', detail },
  });
  const USAGE: RunUsage = { tokens: 140, cost: 0.42, source: 'billed', unpricedSteps: 0, meteredSteps: 1, pinnedSteps: 0, reusedSteps: 0 };

  it('reads as today with no events, or with no check that errored', () => {
    mount({}, [], USAGE);
    expect(screen.getByText('All passed')).toBeInTheDocument();
    mount({}, [], USAGE, [check(1, null)]);
    expect(screen.getAllByText('All passed')).toHaveLength(2);
    expect(screen.queryByText(/couldn’t run/)).not.toBeInTheDocument();
  });

  it('says a clean run whose every check errored went out unchecked', () => {
    mount({}, [], USAGE, [check(1, NO_JUDGE), check(2, NO_JUDGE)]);
    expect(screen.getByText('Not checked')).toBeInTheDocument();
    expect(screen.queryByText('All passed')).not.toBeInTheDocument();
    expect(
      screen.getByText('2 checks couldn’t run, so this run went out unchecked.'),
    ).toBeInTheDocument();
  });

  it('says a clean run with some errored checks was partly checked', () => {
    mount({}, [], USAGE, [check(1, 'detector error (Timeout): boom'), check(2, null), check(3, null)]);
    expect(screen.getByText('Partly checked')).toBeInTheDocument();
    expect(
      screen.getByText('1 of 3 checks couldn’t run. Nothing was flagged by the rest.'),
    ).toBeInTheDocument();
    // Only the judge-model cause is named; any other detail is never shown.
    expect(screen.queryByText('No judge model is set.', { exact: false })).not.toBeInTheDocument();
    expect(screen.queryByText(/boom/)).not.toBeInTheDocument();
  });

  it('keeps the verdict of a run that was not clean, and adds the count', () => {
    mount({ trust_status: 'blocked' }, [], USAGE, [check(1, NO_JUDGE), check(2, null)]);
    expect(screen.getByText('A guardrail blocked content on this run.')).toBeInTheDocument();
    expect(screen.getByText('1 check couldn’t run.')).toBeInTheDocument();
    expect(screen.queryByText('Partly checked')).not.toBeInTheDocument();
  });

  it('names a missing judge model and links to where one is set, never the raw detail', () => {
    mount({}, [], USAGE, [check(1, NO_JUDGE)]);
    expect(screen.getByText('1 check couldn’t run, so this run went out unchecked.')).toBeInTheDocument();
    expect(screen.getByText('No judge model is set.', { exact: false })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Set a judge model' })).toHaveAttribute('href', '/trust');
    expect(document.body.textContent).not.toContain('detector error');
    expect(document.body.textContent).not.toContain('guardrail_model_profile');
  });
});

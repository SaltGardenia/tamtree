import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { StepTestResult } from '../../lib/api/flows';

const testStep = vi.fn();
const getRunPlan = vi.fn();
const getStepContract = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  testStep: (...args: unknown[]) => testStep(...args),
  getRunPlan: (...args: unknown[]) => getRunPlan(...args),
  getStepContract: (...args: unknown[]) => getStepContract(...args),
}));

const { StepWorkbench } = await import('./StepWorkbench');
const { clearAttempts } = await import('./attempts');
const { planSummary } = await import('./WorkbenchHeader');
const { InRunBannerSlot } = await import('./run-banner-slot');
const { useInsertTargetClaim } = await import('./insert-target');

/** A Settings field as far as the Input pane cares: it claims the insert
 *  target on focus and takes the spelled text. */
function ClaimingField({ onText }: { onText: (raw: string) => void }) {
  const claim = useInsertTargetClaim('Prompt', 'Prompt', () => undefined, onText);
  return <input aria-label="Prompt" onFocus={claim.onFocus} />;
}

function result(overrides: Partial<StepTestResult> = {}): StepTestResult {
  return {
    node_id: 'send',
    status: 'succeeded',
    ports: { main: [{ json: { status: 'dry_run' } }] },
    logs: null,
    sent: { kind: 'email', to: 'ada@acme.io', dry_run: true },
    dry_run: true,
    duration_ms: 412,
    tokens_in: 0,
    tokens_out: 0,
    cost_usd: null,
    error: null,
    error_field: null,
    pinned: false,
    upstream: [],
    plan: [],
    ...overrides,
  };
}

function renderBench(
  props: Partial<Parameters<typeof StepWorkbench>[0]> = {},
  url = '/flows/f1?case=c1',
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <StepWorkbench
          nodeId="send"
          upstreamSteps={[]}
          isFirstStep
          flowId="f1"
          stepName="send"
          params={{ to: '{{ $json.email }}' }}
          hasDownstream
          getDefinition={() => ({ nodes: [] })}
          onContinue={vi.fn()}
          {...props}
        >
          {props.children ?? <div>settings</div>}
        </StepWorkbench>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('StepWorkbench (3.3-4.4)', () => {
  beforeEach(async () => {
    clearAttempts();
    (await import('./step-rail')).clearCarriedInputs();
    localStorage.clear();
    sessionStorage.clear();
    testStep.mockReset();
    getRunPlan.mockReset();
    getRunPlan.mockResolvedValue({ plan: [] });
    getStepContract.mockReset();
    getStepContract.mockRejectedValue(new Error('not mocked'));
  });
  afterEach(() => {
    clearAttempts();
    sessionStorage.clear();
  });

  it('shows no test control on a run’s data, only Test step (run edit mode)', () => {
    renderBench({}, '/flows/f1?run=r1&mode=edit');
    expect(screen.queryByTestId('test-with-trigger')).not.toBeInTheDocument();
    expect(screen.getByTestId('test-step')).toBeInTheDocument();
  });

  it('Test step runs on the Test with case, as a dry run, and keeps the attempt', async () => {
    testStep.mockResolvedValue(result());
    renderBench();

    fireEvent.click(screen.getByTestId('test-step'));

    await waitFor(() => expect(screen.getByTestId('attempt-nav')).toHaveTextContent('attempt 1 of 1'));
    expect(testStep).toHaveBeenCalledWith('f1', 'send', {
      mode: 'dry_run',
      live: [],
      definition: { nodes: [] },
      source: { case_id: 'c1' },
    });
    const output = screen.getByRole('region', { name: 'Output' });
    expect(within(output).getByTestId('output-status')).toHaveTextContent('Dry run');
    fireEvent.click(within(output).getByRole('tab', { name: 'Sent' }));
    expect(within(output).getByTestId('output-sent')).toHaveTextContent('ada@acme.io');
  });

  it('steps back through attempts, newest first', async () => {
    testStep.mockResolvedValueOnce(result({ duration_ms: 1 }));
    testStep.mockResolvedValueOnce(result({ duration_ms: 2 }));
    renderBench();
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => screen.getByTestId('attempt-nav'));
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => expect(screen.getByTestId('attempt-nav')).toHaveTextContent('2 / 2'));
    fireEvent.click(screen.getByRole('button', { name: 'Older attempt' }));
    expect(screen.getByTestId('attempt-nav')).toHaveTextContent('1 / 2');
  });

  /* Send is the step's own choice on Test step's
     button, never a flow setting; nothing else sends. */
  it('sends the step for real only once Send is its choice', async () => {
    testStep.mockResolvedValue(result({ dry_run: false, sent: { kind: 'email' } }));
    renderBench({ sendPlanSteps: { sending: ['send'], blocked: [] } }, '/flows/f1');
    expect(screen.getByTestId('test-step-choice')).toHaveTextContent('Preview');
    fireEvent.pointerDown(screen.getByTestId('test-step-menu'), { button: 0, ctrlKey: false });
    fireEvent.click(await screen.findByRole('menuitem', { name: /send for real/i }));
    expect(screen.getByTestId('test-step-choice')).toHaveTextContent('Send');
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => expect(testStep).toHaveBeenCalledTimes(1));
    expect(testStep.mock.calls[0][2]).toMatchObject({ mode: 'dry_run', live: ['send'] });
  });

  it('holds Test step on a step that cannot dry-run until Send is picked', () => {
    renderBench({ sendPlanSteps: { sending: ['send'], blocked: ['send'] } }, '/flows/f1');
    expect(screen.getByTestId('test-step')).toBeDisabled();
    expect(screen.getByTestId('test-step-choice')).toHaveTextContent('choose');
  });

  it('says inline where the steps before it come from, and opens the full plan', async () => {
    const onContinue = vi.fn();
    getRunPlan.mockResolvedValue({
      plan: [
        { node_id: 'topic', node_type: 't', name: 'Topic', how: 'recorded', from_run_id: 'run-01a17d38e8f61d', side_effecting: false, mode: null },
        { node_id: 'settings', node_type: 't', name: 'Settings', how: 'run', from_run_id: null, side_effecting: false, mode: null, changed: [{ path: 'params.q', before: 1, after: 2 }] },
        { node_id: 'send', node_type: 't', name: 'Send', how: 'run', from_run_id: null, side_effecting: true, mode: 'dry_run' },
      ],
    });
    renderBench({ onContinue }, '/flows/f1');
    expect(await screen.findByTestId('test-step-plan')).toHaveTextContent(
      '↺ run #e8f61d for Topic · Settings runs (changed)',
    );
    fireEvent.click(screen.getByTestId('test-step-full-plan'));
    expect(onContinue).toHaveBeenCalledOnce();
  });

  it('tests from the pin through the Test step menu', async () => {
    testStep.mockResolvedValue(result({ pinned: true }));
    renderBench({ pinnedData: { send: [{ json: { ok: true } }] } as never });
    fireEvent.pointerDown(screen.getByTestId('test-step-menu'), { button: 0, ctrlKey: false });
    fireEvent.click(await screen.findByRole('menuitem', { name: /use pinned output/i }));
    await waitFor(() => expect(testStep).toHaveBeenCalledTimes(1));
    expect(testStep.mock.calls[0][2]).toMatchObject({ mode: 'pinned' });
  });

  it('states no mode on Continue from here: the run panel shows what sends', () => {
    renderBench({ sendPlanSteps: { sending: ['send'], blocked: [] } }, '/flows/f1');
    expect(screen.getByTestId('continue-from-here')).not.toHaveTextContent('dry');
    expect(screen.queryByTestId('send-plan')).toBeNull();
  });

  it('carries the attempt to the next step, which reads it as its input', async () => {
    testStep.mockResolvedValue(result({ ports: { main: [{ json: { greeting: 'hi' } }] } }));
    const onMoveTo = vi.fn();
    renderBench({ rail: { previous: [], next: [{ id: 'log', port: 'main' }] }, onMoveTo });
    fireEvent.click(screen.getByTestId('test-step'));
    fireEvent.click(await screen.findByTestId('open-next-step'));
    expect(onMoveTo).toHaveBeenCalledWith('log');
    const { carriedInput } = await import('./step-rail');
    expect(carriedInput('f1', 'log')).toEqual({
      from: 'send',
      dryRun: true,
      items: [{ json: { greeting: 'hi' } }],
    });
  });

  it('compares an attempt with the one before, and restores its config', async () => {
    testStep.mockResolvedValue(result());
    const onRestoreConfig = vi.fn();
    const view = renderBench({ onRestoreConfig, params: { subject: 'One' } });
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => screen.getByTestId('attempt-nav'));
    view.rerender(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={['/flows/f1?case=c1']}>
          <StepWorkbench
            nodeId="send"
            upstreamSteps={[]}
            isFirstStep
            flowId="f1"
            params={{ subject: 'Two' }}
            onRestoreConfig={onRestoreConfig}
          >
            <div>settings</div>
          </StepWorkbench>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => expect(screen.getByTestId('attempt-nav')).toHaveTextContent('2 / 2'));
    const output = screen.getByRole('region', { name: 'Output' });
    fireEvent.click(within(output).getByRole('tab', { name: 'Compare' }));
    expect(within(output).getByTestId('attempt-delta')).toHaveTextContent('~ subject: "One" → "Two"');
    fireEvent.click(within(output).getByRole('button', { name: 'Older attempt' }));
    fireEvent.click(within(output).getByRole('tab', { name: 'Compare' }));
    expect(output).toHaveTextContent('This is the first attempt.');
    fireEvent.click(within(output).getByRole('button', { name: 'Newer attempt' }));
    fireEvent.click(within(output).getByTestId('restore-config'));
    expect(onRestoreConfig).toHaveBeenCalledWith({ subject: 'Two' });
  });

  it('shows one input tab per port on a join, from the sources\' pins', () => {
    renderBench({
      isFirstStep: false,
      upstreamSteps: [{ id: 'orders', name: 'orders' } as never],
      pinnedData: {
        orders: [{ json: { order: 1 } }, { json: { order: 2 } }],
        customers: [{ json: { name: 'Ada' } }],
      },
      inboundSources: [
        { port: 'main', from: 'orders' },
        { port: 'secondary', from: 'customers' },
      ],
      rail: {
        previous: [
          { id: 'orders', port: 'main' },
          { id: 'customers', port: 'main' },
        ],
        next: [],
      },
      onMoveTo: vi.fn(),
    });
    fireEvent.click(screen.getByRole('tab', { name: 'Records' }));
    const ports = screen.getByTestId('input-ports');
    expect(within(ports).getByRole('tab', { name: /main · 2/ })).toBeInTheDocument();
    fireEvent.click(within(ports).getByRole('tab', { name: /secondary · 1/ }));
    expect(screen.getByRole('region', { name: 'Input' })).toHaveTextContent('Ada');
  });

  it('lists what every step before this one sends, like the insert picker', async () => {
    getStepContract.mockImplementation(async (_flow: string, nodeId: string) => ({
      node_id: nodeId,
      port: 'main',
      provenance: null,
      json_schema: {},
      fields: [
        { name: nodeId === 'orders' ? 'total' : 'email', path: nodeId === 'orders' ? 'total' : 'email', expression: '', type: 'string', required: true, sample: null },
      ],
      drift: [],
      sources: [],
      sample_source: null,
      run_id: null,
    }));
    renderBench({
      isFirstStep: false,
      upstreamSteps: [
        { id: 'orders', name: 'orders' } as never,
        { id: 'webhook', name: 'webhook' } as never,
      ],
      variables: [],
    });
    const fields = screen.getByTestId('input-fields');
    // Every group starts shut; the step names are the list.
    const orders = await within(fields).findByRole('group', { name: 'orders' });
    const header = await within(orders).findByRole('button', { expanded: false });
    expect(within(fields).queryByText('total')).not.toBeInTheDocument();
    expect(within(fields).getByText('Variables')).toBeInTheDocument();
    fireEvent.click(header);
    expect(await within(fields).findByText('total')).toBeInTheDocument();
    const webhook = within(fields).getByRole('group', { name: 'webhook' });
    fireEvent.click(await within(webhook).findByRole('button', { expanded: false }));
    expect(await within(fields).findByText('email')).toBeInTheDocument();
  });

  it('inserts a picked field into the Settings field that last held the caret', async () => {
    getStepContract.mockResolvedValue({
      node_id: 'orders', port: 'main', provenance: null, json_schema: {}, drift: [], sources: [],
      sample_source: null, run_id: null,
      fields: [{ name: 'total', path: 'total', expression: '["total"]', type: 'number', required: true, sample: null }],
    });
    const onText = vi.fn();
    renderBench({
      isFirstStep: false,
      upstreamSteps: [{ id: 'orders', name: 'orders' } as never],
      children: <ClaimingField onText={onText} />,
    });
    fireEvent.focus(screen.getByRole('textbox', { name: 'Prompt' }));
    expect(screen.getByTestId('input-insert-target')).toHaveTextContent('Inserting into Prompt');
    const orders = await screen.findByRole('group', { name: 'orders' });
    fireEvent.click(await within(orders).findByRole('button', { expanded: false }));
    fireEvent.click(await screen.findByTitle(/^Insert .*orders.*total/));
    expect(onText).toHaveBeenCalledWith(expect.stringContaining('total'));
  });

  it('starts a trigger with its Input pane folded away', () => {
    renderBench({ isTrigger: true });
    expect(screen.getByTestId('workbench-spine-input')).toHaveTextContent('trigger · no input');
    fireEvent.click(screen.getByTestId('workbench-spine-input'));
    expect(screen.getByTestId('input-none')).toHaveTextContent('A trigger starts the flow');
  });

  it('shows the Settings pane\'s run banner at the top of Output (5.4)', () => {
    renderBench({
      children: (
        <InRunBannerSlot>
          <p>Step failed</p>
        </InRunBannerSlot>
      ),
    });
    expect(within(screen.getByTestId('run-banner-slot')).getByText('Step failed')).toBeInTheDocument();
  });

  it('hides Continue from here when nothing is downstream', () => {
    renderBench({ hasDownstream: false });
    expect(screen.queryByTestId('continue-from-here')).not.toBeInTheDocument();
  });

  it('collapses a pane to a spine and keeps at least one open', () => {
    renderBench({ isFirstStep: false });
    fireEvent.click(screen.getByRole('button', { name: 'Collapse Input' }));
    fireEvent.click(screen.getByRole('button', { name: 'Collapse Output' }));
    expect(screen.getByTestId('workbench-spine-input')).toBeInTheDocument();
    expect(screen.getByTestId('workbench-spine-output')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Settings' })).toBeInTheDocument();
  });
});

describe('planSummary', () => {
  it('names every step that matters and how it runs', () => {
    expect(
      planSummary([
        { node_id: 'a', node_type: 't', name: 'Fetch', how: 'recorded', from_run_id: 'run-000418', side_effecting: false, mode: null },
        { node_id: 'b', node_type: 't', name: 'Draft', how: 'pinned', from_run_id: null, side_effecting: false, mode: null },
        { node_id: 'c', node_type: 't', name: 'Send', how: 'run', from_run_id: null, side_effecting: true, mode: 'dry_run' },
        { node_id: 'd', node_type: 't', name: 'Charge', how: 'run', from_run_id: null, side_effecting: true, mode: 'blocked' },
        { node_id: 'e', node_type: 't', name: 'Log', how: 'skipped', from_run_id: null, side_effecting: false, mode: null },
      ]),
    ).toEqual([
      'Fetch: from run #000418',
      "Draft: pinned, won't run",
      'Send: runs as a dry run',
      "Charge: can't dry-run, will be refused",
    ]);
  });
});

/* (reverses run-view-modes): the run's output is shown,
   dimmed, with exactly what changed since — not withheld. */
describe('StepWorkbench: a changed step shows the run’s output and says why', () => {
  beforeEach(() => {
    clearAttempts();
    // An earlier test may have collapsed Output; the layout is remembered.
    localStorage.clear();
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
  });

  it('names the changed field, and reverts to the run’s settings', () => {
    const onRestoreConfig = vi.fn();
    renderBench({
      runId: 'run-abc123',
      changedSinceRun: true,
      onRestoreConfig,
      runChange: {
        runId: 'run-abc123',
        fields: [{ path: 'params.quality', before: 'final', after: 'draft' }],
        ranParams: { quality: 'final', bucket: 'b' },
        feeding: [],
      },
    });
    expect(screen.queryByTestId('output-withheld')).toBeNull();
    const notice = screen.getByTestId('stale-run-notice');
    expect(notice).toHaveTextContent('Output from run #abc123, recorded with older settings');
    expect(within(notice).getByTestId('stale-field')).toHaveTextContent('quality final → draft');
    expect(within(notice).getByTestId('stale-test-step')).toBeInTheDocument();
    fireEvent.click(within(notice).getByTestId('stale-revert'));
    expect(onRestoreConfig).toHaveBeenCalledWith({ quality: 'final', bucket: 'b' });
  });

  it('names the earlier step that changed, and which of its fields', () => {
    renderBench({
      runId: 'run-abc123',
      inputStale: true,
      runChange: { runId: 'run-abc123', fields: [], feeding: [{ id: 'settings', fields: ['quality'] }] },
    });
    const notice = screen.getByTestId('stale-run-notice');
    expect(notice).toHaveTextContent('an earlier step changed');
    expect(within(notice).getByTestId('stale-feeding')).toHaveTextContent('settings (quality)');
    // Only this step's own params can be put back.
    expect(within(notice).queryByTestId('stale-revert')).toBeNull();
  });

  it('still says it is out of date before the fields are known', () => {
    renderBench({ runId: 'run-abc123', changedSinceRun: true });
    expect(screen.getByTestId('stale-run-notice')).toHaveTextContent('changed after that run');
  });

  it('says nothing for a step unchanged since the run', () => {
    renderBench({ runId: 'run-abc123' });
    expect(screen.queryByTestId('stale-run-notice')).toBeNull();
  });
});


/* Workbench redesign: the bar's chevrons, position and breadcrumb. */
describe('the workbench bar', () => {
  beforeEach(async () => {
    clearAttempts();
    (await import('./step-rail')).clearCarriedInputs();
    localStorage.clear();
    sessionStorage.clear();
  });

  it('shows where the step is: position in the flow and a breadcrumb', () => {
    renderBench({
      flowName: 'Blog ideas',
      position: { position: 3, total: 9 },
      rail: { previous: [{ id: 'topic', port: 'main' }], next: [{ id: 'premise', port: 'main' }] },
      onMoveTo: vi.fn(),
    });
    expect(screen.getByTestId('step-position')).toHaveTextContent('3 of 9');
    expect(screen.getByTestId('step-breadcrumb')).toHaveTextContent('Blog ideas/send');
  });

  it('names each neighbour on its chevron and moves to it', () => {
    const onMoveTo = vi.fn();
    renderBench({
      rail: { previous: [{ id: 'topic', port: 'main' }], next: [] },
      onMoveTo,
    });
    const rail = screen.getByRole('navigation', { name: 'Step rail' });
    fireEvent.click(within(rail).getByRole('button', { name: /Previous step, topic/ }));
    expect(onMoveTo).toHaveBeenCalledWith('topic');
    expect(within(rail).getByRole('button', { name: 'No next step' })).toBeDisabled();
  });

  it('puts several neighbours on one side behind a menu', () => {
    const onMoveTo = vi.fn();
    renderBench({
      rail: {
        previous: [],
        next: [
          { id: 'yes_branch', port: 'true' },
          { id: 'no_branch', port: 'false' },
        ],
      },
      onMoveTo,
    });
    fireEvent.pointerDown(screen.getByTestId('rail-next'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(screen.getByRole('menuitem', { name: /no_branch · false/ }));
    expect(onMoveTo).toHaveBeenCalledWith('no_branch');
  });
});

/* Workbench redesign: no variables yet is one card with its way out. */
describe('the Input pane’s Variables', () => {
  it('offers Add a variable inside the empty Variables card', async () => {
    const onEditVariables = vi.fn();
    renderBench({
      isFirstStep: false,
      upstreamSteps: [{ id: 'orders', name: 'orders' } as never],
      variables: [],
      onEditVariables,
    });
    const fields = screen.getByTestId('input-fields');
    expect(await within(fields).findByText('No variables in this flow yet.')).toBeInTheDocument();
    fireEvent.click(within(fields).getByRole('button', { name: 'Add a variable' }));
    expect(onEditVariables).toHaveBeenCalled();
  });
});

/* Workbench redesign: one line per field, its verbs behind ⋯. */
describe('the Input pane’s field rows', () => {
  it('says the type in words and keeps Copy reference behind ⋯', async () => {
    getStepContract.mockResolvedValue({
      node_id: 'orders', port: 'main', provenance: null, json_schema: {}, drift: [], sources: [],
      sample_source: null, run_id: null,
      fields: [{ name: 'total', path: 'total', expression: '["total"]', type: 'number', required: true, sample: null }],
    });
    renderBench({ isFirstStep: false, upstreamSteps: [{ id: 'orders', name: 'orders' } as never] });
    const fields = screen.getByTestId('input-fields');
    // Every group starts shut (insertpicker autoCollapse).
    const orders = await within(fields).findByRole('group', { name: 'orders' });
    fireEvent.click(await within(orders).findByRole('button', { expanded: false }));
    const row = (await within(fields).findByText('total')).closest('[role="option"]') as HTMLElement;
    expect(row).toHaveTextContent('Number');
    expect(within(row).queryByRole('button', { name: /^Save total/ })).toBeNull();
    fireEvent.pointerDown(within(row).getByRole('button', { name: 'More for total' }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: /Copy reference/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Save this field/ })).toBeInTheDocument();
  });
});

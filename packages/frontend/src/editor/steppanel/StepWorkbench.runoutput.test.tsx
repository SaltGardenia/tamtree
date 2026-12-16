import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getNodeOutput = vi.fn();
const getRunSteps = vi.fn();
const getFlowSuites = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  getNodeOutput: (...args: unknown[]) => getNodeOutput(...args),
  getRunSteps: (...args: unknown[]) => getRunSteps(...args),
  getRunPlan: vi.fn().mockRejectedValue(new Error('no plan')),
  getStepContract: vi.fn().mockRejectedValue(new Error('no contract')),
}));
vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { StepWorkbench } = await import('./StepWorkbench');
const { clearAttempts, recordAttempt } = await import('./attempts');

const step = (status: string, finishedAt: string | null = null) => ({
  items: [
    {
      node_id: 'code_1',
      status,
      duration_ms: status === 'running' ? null : 64,
      finished_at: finishedAt,
      logs: null,
      cost_usd: null,
    },
  ],
});

function renderBench(
  client: QueryClient,
  url = '/flows/f1',
  extra: { onResume?: () => void; crewStep?: boolean } = {},
) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <StepWorkbench
          nodeId="code_1"
          upstreamSteps={[]}
          isFirstStep
          flowId="f1"
          stepName="code_1"
          params={{}}
          hasDownstream
          runId="run-1"
          getDefinition={() => ({ nodes: [] })}
          onContinue={vi.fn()}
          {...extra}
        >
          <div>settings</div>
        </StepWorkbench>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/* Continue from here opens the new run before this step has run: the output
   read then is empty, and the pane must read it again once the step is done. */
describe('StepWorkbench output of a run still going', () => {
  beforeEach(() => {
    clearAttempts();
    sessionStorage.clear();
    getFlowSuites.mockReset().mockResolvedValue({ own: null, gates: [] });
    getNodeOutput.mockReset().mockResolvedValue({ ports: {}, sent: null });
    getRunSteps.mockReset().mockResolvedValue(step('running'));
  });

  it('reads the output again when the step finishes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderBench(client);
    expect(await screen.findByText(/0 items/)).toBeInTheDocument();

    getNodeOutput.mockResolvedValue({ ports: { main: [{ json: { sum: 20230 } }] }, sent: null });
    getRunSteps.mockResolvedValue(step('succeeded'));
    // The run's poll refreshes the step rows; nothing touches the output.
    await act(() => client.invalidateQueries({ queryKey: ['run-steps', 'run-1'] }));

    expect(await screen.findByText(/1 item\b/)).toBeInTheDocument();
    expect(getNodeOutput).toHaveBeenCalledTimes(2);
  });

  /* Continue from here after some Test steps: the run finished after the
     latest attempt, so it is the output on screen, not "Try 5/5". */
  it('shows a run that finished after the latest attempt, not the attempt', async () => {
    recordAttempt('f1', 'code_1', {
      mode: 'dry_run',
      config: {},
      source: 'pins',
      inputs: undefined,
      result: { node_id: 'code_1', status: 'succeeded', ports: { main: [{ json: { sum: 20200050 } }] } },
    } as never);
    getNodeOutput.mockResolvedValue({ ports: { main: [{ json: { sum: 202000491 } }] }, sent: null });
    getRunSteps.mockResolvedValue(step('succeeded', new Date(Date.now() + 60_000).toISOString()));
    renderBench(new QueryClient({ defaultOptions: { queries: { retry: false } } }));
    expect(await screen.findByText('202000491')).toBeInTheDocument();
    expect(screen.queryByText('20200050')).toBeNull();
  });

  /* Pin again › Old output: the case replays the recording, so that is the
     step's output, not the open run's newer value. */
  it("shows the case's pin over an open run once the step is pinned again", async () => {
    getFlowSuites.mockResolvedValue({
      own: {
        suite: { id: 's1' },
        cases: [
          {
            id: 'c1',
            suite_id: 's1',
            name: 'tygyutt',
            input: {},
            assertions: [],
            last: null,
            fixture: {
              v: 1,
              scope: { kind: 'flow' },
              trigger: { items: [] },
              mocks: {
                code_1: {
                  port: 'main',
                  items: [{ json: { sum: 20223 } }],
                  recorded: { params: { code: '1 + 20222' }, at_run: 'r0', definition_hash: 'h' },
                },
              },
            },
          },
        ],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
    getNodeOutput.mockResolvedValue({ ports: { main: [{ json: { sum: 202000491 } }] }, sent: null });
    getRunSteps.mockResolvedValue(step('succeeded', new Date(Date.now() + 60_000).toISOString()));
    renderBench(new QueryClient({ defaultOptions: { queries: { retry: false } } }), '/flows/f1?case=c1');
    expect(await screen.findByText('20223')).toBeInTheDocument();
    expect(screen.queryByText('202000491')).toBeNull();
  });
});

describe('StepWorkbench output of a failed run', () => {
  beforeEach(() => {
    clearAttempts();
    sessionStorage.clear();
    getFlowSuites.mockReset().mockResolvedValue({ own: null, gates: [] });
    getNodeOutput.mockReset().mockResolvedValue({ ports: {}, sent: null });
    getRunSteps.mockReset().mockResolvedValue(step('failed'));
  });

  it('offers Resume from here beside the failure', async () => {
    const onResume = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderBench(client, '/flows/f1', { onResume });
    fireEvent.click(await screen.findByTestId('output-resume'));
    expect(onResume).toHaveBeenCalledOnce();
  });
});

/* A crew's lead or member writes no output of its own; its work is the
   conversation. "0 items" and "This step returned nothing" would both be
   false, so the pane says where the work is instead. */
describe('StepWorkbench for a crew step', () => {
  beforeEach(() => {
    clearAttempts();
    sessionStorage.clear();
    getFlowSuites.mockReset().mockResolvedValue({ own: null, gates: [] });
    getNodeOutput.mockReset().mockResolvedValue({ ports: {}, sent: null });
  });

  it('points at the conversation, with no item count', async () => {
    getRunSteps.mockReset().mockResolvedValue(step('running'));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderBench(client, '/flows/f1', { crewStep: true });
    expect(
      await screen.findByText('A crew’s work is in the conversation, in the run panel below.'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/0 items/)).toBeNull();
    expect(screen.queryByText('This step returned nothing.')).toBeNull();
  });

  it('reads as any step without it', async () => {
    getRunSteps.mockReset().mockResolvedValue(step('running'));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderBench(client);
    expect(await screen.findByText('This step returned nothing.')).toBeInTheDocument();
    expect(screen.getByText(/0 items/)).toBeInTheDocument();
  });
});

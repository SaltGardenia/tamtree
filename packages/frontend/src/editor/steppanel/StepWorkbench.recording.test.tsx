import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { StepTestResult } from '../../lib/api/flows';

const testStep = vi.fn();
const getFlowSuites = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  testStep: (...args: unknown[]) => testStep(...args),
  getRunPlan: vi.fn().mockRejectedValue(new Error('no plan')),
  getStepContract: vi.fn().mockResolvedValue(null),
}));
vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { StepWorkbench } = await import('./StepWorkbench');
const { clearAttempts } = await import('./attempts');

const RESULT: StepTestResult = {
  node_id: 'code_1',
  status: 'succeeded',
  ports: { main: [{ json: { sum: 21 } }] },
  logs: null,
  sent: null,
  dry_run: true,
  duration_ms: 12,
  tokens_in: 0,
  tokens_out: 0,
  cost_usd: null,
  error: null,
  error_field: null,
  pinned: false,
  upstream: [],
  plan: [],
} as unknown as StepTestResult;

const CASE = {
  id: 'c1',
  suite_id: 's1',
  name: 'hhhhhhh',
  input: {},
  assertions: [],
  fixture: {
    v: 1,
    scope: { kind: 'flow' },
    trigger: { items: [] },
    mocks: {
      code_1: {
        port: 'main',
        items: [{ json: { sum: 20 } }],
        recorded: { params: { code: '1 + 19', language: 'python' } },
        replay: false,
      },
    },
  },
  last: null,
};

/* An unpinned step's Compare sets the new output against the
   one its test case recorded. */
describe('StepWorkbench Compare against a recording', () => {
  beforeEach(() => {
    clearAttempts();
    testStep.mockReset().mockResolvedValue(RESULT);
    getFlowSuites.mockReset().mockResolvedValue({
      own: { suite: { id: 's1' }, cases: [CASE], run_only: false, threshold: null },
      gates: [],
    });
  });

  it('compares the attempt with the recorded output and settings', async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={['/flows/f1?case=c1']}>
          <StepWorkbench
            nodeId="code_1"
            upstreamSteps={[]}
            isFirstStep
            flowId="f1"
            stepName="code_1"
            params={{ code: '1 + 20' }}
            paramDefaults={{ language: 'python' }}
            getDefinition={() => ({ nodes: [] })}
          >
            <div>settings</div>
          </StepWorkbench>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const output = screen.getByRole('region', { name: 'Output' });
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId('test-step'));
    await waitFor(() => screen.getByTestId('attempt-nav'));
    fireEvent.click(within(output).getByRole('tab', { name: 'Compare' }));
    const delta = within(output).getByTestId('attempt-delta');
    expect(within(delta).getByTestId('delta-against')).toHaveTextContent('against the output recorded in “hhhhhhh”');
    expect(delta).toHaveTextContent('~ code: "1 + 19" → "1 + 20"');
    expect(delta).toHaveTextContent('~ main.0.json.sum: 20 → 21');
    expect(delta).not.toHaveTextContent('language');
  });
});

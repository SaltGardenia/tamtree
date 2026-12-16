import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const getFlowSuites = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  getRunPlan: vi.fn().mockRejectedValue(new Error('no plan')),
  getStepContract: vi.fn().mockResolvedValue(null),
}));
vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { StepWorkbench } = await import('./StepWorkbench');

const serve = (mock: Record<string, unknown>) =>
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
          fixture: { v: 1, scope: { kind: 'flow' }, trigger: { items: [] }, mocks: { draft_reminder: mock } },
        },
      ],
      run_only: false,
      threshold: null,
    },
    gates: [],
  });

function renderBench() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/flows/f1?case=c1']}>
        <StepWorkbench nodeId="draft_reminder" upstreamSteps={[]} flowId="f1" getDefinition={() => ({ nodes: [] })}>
          <div>settings</div>
        </StepWorkbench>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/* With a case picked and nothing run, the Output pane shows
   the step's pin, or its recording once unpinned, not an empty state. */
describe('StepWorkbench output from a picked case', () => {
  it('shows a replayed pin as the step’s output', async () => {
    serve({ port: 'main', items: [{ json: { text: 'Total 20' } }], recorded: { params: {} } });
    renderBench();
    await waitFor(() => expect(screen.getByRole('region', { name: 'Output' })).toHaveTextContent('Total 20'));
    // One Pinned, on the case controls (with Edit and Unpin), not a second in the status line.
    expect(screen.getByTestId('output-status')).toHaveTextContent('1 item');
    expect(screen.getByTestId('output-status')).not.toHaveTextContent('Pinned');
  });

  it('shows an unpinned step’s recording, saying tests run the step', async () => {
    serve({ port: 'main', items: [{ json: { text: 'Total 20' } }], recorded: { params: {} }, replay: false });
    renderBench();
    await waitFor(() => expect(screen.getByTestId('output-status')).toHaveTextContent('Recorded · not replayed'));
    expect(screen.getByTestId('case-recording-note')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Output' })).toHaveTextContent('Total 20');
  });
});

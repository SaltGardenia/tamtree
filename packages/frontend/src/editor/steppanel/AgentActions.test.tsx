import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const proposeStepChange = vi.fn();
const testStep = vi.fn();
const explainStep = vi.fn();
const getFlowSuites = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  proposeStepChange: (...args: unknown[]) => proposeStepChange(...args),
  testStep: (...args: unknown[]) => testStep(...args),
  explainStep: (...args: unknown[]) => explainStep(...args),
}));
vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { AgentActions, withParams } = await import('./AgentActions');
const { edgeCases } = await import('../canvas/edge-cases');

function renderActions(onAccept = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AgentActions
        flowId="f1"
        nodeId="greet"
        params={{ fields: { greeting: 'hi' } }}
        inputItems={[{ json: { name: 'Ada' } }]}
        output={[{ greeting: 'hi' }]}
        sent={null}
        error={null}
        getDefinition={() => ({ nodes: [{ id: 'greet', params: { fields: {} } }] })}
        onAccept={onAccept}
      />
    </QueryClientProvider>,
  );
  return onAccept;
}

const openMenu = () =>
  fireEvent.pointerDown(screen.getByTestId('ask-ai'), { button: 0, ctrlKey: false });

describe('the agent on the bench', () => {
  it('tests a proposal on every case before showing it, and accepts it', async () => {
    getFlowSuites.mockResolvedValue({
      own: { suite: { id: 's1' }, cases: [{ id: 'c1', name: 'happy' }, { id: 'c2', name: 'no name' }] },
      gates: [],
    });
    proposeStepChange.mockResolvedValue({
      params: { fields: { greeting: "Hi {{ $json['name'] }}" } },
      summary: 'Greets by name',
    });
    testStep.mockResolvedValueOnce({ status: 'succeeded', ports: { main: [{ json: { greeting: 'Hi Ada' } }] } });
    testStep.mockResolvedValueOnce({ status: 'failed', ports: {}, error: 'name is missing' });
    const onAccept = renderActions();
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    openMenu();
    fireEvent.click(await screen.findByRole('menuitem', { name: /make the output look like this/i }));
    fireEvent.click(screen.getByTestId('propose'));
    const trials = await screen.findByTestId('proposal-trials');
    expect(trials).toHaveTextContent('✓ happy');
    expect(trials).toHaveTextContent('✗ no name — name is missing');
    expect(testStep).toHaveBeenCalledWith('f1', 'greet', {
      definition: { nodes: [{ id: 'greet', params: { fields: { greeting: "Hi {{ $json['name'] }}" } } }] },
      mode: 'dry_run',
      source: { case_id: 'c1' },
    });
    fireEvent.click(screen.getByTestId('accept-proposal'));
    expect(onAccept).toHaveBeenCalledWith({ fields: { greeting: "Hi {{ $json['name'] }}" } });
  });

  it('explains the step', async () => {
    getFlowSuites.mockResolvedValue({ own: null, gates: [] });
    explainStep.mockResolvedValue({ explanation: 'It copies the name into greeting.' });
    renderActions();
    openMenu();
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Explain this step' }));
    expect(await screen.findByTestId('explanation')).toHaveTextContent('It copies the name');
  });

  it('replaces only this step\'s params when trying a proposal', () => {
    expect(
      withParams({ nodes: [{ id: 'a', params: { x: 1 } }, { id: 'b', params: {} }] }, 'a', { x: 2 }),
    ).toEqual({ nodes: [{ id: 'a', params: { x: 2 } }, { id: 'b', params: {} }] });
  });
});

describe('edge cases (9.2)', () => {
  it('makes the inputs that break mappings, deterministically', () => {
    const cases = edgeCases({ email: 'ada@acme.io', lines: [1, 2], total: 3 });
    expect(cases.map((c) => c.name)).toEqual([
      'Empty lines',
      'Missing email',
      'Missing lines',
      'Null email',
      'Unicode email',
      'Very long email',
    ]);
    expect(cases[0].payload).toEqual({ email: 'ada@acme.io', lines: [], total: 3 });
    expect((cases[5].payload.email as string).length).toBe(10_000);
  });
});

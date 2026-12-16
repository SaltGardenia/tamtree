import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getFlowSuites = vi.fn();
const getNodeOutput = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));
vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  getNodeOutput: (...args: unknown[]) => getNodeOutput(...args),
}));

const { useTriggerTestData } = await import('./use-trigger-test-data');

const fixture = (email: string) => ({
  v: 1 as const,
  scope: { kind: 'flow' as const },
  trigger: { node: 'trigger_1', items: [{ json: { email } }] },
});
const suites = (cases: Array<{ id: string; name: string; email: string }>) => ({
  own: {
    suite: { id: 's1', name: 'Tests', kind: 'flow_tests' },
    cases: cases.map((c) => ({ id: c.id, suite_id: 's1', name: c.name, fixture: fixture(c.email) })),
  },
  gates: [],
});

function setup(url: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
  return renderHook(() => useTriggerTestData('f1', 'trigger_1'), { wrapper });
}

/* Evals-only test data: the trigger's test data is the picked case's, read
   here and edited on the Evals page. */
describe('useTriggerTestData (read-only; Evals owns test data)', () => {
  beforeEach(() => {
    getFlowSuites.mockReset();
    getNodeOutput.mockReset();
  });

  it('reads the picked case, with a link to edit it in Evals', async () => {
    getFlowSuites.mockResolvedValue(suites([{ id: 'c1', name: 'Ada, inbound', email: 'ada@example.com' }]));
    const { result } = setup('/flows/f1?case=c1');
    await waitFor(() => expect(result.current.kind).toBe('case'));
    await waitFor(() => expect(result.current.caseName).toBe('Ada, inbound'));
    expect(result.current.items).toEqual([{ json: { email: 'ada@example.com' } }]);
    expect(result.current.editHref).toBe('/evals/s1?case=c1');
  });

  it('shows no data when nothing is picked, even with a case named Default', async () => {
    getFlowSuites.mockResolvedValue(suites([{ id: 'c0', name: 'Default', email: 'default@example.com' }]));
    const { result } = setup('/flows/f1');
    await waitFor(() => expect(result.current.ready).toBe(true));
    await waitFor(() => expect(result.current.editHref).toBe('/evals/s1'));
    expect(result.current).toMatchObject({ kind: 'none', items: [] });
  });

  it("shows a past run's recorded payload", async () => {
    getFlowSuites.mockResolvedValue({ own: null, gates: [] });
    getNodeOutput.mockResolvedValue({ ports: { main: [{ json: { email: 'run@example.com' } }] } });
    const { result } = setup('/flows/f1?run=run-01a00f');
    await waitFor(() => expect(result.current.items).toEqual([{ json: { email: 'run@example.com' } }]));
    expect(result.current).toMatchObject({ kind: 'run', runId: 'run-01a00f', editHref: undefined });
  });
});

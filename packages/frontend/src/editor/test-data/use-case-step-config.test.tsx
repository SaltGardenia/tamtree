import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getFlowSuites = vi.fn();

vi.mock('../../lib/api/evals', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/evals')>()),
  getFlowSuites: (...args: unknown[]) => getFlowSuites(...args),
}));

const { useCaseStepConfig } = await import('./use-case-step-config');

const FIXTURE = {
  v: 1,
  scope: { kind: 'flow' },
  trigger: { items: [] },
  overrides: { gate: { title: 'Refund?', timeout_s: 60 }, unpinned: { code: 'x' } },
  mocks: {
    code_1: { port: 'main', items: [{ json: { sum: 20 } }], recorded: { params: { code: '1 + 19' } } },
    unpinned: { port: 'main', items: [], recorded: { params: { code: 'x' } }, replay: false },
    stub: { port: 'main', items: [] },
  },
};

function wrapper(url: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

/* read-only in the editor (evals-only test data): which steps the picked
   case keeps its own settings for. They are edited on the Evals page. */
describe('useCaseStepConfig', () => {
  beforeEach(() => {
    getFlowSuites.mockReset().mockResolvedValue({
      own: {
        suite: { id: 's1', name: 'Tests', kind: 'flow_tests' },
        cases: [{ id: 'c1', suite_id: 's1', name: 'rerere', input: {}, last: null, source: 'run', fixture: FIXTURE }],
        run_only: false,
        threshold: null,
      },
      gates: [],
    });
  });

  it('says which steps the picked case keeps its own settings for', async () => {
    const { result } = renderHook(() => useCaseStepConfig('f1', true), { wrapper: wrapper('/flows/f1?case=c1') });
    await waitFor(() => expect(result.current.testCase?.id).toBe('c1'));
    expect(result.current.keeps('gate')).toBe(true);
    expect(result.current.keeps('agent')).toBe(false);
    // Unpinned from its recording, the step runs with the draft's settings.
    expect(result.current.keeps('unpinned')).toBe(false);
  });

  it('gives a replayed pin’s record, and nothing for an unpinned step or a bare stub', async () => {
    const { result } = renderHook(() => useCaseStepConfig('f1', true), { wrapper: wrapper('/flows/f1?case=c1') });
    await waitFor(() => expect(result.current.testCase?.id).toBe('c1'));
    expect(result.current.pinRecord('code_1')).toEqual({ code: '1 + 19' });
    expect(result.current.pinRecord('unpinned')).toBeNull();
    expect(result.current.pinRecord('stub')).toBeNull();
    expect(result.current.pinRecord('gate')).toBeNull();
  });

  it('has no case when none is picked', async () => {
    const { result } = renderHook(() => useCaseStepConfig('f1', true), { wrapper: wrapper('/flows/f1') });
    await waitFor(() => expect(getFlowSuites).toHaveBeenCalled());
    expect(result.current.testCase).toBeNull();
    expect(result.current.keeps('gate')).toBe(false);
  });
});

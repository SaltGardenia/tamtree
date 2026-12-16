import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getNodeOutput = vi.fn();

vi.mock('../../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/flows')>()),
  getNodeOutput: (...args: unknown[]) => getNodeOutput(...args),
}));

const { clearStepData, forgetStepData, recordStepData, useFlowData } = await import('./flow-data');

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

/* A run started after a Test step is newer evidence: once the editor forgets
   the session's tests, the Input pane reads the run, not the old test. */
describe('useFlowData after a new run', () => {
  beforeEach(() => {
    clearStepData();
    getNodeOutput.mockReset().mockResolvedValue({ ports: { main: [{ json: { sum: 2021 } }] } });
  });

  it("reads the run once the flow's tests are forgotten, on every source", async () => {
    recordStepData('f1', 'case:c1', { code_1: { main: [{ json: { sum: 20223 } }] } });
    recordStepData('f2', 'none', { code_1: { main: [{ json: { sum: 7 } }] } });
    const { result } = renderHook(
      () => useFlowData({ flowId: 'f1', selection: { kind: 'run', runId: 'r2' }, runId: 'r2', stepIds: ['code_1'] }),
      { wrapper },
    );
    const session = renderHook(
      () => useFlowData({ flowId: 'f1', selection: { kind: 'case', caseId: 'c1' }, runId: 'r2', stepIds: ['code_1'] }),
      { wrapper },
    );
    await waitFor(() => expect(session.result.current.code_1?.origin).toBe('test'));

    act(() => forgetStepData('f1'));

    await waitFor(() => expect(session.result.current.code_1?.origin).toBe('run'));
    expect(session.result.current.code_1?.ports.main[0].json.sum).toBe(2021);
    expect(result.current.code_1?.origin).toBe('run');
    // Another flow's tests are left alone.
    const other = renderHook(
      () => useFlowData({ flowId: 'f2', selection: { kind: 'none' }, stepIds: ['code_1'] }),
      { wrapper },
    );
    expect(other.result.current.code_1?.origin).toBe('test');
  });
});

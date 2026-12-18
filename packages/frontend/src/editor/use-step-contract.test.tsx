import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { hasFields, stepContractKey, useStepContract, useStepContracts } from './use-step-contract';
import type { StepContract } from '../lib/api/flows';

const getStepContract = vi.hoisted(() => vi.fn());
vi.mock('../lib/api/flows', () => ({ getStepContract }));

function contract(nodeId: string): StepContract {
  return {
    node_id: nodeId,
    port: 'main',
    provenance: 'declared',
    json_schema: { type: 'object' },
    fields: [
      {
        name: 'email',
        path: 'email',
        expression: '["email"]',
        type: 'string',
        required: true,
        sample: null,
        children: [],
      },
    ],
    drift: [],
    sources: ['declared'],
    sample_source: null,
    run_id: null,
  };
}

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

afterEach(() => {
  vi.clearAllMocks();
});

describe('useStepContract', () => {
  it('reads the contract for one step', async () => {
    getStepContract.mockResolvedValue(contract('greet'));
    const { result } = renderHook(() => useStepContract({ flowId: 'f1', nodeId: 'greet' }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(getStepContract).toHaveBeenCalledWith('f1', 'greet', { port: 'main', runId: undefined });
    expect(hasFields(result.current.data)).toBe(true);
  });

  it('asks for nothing until it is enabled', () => {
    // A popover nobody has opened costs no request — the canvas would
    // otherwise fetch a contract per node on every select.
    renderHook(() => useStepContract({ flowId: 'f1', nodeId: 'greet', enabled: false }), {
      wrapper,
    });
    expect(getStepContract).not.toHaveBeenCalled();
  });

  it('asks for nothing before there is a flow or a step', () => {
    renderHook(() => useStepContract({ flowId: undefined, nodeId: 'greet' }), { wrapper });
    expect(getStepContract).not.toHaveBeenCalled();
  });

  it('passes the port and the pinned run through', async () => {
    getStepContract.mockResolvedValue(contract('greet'));
    renderHook(
      () => useStepContract({ flowId: 'f1', nodeId: 'greet', port: 'error', runId: 'run-9' }),
      { wrapper },
    );
    await waitFor(() =>
      expect(getStepContract).toHaveBeenCalledWith('f1', 'greet', {
        port: 'error',
        runId: 'run-9',
      }),
    );
  });
});

describe('useStepContracts', () => {
  it('fetches a whole upstream set on one key shape', async () => {
    getStepContract.mockImplementation((_flow: string, nodeId: string) =>
      Promise.resolve(contract(nodeId)),
    );
    const { result } = renderHook(
      () =>
        useStepContracts([
          { flowId: 'f1', nodeId: 'start' },
          { flowId: 'f1', nodeId: 'greet' },
        ]),
      { wrapper },
    );

    await waitFor(() => expect(result.current.every((query) => query.data)).toBe(true));
    expect(result.current.map((query) => query.data?.node_id)).toEqual(['start', 'greet']);
  });
});

describe('stepContractKey', () => {
  it('is prefixed by the flow so a save can invalidate every step at once', () => {
    expect(stepContractKey('f1', 'greet')).toEqual(['step-contract', 'f1', 'greet', 'main', undefined]);
  });
});

describe('hasFields', () => {
  it('separates "nothing known" from "still loading"', () => {
    expect(hasFields(undefined)).toBe(false);
    expect(hasFields({ ...contract('greet'), fields: [] })).toBe(false);
  });
});

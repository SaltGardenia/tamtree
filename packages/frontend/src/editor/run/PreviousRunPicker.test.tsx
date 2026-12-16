import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PreviousRunPicker, payloadSummary } from './PreviousRunPicker';

const RUNS = {
  items: [
    { id: 'run-01a00f', status: 'succeeded', created_at: new Date().toISOString() },
    { id: 'run-019e02', status: 'failed', created_at: new Date().toISOString() },
    { id: 'run-019a7c', status: 'succeeded', created_at: new Date().toISOString() },
  ],
  next_cursor: null,
};

const OUTPUT: Record<string, unknown> = {
  'run-01a00f': { ports: { main: [{ json: { number1: 5 } }] } },
  'run-019e02': { ports: { main: [{ json: { number1: 0 } }] } },
  'run-019a7c': { ports: { main: [] } },
};

function stub() {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      const match = /\/api\/runs\/([^/]+)\/nodes\//.exec(url);
      const body = match ? OUTPUT[match[1]] : url.includes('/api/runs') ? RUNS : {};
      return Promise.resolve(
        new Response(JSON.stringify(body ?? {}), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
      );
    }),
  );
}

function renderPicker(onUse = vi.fn()) {
  stub();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PreviousRunPicker flowId="flow-1" nodeId="start" onUse={onUse} onCancel={vi.fn()} />
    </QueryClientProvider>,
  );
  return onUse;
}

afterEach(() => vi.unstubAllGlobals());

describe('PreviousRunPicker', () => {
  it('shows each run’s payload, which is the thing actually being chosen', async () => {
    renderPicker();

    expect(await screen.findByText('{number1: 5}')).toBeInTheDocument();
    expect(screen.getByText('{number1: 0}')).toBeInTheDocument();
  });

  it('keeps failed runs as first-class rows — reproducing a failure is the point', async () => {
    renderPicker();

    expect(await screen.findByText('Failed')).toBeInTheDocument();
  });

  it('takes the run’s items straight in, without parsing them', async () => {
    const onUse = renderPicker();

    fireEvent.click(await screen.findByRole('radio', { name: /01a00f/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Use this' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Use this' }));

    expect(onUse.mock.calls[0][0]).toEqual([{ json: { number1: 5 } }]);
    expect((onUse.mock.calls[0][1] as { id: string }).id).toBe('run-01a00f');
  });

  it('refuses a run that carried nothing, and says so rather than sending an empty fixture', async () => {
    renderPicker();

    fireEvent.click(await screen.findByRole('radio', { name: /019a7c/ }));
    expect(await screen.findByText(/started with no data/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Use this' })).toBeDisabled();
  });
});

describe('payloadSummary', () => {
  it('says "no data" in words for an empty payload', () => {
    expect(payloadSummary([], false, false)).toBe('no data');
    expect(payloadSummary([{ json: {} }], false, false)).toBe('no data');
  });

  it('names the first fields, and how many items followed', () => {
    expect(payloadSummary([{ json: { a: 1, b: 'x' } }], false, false)).toBe('{a: 1, b: "x"}');
    expect(payloadSummary([{ json: { a: 1 } }, { json: { a: 2 } }], false, false)).toBe(
      '{a: 1} +1 more',
    );
  });

  it('marks a payload still loading rather than claiming it is empty', () => {
    expect(payloadSummary([], true, false)).toBe('…');
  });
});

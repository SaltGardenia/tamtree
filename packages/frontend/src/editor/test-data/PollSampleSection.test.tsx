import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PollSampleSection } from './PollSampleSection';
import type { PollSample } from '../../lib/api/flows';

function sample(overrides: Partial<PollSample> = {}): PollSample {
  return {
    items: [],
    run_items: [],
    total: 0,
    filtered_count: 0,
    filter_error: null,
    error: null,
    ...overrides,
  };
}

function setup(answer: PollSample, onUse = vi.fn()) {
  const posted: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      posted.push(`${init?.method ?? 'GET'} ${String(input)}`);
      return Promise.resolve(
        new Response(JSON.stringify(answer), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <PollSampleSection flowId="flow-1" nodeId="poll" onUse={onUse} />
    </QueryClientProvider>,
  );
  return { posted, onUse };
}

afterEach(() => vi.unstubAllGlobals());

describe('PollSampleSection', () => {
  it('fetches nothing until asked, then asks the server once', async () => {
    const { posted } = setup(sample({ items: [{ id: 'a' }], run_items: [{ id: 'a' }], total: 1 }));
    expect(posted).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Fetch sample now' }));
    expect(await screen.findByText('Found 1 item.')).toBeInTheDocument();
    expect(posted).toEqual(['POST /api/flows/flow-1/steps/poll/poll-sample']);
  });

  it('says when the filter let nothing through, and offers nothing to use', async () => {
    setup(sample({ total: 3, filtered_count: 3 }));
    fireEvent.click(screen.getByRole('button', { name: 'Fetch sample now' }));
    expect(
      await screen.findByText('Found 3 items, and the filter let none through.'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Use as test data' })).toBeNull();
  });

  it('keeps what one run would start with as the test data', async () => {
    const items = [{ id: 'a' }, { id: 'b' }];
    const { onUse } = setup(sample({ items, run_items: [{ id: 'a' }], total: 2 }));
    fireEvent.click(screen.getByRole('button', { name: 'Fetch sample now' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Use as test data' }));
    expect(onUse).toHaveBeenCalledWith([{ id: 'a' }]);
    expect(screen.getByText(/one run per item/)).toBeInTheDocument();
  });

  it('shows an unreachable source as the answer, with a way to try again', async () => {
    setup(sample({ error: 'the endpoint could not be reached' }));
    fireEvent.click(screen.getByRole('button', { name: 'Fetch sample now' }));
    expect(await screen.findByText('the endpoint could not be reached')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fetch again' })).toBeInTheDocument();
  });
});

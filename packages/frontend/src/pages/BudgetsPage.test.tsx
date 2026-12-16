import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { UsageSummary } from '../lib/api/budgets';
import { BudgetsPage } from './BudgetsPage';

const summary = (overrides: Partial<UsageSummary> = {}): UsageSummary => ({
  month: '2026-07',
  tokens_in: 1500,
  tokens_out: 900,
  cost_usd: '12.500000',
  cost_exact: '12.500000',
  cost_estimated: '0',
  unpriced_calls: 0,
  budget: {
    monthly_limit_usd: '100.00',
    enabled: true,
    warn_threshold_pct: 80,
    unpriced_block_count: 0,
    created_at: '2026-07-01T10:00:00',
    updated_at: '2026-07-07T10:00:00',
  },
  ...overrides,
});

function stubApi(initial: UsageSummary) {
  let body = initial;
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/api/usage/summary')) {
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.endsWith('/api/budgets') && init?.method === 'PUT') {
      const payload = JSON.parse(String(init.body)) as {
        monthly_limit_usd: string;
        enabled: boolean;
        warn_threshold_pct?: number;
        unpriced_block_count?: number;
      };
      body = {
        ...body,
        budget: {
          monthly_limit_usd: payload.monthly_limit_usd,
          enabled: payload.enabled,
          warn_threshold_pct: payload.warn_threshold_pct ?? 80,
          unpriced_block_count: payload.unpriced_block_count ?? 0,
          created_at: '2026-07-01T10:00:00',
          updated_at: '2026-07-07T12:00:00',
        },
      };
      return Promise.resolve(
        new Response(JSON.stringify({ budget: body.budget }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.endsWith('/api/budgets') && init?.method === 'DELETE') {
      body = { ...body, budget: null };
      return Promise.resolve(new Response(null, { status: 204 }));
    }
    return Promise.resolve(new Response('{}', { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/budgets']}>
        <BudgetsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = ResizeObserverStub as typeof ResizeObserver;
});

afterEach(() => vi.unstubAllGlobals());

describe('BudgetsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi(summary());
    mount();
    await screen.findByRole('heading', { name: 'Spent this month' });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('shows month-to-date usage and the spend meter', async () => {
    stubApi(summary());
    mount();

    expect(await screen.findByRole('heading', { name: 'Spent this month' })).toBeTruthy();
    expect(screen.getByText('1,500')).toBeTruthy();
    expect(screen.getByText('900')).toBeTruthy();
    expect(screen.getByText('$12.50')).toBeTruthy();
    expect(screen.getByText('$12.50 of $100.00')).toBeTruthy();
    expect(screen.getByRole('meter', { name: 'Monthly spend versus budget' })).toBeTruthy();
  });

  it('shows the set-budget form when no budget exists', async () => {
    stubApi(summary({ budget: null }));
    mount();

    expect(await screen.findByLabelText('Monthly budget (USD)')).toBeTruthy();
    expect(screen.getByText('No budget yet — set one above to cap monthly spend.')).toBeTruthy();
  });

  it('saves a new monthly limit from the form', async () => {
    const fetchMock = stubApi(summary({ budget: null }));
    mount();

    const input = await screen.findByLabelText('Monthly budget (USD)');
    fireEvent.change(input, { target: { value: '250' } });
    fireEvent.click(screen.getByText('Save budget'));
    await screen.findByText('Edit budget');

    const put = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith('/api/budgets') && init?.method === 'PUT',
    );
    expect(put).toBeTruthy();
    expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({
      monthly_limit_usd: '250',
      enabled: true,
      warn_threshold_pct: 80,
      unpriced_block_count: 0,
    });
  });

  it('clears an existing budget', async () => {
    const fetchMock = stubApi(summary());
    mount();
    fireEvent.click(await screen.findByText('Clear budget'));
    await screen.findByLabelText('Monthly budget (USD)');

    const del = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith('/api/budgets') && init?.method === 'DELETE',
    );
    expect(del).toBeTruthy();
  });

  /* Decision 2, wired: `warn_threshold_pct` was a column nothing read, and this
     meter had a hardcoded 0.85 instead. Both are gone — the workspace's own
     threshold is what colours the bar and what the copy quotes. */
  it('warns at the workspace threshold, below the hard stop', async () => {
    stubApi(
      summary({
        cost_usd: '61.000000',
        cost_exact: '61.000000',
        budget: {
          monthly_limit_usd: '100.00',
          enabled: true,
          warn_threshold_pct: 60,
          unpriced_block_count: 0,
          created_at: '2026-07-01T10:00:00',
          updated_at: '2026-07-07T10:00:00',
        },
      }),
    );
    mount();

    expect(await screen.findByText(/past 60% of the monthly budget/)).toBeTruthy();
    expect(screen.getByText(/\$39\.00 left/)).toBeTruthy();
    // Warned, not stopped — the hard-stop copy must not appear yet.
    expect(screen.queryByText(/new runs are paused until you raise the limit/)).toBeNull();
  });

  it('says nothing about the warn tier below the threshold', async () => {
    stubApi(summary());
    mount();
    await screen.findByText('$12.50 of $100.00');
    expect(screen.queryByText(/of the monthly budget/)).toBeNull();
  });

  /* Decision 1: unpriced calls cost the budget nothing, so above the allowance
     admission stops. The page has to explain that with the allowance, not with
     the cap — raising the cap does not clear this. */
  it('explains the unpriced block when the month is over the allowance', async () => {
    stubApi(
      summary({
        unpriced_calls: 12,
        budget: {
          monthly_limit_usd: '100.00',
          enabled: true,
          warn_threshold_pct: 80,
          unpriced_block_count: 10,
          created_at: '2026-07-01T10:00:00',
          updated_at: '2026-07-07T10:00:00',
        },
      }),
    );
    mount();

    expect(await screen.findByText(/12 calls this month couldn't be priced/)).toBeTruthy();
    expect(screen.getByText(/allowance of 10/)).toBeTruthy();
  });

  it('does not block on unpriced calls when the allowance is 0', async () => {
    stubApi(summary({ unpriced_calls: 40 }));
    mount();
    await screen.findByText('$12.50 of $100.00');
    expect(screen.queryByText(/couldn't be priced/)).toBeNull();
  });

  it('sends the warn tier and the unpriced allowance the operator typed', async () => {
    const fetchMock = stubApi(summary({ budget: null }));
    mount();

    fireEvent.change(await screen.findByLabelText('Monthly budget (USD)'), {
      target: { value: '250' },
    });
    fireEvent.change(screen.getByLabelText('Warn at (% of budget)'), { target: { value: '65' } });
    fireEvent.change(screen.getByLabelText('Unpriced calls allowed'), { target: { value: '25' } });
    fireEvent.click(screen.getByText('Save budget'));
    await screen.findByText('Edit budget');

    const put = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith('/api/budgets') && init?.method === 'PUT',
    );
    expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({
      monthly_limit_usd: '250',
      enabled: true,
      warn_threshold_pct: 65,
      unpriced_block_count: 25,
    });
  });

  it('refuses to save a warn tier outside 1-100', async () => {
    stubApi(summary({ budget: null }));
    mount();

    fireEvent.change(await screen.findByLabelText('Monthly budget (USD)'), {
      target: { value: '250' },
    });
    fireEvent.change(screen.getByLabelText('Warn at (% of budget)'), { target: { value: '140' } });

    expect(screen.getByText('Enter a whole number from 1 to 100.')).toBeTruthy();
    expect((screen.getByText('Save budget') as HTMLButtonElement).disabled).toBe(true);
  });
});

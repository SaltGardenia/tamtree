import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { InsightsSummary } from '../lib/api/insights';
import { DashboardPage } from './DashboardPage';

const POPULATED: InsightsSummary = {
  range_days: 30,
  totals: {
    runs: 100,
    succeeded: 90,
    failed: 8,
    cancelled: 2,
    active_flows: 3,
    cost_usd: 12.5,
    cost_exact: 12.5,
    cost_estimated: 0,
    unpriced_calls: 0,
    tokens_in: 1000,
    tokens_out: 500,
  },
  daily: [
    { date: '2026-07-10', runs: 40, failed: 3, cost_usd: 5.0, avg_duration_ms: 2000 },
    { date: '2026-07-11', runs: 60, failed: 5, cost_usd: 7.5, avg_duration_ms: 3000 },
  ],
  top_flows: [
    { flow_id: 'flow-busy', name: 'Support Assistant', runs: 80, failed: 4, cost_usd: 10.0, avg_duration_ms: 2500 },
    { flow_id: 'flow-flaky', name: 'Invoice sync', runs: 20, failed: 5, cost_usd: 2.5, avg_duration_ms: 1200 },
  ],
  quality: [
    {
      flow_id: 'flow-busy',
      name: 'Support Assistant',
      flow_version: 3,
      day: '2026-07-11',
      avg_score: 0.9,
      sample_count: 10,
      drift_alert: false,
    },
    {
      flow_id: 'flow-flaky',
      name: 'Invoice sync',
      flow_version: 2,
      day: '2026-07-10',
      avg_score: 0.4,
      sample_count: 5,
      drift_alert: true,
    },
  ],
};

const EMPTY: InsightsSummary = {
  range_days: 30,
  totals: {
    runs: 0,
    succeeded: 0,
    failed: 0,
    cancelled: 0,
    active_flows: 0,
    cost_usd: 0,
    cost_exact: 0,
    cost_estimated: 0,
    unpriced_calls: 0,
    tokens_in: 0,
    tokens_out: 0,
  },
  daily: [],
  top_flows: [],
  quality: [],
};

function stubApi(summary: InsightsSummary) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '');
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      if (path.startsWith('/api/insights/summary')) return json(summary);
      return json({ items: [] });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DashboardPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('DashboardPage', () => {
  it('requests the 30-day window by default and renders the stat tiles', async () => {
    const fetchMock = stubApi(POPULATED);
    mount();

    // The four headline tiles.
    expect(await screen.findByText('100')).toBeTruthy(); // Runs
    expect(screen.getByText('8.0%')).toBeTruthy(); // Failure rate = 8/100
    expect(screen.getByText('$12.50')).toBeTruthy(); // Spend
    expect(screen.getByText('73%')).toBeTruthy(); // Weighted quality = (0.9*10 + 0.4*5)/15

    const called = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/api/insights/summary'),
    );
    expect(String(called?.[0])).toContain('days=30');
  });

  it('renders both charts and the most-active workflows with failure highlighting', async () => {
    stubApi(POPULATED);
    mount();

    expect(await screen.findByLabelText('Runs per day, done and failed')).toBeTruthy();
    expect(screen.getByLabelText('Spend per day in US dollars')).toBeTruthy();

    // Top-flows rows link to the per-flow runs view; the flaky flow's success
    // rate (15/20 = 75%) is under the 90% threshold.
    const flaky = screen.getByRole('link', { name: 'Invoice sync' });
    expect(flaky.getAttribute('href')).toBe('/runs?flow=flow-flaky');
    expect(screen.getByText('75.0%')).toBeTruthy();
    expect(screen.getByText('95.0%')).toBeTruthy(); // Support Assistant 76/80
  });

  it('shows the drift alert for the drifting version and hides the steady one', async () => {
    stubApi(POPULATED);
    mount();

    expect(await screen.findByText(/Quality dropped to 40%/)).toBeTruthy();
    // Only the drifting row (Invoice sync v2) is listed; the steady Support
    // Assistant rollup is not a drift alert.
    expect(screen.getByText('v2')).toBeTruthy();
    expect(screen.queryByText('No drift alerts.')).toBeNull();
  });

  it('shows plain-language empty states when nothing has run', async () => {
    stubApi(EMPTY);
    mount();

    // Both charts render an empty state.
    expect((await screen.findAllByText('No activity in this range yet.')).length).toBe(2);
    expect(screen.getByText('No runs in this range yet.')).toBeTruthy();
    expect(screen.getByText('No drift alerts.')).toBeTruthy();
    expect(screen.getByText('—')).toBeTruthy(); // quality tile with no samples
  });
});

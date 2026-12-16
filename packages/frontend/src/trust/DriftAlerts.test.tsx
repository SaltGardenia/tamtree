import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { GuardrailDriftAlert } from '../lib/api/guardrails';
import { DriftAlerts, driftSummary } from './DriftAlerts';

const alert = (overrides: Partial<GuardrailDriftAlert> = {}): GuardrailDriftAlert => ({
  detector: 'pii',
  flow_id: 'flow-1',
  flow_version: 3,
  flow_name: 'Support Assistant',
  rate: 0.4,
  baseline_rate: 0.1,
  events: 40,
  runs: 100,
  first_alerted_at: '2026-07-28T09:00:00Z',
  ...overrides,
});

function stubApi(items: GuardrailDriftAlert[]) {
  const fetchMock = vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify({ items }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DriftAlerts />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('driftSummary', () => {
  it('states the comparison in runs, not in rates', () => {
    // "0.4" is a number a reader has to convert; "40% of runs" is the fact.
    expect(driftSummary(alert())).toBe('on 40% of runs, up from 10%');
  });

  it('spells out the case a factor cannot describe', () => {
    // A baseline of zero has no multiple — and this is the clearest drift
    // there is, so it must read as a sentence rather than "up from 0%".
    expect(driftSummary(alert({ baseline_rate: 0 }))).toBe(
      'on 40% of runs — it wasn’t firing here at all before',
    );
  });
});

describe('DriftAlerts', () => {
  it('names the check, the flow version, and the comparison', async () => {
    stubApi([alert()]);
    mount();

    expect(await screen.findByText('1 check is firing more than it used to')).toBeTruthy();
    expect(screen.getByText(/Support Assistant v3/)).toBeTruthy();
    expect(screen.getByText(/on 40% of runs, up from 10%/)).toBeTruthy();
    expect(screen.getByText(/40 in the last 100 runs/)).toBeTruthy();
  });

  it('links to that flow’s runs, filtered to the ones the checks acted on', async () => {
    stubApi([alert()]);
    mount();

    const link = (await screen.findByText(/Support Assistant v3/)).closest('a');
    expect(link?.getAttribute('href')).toBe(
      '/runs?flow=flow-1&trust=flagged,redacted,regenerated,escalated,blocked',
    );
  });

  it('renders nothing at all when nothing is drifting', async () => {
    // A panel that says "all clear" every day is one people stop reading —
    // the same reason the server's alert is edge-triggered.
    stubApi([]);
    const { container } = mount();
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.queryByTestId('drift-alerts')).toBeNull();
    expect(container.textContent).toBe('');
  });

  it('counts plurally, and survives a flow whose name is gone', async () => {
    stubApi([alert(), alert({ detector: 'groundedness', flow_id: 'flow-2', flow_name: null })]);
    mount();

    expect(await screen.findByText('2 checks are firing more than they used to')).toBeTruthy();
    expect(screen.getByText(/on a workflow v3/)).toBeTruthy();
  });
});

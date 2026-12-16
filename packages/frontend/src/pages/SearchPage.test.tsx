import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SearchHit, SearchResults } from '../lib/api/search';
import { SearchPage } from './SearchPage';

function flowHit(i: number): SearchHit {
  return {
    kind: 'flow',
    id: `f${i}`,
    title: `Invoice flow ${i}`,
    subtitle: null,
    snippet_html: i === 1 ? 'parses <mark>invoices</mark> &lt;b&gt;' : null,
    url: `/flows/f${i}/edit`,
    meta: i === 1 ? { live: true, runs_7d: [0, 0, 0, 1, 0, 2, 1] } : {},
    score: 1,
  };
}

const ALL: SearchResults = {
  took_ms: 2,
  groups: [
    { kind: 'flow', label: 'Workflows', total: 23, items: [1, 2, 3, 4, 5].map(flowHit) },
    {
      kind: 'policy',
      label: 'Policies',
      total: 1,
      items: [
        {
          kind: 'policy',
          id: 'p1',
          title: 'Invoice limits',
          subtitle: 'Policy · mandatory',
          snippet_html: null,
          url: '/trust/policies/p1',
          meta: {},
          score: 1,
        },
      ],
    },
  ],
};

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}

function setup(entry: string, respond?: (url: URL) => SearchResults) {
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://x');
      calls.push(url.pathname + url.search);
      if ((init?.method ?? 'GET') !== 'GET') return Promise.resolve(new Response(null, { status: 204 }));
      const body = respond ? respond(url) : ALL;
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <SearchPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls };
}

afterEach(() => vi.unstubAllGlobals());

describe('SearchPage', () => {
  it('without a query, says what to type and fetches nothing', () => {
    const { calls } = setup('/search');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Search');
    expect(screen.getByText('Search your workspace.')).toBeInTheDocument();
    expect(calls).toEqual([]);
  });

  it('All tab: grouped top hits, tab counts from the totals, snippet as marks only', async () => {
    setup('/search?q=invoice');
    expect(await screen.findByText('Invoice flow 1')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /All\s*24/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: /Workflows\s*23/ })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Policies\s*1/ })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: /Agents/ })).toBeNull();
    expect(screen.getByText('invoices').tagName).toBe('MARK');
    expect(document.querySelector('b')).toBeNull();
    expect(screen.getByRole('img', { name: '4 runs in the last 7 days' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Invoice limits' })).toHaveAttribute('href', '/trust/policies/p1');
    expect(screen.queryByText(/See all 1 policies/)).toBeNull(); // nothing more to see
  });

  it('See all opens the kind tab, which pages with offset', async () => {
    const { calls } = setup('/search?q=invoice', (url) => {
      if (url.searchParams.get('kinds') !== 'flow') return ALL;
      const offset = Number(url.searchParams.get('offset') ?? 0);
      return {
        took_ms: 1,
        groups: [
          {
            kind: 'flow',
            label: 'Workflows',
            total: 23,
            items: Array.from({ length: Math.min(20, 23 - offset) }, (_, i) => flowHit(offset + i + 1)),
          },
        ],
      };
    });
    fireEvent.click(await screen.findByRole('button', { name: /See all 23 workflows/ }));
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/search?q=invoice&kind=flow'));
    expect(await screen.findByText('Invoice flow 20')).toBeInTheDocument();
    expect(calls).toContain('/api/search?q=invoice&kinds=flow&limit=20');

    fireEvent.click(screen.getByRole('button', { name: /^2$|page 2/i }));
    expect(await screen.findByText('Invoice flow 23')).toBeInTheDocument();
    expect(calls).toContain('/api/search?q=invoice&kinds=flow&limit=20&offset=20');
    expect(screen.getByTestId('where').textContent).toBe('/search?q=invoice&kind=flow&page=2');
  });

  it('typing a new query replaces the URL and starts on All', async () => {
    setup('/search?q=invoice&kind=flow&page=2');
    const box = screen.getByRole('textbox', { name: 'Search the workspace' });
    expect(box).toHaveValue('invoice');
    fireEvent.change(box, { target: { value: 'payroll' } });
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/search?q=payroll'), {
      timeout: 2000,
    });
  });

  it('no results: distinct copy and a way back', async () => {
    setup('/search?q=zzz', () => ({ took_ms: 1, groups: [] }));
    expect(await screen.findByText('Nothing matches “zzz”.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }));
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/search'), { timeout: 2000 });
  });

  it('an empty kind tab offers the All tab', async () => {
    setup('/search?q=invoice&kind=agent', (url) =>
      url.searchParams.get('kinds') === 'agent' ? { took_ms: 1, groups: [] } : ALL,
    );
    expect(await screen.findByText('No agents match “invoice”.')).toBeInTheDocument();
    expect(within(screen.getByRole('tablist')).getByRole('tab', { name: /Agents\s*0/ })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Show all kinds' }));
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/search?q=invoice'));
  });

  it('a failed search says so', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 500 })));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={['/search?q=x']}>
          <SearchPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Couldn’t search right now/)).toBeInTheDocument();
  });
});

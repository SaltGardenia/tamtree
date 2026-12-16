import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { parseQuery, secondaryAction, snippetParts, type RecentHit, type SearchResults } from '../lib/api/search';
import { GlobalSearch } from './GlobalSearch';

const FLOW_ID = '01980000-0000-7000-8000-0000000000f1';

const RESULTS: SearchResults = {
  took_ms: 3,
  groups: [
    {
      kind: 'flow',
      label: 'Workflows',
      total: 7,
      items: [
        {
          kind: 'flow',
          id: FLOW_ID,
          title: 'Invoice triage',
          subtitle: 'Finance › Inbox',
          snippet_html: 'Sends &lt;b&gt; <mark>invoices</mark> on',
          url: `/flows/${FLOW_ID}/edit`,
          meta: {
            live: true,
            trigger: 'tamtree.gmail_trigger',
            node_types: ['tamtree.gmail_trigger', 'tamtree.set'],
            last_runs: [
              { id: 'r1', status: 'failed', at: new Date().toISOString() },
              { id: 'r2', status: 'succeeded', at: new Date().toISOString() },
            ],
            last_run: { id: 'r1', status: 'failed', at: new Date().toISOString() },
            runs_7d: [0, 0, 1, 0, 2, 0, 3],
          },
          score: 3,
        },
      ],
    },
  ],
};

const RECENT: RecentHit[] = [
  {
    kind: 'agent',
    id: 'a1',
    title: 'AP clerk',
    subtitle: null,
    url: '/agents/a1',
    meta: {},
    opened_at: new Date().toISOString(),
  },
];

function Where() {
  const location = useLocation();
  return <output data-testid="where">{location.pathname + location.search}</output>;
}

function setup(initialQuery?: string) {
  const calls: { url: string; method: string; body?: string }[] = [];
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? 'GET', body: init?.body as string | undefined });
    let body: unknown = {};
    if (url.startsWith('/api/search/recent') && (init?.method ?? 'GET') === 'GET') body = { items: RECENT };
    else if (url.startsWith('/api/search/recent')) return Promise.resolve(new Response(null, { status: 204 }));
    else if (url.startsWith('/api/search?')) body = RESULTS;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/dashboard']}>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <GlobalSearch open onClose={onClose} permissions={['read:workspace']} initialQuery={initialQuery} />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls, onClose };
}

const results = () => within(screen.getByLabelText('Results'));

function type(value: string) {
  fireEvent.change(screen.getByRole('searchbox', { name: 'Search everything' }), {
    target: { value },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('GlobalSearch', () => {
  it('shows recents and quick actions before typing', async () => {
    setup();
    expect(await results().findByText('AP clerk')).toBeInTheDocument();
    expect(screen.getByText('Recent')).toBeInTheDocument();
    expect(screen.getByText('New workflow')).toBeInTheDocument();
  });

  it('searches after typing and shows grouped hits with the snippet as text and marks', async () => {
    const { calls } = setup();
    type('invoice');
    expect(await results().findByText('Invoice triage')).toBeInTheDocument();
    expect(calls.some((c) => c.url === '/api/search?q=invoice')).toBe(true);
    expect(screen.getByText('1 of 7')).toBeInTheDocument();
    expect(results().getByText('Live')).toBeInTheDocument();
    const mark = screen.getByText('invoices');
    expect(mark.tagName).toBe('MARK');
    // The escaped `<b>` stays text: no element was made from it.
    expect(screen.getByText(/Sends <b>/)).toBeInTheDocument();
    expect(document.querySelector('b')).toBeNull();
  });

  it('opens a hit with Enter, records the open and closes', async () => {
    const { calls, onClose } = setup();
    type('invoice');
    await results().findByText('Invoice triage');
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Enter' });
    expect(screen.getByTestId('where').textContent).toBe(`/flows/${FLOW_ID}/edit`);
    expect(onClose).toHaveBeenCalled();
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'POST')?.body).toBe(
        JSON.stringify({ kind: 'flow', id: FLOW_ID }),
      ),
    );
  });

  it('previews the highlighted workflow with its steps, last runs and sparkline', async () => {
    setup();
    type('invoice');
    await results().findByText('Invoice triage');
    const preview = within(screen.getByLabelText('Preview'));
    expect(preview.getByText('Invoice triage')).toBeInTheDocument();
    expect(preview.getByText('Gmail trigger', { selector: 'li' })).toBeInTheDocument();
    expect(preview.getByText('Set')).toBeInTheDocument();
    expect(preview.getAllByTitle(/^(failed|succeeded) · /)).toHaveLength(2);
    expect(preview.getByRole('img', { name: '6 runs in the last 7 days' })).toBeInTheDocument();
    expect(results().getByRole('img', { name: '6 runs in the last 7 days' })).toBeInTheDocument();
  });

  it('⌘↵ takes the secondary move: a workflow opens its runs', async () => {
    setup();
    type('invoice');
    await results().findByText('Invoice triage');
    expect(screen.getByText('⌘⏎ see runs')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Enter', metaKey: true });
    expect(screen.getByTestId('where').textContent).toBe(`/runs?flow=${FLOW_ID}`);
  });

  it('⌘C copies the highlighted hit\'s link', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    setup();
    type('invoice');
    await results().findByText('Invoice triage');
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'c', metaKey: true });
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/flows/${FLOW_ID}/edit`);
    expect(await screen.findByText('Link copied')).toBeInTheDocument();
  });

  it('opens with a handed-over query and offers the full results page', async () => {
    const { calls } = setup('invoice');
    expect(screen.getByRole('searchbox', { name: 'Search everything' })).toHaveValue('invoice');
    await results().findByText('Invoice triage');
    expect(calls.some((c) => c.url === '/api/search?q=invoice')).toBe(true);
    fireEvent.click(results().getByRole('button', { name: /See all 7 results for “invoice”/ }));
    expect(screen.getByTestId('where').textContent).toBe('/search?q=invoice');
  });

  it('matches rail pages locally and opens them', async () => {
    setup();
    type('runs');
    const page = await screen.findByRole('button', { name: /^Runs\s*Page$/ });
    fireEvent.click(page);
    expect(screen.getByTestId('where').textContent).toBe('/runs');
  });

  it('a typed kind prefix becomes the chip and narrows the request', async () => {
    const { calls } = setup();
    type('agent: clerk');
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/search?q=clerk&kinds=agent')).toBe(true),
    );
    expect(screen.getByRole('tab', { name: 'Agents' })).toHaveAttribute('aria-selected', 'true');
  });

  it('Tab cycles the kind chips', async () => {
    setup();
    await results().findByText('AP clerk');
    const dialog = screen.getByRole('dialog');
    act(() => {
      fireEvent.keyDown(dialog, { key: 'Tab' });
    });
    expect(screen.getByRole('tab', { name: 'Workflows' })).toHaveAttribute('aria-selected', 'true');
    act(() => {
      fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true });
    });
    expect(screen.getByRole('tab', { name: 'All' })).toHaveAttribute('aria-selected', 'true');
  });
});

describe('search helpers', () => {
  it('parseQuery reads known prefixes only', () => {
    expect(parseQuery('flow: invoice')).toEqual({ kind: 'flow', text: 'invoice' });
    expect(parseQuery('Workflow:x')).toEqual({ kind: 'flow', text: 'x' });
    expect(parseQuery('http://x')).toEqual({ kind: null, text: 'http://x' });
    expect(parseQuery('kb: pricing')).toEqual({ kind: 'knowledge', text: 'pricing' });
    expect(parseQuery('policy:refunds')).toEqual({ kind: 'policy', text: 'refunds' });
    expect(parseQuery('memory: x')).toEqual({ kind: null, text: 'memory: x' });
  });

  it('secondaryAction only navigates, and only where there is somewhere to go', () => {
    expect(secondaryAction({ kind: 'run', id: 'r', meta: { flow_id: 'f' } })).toEqual({
      label: 'Open workflow',
      to: '/flows/f/edit',
    });
    expect(secondaryAction({ kind: 'run', id: 'r', meta: {} })).toBeNull();
    expect(secondaryAction({ kind: 'credential', id: 'c', meta: {} })).toBeNull();
  });

  it('snippetParts decodes entities and never treats other tags as marks', () => {
    expect(snippetParts('a &lt;mark&gt; <mark>b &amp; c</mark> d')).toEqual([
      { text: 'a <mark> ', marked: false },
      { text: 'b & c', marked: true },
      { text: ' d', marked: false },
    ]);
  });
});

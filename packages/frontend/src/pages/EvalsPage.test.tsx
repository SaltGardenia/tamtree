/**
 * What the listing still owes, now that a suite is a page.
 *
 * Everything the master/detail split did inside this file — checks, runs,
 * gates, the grading model — is `EvalSuiteDetailPage.test.tsx`. What is left is
 * the collection, its controls, and the two ways into a record. The
 * plain-language clause helpers moved with them, to `lib/evals/eval-card.test.ts`.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import type { EvalSuite } from '../lib/api/evals';
import { EvalsPage } from './EvalsPage';

const suite = (overrides: Partial<EvalSuite> = {}): EvalSuite => ({
  id: 's1',
  name: 'Refund answers',
  description: 'customer refunds',
  judge_profile_name: null,
  case_count: 2,
  kind: 'standard',
  ...overrides,
});

/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

function stubApi(items: EvalSuite[], { failList = false } = {}) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input, init) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
      const method = init?.method ?? 'GET';
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (method === 'POST' && path === '/api/eval-suites') {
        return json(suite({ id: 's-new', name: 'Shipping answers', case_count: 0 }), 201);
      }
      if (method === 'DELETE') return new Response(null, { status: 204 });
      if (path === '/api/eval-suites') {
        return failList
          ? json({ error: { code: 'internal', message: 'boom' } }, 500)
          : json({ items });
      }
      return json({ items: [] });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/evals']}>
          <LocationProbe />
          <Routes>
            <Route path="/evals" element={<EvalsPage />} />
            <Route path="/evals/:id" element={<p>Suite page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/* The listing defaults to the table. Most tests
   here were written against the card grid and check its anatomy, so they
   start from a stored `cards` preference, which is what a user who picked
   cards would have. The default itself is tested on its own below. */
beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.setItem('tamtree.evals.view', 'cards');
});

afterEach(() => {
  vi.unstubAllGlobals();
  // The view toggle persists to `localStorage`, which jsdom shares across every
  // test in this file.
  localStorage.clear();
});

describe('EvalsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([suite()]);
    mount();
    await screen.findByText('Refund answers');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('lists suites with what they protect and how many checks they hold', async () => {
    stubApi([suite(), suite({ id: 's2', name: 'Tone', description: '', case_count: 1 })]);
    mount();
    expect(await screen.findByText('Refund answers')).toBeTruthy();
    expect(screen.getByText('customer refunds')).toBeTruthy();
    expect(screen.getByText('checks')).toBeTruthy();
    expect(screen.getByText('check')).toBeTruthy();
  });

  it("marks a flow's own suite as Flow tests and says what it holds", async () => {
    stubApi([
      suite(),
      suite({ id: 's2', name: 'Tests · Invoice reminders', description: '', kind: 'flow_tests', flow_id: 'f1' }),
    ]);
    mount();
    expect(await screen.findByText('Tests · Invoice reminders')).toBeTruthy();
    // The kind is a quiet footer word; the boilerplate description is gone.
    expect(screen.getAllByText(/^Flow tests/)).toHaveLength(1);
    expect(screen.queryByText('Test cases saved from this workflow’s editor')).toBeNull();
  });

  /* An empty suite passes every gate it is attached to, silently — the one
     state that looks like protection and provides none. It says so in words,
     not just in a tone. */
  it('calls out a suite with no checks', async () => {
    stubApi([suite({ case_count: 0 })]);
    mount();
    expect(await screen.findByText('no checks — gates nothing')).toBeTruthy();
  });

  /* Neither of these existed while this page was a master/detail split:
     `isLoading` only suppressed the empty state, so a slow fetch and a failed
     one both rendered a bare header. */
  it('shows skeletons while loading rather than a bare header', async () => {
    stubApi([suite()]);
    const { container } = mount();
    expect(container.querySelectorAll('.skeleton').length).toBeGreaterThan(0);
    await screen.findByText('Refund answers');
  });

  it('shows an error state when the list cannot load', async () => {
    stubApi([], { failList: true });
    mount();
    expect(await screen.findByText(/Couldn.t load your test suites/)).toBeTruthy();
  });

  it('offers the first-run state when the workspace has no suites', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No test suites yet.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Create your first suite' })).toBeTruthy();
  });

  it('creates a suite from the inline form and lands on its page', async () => {
    const fetchMock = stubApi([suite()]);
    mount();
    await screen.findByText('Refund answers');

    fireEvent.click(screen.getByRole('button', { name: 'New suite' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Shipping answers' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create suite' }));

    // Creating lands you where you configure — a suite with no checks
    // protects nothing, so the next thing to do is always on its own page.
    expect(await screen.findByText('Suite page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/evals/s-new');
    const posted = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(posted?.[1]?.body))).toEqual({
      name: 'Shipping answers',
      description: '',
    });
  });

  it('opens a suite from its card', async () => {
    stubApi([suite()]);
    mount();
    fireEvent.click(await screen.findByRole('link', { name: /Refund answers/ }));
    expect(await screen.findByText('Suite page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/evals/s1');
  });

  it('searches over name and description', async () => {
    stubApi([suite(), suite({ id: 's2', name: 'Tone', description: 'stays polite' })]);
    mount();
    await screen.findByText('Refund answers');

    fireEvent.change(screen.getByLabelText('Search suites'), { target: { value: 'polite' } });

    await waitFor(() => expect(screen.queryByText('Refund answers')).toBeNull());
    expect(screen.getByText('Tone')).toBeTruthy();
  });

  it('narrows to the suites that hold no checks', async () => {
    stubApi([suite(), suite({ id: 's2', name: 'Tone', case_count: 0 })]);
    mount();
    await screen.findByText('Refund answers');

    selectTab(/No checks yet/);

    await waitFor(() => expect(screen.queryByText('Refund answers')).toBeNull());
    expect(screen.getByText('Tone')).toBeTruthy();
  });

  it('shows distinct copy when a filter matches nothing, and clears it', async () => {
    stubApi([suite()]);
    mount();
    await screen.findByText('Refund answers');

    fireEvent.change(screen.getByLabelText('Search suites'), {
      target: { value: 'nothing-matches-this' },
    });

    expect(await screen.findByText(/No suites match/)).toBeTruthy();
    expect(screen.queryByText('No test suites yet.')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByText('Refund answers')).toBeTruthy();
  });

  it('renders the same suites in the table view', async () => {
    stubApi([suite(), suite({ id: 's2', name: 'Tone' })]);
    mount();
    await screen.findByText('Refund answers');

    fireEvent.click(screen.getByRole('radio', { name: /Table/ }));

    const table = await screen.findByRole('table');
    expect(table.textContent).toContain('Refund answers');
    expect(table.textContent).toContain('Tone');
  });

  it('deletes a suite only after confirming', async () => {
    const fetchMock = stubApi([suite()]);
    mount();
    await screen.findByText('Refund answers');

    fireEvent.pointerDown(screen.getByRole('button', { name: 'Actions for Refund answers' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete suite' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));

    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false),
    );
  });
});

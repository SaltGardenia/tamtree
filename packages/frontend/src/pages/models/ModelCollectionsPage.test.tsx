/**
 * The collections listing: what it lists, the controls, and the two ways into a
 * record.
 *
 * The states worth their own case are the ones `/routing` could not have. An
 * **empty** collection is a real record with a real problem — selectable
 * nowhere, silently falling back where it is already named — so it is called
 * out in words rather than shown as `0`. A **builtin** cannot be deleted, and
 * says so in place instead of the item vanishing. And there is no
 * empty-workspace state at all: the two builtins are created on first read, so
 * the list is never empty.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { ModelCollection } from '../../lib/api/model-collections';
import { ModelCollectionsPage } from './ModelCollectionsPage';

const member = (name: string, position: number) => ({
  profile_id: `p-${name}`,
  name,
  provider: 'openai',
  model: 'gpt-4o-mini',
  modality: 'chat',
  position,
});

const collection = (overrides: Partial<ModelCollection> = {}): ModelCollection => ({
  id: 'c1',
  slug: 'fast',
  name: 'Fast',
  description: 'Cheapest and quickest.',
  builtin: null,
  modality: 'chat',
  members: [member('cheap', 0), member('spare', 1)],
  used_by_agents: 2,
  created_at: '2026-08-19T10:00:00',
  updated_at: '2026-08-19T10:00:00',
  ...overrides,
});

/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

function stubApi(items: ModelCollection[], { failList = false } = {}) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input, init) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
      const method = init?.method ?? 'GET';
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (method === 'DELETE') return new Response(null, { status: 204 });
      if (path === '/api/model-collections') {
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
        <MemoryRouter initialEntries={['/model-collections']}>
          <LocationProbe />
          <Routes>
            <Route path="/model-collections" element={<ModelCollectionsPage />} />
            <Route path="/model-collections/new" element={<p>New page</p>} />
            <Route path="/model-collections/:id" element={<p>Collection page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  // The view toggle and the pins persist to `localStorage`, which jsdom shares
  // across every test in this file.
  localStorage.clear();
});

describe('ModelCollectionsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls
     `usePageHeader`; this says what that buys — one `<h1>`, not two. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([collection()]);
    mount();
    await screen.findByText('Fast');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('lists collections with their identifier, models and what they resolve to', async () => {
    stubApi([collection()]);
    mount();
    expect(await screen.findByText('Fast')).toBeTruthy();
    expect(screen.getByText('fast')).toBeTruthy();
    expect(screen.getByText('Cheapest and quickest.')).toBeTruthy();
    expect(screen.getByText('models')).toBeTruthy();
    expect(screen.getByText('Starts with cheap')).toBeTruthy();
  });

  it('calls an empty collection out in words, never as a zero', async () => {
    stubApi([collection({ members: [], used_by_agents: 0 })]);
    mount();
    expect(await screen.findByText('no models yet')).toBeTruthy();
    expect(screen.getByText('Falls back to the workspace default')).toBeTruthy();
  });

  it('says an embedding collection does not fail over', async () => {
    stubApi([
      collection({
        slug: 'embedding',
        name: 'Embedding',
        builtin: 'embedding',
        modality: 'embedding',
        members: [{ ...member('embedder', 0), modality: 'embedding' }],
      }),
    ]);
    mount();
    expect(await screen.findByText(/never fails over/i)).toBeTruthy();
  });

  it('shows a builtin’s delete as disabled with the reason, not missing', async () => {
    stubApi([collection({ builtin: 'composer', name: 'Composer', slug: 'composer' })]);
    mount();
    await screen.findByText('Composer');
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Actions for Composer' }), {
      button: 0,
      pointerType: 'mouse',
    });
    const item = await screen.findByRole('menuitem', { name: /predefined — can’t delete/i });
    expect(item).toHaveAttribute('aria-disabled', 'true');
  });

  it('opens a collection from the card', async () => {
    stubApi([collection()]);
    mount();
    fireEvent.click(await screen.findByRole('link', { name: 'Fast' }));
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/model-collections/c1'),
    );
  });

  it('sends the header primary to the create page', async () => {
    stubApi([collection()]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /new collection/i }));
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/model-collections/new'),
    );
  });

  it('searches names, identifiers and the models inside', async () => {
    stubApi([collection(), collection({ id: 'c2', slug: 'deep', name: 'Deep', description: '', members: [] })]);
    mount();
    await screen.findByText('Deep');
    fireEvent.change(screen.getByLabelText('Search collections'), {
      target: { value: 'cheap' },
    });
    await waitFor(() => expect(screen.queryByText('Deep')).toBeNull());
    expect(screen.getByText('Fast')).toBeTruthy();
  });

  it('has a tab for the collections nothing can use yet', async () => {
    stubApi([collection(), collection({ id: 'c2', slug: 'deep', name: 'Deep', description: '', members: [] })]);
    mount();
    await screen.findByText('Deep');
    selectTab(/No models/);
    await waitFor(() => expect(screen.queryByText('Fast')).toBeNull());
    expect(screen.getByText('Deep')).toBeTruthy();
  });

  it('distinguishes an empty filter result from an empty workspace', async () => {
    stubApi([collection()]);
    mount();
    await screen.findByText('Fast');
    fireEvent.change(screen.getByLabelText('Search collections'), {
      target: { value: 'nothing-matches-this' },
    });
    expect(await screen.findByText(/No collections match/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /clear filters/i }));
    expect(await screen.findByText('Fast')).toBeTruthy();
  });

  it('shows an error line rather than an empty page when the list fails', async () => {
    stubApi([], { failList: true });
    mount();
    expect(await screen.findByText(/couldn’t load your model collections/i)).toBeTruthy();
  });

  it('deletes only after confirming, and types the name when agents use it', async () => {
    const fetchMock = stubApi([collection()]);
    mount();
    await screen.findByText('Fast');
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Actions for Fast' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete collection' }));
    // Two agents use it, so the confirm is typed — nothing has been sent yet.
    expect(await screen.findByText(/2 agents use it/i)).toBeTruthy();
    expect(screen.getByText(/workflow steps may name it too/i)).toBeTruthy();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false);
  });
});

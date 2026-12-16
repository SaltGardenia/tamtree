/**
 * What the listing still owes, now that add and edit are pages.
 *
 * The form tests that used to live here moved with the form: creating is
 * `ModelNewPage.test.tsx`, editing and Test connection are
 * `ModelDetailPage.test.tsx`. What is left is what a listing is for — showing
 * the collection, and the two ways into a record.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { ModelProfile } from '../../lib/api/models';
import { ModelsPage } from './ModelsPage';

const profile = (overrides: Partial<ModelProfile>): ModelProfile => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'FakeModel (dev)',
  provider: 'fake',
  model: 'fakemodel',
  params: {},
  is_default: true,
  has_credential: false,
  modality: 'chat',
  collection_ids: [],
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi(items: ModelProfile[]) {
  const fetchMock = vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (init?.method === 'PUT') {
      return Promise.resolve(
        new Response(JSON.stringify(profile({ id: 'edited' })), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    return Promise.resolve(
      new Response(JSON.stringify({ items }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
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
        <MemoryRouter initialEntries={['/models']}>
          <LocationProbe />
          <Routes>
            <Route path="/models" element={<ModelsPage />} />
            <Route path="/models/new" element={<p>New page</p>} />
            <Route path="/models/:id" element={<p>Detail page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

/** Radix opens its menu on pointerdown, not click. */
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

describe('ModelsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([profile({})]);
    mount();
    await screen.findByText('FakeModel (dev)');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('lists profiles with provider, key status, and the default', async () => {
    stubApi([
      profile({}),
      profile({
        id: '01980000-0000-7000-8000-000000000002',
        name: 'Sonnet',
        provider: 'anthropic',
        model: 'claude-sonnet-5',
        is_default: false,
        has_credential: true,
        modality: 'chat',
      }),
    ]);
    mount();

    expect(await screen.findByRole('link', { name: 'FakeModel (dev)' })).toBeTruthy();
    expect(screen.getByText('Sonnet')).toBeTruthy();
    expect(screen.getByText('Anthropic · claude-sonnet-5')).toBeTruthy();
    expect(screen.getByText('Key saved')).toBeTruthy();
    expect(screen.getByText('No key')).toBeTruthy();
    // Plain words, the common table row: no badge pill on every row.
    expect(screen.getByText('Key saved').closest('.rounded-sm')).toBeNull();
    expect(screen.getAllByRole('cell', { name: 'Default' })).toHaveLength(1);
    // The hued identity tile leads the name, like every other listing.
    expect(screen.getByText('SO')).toBeTruthy();
  });

  it('shows the empty state before any model exists', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No models yet.')).toBeTruthy();
    expect(screen.getByText('Add your first model')).toBeTruthy();
  });

  it('shows what each model is for', async () => {
    stubApi([profile({ modality: 'embedding' })]);
    mount();
    expect(await screen.findByText('Embeddings')).toBeTruthy();
  });

  it('labels an OpenRouter profile in the table, not the raw provider id', async () => {
    // The table reads the stored id back through `providerLabel`; without an
    // entry for it this cell shows the raw `openrouter`.
    stubApi([
      profile({
        id: 'or1',
        name: 'Router',
        provider: 'openrouter',
        model: 'anthropic/claude-sonnet-4.5',
        has_credential: true,
      }),
    ]);
    mount();
    expect(await screen.findByText('OpenRouter · anthropic/claude-sonnet-4.5')).toBeTruthy();
  });

  /* Add and edit are pages now, not one bordered box above the table doing
     double duty. What this listing owes them is a way in — and only that. */
  it('sends the primary to the create page rather than unfolding a form', async () => {
    stubApi([]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Add model' }));
    expect(await screen.findByText('New page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/models/new');
  });

  it('opens a profile from its name', async () => {
    stubApi([profile({})]);
    mount();
    fireEvent.click(await screen.findByRole('link', { name: 'FakeModel (dev)' }));
    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe(
      '/models/01980000-0000-7000-8000-000000000001',
    );
  });

  it('opens a profile from anywhere on its row', async () => {
    stubApi([profile({})]);
    mount();
    fireEvent.click(await screen.findByText('FakeModel (dev) · fakemodel'));
    expect(await screen.findByText('Detail page')).toBeTruthy();
  });

  it('opens a profile from the row menu', async () => {
    stubApi([profile({})]);
    mount();
    openMenu(await screen.findByRole('button', { name: 'Actions for FakeModel (dev)' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Open' }));
    expect(await screen.findByText('Detail page')).toBeTruthy();
  });

  it('still sets the workspace default from the row, without leaving the page', async () => {
    const fetchMock = stubApi([profile({ is_default: false })]);
    mount();
    openMenu(await screen.findByRole('button', { name: 'Actions for FakeModel (dev)' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Use by default' }));
    expect(screen.getByTestId('location').textContent).toBe('/models');

    const put = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'PUT');
      expect(found).toBeTruthy();
      return found!;
    });
    expect(JSON.parse(String((put[1] as RequestInit).body))).toEqual({ is_default: true });
  });

  it('removes only behind a confirm', async () => {
    const fetchMock = stubApi([profile({})]);
    mount();
    openMenu(await screen.findByRole('button', { name: 'Actions for FakeModel (dev)' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove model' }));
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
    ).toBe(false);

    fireEvent.click(await screen.findByRole('button', { name: 'Remove model' }));
    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
      ).toBe(true),
    );
  });
});

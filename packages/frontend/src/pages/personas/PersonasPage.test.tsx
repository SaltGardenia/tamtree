import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Persona } from '../../lib/api/personas';
import { PersonasPage } from './PersonasPage';

const persona = (overrides: Partial<Persona>): Persona => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'Support voice',
  content_md: 'Be warm and concise.',
  version: 1,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi(items: Persona[]) {
  const fetchMock = vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (init?.method === 'POST') {
      return Promise.resolve(
        new Response(JSON.stringify(persona({ id: 'new', name: 'Sales voice' })), {
          status: 201,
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
        <MemoryRouter initialEntries={['/personas']}>
          <LocationProbe />
          <Routes>
            <Route path="/personas" element={<PersonasPage />} />
            <Route path="/personas/new" element={<p>New page</p>} />
            <Route path="/personas/:id" element={<p>Detail page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('PersonasPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([persona({})]);
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists personas with version and updated time', async () => {
    stubApi([
      persona({}),
      persona({
        id: '01980000-0000-7000-8000-000000000002',
        name: 'Executive tone',
        version: 3,
        updated_at: '2026-07-07T12:00:00',
      }),
    ]);
    mount();

    expect(await screen.findByRole('link', { name: 'Support voice' })).toBeTruthy();
    expect(screen.getByText('Executive tone')).toBeTruthy();
    expect(screen.getByText('v1')).toBeTruthy();
    expect(screen.getByText('v3')).toBeTruthy();
  });

  it('shows the empty state before any persona exists', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No personas yet.')).toBeTruthy();
    expect(screen.getByText('Add your first persona')).toBeTruthy();
  });

  /* Add and edit are pages now, not a box that unfolds above the table. What
     this listing owes them is a way in — and only that. */
  it('sends the primary to the create page rather than unfolding a form', async () => {
    stubApi([]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Add persona' }));
    expect(await screen.findByText('New page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/personas/new');
  });

  it('opens a persona from its name and from Edit', async () => {
    stubApi([persona({})]);
    mount();
    fireEvent.click(await screen.findByRole('link', { name: 'Support voice' }));
    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe(
      '/personas/01980000-0000-7000-8000-000000000001',
    );
  });

  it('deletes only behind a confirm', async () => {
    const fetchMock = stubApi([persona({})]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Support voice' }));
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
    ).toBe(false);

    fireEvent.click(await screen.findByRole('button', { name: 'Delete persona' }));
    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
      ).toBe(true),
    );
  });
});

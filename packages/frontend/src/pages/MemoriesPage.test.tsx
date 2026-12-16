import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Memory } from '../lib/api/memories';
import { MemoriesPage } from './MemoriesPage';

const memory = (overrides: Partial<Memory>): Memory => ({
  id: '01980000-0000-7000-8000-000000000001',
  scope: 'user',
  scope_key: 'alice',
  text: 'Prefers email over phone.',
  embed_profile: 'default',
  has_embedding: true,
  metadata: {},
  created_at: '2026-07-09T10:00:00',
  updated_at: '2026-07-09T10:00:00',
  ...overrides,
});

function stubApi(items: Memory[]) {
  const fetchMock = vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'PATCH') {
      return Promise.resolve(
        new Response(JSON.stringify(memory({ text: 'Prefers phone.', has_embedding: false })), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (init?.method === 'DELETE') {
      return Promise.resolve(new Response(null, { status: 204 }));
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

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/memories']}>
        <MemoriesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('MemoriesPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([memory({})]);
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists memory with scope and a recall badge', async () => {
    stubApi([
      memory({}),
      memory({
        id: '01980000-0000-7000-8000-000000000002',
        scope_key: 'bob',
        text: 'Lives in Berlin.',
        has_embedding: false,
      }),
    ]);
    mount();

    expect(await screen.findByText('Prefers email over phone.')).toBeTruthy();
    expect(screen.getByText('Lives in Berlin.')).toBeTruthy();
    expect(screen.getByText('Recall-able')).toBeTruthy();
    expect(screen.getByText('Text only')).toBeTruthy();
  });

  it('shows the empty state with no memory', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No memory stored yet.')).toBeTruthy();
  });

  it('edits a fact through the inline editor', async () => {
    const fetchMock = stubApi([memory({})]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit this memory' }));
    fireEvent.change(screen.getByLabelText('Edit fact'), {
      target: { value: 'Prefers phone.' },
    });
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(patch).toBeTruthy();
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        text: 'Prefers phone.',
      });
    });
  });

  it('removes a memory', async () => {
    const fetchMock = stubApi([memory({})]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove this memory' }));
    await waitFor(() => {
      const del = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'DELETE',
      );
      expect(del).toBeTruthy();
    });
  });
});

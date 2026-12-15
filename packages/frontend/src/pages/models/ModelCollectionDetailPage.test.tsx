/**
 * The record page: the ordering contract, and the two things it must not let
 * you do.
 *
 * Ordering *is* the record — position 0 is the default — so "Make default" and
 * "Move up" are asserted to write the same thing, one `PUT` of the whole list.
 * The identifier is disabled because agents and published steps store it, and
 * a non-chat collection greys everything past the head because the query side
 * has no drift guard to catch a silent failover.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { ModelCollection } from '../../lib/api/model-collections';
import { ModelCollectionDetailPage } from './ModelCollectionDetailPage';

vi.mock('../../layouts/AppShell', () => ({
  usePageHeader: () => undefined,
  useLeaveGuard: () => undefined,
}));

const member = (name: string, position: number, modality = 'chat') => ({
  profile_id: `p-${name}`,
  name,
  provider: 'openai',
  model: 'gpt-4o-mini',
  modality,
  position,
});

const profile = (name: string, modality = 'chat') => ({
  id: `p-${name}`,
  name,
  provider: 'openai',
  model: 'gpt-4o-mini',
  params: {},
  is_default: false,
  has_credential: true,
  modality,
  created_at: '2026-08-19T10:00:00',
  updated_at: '2026-08-19T10:00:00',
});

const collection = (overrides: Partial<ModelCollection> = {}): ModelCollection => ({
  id: 'c1',
  slug: 'fast',
  name: 'Fast',
  description: 'Cheapest and quickest.',
  builtin: null,
  modality: 'chat',
  members: [member('cheap', 0), member('spare', 1)],
  used_by_agents: 0,
  created_at: '2026-08-19T10:00:00',
  updated_at: '2026-08-19T10:00:00',
  ...overrides,
});

function stubApi(one: ModelCollection, profiles = [profile('cheap'), profile('spare'), profile('extra')]) {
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
      if (method === 'PUT' || method === 'PATCH') return json(one);
      if (path === '/api/model-collections') return json({ items: [one] });
      if (path === '/api/models') return json({ items: profiles });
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
      <ToastProvider>
        <MemoryRouter initialEntries={['/model-collections/c1']}>
          <Routes>
            <Route path="/model-collections" element={<p>Listing</p>} />
            <Route path="/model-collections/:id" element={<ModelCollectionDetailPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/** The one `PUT .../members` body, parsed. */
function membersWrite(fetchMock: ReturnType<typeof stubApi>): string[] | null {
  const call = fetchMock.mock.calls.find(
    ([input, init]) => init?.method === 'PUT' && String(input).endsWith('/members'),
  );
  return call ? (JSON.parse(String(call[1]?.body)).profile_ids as string[]) : null;
}

afterEach(() => vi.unstubAllGlobals());

describe('ModelCollectionDetailPage', () => {
  it('names the head as the default and the rest as backups', async () => {
    stubApi(collection());
    mount();
    expect(await screen.findByText('Default')).toBeTruthy();
    expect(screen.getByText('Backup 1')).toBeTruthy();
  });

  it('keeps the identifier visible and disabled — stored data refers to it', async () => {
    stubApi(collection());
    mount();
    const slug = await screen.findByLabelText('Identifier');
    expect(slug).toHaveValue('fast');
    expect(slug).toBeDisabled();
  });

  it('"Make default" is a move to position 0, written as the whole ordered list', async () => {
    const fetchMock = stubApi(collection());
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Make spare the default' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(membersWrite(fetchMock)).toEqual(['p-spare', 'p-cheap']));
  });

  it('moving up writes exactly what making it default would — one contract', async () => {
    const fetchMock = stubApi(collection());
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Move spare up' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(membersWrite(fetchMock)).toEqual(['p-spare', 'p-cheap']));
  });

  it('saves nothing until you press Save, and Discard puts the order back', async () => {
    const fetchMock = stubApi(collection());
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove spare' }));
    expect(await screen.findByText(/you have unsaved changes/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(screen.getByText('Backup 1')).toBeTruthy());
    expect(membersWrite(fetchMock)).toBeNull();
  });

  it('greys everything past the head on a collection that cannot fail over', async () => {
    stubApi(
      collection({
        slug: 'embedding',
        name: 'Embedding',
        builtin: 'embedding',
        modality: 'embedding',
        members: [member('e1', 0, 'embedding'), member('e2', 1, 'embedding')],
      }),
      [profile('e1', 'embedding'), profile('e2', 'embedding')],
    );
    mount();
    expect(await screen.findByText(/not used — embeddings can’t fail over/i)).toBeTruthy();
    expect(screen.getByText('Spare')).toBeTruthy();
  });

  it('says an empty collection cannot be selected anywhere', async () => {
    stubApi(collection({ members: [] }));
    mount();
    expect(await screen.findByText(/nothing can select it/i)).toBeTruthy();
  });

  it('refuses to delete a builtin, in place rather than by hiding the action', async () => {
    stubApi(collection({ builtin: 'composer', name: 'Composer', slug: 'composer' }));
    mount();
    await screen.findByText('Backup 1');
    fireEvent.pointerDown(
      screen.getByRole('button', { name: 'More actions for Composer' }),
      { button: 0, pointerType: 'mouse' },
    );
    const item = await screen.findByRole('menuitem', { name: /predefined — can’t delete/i });
    expect(item).toHaveAttribute('aria-disabled', 'true');
  });
});

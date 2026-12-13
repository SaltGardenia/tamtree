import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import type { PendingDrop, VectorStoreConnection } from '../lib/vectorStores';
import { needsAttention, VectorStoresPage } from './VectorStoresPage';

const connection = (overrides: Partial<VectorStoreConnection> = {}): VectorStoreConnection => ({
  id: 'c-1',
  name: 'Team Qdrant',
  provider: 'qdrant',
  credential_id: null,
  params: { url: 'http://qdrant:6333' },
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
  health: 'healthy',
  used_by: [],
  pending_drops: 0,
  ...overrides,
});

const drop = (overrides: Partial<PendingDrop> = {}): PendingDrop => ({
  id: 'd-1',
  connection_id: null,
  connection_name: null,
  vector_store: 'qdrant',
  index_key: 'kb-9-g1',
  reason: 'kb_deleted',
  attempts: 3,
  last_error: 'ConnectionError',
  created_at: '2026-12-01T10:00:00Z',
  last_attempt_at: '2026-12-01T10:05:00Z',
  ...overrides,
});

const QDRANT = {
  name: 'qdrant',
  family: 'vector_stores',
  tier: 'code',
  declared: true,
  capabilities: null,
  plugin: 'tamtree-vectorstore-qdrant',
  enabled: true,
  manifest: {
    name: 'qdrant',
    display_name: 'Qdrant',
    description: '',
    icon: null,
    version: 1,
    tier: 'code',
    group_label: 'Bring your own',
    badges: [],
    params: [{ name: 'url', label: 'Endpoint', type: 'string', required: true }],
    credentials: [],
    supports_probe: false,
    docs_url: null,
  },
};

function stub(connections: VectorStoreConnection[], drops: PendingDrop[] = []) {
  const json = (payload: unknown, status = 200) =>
    Promise.resolve(
      new Response(status === 204 ? null : JSON.stringify(payload), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/pending-drops/') && init?.method === 'DELETE') return json(null, 204);
    if (url.endsWith('/pending-drops')) return json({ items: drops });
    if (url.includes('/health'))
      return json({
        ok: true,
        detail: '',
        latency_ms: 3,
        breaker: 'healthy',
        checked_at: '2026-12-12T00:00:00Z',
        cached: false,
      });
    if (url.includes('family=vector_stores')) return json({ items: [QDRANT] });
    return json({ items: connections });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/settings/vector-stores']}>
          <VectorStoresPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('VectorStoresPage (knowledge indexing 3.4)', () => {
  it('lists each connection with its store, health and what uses it', async () => {
    stub([
      connection({ used_by: [{ id: 'kb-1', name: 'Handbook' }] }),
      connection({ id: 'c-2', name: 'Spare', health: 'open' }),
    ]);
    mount();
    const table = await screen.findByRole('table');
    const team = within(table).getByText('Team Qdrant').closest('tr')!;
    expect(within(team).getByText('Qdrant')).toBeInTheDocument();
    expect(within(team).getByText('No recent errors')).toBeInTheDocument();
    expect(within(team).getByText('Handbook')).toBeInTheDocument();
    const spare = within(table).getByText('Spare').closest('tr')!;
    expect(within(spare).getByText('Unreachable — searches paused')).toBeInTheDocument();
  });

  it('counts what needs attention, and filters to it', async () => {
    stub([
      connection(),
      connection({ id: 'c-2', name: 'Stuck', pending_drops: 2 }),
    ]);
    mount();
    await screen.findByRole('table');
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Needs attention/ }));
    fireEvent.click(screen.getByRole('tab', { name: /Needs attention/ }));
    await waitFor(() => expect(screen.queryByText('Team Qdrant')).toBeNull());
    expect(screen.getByText('2 collections to remove')).toBeInTheDocument();
    expect(needsAttention(connection({ health: 'degraded' }))).toBe(true);
    expect(needsAttention(connection())).toBe(false);
  });

  it('will not offer to delete a connection that holds a knowledge base', async () => {
    stub([connection({ used_by: [{ id: 'kb-1', name: 'Handbook' }] })]);
    mount();
    fireEvent.pointerDown(await screen.findByRole('button', { name: 'Actions for Team Qdrant' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    expect(await screen.findByText(/holds knowledge for Handbook/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
  });

  it('checks a connection now, asking for a fresh answer', async () => {
    const fetchMock = stub([connection()]);
    mount();
    fireEvent.pointerDown(await screen.findByRole('button', { name: 'Actions for Team Qdrant' }), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Check now' }));
    expect(await screen.findByText('“Team Qdrant” is answering.')).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).endsWith('/c-1/health?refresh=true')),
    ).toBe(true);
  });

  it('lists collections it could not remove from deleted connections, to forget', async () => {
    const fetchMock = stub([connection()], [drop()]);
    mount();
    expect(await screen.findByText('kb-9-g1')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Forget' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Forget' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([u, init]) =>
            String(u).endsWith('/pending-drops/d-1') && (init as RequestInit)?.method === 'DELETE',
        ),
      ).toBe(true),
    );
  });

  it('says what a store is for when none is connected', async () => {
    stub([]);
    mount();
    expect(await screen.findByText('No vector stores connected yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Connect a store' }));
    expect(await screen.findByText('Choose a store')).toBeInTheDocument();
  });
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';

import type { KnowledgeBase } from '../../lib/api/knowledge';
import { KnowledgePage } from './KnowledgePage';
import { HeaderHarness } from '../../test/header-harness';

/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

/** Radix DropdownMenu opens on pointerdown; a trailing click toggles it shut. */
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

const kb = (overrides: Partial<KnowledgeBase>): KnowledgeBase => ({
  status: 'active',
  draft: {},
  id: '01980000-0000-7000-8000-000000000001',
  name: 'Handbook',
  description: 'HR docs',
  embed_profile: 'fake',
  embed_dim: 8,
  chunk_target_tokens: 800,
  chunk_overlap_pct: 15,
  chunk_strategy: 'auto',
  retriever_neighbor_radius: 0,
  rerank_profile: '',
  rerank_top_n: null,
  embed_model: '',
  active_document_count: 0,
  error_document_count: 0,
  prep: {},
  vector_store_connection_id: null,
  backing: 'vector_store',
  provider: null,
  provider_config: {},
  sync_frequency: 'manual',
  last_synced_at: null,
  retriever_mode: 'hybrid',
  retriever_top_k: 5,
  retriever_min_score: null,
  retriever_filters: {},
  retriever_hybrid_alpha: null,
  distance_metric: 'cosine',
  vector_store: 'pgvector',
  document_count: 1,
  chunk_count: 4,
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
  ...overrides,
});

/** What `GET /api/extensions?family=knowledge_sources` answers. Deliberately
 *  fictional: the wizard's tiles must come from the inventory, so a test naming
 *  a real source would pass for the wrong reason. */
const SOURCES = [
  {
    name: 'url',
    family: 'knowledge_sources',
    tier: 'code',
    declared: true,
    plugin: null,
    enabled: true,
    capabilities: null,
    manifest: {
      name: 'url',
      display_name: 'A web page',
      description: 'Read one page and keep it up to date.',
      icon: null,
      tier: 'code',
      group_label: 'Built-in',
      badges: [],
      params: [],
      credentials: [],
      supports_probe: false,
      docs_url: null,
    },
  },
  {
    name: 'acme-tickets',
    family: 'knowledge_sources',
    tier: 'declarative',
    declared: true,
    plugin: null,
    enabled: true,
    capabilities: null,
    manifest: {
      name: 'acme-tickets',
      display_name: 'Acme Tickets',
      description: 'A source that exists only in this test.',
      icon: null,
      tier: 'declarative',
      group_label: 'Bring your own',
      badges: [],
      params: [],
      credentials: [],
      supports_probe: true,
      docs_url: null,
    },
  },
];

function stubApi(kbs: KnowledgeBase[], sources: unknown[] = SOURCES) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (init?.method === 'POST' && url.includes('/documents')) return json({ id: 'doc1' }, 201);
    if (url.includes('family=knowledge_sources')) return json({ items: sources });
    if (url.includes('family=vector_stores')) return json({ items: [] });
    if (url.includes('/api/vector-store-connections')) return json({ items: [] });
    if (url.includes('/api/models')) return json({ items: [] });
    if (url.includes('/api/extensions')) return json({ items: [] });
    if (init?.method === 'DELETE') return json({}, 204);
    if (init?.method === 'POST' && url.endsWith('/knowledge-bases'))
      return json(kb({ id: 'created', name: 'Support docs' }), 201);
    if (url.endsWith('/knowledge-bases')) return json({ items: kbs });
    return json({ items: kbs });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/knowledge']}>
          <HeaderHarness>
            <KnowledgePage />
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe('KnowledgePage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([kb({})]);
    mount();
    await screen.findByText('Handbook');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists knowledge bases with their key facts', async () => {
    stubApi([kb({}), kb({ id: 'kb2', name: 'FAQ', document_count: 0, chunk_count: 0 })]);
    mount();
    expect(await screen.findByText('Handbook')).toBeTruthy();
    expect(screen.getByText('FAQ')).toBeTruthy();
    // A `CountChip` puts its count in a child span, so the label is what the
    // outer element's own text matches — count-chip.test.tsx queries the same way.
    expect(screen.getByText('document')).toBeTruthy();
    expect(screen.getByText('passages')).toBeTruthy();
  });

  it('gives the shell its title and its one primary action', async () => {
    stubApi([kb({})]);
    mount();
    expect(await screen.findByRole('heading', { level: 1, name: 'Knowledge' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'New knowledge base' })).toBeTruthy();
  });

  it('links each knowledge base to its detail page', async () => {
    stubApi([kb({})]);
    mount();
    const link = await screen.findByText('Handbook');
    expect(link.closest('a')?.getAttribute('href')).toBe(
      '/knowledge/01980000-0000-7000-8000-000000000001',
    );
  });

  it('flags a draft and opens it back in its setup wizard', async () => {
    stubApi([kb({ status: 'draft', draft: { step: 3 }, description: 'unused' })]);
    mount();
    const link = await screen.findByText('Handbook');
    expect(link.closest('a')?.getAttribute('href')).toBe(
      '/knowledge/new?draft=01980000-0000-7000-8000-000000000001',
    );
    expect(screen.getByText('Draft')).toBeInTheDocument();
    expect(screen.getByText(/Setup 3 of 5 steps done/)).toBeInTheDocument();
  });

  // -- the stat strip ---------------------------------------------------------

  it('totals the workspace and names each figure’s scope', async () => {
    stubApi([
      kb({ document_count: 3, chunk_count: 40 }),
      kb({ id: 'kb2', name: 'FAQ', document_count: 2, chunk_count: 8 }),
    ]);
    mount();
    await screen.findByText('FAQ');
    expect(screen.getByText('Knowledge bases')).toBeTruthy();
    expect(screen.getByText('In this workspace')).toBeTruthy();
    expect(screen.getByText('What agents actually search')).toBeTruthy();
    expect(screen.getByText('5')).toBeTruthy(); // documents, summed
    expect(screen.getByText('48')).toBeTruthy(); // passages, summed
  });

  it('says how many documents are still indexing rather than only totalling them', async () => {
    stubApi([kb({ document_count: 4, active_document_count: 2 })]);
    mount();
    expect(await screen.findByText('2 still indexing')).toBeTruthy();
  });

  it('says plainly when nothing is failing', async () => {
    stubApi([kb({})]);
    mount();
    expect(await screen.findByText('Nothing failing')).toBeTruthy();
  });

  // -- states -----------------------------------------------------------------

  it('shows the empty workspace state before any knowledge base exists', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No knowledge bases yet.')).toBeTruthy();
    expect(screen.getByText('Create your first knowledge base')).toBeTruthy();
  });

  it('distinguishes an empty filter result from an empty workspace', async () => {
    stubApi([kb({})]);
    mount();
    fireEvent.change(await screen.findByLabelText('Search knowledge bases'), {
      target: { value: 'nothing matches this' },
    });
    expect(await screen.findByText('No knowledge bases match “nothing matches this”.')).toBeTruthy();
    // Never the same words as the empty workspace.
    expect(screen.queryByText('No knowledge bases yet.')).toBeNull();

    fireEvent.click(screen.getByText('Clear filters'));
    expect(await screen.findByText('Handbook')).toBeTruthy();
  });

  it('reports a failed load without blanking the page', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('nope', { status: 500 })),
    );
    mount();
    expect(await screen.findByText(/Couldn’t load your knowledge bases/)).toBeTruthy();
  });

  // -- search, filters, tabs, sort --------------------------------------------

  it('searches over name and description', async () => {
    stubApi([kb({}), kb({ id: 'kb2', name: 'FAQ', description: 'Common questions' })]);
    mount();
    await screen.findByText('Handbook');
    fireEvent.change(screen.getByLabelText('Search knowledge bases'), {
      target: { value: 'common' },
    });
    await waitFor(() => expect(screen.queryByText('Handbook')).toBeNull());
    expect(screen.getByText('FAQ')).toBeTruthy();
  });

  it('counts each tab from real data and filters to it', async () => {
    stubApi([
      kb({}),
      kb({ id: 'kb2', name: 'Busy', active_document_count: 1 }),
      kb({ id: 'kb3', name: 'Broken', error_document_count: 2 }),
    ]);
    mount();
    await screen.findByText('Handbook');

    selectTab(/Needs attention/);
    await waitFor(() => expect(screen.queryByText('Handbook')).toBeNull());
    expect(screen.getByText('Broken')).toBeTruthy();
    expect(screen.queryByText('Busy')).toBeNull();
  });

  it('never calls an upload-only base overdue', async () => {
    // Nothing re-reads an upload, so "never synced" is its correct permanent
    // state — the tab would be noise if it listed every manual base.
    stubApi([kb({ sync_frequency: 'manual' }), kb({ id: 'kb2', name: 'Nightly', sync_frequency: 'daily' })]);
    mount();
    await screen.findByText('Handbook');
    selectTab(/Not synced in 30 days/);
    await waitFor(() => expect(screen.queryByText('Handbook')).toBeNull());
    expect(screen.getByText('Nightly')).toBeTruthy();
  });

  it('sorts by document count when asked', async () => {
    stubApi([
      kb({ name: 'Small', document_count: 1 }),
      kb({ id: 'kb2', name: 'Large', document_count: 90 }),
    ]);
    mount();
    await screen.findByText('Small');
    openMenu(screen.getByRole('button', { name: /Sort:/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Documents' }));

    await waitFor(() => {
      /* Records only — the hero's outbound "Learn more" is a link as well. */
      const names = screen
        .getAllByRole('link')
        .filter((node) => node.getAttribute('href')?.startsWith('/'))
        .map((node) => node.textContent);
      expect(names[0]).toBe('Large');
    });
  });

  // -- views ------------------------------------------------------------------

  it('renders the same set in both views, and remembers the choice', async () => {
    stubApi([kb({}), kb({ id: 'kb2', name: 'FAQ' })]);
    const first = mount();
    await screen.findByText('Handbook');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(await screen.findByRole('table')).toBeTruthy();
    expect(screen.getByText('FAQ')).toBeTruthy();
    first.unmount();

    mount();
    expect(await screen.findByRole('table')).toBeTruthy();
  });

  it('falls back to cards when the stored view is garbage', async () => {
    localStorage.setItem('tamtree.knowledge.view', 'nonsense');
    stubApi([kb({})]);
    mount();
    await screen.findByText('Handbook');
    expect(screen.queryByRole('table')).toBeNull();
  });

  // -- actions ----------------------------------------------------------------

  it('deletes only after confirming', async () => {
    const fetchMock = stubApi([kb({})]);
    mount();
    await screen.findByText('Handbook');
    openMenu(screen.getByRole('button', { name: 'Actions for Handbook' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));

    expect(await screen.findByText(/Delete “Handbook”\?/)).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
    ).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
      ).toBe(true),
    );
  });

  it('pins a base above the rest without changing what is listed', async () => {
    stubApi([kb({ name: 'Zebra' }), kb({ id: 'kb2', name: 'Alpha' })]);
    mount();
    await screen.findByText('Alpha');
    fireEvent.click(screen.getByRole('button', { name: 'Pin Zebra' }));

    await waitFor(() => {
      /* Records only — the hero's outbound "Learn more" is a link as well. */
      const names = screen
        .getAllByRole('link')
        .filter((node) => node.getAttribute('href')?.startsWith('/'))
        .map((node) => node.textContent);
      expect(names).toEqual(['Zebra', 'Alpha']);
    });
  });

  it('keeps a pinned base hidden when a filter excludes it', async () => {
    // Pinning changes order, never membership.
    stubApi([kb({ name: 'Zebra' }), kb({ id: 'kb2', name: 'Alpha' })]);
    mount();
    await screen.findByText('Zebra');
    fireEvent.click(screen.getByRole('button', { name: 'Pin Zebra' }));
    fireEvent.change(screen.getByLabelText('Search knowledge bases'), {
      target: { value: 'alpha' },
    });
    await waitFor(() => expect(screen.queryByText('Zebra')).toBeNull());
  });
});

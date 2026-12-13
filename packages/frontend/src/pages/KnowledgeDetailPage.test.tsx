import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';

import acmeTickets from '../components/__fixtures__/acme-tickets.extension.json';
import type { DocumentPreview, KbDocument, KnowledgeBase } from '../lib/knowledge';
import { draftFromKb, KnowledgeDetailPage, patchFromDraft } from './KnowledgeDetailPage';
import { HeaderHarness } from '../test/header-harness';

const KB_ID = '01980000-0000-7000-8000-000000000001';

const kb = (overrides: Partial<KnowledgeBase>): KnowledgeBase => ({
  status: 'active',
  draft: {},
  id: KB_ID,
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

const doc = (overrides: Partial<KbDocument>): KbDocument => ({
  id: '01980000-0000-7000-8000-0000000000aa',
  kb_id: KB_ID,
  source_kind: 'url',
  uri: 'https://example.com/policy.txt',
  title: '',
  tags: [],
  mime_type: 'text/plain',
  status: 'ready',
  error: '',
  chunk_count: 4,
  ingest_stage: '',
  warning: '',
  parent_document_id: null,
  source_version: null,
  run_id: null,
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
  ...overrides,
});

const PREVIEW: DocumentPreview = {
  format: 'csv',
  record_count_estimate: 120,
  fields: [
    { name: 'name', sample_values: ['Kettle', 'Toaster'], type_guess: 'string' },
    { name: 'price', sample_values: ['19.99'], type_guess: 'number' },
  ],
};

function stubApi(
  kbs: KnowledgeBase[],
  docs: KbDocument[],
  preview: DocumentPreview = PREVIEW,
  // P7.1/P7.2: what `/api/extensions?family=knowledge_sources` answers. Empty is
  // the default because `local_volume` is absent unless an operator allowed a
  // folder, and an extension source is absent unless one is installed — the
  // page's own capability check reads exactly this. A bare string is a source
  // with no manifest worth rendering; an object is the real inventory row.
  knowledgeSources: (string | Record<string, unknown>)[] = [],
  // P8.2: what `family=vector_stores` answers. Empty is fine for every test
  // that is not about storage — the picker then renders no rows, which is what
  // an inventory that has not answered yet looks like.
  vectorStores: Record<string, unknown>[] = [],
  // P9.3: what `/{kb_id}/indexing-runs` answers. Empty is the default because
  // the page only asks when a workflow-written document is present, so every
  // test that is not about provenance never reaches it.
  indexingRuns: Record<string, unknown>[] = [],
  // 1.4: what `/indexing-health` answers. Online unless a test says otherwise.
  workerHealth: 'online' | 'offline' | 'unknown' = 'online',
  usage: Record<string, unknown> = { agents: [], flows: [] },
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (init?.method === 'POST' && url.endsWith('/api/assets')) {
      // H4: uploads go to Assets › knowledge first; answer with the file's name.
      const file = (init.body as FormData).get('file') as File;
      return json(
        { id: `asset-${file.name}`, name: file.name, mime_type: file.type, folder: 'knowledge' },
        201,
      );
    }
    // ADR D3: an attached base's chunk browser.
    if (url.includes('/attached/points'))
      return json({
        items: [
          {
            id: 'p1',
            document_id: 'p1',
            text: 'Refunds take five days.',
            metadata: { title: 'Refunds' },
          },
        ],
        next_cursor: null,
      });
    if (url.endsWith('/documents/preview')) return json(preview);
    if (url.endsWith('/indexing-runs')) return json({ items: indexingRuns });
    if (url.endsWith('/document-types'))
      return json({
        types: [{ label: 'PDF', mime: 'application/pdf', extensions: ['.pdf'] }],
        max_bytes: 25 * 1024 * 1024,
      });
    if (url.endsWith('/indexing-health'))
      return json({ worker: workerHealth, checked_at: '2026-12-06T10:00:00Z' });
    if (url.endsWith('/metadata-keys'))
      return json({ keys: [{ name: 'country', sample_values: ['LK', 'AU'] }] });
    if (init?.method === 'POST' && url.endsWith('/sync')) return json({ items: [] });
    if (init?.method === 'POST' && url.endsWith('/reindex')) return json({ items: docs });
    // 5.5: what uses the base. Nothing, unless a test says so.
    if (url.endsWith('/usage')) return json(usage);
    // 2.3: the rebuild dialog's pre-flight, and starting one.
    if (url.endsWith('/rebuild/preflight'))
      return json({
        documents: docs.length,
        cannot_rebuild: docs.filter(
          (d) =>
            d.parent_document_id === null &&
            ((d.source_kind === 'upload' && d.status === 'needs_reupload') ||
              d.source_kind === 'workflow'),
        ).length,
        tokens: 1200,
        cost_usd: null,
        moving: false,
        supported: true,
        detail: '',
      });
    if (init?.method === 'POST' && /\/rebuild(\/(cancel|swap))?$/.test(url)) return json(kbs[0]);
    // The detail read, which carries the index (2.2/2.3).
    if ((init?.method ?? "GET") === "GET" && url.endsWith(`/api/knowledge-bases/${KB_ID}`))
      return json(kbs[0]);
    if (init?.method === 'POST' && url.endsWith('/documents')) return json(docs[0], 201);
    if (url.includes('/documents')) return json({ items: docs });
    // P5.1's embedding picker asks for these; answering them keeps the stub
    // honest about which requests the page actually makes.
    if (url.includes('/api/models')) return json({ items: [] });
    if (url.includes('family=vector_stores')) return json({ items: vectorStores });
    if (url.includes('/api/vector-store-connections')) return json({ items: [] });
    if (url.includes('family=knowledge_sources'))
      return json({
        items: knowledgeSources.map((entry) =>
          typeof entry === 'string' ? { name: entry } : entry,
        ),
      });
    if (url.includes('/api/extensions')) return json({ items: [] });
    if (init?.method === 'PATCH' && url.includes('/knowledge-bases/')) return json(kbs[0]);
    if (url.endsWith('/knowledge-bases')) return json({ items: kbs });
    return json({ items: kbs });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Radix DropdownMenu opens on pointerdown, not click. */
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

/** The documents section holds the add-document form behind a hero action. */
async function openAddDocument() {
  fireEvent.click(await screen.findByRole('button', { name: /Add documents/ }));
}

/** 4.8: the add form shows one source at a time, by tab. */
async function chooseSource(name: string) {
  const tab = await screen.findByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

async function sourceField(tab: string, label: string) {
  await chooseSource(tab);
  return screen.findByLabelText(label);
}

/** 4.1: the page opens on Documents; a test about settings or the playground
 *  mounts on the tab it is about, as a link to `?tab=` would. */
function mount(tab?: 'test' | 'settings') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[`/knowledge/${KB_ID}${tab ? `?tab=${tab}` : ''}`]}>
          <HeaderHarness>
            <Routes>
              <Route path="/knowledge/:id" element={<KnowledgeDetailPage />} />
              <Route path="/knowledge" element={<div>Knowledge list</div>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('KnowledgeDetailPage', () => {
  it('shows documents with a plain-language status', async () => {
    stubApi([kb({})], [doc({ status: 'ingesting' })]);
    mount();
    // 4.2: the summary chips repeat the status words; read the table.
    const table = await screen.findByRole('table');
    expect(await within(table).findByText('Processing')).toBeTruthy();
    expect(within(table).getByText('https://example.com/policy.txt')).toBeTruthy();
  });

  it('names the store the way the store names itself', async () => {
    // P8.2 (D-K12): read from the inventory's manifest, not from a map of
    // vendor names in `src/`. The store below is fictional on purpose — the old
    // test passed because someone had typed "Qdrant" into the frontend.
    stubApi([kb({ vector_store: 'novel-store' })], [], PREVIEW, [], [
      {
        name: 'novel-store',
        family: 'vector_stores',
        tier: 'code',
        declared: true,
        plugin: null,
        enabled: true,
        capabilities: { native_hybrid: false, native_keyword: false },
        manifest: {
          name: 'novel-store',
          display_name: 'Novel Store',
          description: '',
          icon: null,
          tier: 'code',
          group_label: 'Bring your own',
          badges: [],
          params: [],
          credentials: [],
          supports_probe: false,
          docs_url: null,
        },
      },
    ]);
    mount('settings');
    expect(await screen.findByText(/Storage:/)).toBeTruthy();
    expect(await screen.findByText('Novel Store')).toBeTruthy();
  });

  it('saves a provider base\'s settings as the provider\'s, keeping its credential (4.8)', () => {
    const base = kb({
      backing: 'provider',
      provider: 'acme-rag',
      provider_config: { region: 'eu', credential_id: 'cred-1' },
    });
    const draft = draftFromKb(base);
    expect(patchFromDraft(base, draft)).toEqual({});
    const edited = {
      ...draft,
      provider: {
        ...draft.provider,
        config: { config: { region: 'us' }, credentials: { acme_key: 'cred-1' } },
      },
    };
    expect(patchFromDraft(base, edited)).toEqual({
      backing: 'provider',
      provider: 'acme-rag',
      provider_config: { region: 'us', credential_id: 'cred-1' },
    });
  });

  it('shows a provider base its provider, not splitting or a vector store (4.8)', async () => {
    stubApi([kb({ backing: 'provider', provider: 'acme-rag', provider_config: {} })], []);
    mount('settings');
    // Journey review #4: folded, with a one-line summary.
    expect(await screen.findByText('Provider', { exact: true })).toBeTruthy();
    expect(screen.queryByText('Preparation', { exact: true })).toBeNull();
    expect(screen.queryByText('Storage & embedding', { exact: true })).toBeNull();
  });

  it('shows an attached base where its documents really are, with no write actions (ADR D3)', async () => {
    stubApi(
      [
        kb({
          mode: 'attached',
          backing: 'vector_store',
          vector_store_connection_id: 'conn-1',
          attached: {
            collection: 'handbook',
            vector: '',
            text_field: 'body',
            id_field: '',
            title_field: 'heading',
            uri_field: '',
            metadata_fields: ['team'],
          },
          document_count: 0,
          chunk_count: 0,
        }),
      ],
      [],
    );
    mount();
    expect(await screen.findByText(/Reads handbook in/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Add documents/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Sync now/ })).toBeNull();
    expect(screen.getByText('heading')).toBeTruthy();
    // Its passages, read through the mapping, in place of a documents table.
    expect(await screen.findByText('Refunds take five days.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('adds what the chosen tab holds, not a link left in another (4.8)', async () => {
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Link or site', 'Page or site address'), {
      target: { value: 'https://example.com/forgotten.md' },
    });
    fireEvent.change(await sourceField('Paste', 'Text to index'), {
      target: { value: 'Leave is 25 days.' },
    });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body));
    expect(body).toMatchObject({ source_kind: 'upload', text: 'Leave is 25 days.' });
  });

  it('adds a url document through the form', async () => {
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Link or site', 'Page or site address'), {
      target: { value: 'https://example.com/new.md' },
    });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body));
    expect(body).toEqual({ source_kind: 'url', url: 'https://example.com/new.md' });
  });

  it('adds an uploaded file through the form (issues-manual #3)', async () => {
    // The wizard's Dropzone never covered this page — a KB created without an
    // initial upload, or a second batch added later, had no file input at all.
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    const file = new File(['hello'], 'note.txt', { type: 'text/plain' });
    fireEvent.change(await screen.findByLabelText('Choose documents'), {
      target: { files: [file] },
    });
    await screen.findByText('note.txt');
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body));
    // H4: by way of Assets › knowledge, so Re-ingest can read it again.
    expect(body).toMatchObject({
      source_kind: 'upload',
      filename: 'note.txt',
      asset_id: 'asset-note.txt',
    });
    expect(body.content_base64).toBeUndefined();
    const upload = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/api/assets'));
    expect(((upload?.[1] as RequestInit).body as FormData).get('folder')).toBe('knowledge');
  });

  it('saves retrieval settings as a PATCH', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '9' },
    });
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '0.3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).includes('/knowledge-bases/') && (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body));
    // P11.2: only what actually changed. Sending the whole draft would work,
    // but it would also mean saving a sync cadence re-sends `embed_profile` —
    // and the endpoint clears the drift-guard provenance whenever that field
    // arrives with a different value. In particular `retriever_hybrid_alpha`
    // stays absent: `null` means unweighted, which is *not* the same claim as
    // parking the slider at 0.5, and an unrelated save must not make it (BC1).
    expect(body).toEqual({ retriever_top_k: 9, retriever_min_score: 0.3 });
  });

  it('sends a balance the user actually moved', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    const slider = await screen.findByLabelText('Keywords to Meaning');
    // Radix drives the value from the keyboard as well as the pointer;
    // ArrowRight is the one interaction jsdom can carry out faithfully, having
    // no layout for a drag to happen in.
    fireEvent.keyDown(slider, { key: 'ArrowRight' });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).includes('/knowledge-bases/') && (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body));
    expect(body.retriever_hybrid_alpha).toBeGreaterThan(0.5);
  });

  it('offers the distance metric in plain language', async () => {
    stubApi([kb({})], []);
    mount('settings');
    expect(await screen.findByLabelText('How closeness is measured')).toBeInTheDocument();
    // Plain-language UX: the label says what it does for the user, and the
    // metric's own jargon rides along in parentheses rather than leading.
    expect(screen.getByText('Meaning match (cosine) — recommended')).toBeInTheDocument();
  });

  it('gives the playground a full-width tab of its own (4.1)', async () => {
    stubApi([kb({})], []);
    mount();
    // Not on Documents any more: it was a 320px rail widget beside them.
    await screen.findByRole('heading', { name: 'Documents' });
    expect(screen.queryByText('Test a question')).toBeNull();

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Test' }));
    expect(await screen.findByText('Test a question')).toBeInTheDocument();
    expect(screen.getByRole('complementary', { name: 'Tuning' })).toBeInTheDocument();
  });

  it('offers the split strategies in plain language (P3.1)', async () => {
    stubApi([kb({})], []);
    mount('settings');
    expect(await screen.findByLabelText('Split by')).toBeInTheDocument();
    expect(screen.getByText('Automatic (recommended)')).toBeInTheDocument();
    // The hint explains what the choice does, since "auto" alone says nothing
    // about what it will do to a document.
    expect(
      screen.getByText(/Splits by heading where a document has them/),
    ).toBeInTheDocument();
  });

  it('says when splitting changes take effect, as a standing fact', async () => {
    // P11.2: this used to appear only once something was dirty. The benchmark
    // asks every section to state when it applies, permanently — "these are the
    // settings that wait for a re-ingest" is what tells someone which knob to
    // reach for, and it is exactly as true before the edit as after it.
    stubApi([kb({ chunk_target_tokens: 800 })], []);
    mount('settings');
    await screen.findByLabelText('Piece size (tokens)');
    expect(screen.getByText(/reaches a document the next time it is read/)).toBeTruthy();
  });

  it('saves the split settings together', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Piece size (tokens)'), {
      target: { value: '400' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body)) as Record<string, unknown>;
    // P11.2: only what changed. The strategy and the overlap were untouched.
    expect(body).toEqual({ chunk_target_tokens: 400 });
    // Retrieval settings are a separate card and a separate save — this PATCH
    // must not quietly restate them.
    expect(body.retriever_mode).toBeUndefined();
  });

  it('hides the size controls for the one strategy that does not size (P3.1)', async () => {
    stubApi([kb({ chunk_strategy: 'whole' })], []);
    mount('settings');
    expect(await screen.findByLabelText('Split by')).toBeInTheDocument();
    expect(screen.queryByLabelText('Piece size (tokens)')).toBeNull();
  });

  it('saves the neighbour setting with the rest of retrieval (P3.2)', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    // Same card as mode and top-k: it changes what the next search returns,
    // unlike the splitting settings, which wait for a re-ingest.
    // P11.2: the bar only appears once something is dirty, so the setting has
    // to actually move — which is the behaviour worth pinning anyway.
    expect(await screen.findByLabelText('Include surrounding text')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Include surrounding text'));
    fireEvent.click(await screen.findByText('One piece either side'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body.retriever_neighbor_radius).toBe(1);
  });

  it('shows a document by title with its uri underneath (P3.3)', async () => {
    stubApi([kb({})], [doc({ title: 'Refund policy' })]);
    mount();
    expect(await screen.findByText('Refund policy')).toBeInTheDocument();
    // The title says what the document is; the uri says which file it came
    // from. A list of documents needs both.
    expect(screen.getByText('https://example.com/policy.txt')).toBeInTheDocument();
  });

  it('falls back to the uri when nothing has been extracted yet', async () => {
    stubApi([kb({})], [doc({ title: '' })]);
    mount();
    expect(await screen.findByText('https://example.com/policy.txt')).toBeInTheDocument();
  });

  it('saves tags on blur, not per keystroke (P3.3)', async () => {
    const fetchMock = stubApi([kb({})], [doc({ tags: ['hr'] })]);
    mount();
    const tags = await screen.findByLabelText('Tags');
    // P4.2: chips, not a comma-string — the existing tag is a chip and the box
    // beside it is empty, waiting for the next one.
    expect(tags).toHaveValue('');
    expect(screen.getByLabelText('Remove hr')).toBeTruthy();

    fireEvent.change(tags, { target: { value: 'billing' } });
    // Nothing sent yet — a three-letter tag would otherwise be three PATCHes.
    expect(
      fetchMock.mock.calls.filter(([, init]) => (init as RequestInit)?.method === 'PATCH'),
    ).toHaveLength(0);

    fireEvent.blur(tags);
    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body).toEqual({ tags: ['hr', 'billing'] });
  });

  it('does not save when the tags did not actually change', async () => {
    const fetchMock = stubApi([kb({})], [doc({ tags: ['hr'] })]);
    mount();
    await openAddDocument();
    const tags = await screen.findByLabelText('Tags');
    // Whitespace and a trailing comma normalise to the same list, so this is
    // not an edit and must not cost a request.
    fireEvent.change(tags, { target: { value: ' hr , ' } });
    fireEvent.blur(tags);
    expect(
      fetchMock.mock.calls.filter(([, init]) => (init as RequestInit)?.method === 'PATCH'),
    ).toHaveLength(0);
  });

  // -- P4.1: the structured field picker ---------------------------------------

  const nameAsCsv = async () => {
    await openAddDocument();
    fireEvent.change(await sourceField('Paste', 'Text to index'), {
      target: { value: 'sku,name\nA1,Kettle\n' },
    });
    fireEvent.change(screen.getByLabelText('File name (optional)'), {
      target: { value: 'products.csv' },
    });
  };

  it('offers the field picker only for a file that looks like records', async () => {
    stubApi([kb({})], []);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Paste', 'Text to index'), {
      target: { value: 'just prose' },
    });
    expect(screen.queryByText('Choose fields')).toBeNull();

    fireEvent.change(screen.getByLabelText('File name (optional)'), {
      target: { value: 'products.csv' },
    });
    expect(screen.getByText('Choose fields')).toBeTruthy();
  });

  it('previews fields and guesses what each one is for', async () => {
    stubApi([kb({})], []);
    mount();
    await nameAsCsv();
    fireEvent.click(screen.getByText('Choose fields'));

    // Text is what a question is asked against; a number is what a result is
    // narrowed by — a first guess, and one click either way.
    const searchOnName = (await screen.findByLabelText('Search on name')) as HTMLInputElement;
    const filterByPrice = screen.getByLabelText('Filter by price') as HTMLInputElement;
    expect(searchOnName.checked).toBe(true);
    expect((screen.getByLabelText('Search on price') as HTMLInputElement).checked).toBe(false);
    expect(filterByPrice.checked).toBe(true);
    expect(screen.getByText(/About 120 records/)).toBeTruthy();
  });

  it('adds the document with the chosen field map', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount();
    await nameAsCsv();
    fireEvent.click(screen.getByText('Choose fields'));
    fireEvent.click(await screen.findByLabelText('Filter by name'));
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body.field_map).toEqual({ embed: ['name'], metadata: ['name', 'price'] });
  });

  it('will not add a mapped file with nothing to search on', async () => {
    // Falling back to prose here would look like the picker did nothing.
    stubApi([kb({})], []);
    mount();
    await nameAsCsv();
    fireEvent.click(screen.getByText('Choose fields'));
    fireEvent.click(await screen.findByLabelText('Search on name'));

    expect(screen.getByText('Choose at least one field to search on.')).toBeTruthy();
    expect((screen.getByText('Add document') as HTMLButtonElement).disabled).toBe(true);
  });

  it('drops a preview when the file being added changes', async () => {
    // Mapping field names from the previous file onto this one would silently
    // index the wrong columns.
    stubApi([kb({})], []);
    mount();
    await nameAsCsv();
    fireEvent.click(screen.getByText('Choose fields'));
    expect(await screen.findByLabelText('Search on name')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('File name (optional)'), {
      target: { value: 'other.csv' },
    });
    expect(screen.queryByLabelText('Search on name')).toBeNull();
    expect(screen.getByText('Choose fields')).toBeTruthy();
  });

  it('edits the default metadata filters rather than describing them (P4.2)', async () => {
    // Read-only from P6.7 until P3 gave chunk metadata something to hold; a
    // summary line describing filters nobody could set was the last thing
    // between the filter machinery and anyone using it.
    const fetchMock = stubApi([kb({ retriever_filters: { country: 'LK' } })], []);
    mount('settings');
    const value = await screen.findByLabelText('Value');
    expect((value as HTMLInputElement).value).toBe('LK');
    fireEvent.change(value, { target: { value: 'AU' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).includes('/knowledge-bases/') && (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body.retriever_filters).toEqual({ country: 'AU' });
  });

  it('saves the re-ranking settings with the rest of the card (P5.2)', async () => {
    const fetchMock = stubApi([kb({ rerank_profile: 'reranker', rerank_top_n: 3 })], []);
    mount('settings');
    const topN = await screen.findByLabelText('Results to keep after re-ranking');
    expect((topN as HTMLInputElement).value).toBe('3');
    fireEvent.change(topN, { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).includes('/knowledge-bases/') && (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body)) as Record<string, unknown>;
    // P11.2 sends only what changed; the profile was untouched.
    expect(body).toEqual({ rerank_top_n: 4 });
  });

  it('hides the re-ranking size box when re-ranking is off', async () => {
    // Nothing to size when nothing runs — and a box with no effect reads as a
    // setting that is not working.
    stubApi([kb({})], []);
    mount('settings');
    await screen.findByLabelText('Re-ranking');
    expect(screen.queryByLabelText('Results to keep after re-ranking')).toBeNull();
  });

  it('shows a not-found message for a missing knowledge base', async () => {
    stubApi([], []);
    mount();
    expect(await screen.findByText(/doesn’t exist/)).toBeTruthy();
  });

  // -- P6.1 (D-K7): sync settings ---------------------------------------------

  it('shows “Never synced” until the sweep has run, then how long ago', async () => {
    stubApi([kb({ sync_frequency: 'daily' })], []);
    mount();
    // Twice over since P11.2: once as a hero fact, once inside the Sync
    // section — the same truth, in the two places someone looks for it.
    expect((await screen.findAllByText('Never synced')).length).toBeGreaterThan(0);
  });

  it('saves a chosen sync cadence', async () => {
    // Sync shows where it applies: a document from a web address can be re-read.
    const fetchMock = stubApi([kb({})], [doc({})]);
    mount('settings');

    // P11.2's intent is unchanged — the page never offers to write back what is
    // already stored — but Save now lives in the sticky hero, so it is on screen
    // from the first paint and being clean is what disables it. The *bar* still
    // does not exist until something is dirty; it is the unsaved-changes notice.
    await screen.findByLabelText('Check for changes');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(screen.queryByRole('region', { name: /Unsaved/ })).toBeNull();

    fireEvent.click(screen.getByLabelText('Check for changes'));
    fireEvent.click(await screen.findByText('Every 6 hours'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({
      sync_frequency: '6h',
    });
  });

  // -- P6.2 (D-K7): crawl and DOM scoping -------------------------------------

  it('adds a whole site as a crawl, with its bounds and selectors', async () => {
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Link or site', 'Page or site address'), {
      target: { value: 'https://docs.test/' },
    });
    fireEvent.click(await screen.findByLabelText('Index the whole site'));
    fireEvent.change(screen.getByLabelText('Most pages to index'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('Only read content inside'), {
      target: { value: 'main' },
    });
    fireEvent.change(screen.getByLabelText('Ignore these parts'), {
      target: { value: 'nav, footer' },
    });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({
      source_kind: 'crawl',
      url: 'https://docs.test/',
      content_selector: 'main',
      exclude_selectors: ['nav', 'footer'],
      max_pages: 10,
      use_sitemap: true,
    });
  });

  it('omits blank selectors rather than sending them empty', async () => {
    // The server hashes this config into the fingerprint, so "no selector" and
    // "an empty selector" must not be two different documents.
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Link or site', 'Page or site address'), {
      target: { value: 'https://docs.test/page' },
    });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    expect(JSON.parse(String((post[1] as RequestInit).body))).toEqual({
      source_kind: 'url',
      url: 'https://docs.test/page',
    });
  });

  it('offers the crawl options only once there is a link to apply them to', async () => {
    stubApi([kb({ document_count: 0, chunk_count: 0 })], []);
    mount();
    await openAddDocument();
    await sourceField('Link or site', 'Page or site address');
    expect(screen.queryByLabelText('Index the whole site')).toBeNull();
  });

  it('shows a scoping warning without calling the document broken', async () => {
    stubApi(
      [kb({})],
      [doc({ status: 'ready', warning: 'Nothing on the page matched “#docs”.' })],
    );
    mount();
    // 4.2: the summary chips repeat the status words; read the table.
    const table = await screen.findByRole('table');
    // `ready`, not `error` — the document is searchable, just not scoped the
    // way it was set up.
    expect(await within(table).findByText('Ready')).toBeTruthy();
    expect(within(table).getByText(/Nothing on the page matched/)).toBeTruthy();
  });

  it('nests crawled pages under the crawl that found them', async () => {
    const parent = doc({ id: 'crawl-1', source_kind: 'crawl', uri: 'https://docs.test/' });
    const child = doc({
      id: 'page-1',
      uri: 'https://docs.test/a',
      parent_document_id: 'crawl-1',
    });
    // Server order is newest-first, so the child can arrive before its parent —
    // the grouping must not depend on the order it was sent in.
    stubApi([kb({})], [child, parent]);
    mount();

    const rows = await vi.waitFor(() => {
      const found = document.querySelectorAll('tbody tr');
      if (found.length < 2) throw new Error('rows not rendered yet');
      return Array.from(found);
    });
    expect(rows[0].textContent).toContain('https://docs.test/');
    expect(rows[1].textContent).toContain('https://docs.test/a');
    expect(rows[1].textContent).toContain('↳');
  });

  it('keeps an orphaned child visible at the top level', async () => {
    // A document nobody can see is a document nobody can delete.
    stubApi([kb({})], [doc({ id: 'page-9', parent_document_id: 'not-in-this-page' })]);
    mount();
    const rows = await vi.waitFor(() => {
      const found = document.querySelectorAll('tbody tr');
      if (found.length < 1) throw new Error('rows not rendered yet');
      return Array.from(found);
    });
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).not.toContain('↳');
  });

  // -- P6.3 / P6.4: progress and operational polish ---------------------------

  it('shows the ingest stage in place of the bare status while a document runs', async () => {
    stubApi([kb({})], [doc({ status: 'ingesting', ingest_stage: 'embedding' })]);
    mount();
    // 4.2: the summary chips repeat the status words; read the table.
    const table = await screen.findByRole('table');
    expect(await within(table).findByText('Indexing…')).toBeTruthy();
    expect(within(table).queryByText('Processing')).toBeNull();
  });

  it('falls back to the plain status for a stage it has no copy for', async () => {
    // A source may report anything through `report_stage`; the table must never
    // render a raw pipeline token.
    stubApi([kb({})], [doc({ status: 'ingesting', ingest_stage: 'reticulating' })]);
    mount();
    // 4.2: the summary chips repeat the status words; read the table.
    const table = await screen.findByRole('table');
    expect(await within(table).findByText('Processing')).toBeTruthy();
  });

  it('says how many documents are still processing', async () => {
    stubApi(
      [kb({})],
      [doc({ id: 'a', status: 'ingesting' }), doc({ id: 'b', status: 'ready' })],
    );
    mount();
    expect(await screen.findByText(/1 of 2 documents processing/)).toBeTruthy();
  });

  it('opens the full failure text on demand rather than truncating it', async () => {
    const long =
      'Could not fetch https://docs.test/page: the host refused the connection after 3 retries.';
    stubApi([kb({})], [doc({ status: 'error', error: long })]);
    mount();
    fireEvent.click(await screen.findByLabelText('Failed — why?'));
    expect(screen.getByText(long)).toBeTruthy();
  });

  it('shows a failure and a leftover warning together', async () => {
    // A document that failed this run can still carry a warning from the last
    // one, so neither hides the other.
    stubApi(
      [kb({})],
      [doc({ status: 'error', error: 'Fetch failed.', warning: 'Nothing matched “#docs”.' })],
    );
    mount();
    fireEvent.click(await screen.findByLabelText('Failed — why?'));
    expect(screen.getByText('Fetch failed.')).toBeTruthy();
    expect(screen.getByText('Nothing matched “#docs”.')).toBeTruthy();
  });

  it('syncs now without re-indexing', async () => {
    const fetchMock = stubApi([kb({})], [doc({})]);
    mount();
    // The button is disabled until the documents load — a KB with nothing in it
    // has nothing to sync — so wait for the row before pressing it.
    await screen.findByText('https://example.com/policy.txt');
    fireEvent.click(screen.getByText('Sync now'));

    await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) => String(u).endsWith('/sync') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no sync yet');
      return call;
    });
    // The cheap button must not have triggered the expensive one.
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).endsWith('/reindex')),
    ).toBe(false);
  });

  it('offers re-ingest on a crawled child page too', async () => {
    // P6.2 turned one row into many; a page that failed has to be retryable on
    // its own, not only through its parent.
    const parent = doc({ id: 'crawl-1', source_kind: 'crawl', uri: 'https://docs.test/' });
    const child = doc({
      id: 'page-1',
      uri: 'https://docs.test/a',
      parent_document_id: 'crawl-1',
      status: 'error',
      error: 'Fetch failed.',
    });
    stubApi([kb({})], [parent, child]);
    mount();

    const rows = await vi.waitFor(() => {
      const found = document.querySelectorAll('tbody tr');
      if (found.length < 2) throw new Error('rows not rendered yet');
      return Array.from(found);
    });
    // P11.2: row actions moved into an overflow menu, so what the row carries
    // is the trigger. The child gets its own — which is the property this test
    // exists for: a page that failed must be retryable on its own.
    const trigger = rows[1].querySelector<HTMLElement>('button[aria-label^="Actions for"]');
    expect(trigger).toBeTruthy();
    openMenu(trigger!);
    expect(await screen.findByRole('menuitem', { name: 'Re-ingest' })).toBeTruthy();
    expect(screen.getByRole('menuitem', { name: 'Remove' })).toBeTruthy();
  });

  it('does not offer a server folder where the source is not registered', async () => {
    // P7.1: the inventory is the capability check. A deployment with no volume
    // roots has no such source, so there is nothing to show and nothing to
    // disable — an option that 422s would be worse than one that is absent.
    stubApi([kb({})], []);
    mount();
    await openAddDocument();
    await sourceField('Link or site', 'Page or site address');
    expect(screen.queryByRole('tab', { name: 'Folder' })).toBeNull();
  });

  it('adds a server folder document when the source is registered', async () => {
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], [], PREVIEW, [
      'upload',
      'url',
      'local_volume',
    ]);
    mount();
    await openAddDocument();

    const field = await sourceField('Folder', 'A folder on this server');
    fireEvent.change(field, { target: { value: '/srv/knowledge/handbook' } });
    fireEvent.change(screen.getByLabelText('Files to include (optional)'), {
      target: { value: '**/*.md' },
    });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body));
    expect(body).toEqual({
      source_kind: 'local_volume',
      path: '/srv/knowledge/handbook',
      glob: '**/*.md',
    });
  });

  it('saves the preparation settings, redaction first', async () => {
    // P7.3: redaction is a switch of its own rather than a mode. It is
    // orthogonal to the rest and it is the one setting here with a security
    // meaning — burying it in a dropdown beside "Summarize" would make the safe
    // choice the one you have to find.
    const fetchMock = stubApi([kb({})], []);
    mount('settings');

    fireEvent.click(await screen.findByLabelText('Redact sensitive data'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    const body = JSON.parse(String((patch[1] as RequestInit).body));
    expect(body.prep.redact).toBe(true);
    expect(body.prep.mode).toBe('none');
  });

  it('shows the summarize fields only when summarizing', async () => {
    stubApi([kb({})], []);
    mount('settings');
    await screen.findByLabelText('Rewrite the content');
    expect(screen.queryByLabelText('What to keep')).toBeNull();

    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Rewrite the content' }), {
      key: 'ArrowDown',
    });
    fireEvent.click(await screen.findByRole('option', { name: 'Summarize with a model' }));

    expect(await screen.findByLabelText('What to keep')).toBeTruthy();
  });

  it('renders an installed source’s own form, with no source-specific code', async () => {
    // P7.2 (D-K9): the declarative tier's visible payoff. The fixture is
    // generated from the shipped acme-tickets.yaml and a server test fails if
    // the two drift, so this asserts against what `/api/extensions` really
    // returns — not against a shape invented here.
    const fetchMock = stubApi([kb({ document_count: 0, chunk_count: 0 })], [], PREVIEW, [
      acmeTickets as unknown as Record<string, unknown>,
    ]);
    mount();

    // Radix opens on keyboard as well as pointer, and keyboard is the one that
    // works in jsdom without a pointer-capture shim.
    await openAddDocument();
    await chooseSource('Service');
    fireEvent.keyDown(await screen.findByRole('combobox', { name: 'Add from a service' }), {
      key: 'ArrowDown',
    });
    fireEvent.click(await screen.findByRole('option', { name: 'Acme Tickets' }));

    // Both fields come from the YAML's `params:` block. Nothing in this repo
    // knows what a "Project key" is.
    const project = await screen.findByLabelText('Project key');
    fireEvent.change(await screen.findByLabelText('API host'), {
      target: { value: 'tickets.internal' },
    });
    fireEvent.change(project, { target: { value: 'OPS' } });
    fireEvent.click(screen.getByText('Add document'));

    const post = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).endsWith('/documents') && (init as RequestInit)?.method === 'POST',
      );
      if (!call) throw new Error('no POST yet');
      return call;
    });
    const body = JSON.parse(String((post[1] as RequestInit).body));
    expect(body.source_kind).toBe('acme-tickets');
    expect(body.config).toEqual({ api_host: 'tickets.internal', project: 'OPS' });
  });

  it('does not offer the field picker for a folder', async () => {
    // Its members are not known until the walk runs, and the server refuses the
    // preview outright — offering it would be a dead end with a 422 at the end.
    stubApi([kb({})], [], PREVIEW, ['local_volume']);
    mount();
    await openAddDocument();
    fireEvent.change(await sourceField('Folder', 'A folder on this server'), {
      target: { value: '/srv/knowledge/records.csv' },
    });
    expect(screen.queryByText('Choose fields')).toBeNull();
  });
});

describe('fed by workflow (P9.3)', () => {
  const RUN_ID = '01980000-0000-7000-8000-0000000000ff';
  const FLOW_ID = '01980000-0000-7000-8000-0000000000fe';
  const workflowDoc = doc({
    id: '01980000-0000-7000-8000-0000000000ab',
    source_kind: 'workflow',
    uri: 'handbook',
    run_id: RUN_ID,
  });
  const indexingRun = {
    run_id: RUN_ID,
    flow_id: FLOW_ID,
    flow_name: 'Nightly crawl',
    status: 'succeeded',
    started_at: '2026-08-03T10:00:00Z',
    finished_at: '2026-08-03T10:00:30Z',
    documents: 1,
    chunks: 4,
  };

  it('names the workflows feeding the base and links into each', async () => {
    stubApi([kb({})], [workflowDoc], PREVIEW, [], [], [indexingRun]);
    mount();
    const chip = await screen.findByRole('link', { name: 'Nightly crawl' });
    expect(chip).toHaveAttribute('href', `/flows/${FLOW_ID}`);
  });

  it('lists the recent indexing runs with what each wrote', async () => {
    stubApi([kb({})], [workflowDoc], PREVIEW, [], [], [indexingRun]);
    mount();
    expect(await screen.findByText('Fed by workflow')).toBeTruthy();
    // Awaited rather than read straight after the heading: the heading renders
    // as soon as a workflow document is present, which is *before* the runs
    // query has answered.
    expect(await screen.findByText('succeeded')).toBeTruthy();
    // The run links to its own page — "which run put this here" is the question
    // the panel exists to answer, and the answer has to be reachable.
    const link = screen
      .getAllByRole('link')
      .find((node) => node.getAttribute('href') === `/runs/${RUN_ID}`);
    expect(link).toBeTruthy();
  });

  it('shows provenance on the workflow-written document itself', async () => {
    stubApi([kb({})], [workflowDoc], PREVIEW, [], [], [indexingRun]);
    mount();
    // "via <workflow> · run <short-id>" — the short id because a full uuid in a
    // table cell is unreadable and nobody types one out.
    expect(await screen.findByText(/via Nightly crawl/)).toBeTruthy();
    expect(screen.getByText(`run ${RUN_ID.slice(0, 8)}`)).toBeTruthy();
  });

  it('is absent entirely when nothing came from a pipeline', async () => {
    // Not merely empty: a KB filled by uploads should not pay for the join, and
    // a heading claiming a workflow feeds it would read as a bug.
    const fetchMock = stubApi([kb({})], [doc({})]);
    mount();
    expect(await screen.findByRole('heading', { name: 'Documents' })).toBeTruthy();
    expect(screen.queryByText('Fed by workflow')).toBeNull();
    expect(
      fetchMock.mock.calls.some((call) => String(call[0]).endsWith('/indexing-runs')),
    ).toBe(false);
  });

  it('says so when the runs behind the documents have aged out', async () => {
    stubApi([kb({})], [workflowDoc], PREVIEW, [], [], []);
    mount();
    expect(await screen.findByText(/no longer kept/)).toBeTruthy();
    // The document keeps its provenance line even with no run to name.
    expect(screen.getByText(/via a workflow/)).toBeTruthy();
  });

  // -- P11.2: one save bar for every setting ----------------------------------

  it('names which sections have unsaved changes, not how many', async () => {
    // "Retrieval and Splitting have unsaved changes" tells you where to look;
    // "2 unsaved changes" does not.
    stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '9' },
    });
    expect(await screen.findByText(/Unsaved changes in Search\./)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('Piece size (tokens)'), { target: { value: '400' } });
    expect(await screen.findByText(/Unsaved changes in Search, Preparation\./)).toBeTruthy();
  });

  it('saves every dirty section in one request', async () => {
    // The failure this replaces: six cards with six Save buttons, where
    // changing two things and pressing one button silently dropped the other.
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '9' },
    });
    fireEvent.change(screen.getByLabelText('Piece size (tokens)'), { target: { value: '400' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({
      retriever_top_k: 9,
      chunk_target_tokens: 400,
    });
    // One request, not one per section.
    expect(
      fetchMock.mock.calls.filter(([, init]) => (init as RequestInit)?.method === 'PATCH'),
    ).toHaveLength(1);
  });

  it('discards every edit at once, back to what is stored', async () => {
    stubApi([kb({ retriever_top_k: 5 })], []);
    mount('settings');
    const k = await screen.findByLabelText('Results per search');
    fireEvent.change(k, { target: { value: '9' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }));

    await waitFor(() =>
      expect((screen.getByLabelText('Results per search') as HTMLInputElement).value).toBe('5'),
    );
    // Discarding puts the form back to stored, so Save goes inert again.
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('refuses to save a value the endpoint would reject', async () => {
    // One answer for the whole page, because there is one Save.
    stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '900' },
    });
    expect(await screen.findByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('says why Save is refused, at the field and in the save bar (journey review)', async () => {
    // A piece size of 40 used to grey Save out with no message anywhere: the
    // bar said "Unsaved changes in Splitting" over a button that would not press.
    stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Piece size (tokens)'), {
      target: { value: '40' },
    });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    const field = screen.getByLabelText('Piece size (tokens)');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getAllByText('Between 64 and 4,000 tokens.').length).toBeGreaterThan(0);
    const bar = await screen.findByTestId('save-blocked');
    expect(bar).toHaveTextContent('Piece size: Between 64 and 4,000 tokens.');
    expect(within(bar).getByRole('button', { name: 'Fix it' })).toBeInTheDocument();
  });

  it('offers to apply a saved split change to the documents already here (journey review)', async () => {
    // Saving a piece size changes nothing already indexed. The only pointer used
    // to be a sentence naming the ⋯ menu, so a re-test showed the same results.
    const base = kb({});
    const fetchMock = stubApi([base], [doc({})]);
    // The save is stored, as the endpoint would store it: the refetch that
    // follows then sees a clean form, which is when the offer belongs.
    const answer = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'PATCH') Object.assign(base, JSON.parse(String(init.body)));
      return answer(input, init);
    });
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Piece size (tokens)'), {
      target: { value: '400' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await vi.waitFor(() => {
      if (!fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'PATCH'))
        throw new Error('no PATCH yet');
    });
    const prompt = await screen.findByTestId('apply-prompt');
    expect(prompt).toHaveTextContent('were prepared with the old splitting');
    fireEvent.click(screen.getByRole('button', { name: 'Apply to it' }));
    expect(await screen.findByText(/Rebuild the index of/)).toBeInTheDocument();
  });

  it('asks nothing after a save that only changes how searches run', async () => {
    stubApi([kb({})], [doc({})]);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '9' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved.');
    expect(screen.queryByTestId('apply-prompt')).toBeNull();
  });

  it('puts the destructive actions behind a menu and a confirm', async () => {
    // P11.2 kills `window.confirm`: it cannot be styled, cannot be tested
    // honestly, and reads as a browser error rather than a decision.
    const fetchMock = stubApi([kb({})], []);
    mount();
    openMenu(await screen.findByRole('button', { name: /More actions for Handbook/ }));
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

  it('opens on the documents, with the settings a tab away (4.1)', async () => {
    // Content first. The documents used to sit under the settings cards, then
    // above them in one long column; now each has a tab, and Documents opens.
    stubApi([kb({})], [doc({})]);
    mount();
    expect(await screen.findByRole('heading', { name: 'Documents' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Documents' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('heading', { name: 'Search' })).toBeNull();

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Settings' }));
    expect(await screen.findByRole('heading', { name: 'Search' })).toBeTruthy();
  });

  it('keeps an unsaved edit, and says so on the tab, when switching away', async () => {
    stubApi([kb({})], []);
    mount('settings');
    fireEvent.change(await screen.findByLabelText('Results per search'), {
      target: { value: '9' },
    });
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Documents' }));
    await screen.findByRole('heading', { name: 'Documents' });
    expect(screen.getByRole('img', { name: 'unsaved changes' })).toBeTruthy();

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Settings/ }));
    expect(await screen.findByLabelText('Results per search')).toHaveValue(9);
  });

  it('keeps preparation out of the way, but on the page', async () => {
    // Advanced last and collapsed — plumbing must not compete with the settings
    // people actually reach for, and must not be hidden on another page.
    stubApi([kb({})], []);
    mount('settings');
    expect(await screen.findByText('Advanced settings')).toBeTruthy();
    expect(screen.getByText('Prepare content')).toBeTruthy();
  });

  it('leads with search, folds preparation and storage with a summary (journey review #4)', async () => {
    stubApi([kb({ chunk_strategy: 'auto', chunk_target_tokens: 800 })], []);
    mount('settings');
    const search = await screen.findByRole('heading', { name: 'Search' });
    const preparation = screen.getByText('Preparation', { exact: true }).closest('details')!;
    expect(preparation.open).toBe(false);
    expect(preparation).toHaveTextContent('Automatic split, 800 tokens · no enrichment');
    // Search comes first; the old Pipeline and Splitting cards are gone.
    expect(search.compareDocumentPosition(preparation) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Pipeline' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Splitting' })).toBeNull();
    // The relevance floor is under Advanced, not beside mode and results.
    const advanced = screen.getByText('Advanced settings').closest('details')!;
    expect(advanced.contains(screen.getByLabelText('Relevance floor'))).toBe(true);
    // Uploads only: nothing to sync, so no Sync section.
    expect(screen.queryByRole('heading', { name: 'Sync' })).toBeNull();
  });
});


describe('KnowledgeDetailPage — empty and unbound states (knowledge-plugins F4)', () => {
  it('asks where an unbound knowledge base should live', async () => {
    stubApi([kb({ backing: null, vector_store_connection_id: null })], []);
    mount();
    const banner = await screen.findByTestId('unbound-banner');
    expect(banner).toHaveTextContent('Choose where this knowledge lives');
    // 4.1: the storage field is on the Settings tab, so the link opens it.
    const link = screen.getByRole('link', { name: 'Choose storage' });
    expect(link).toHaveAttribute('href', '?tab=settings#kb-storage');
    fireEvent.click(link);
    expect(await screen.findByRole('tab', { name: /Settings/ })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(document.getElementById('kb-storage')).not.toBeNull();
  });

  it('says to connect a vector store when none is installed', async () => {
    stubApi([kb({ backing: null })], []);
    mount('settings');
    expect(await screen.findByTestId('no-vector-store')).toHaveTextContent(
      'Connect a vector store',
    );
  });

  it('re-uploads a document whose original was deleted, keeping its tags', async () => {
    const stale = doc({
      id: 'old-doc',
      source_kind: 'upload',
      uri: 'handbook.md',
      status: 'needs_reupload',
      tags: ['hr'],
    });
    const fetchMock = stubApi([kb({})], [stale]);
    mount();
    openMenu(await screen.findByRole('button', { name: 'Actions for handbook.md' }));
    fireEvent.click(await screen.findByRole('menuitem', { name: /Re-upload/ }));
    const input = screen.getByLabelText('Choose the file to re-upload');
    fireEvent.change(input, {
      target: { files: [new File(['# Handbook'], 'handbook.md', { type: 'text/markdown' })] },
    });

    await waitFor(() => {
      const calls = fetchMock.mock.calls.map(([url, init]) => [String(url), init?.method]);
      expect(calls).toContainEqual([expect.stringMatching(/\/documents$/), 'POST']);
      expect(calls).toContainEqual([expect.stringMatching(/\/documents\/old-doc$/), 'DELETE']);
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith('/documents') && init?.method === 'POST',
    );
    expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
      source_kind: 'upload',
      filename: 'handbook.md',
      asset_id: 'asset-handbook.md',
      tags: ['hr'],
    });
  });

  it('offers Re-ingest for a flagged upload whose file is still in Assets', async () => {
    const flagged = doc({
      id: 'from-asset',
      source_kind: 'upload',
      uri: 'policy.pdf',
      status: 'needs_reupload',
      asset_id: 'asset-1',
    });
    const fetchMock = stubApi([kb({})], [flagged]);
    mount();
    openMenu(await screen.findByRole('button', { name: 'Actions for policy.pdf' }));
    expect(await screen.findByRole('menuitem', { name: /Re-upload/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /Re-ingest/ }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).endsWith('/documents/from-asset/reingest')),
      ).toBe(true),
    );
  });
});


describe('KnowledgeDetailPage — Pipeline section (knowledge-plugins F2)', () => {
  it('saves a pipeline change as the pipeline alone', async () => {
    const fetchMock = stubApi([kb({})], []);
    mount('settings');
    fireEvent.click(await screen.findByRole('combobox', { name: 'If a plugin stage fails' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Fail the document' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const patch = await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u).includes('/knowledge-bases/') && (init as RequestInit)?.method === 'PATCH',
      );
      if (!call) throw new Error('no PATCH yet');
      return call;
    });
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({
      pipeline: { parser: null, chunker: null, enrichers: [], on_error: 'fail' },
    });
  });

  it('asks before a rebuild, and counts what cannot be read again (2.3)', async () => {
    const fetchMock = stubApi(
      [kb({ backing: 'vector_store' })],
      [
        doc({ id: 'url-doc' }),
        doc({ id: 'gone-upload', source_kind: 'upload', uri: 'a.pdf', status: 'needs_reupload' }),
        doc({ id: 'kept-upload', source_kind: 'upload', uri: 'b.pdf', asset_id: null }),
      ],
    );
    mount();
    openMenu(await screen.findByRole('button', { name: /More actions for Handbook/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Rebuild index' }));

    expect(await screen.findByText(/Rebuild the index of “Handbook”\?/)).toBeTruthy();
    const facts = await screen.findByTestId('rebuild-facts');
    expect(facts.textContent).toContain('1 document can’t be read again');
    expect(facts.textContent).toContain('Search keeps answering from the current index');
    const posted = () =>
      fetchMock.mock.calls.some(
        ([u, init]) => String(u).endsWith('/rebuild') && (init as RequestInit)?.method === 'POST',
      );
    expect(posted()).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Rebuild' }));
    await waitFor(() => expect(posted()).toBe(true));
    expect(
      await screen.findByText('Rebuilding. Search keeps using the current index until it finishes.'),
    ).toBeTruthy();
  });

  it('says why a rebuild did not start', async () => {
    const fetchMock = stubApi([kb({ backing: 'vector_store' })], [doc({})]);
    const fallback = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('/rebuild') && init?.method === 'POST'
        ? Promise.resolve(
            new Response(
              JSON.stringify({
                error: {
                  code: 'rebuild_running',
                  message: 'This knowledge base is already being rebuilt.',
                },
              }),
              { status: 409, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        : fallback(input, init),
    );
    mount();
    openMenu(await screen.findByRole('button', { name: /More actions for Handbook/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Rebuild index' }));
    await screen.findByTestId('rebuild-facts');
    fireEvent.click(screen.getByRole('button', { name: 'Rebuild' }));

    expect(await screen.findByText('This knowledge base is already being rebuilt.')).toBeTruthy();
  });

  it('shows a running rebuild above the documents and can cancel it (2.3)', async () => {
    const fetchMock = stubApi(
      [
        kb({
          backing: 'vector_store',
          index: {
            generation: 0,
            needs_rebuild: false,
            pending_drops: 0,
            rebuild: {
              generation: 1,
              started_at: '2026-12-07T09:00:00Z',
              total: 3,
              done: 1,
              failed: 0,
              pending: 2,
              embed_profile: '',
              connection_id: null,
              metric: 'cosine',
            },
          },
        }),
      ],
      [doc({ searchable_after_rebuild: true })],
    );
    mount();
    expect(await screen.findByText('Rebuilding the index')).toBeTruthy();
    expect(screen.getByText(/1 of 3 documents in the new index/)).toBeTruthy();
    expect(await screen.findByText('Searchable after the rebuild')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel rebuild' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([u, init]) =>
            String(u).endsWith('/rebuild/cancel') && (init as RequestInit)?.method === 'POST',
        ),
      ).toBe(true),
    );
  });

  it('says the indexing worker is offline while a document waits for it', async () => {
    stubApi(
      [kb({})],
      [doc({ status: 'pending', updated_at: new Date(Date.now() - 4 * 60_000).toISOString() })],
      PREVIEW,
      [],
      [],
      [],
      'offline',
    );
    mount();

    expect(await screen.findByTestId('worker-offline-banner')).toHaveTextContent(
      'The indexing worker is offline',
    );
    expect(await screen.findByText('Queued for 4 min')).toBeTruthy();
  });

  it('says nothing about the worker when nothing is waiting', async () => {
    stubApi([kb({})], [doc({ status: 'ready' })], PREVIEW, [], [], [], 'offline');
    mount();
    await screen.findAllByText('Ready');
    expect(screen.queryByTestId('worker-offline-banner')).toBeNull();
  });

  it('shows how far a crawl has got through the pages it found', async () => {
    stubApi(
      [kb({})],
      [
        doc({ id: 'crawl', source_kind: 'crawl', uri: 'https://example.com', status: 'ready' }),
        doc({ id: 'p1', parent_document_id: 'crawl', uri: 'https://example.com/a' }),
        doc({
          id: 'p2',
          parent_document_id: 'crawl',
          uri: 'https://example.com/b',
          status: 'pending',
        }),
      ],
    );
    mount();
    expect(await screen.findByText('1 of 2 pages indexed')).toBeTruthy();
  });

  it('offers one re-upload for every document still missing its file', async () => {
    stubApi(
      [kb({})],
      [
        doc({ id: 'old-1', source_kind: 'upload', uri: 'a.pdf', status: 'needs_reupload' }),
        doc({ id: 'old-2', source_kind: 'upload', uri: 'b.pdf', status: 'needs_reupload' }),
        doc({ id: 'fine', source_kind: 'upload', uri: 'c.pdf' }),
      ],
    );
    mount();
    expect(await screen.findByTestId('missing-files-banner')).toHaveTextContent(
      '2 documents need their file again',
    );
    expect(screen.getByRole('button', { name: 'Re-upload missing files…' })).toBeTruthy();
  });

  // -- knowledge indexing 4.2: indexing visibility -----------------------------

  it('sums the documents up and filters by what it counted', async () => {
    stubApi(
      [kb({})],
      [
        doc({ id: 'r1', uri: 'ready.txt' }),
        doc({ id: 'f1', uri: 'broken.txt', status: 'error', error: 'boom' }),
      ],
    );
    mount();
    const summary = await screen.findByTestId('documents-summary');
    expect(screen.getByRole('progressbar', { name: '1 of 2 documents ready' })).toBeTruthy();
    expect(summary).toBeTruthy();

    fireEvent.click(within(summary).getByRole('button', { name: /^Failed/ }));
    expect(await screen.findByText('broken.txt')).toBeTruthy();
    expect(screen.queryByText('ready.txt')).toBeNull();
  });

  it('retries every failed document in one go', async () => {
    const fetchMock = stubApi(
      [kb({})],
      [
        doc({ id: 'f1', status: 'error', error: 'boom' }),
        doc({ id: 'f2', uri: 'b.txt', status: 'error', error: 'boom' }),
        doc({ id: 'ok', uri: 'c.txt' }),
      ],
    );
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry failed' }));
    await waitFor(() => {
      const reingested = fetchMock.mock.calls
        .filter(
          ([u, init]) =>
            String(u).endsWith('/reingest') && (init as RequestInit | undefined)?.method === 'POST',
        )
        .map(([u]) => String(u).split('/').at(-2));
      expect(reingested.sort()).toEqual(['f1', 'f2']);
    });
  });

  it('acts on the documents you select', async () => {
    const fetchMock = stubApi([kb({})], [doc({ id: 'a' }), doc({ id: 'b', uri: 'b.txt' })]);
    mount();
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Select b.txt' }));
    expect(screen.getByRole('region', { name: 'Selected documents' })).toHaveTextContent(
      '1 selected',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Re-ingest' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([u]) => String(u).endsWith('/documents/b/reingest')),
      ).toBe(true),
    );
  });

  it('shows how far a running ingest has got, and lets you stop it', async () => {
    const fetchMock = stubApi(
      [kb({})],
      [
        doc({
          id: 'run',
          status: 'ingesting',
          updated_at: new Date().toISOString(),
          progress: { started_at: new Date().toISOString(), pieces_done: 1200, pieces_total: 3400 },
        }),
      ],
    );
    mount();
    expect(await screen.findByText('1,200 / 3,400 passages')).toBeTruthy();
    openMenu(screen.getByRole('button', { name: /Actions for/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Cancel' }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/documents/run/cancel'))).toBe(
        true,
      ),
    );
  });

  it('suggests what to do next once something is ready', async () => {
    stubApi([kb({})], [doc({})]);
    mount();
    expect(await screen.findByRole('link', { name: 'Attach it to an agent' })).toHaveAttribute(
      'href',
      '/agents',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Ask it a question' }));
    expect(await screen.findByText('Test a question')).toBeTruthy();
  });

  it('lists what uses the base, and makes deleting it take the name (5.5)', async () => {
    stubApi([kb({})], [doc({})], PREVIEW, [], [], [], 'online', {
      agents: [{ id: 'a1', name: 'Support agent' }],
      flows: [{ id: 'f1', name: 'Support crew', flow_type: 'crew', via_agent: 'Support agent' }],
    });
    mount();
    const used = await screen.findByRole('list', { name: 'Used by' });
    expect(within(used).getByRole('link', { name: 'Support agent' })).toHaveAttribute(
      'href',
      '/agents/a1',
    );
    expect(within(used).getByText(/crew, through Support agent/)).toBeTruthy();

    openMenu(await screen.findByRole('button', { name: /More actions for Handbook/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    expect(await screen.findByText(/Support agent, Support crew use it/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
  });
});

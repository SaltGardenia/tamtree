/**
 * knowledge-plugins H3: the create page as a numbered wizard that saves a draft
 * as it goes. What carried over from the single-form page is unchanged — the
 * source tiles come from the inventory, the settings are out of the way until
 * asked for, there is no Cancel because leaving is what the back control is.
 * What is new is asserted here: the name is a plain field the person fills in,
 * every step is visible but locked until the one before it is done, the first
 * step creates a draft, uploads go to Assets › knowledge before the step
 * counts as done, and Finish publishes before it queues documents.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import { HeaderHarness } from '../test/header-harness';
import { KnowledgeNewPage } from './KnowledgeNewPage';

/** Waits for a multi-request flow that a loaded test run can slow down. */
const SLOW_FLOW_MS = 5000;

/** Deliberately fictional. The tiles must come from the inventory, so a test
 *  naming a real connector would pass for the wrong reason. */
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

/** The Embedding builtin, with a head the create form is meant to copy down. */
const EMBEDDING_COLLECTION = {
  id: 'col-embed',
  slug: 'embedding',
  name: 'Embedding',
  description: '',
  builtin: 'embedding',
  modality: 'embedding',
  members: [
    {
      profile_id: 'p-head',
      name: 'vectors-primary',
      provider: 'acme',
      model: 'acme-embed-1',
      modality: 'embedding',
      position: 0,
    },
    {
      profile_id: 'p-spare',
      name: 'vectors-spare',
      provider: 'acme',
      model: 'acme-embed-0',
      modality: 'embedding',
      position: 1,
    },
  ],
  used_by_agents: 0,
  created_at: '2026-08-19T00:00:00Z',
  updated_at: '2026-08-19T00:00:00Z',
};

const DRAFT = {
  id: 'kb-created',
  name: 'Support docs',
  description: '',
  status: 'draft',
  draft: { step: 1 },
  backing: null,
  vector_store: '',
  vector_store_connection_id: null,
  provider: null,
  provider_config: {},
  pipeline: null,
  query_pipeline: null,
  embed_profile: '',
};

const ASSET = {
  id: 'asset-1',
  name: 'handbook.md',
  kind: 'other',
  mime_type: 'text/markdown',
  size_bytes: 120,
  metadata: { tags: ['knowledge'] },
  source: 'uploaded',
  created_by_run_id: null,
  content_hash: 'h',
  created_at: '2026-10-30T00:00:00Z',
  updated_at: '2026-10-30T00:00:00Z',
  deleted_at: null,
  folder: 'knowledge',
  expires_at: '2026-10-31T00:00:00Z',
  deletes_at: '2026-10-31T00:00:00Z',
};

function stubApi(
  sources: unknown[] = SOURCES,
  collections: unknown[] = [],
  { existing = null as Record<string, unknown> | null, nameTaken = false } = {},
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.includes('family=knowledge_sources')) return json({ items: sources });
    if (url.includes('family=vector_stores'))
      return json({
        items: [
          {
            name: 'memory',
            family: 'vector_stores',
            tier: 'code',
            declared: true,
            capabilities: null,
            plugin: 'test',
            enabled: true,
            manifest: {
              name: 'memory',
              display_name: 'Team store',
              description: '',
              group_label: 'Bring your own',
              icon: '',
              badges: [],
              params: [],
              credentials: [],
            },
          },
        ],
      });
    if (url.includes('/api/vector-store-connections'))
      return json({ items: [{ id: 'conn-1', name: 'Team connection', provider: 'memory', credential_id: null, params: {} }] });
    if (url.includes('/api/model-collections')) return json({ items: collections });
    if (url.includes('/api/models'))
      return json({
        items: collections.length
          ? EMBEDDING_COLLECTION.members.map((member) => ({
              id: member.profile_id,
              name: member.name,
              provider: member.provider,
              model: member.model,
              modality: member.modality,
              is_default: false,
            }))
          : [],
      });
    if (method === 'POST' && url.endsWith('/api/assets')) return json(ASSET, 201);
    if (method === 'GET' && url.includes('/api/assets/')) return json(ASSET);
    if (method === 'POST' && url.includes('/documents')) return json({ id: 'doc1' }, 201);
    if (method === 'POST' && url.endsWith('/publish'))
      return json({ ...DRAFT, status: 'active', draft: {} });
    if (method === 'POST' && url.endsWith('/knowledge-bases')) {
      if (nameTaken)
        return json({ error: { code: 'conflict', message: 'taken' } }, 409);
      const sent = JSON.parse(String(init?.body));
      return json({ ...DRAFT, name: sent.name }, 201);
    }
    if (method === 'PATCH' && url.includes('/knowledge-bases/'))
      return json({ ...DRAFT, ...JSON.parse(String(init?.body)) });
    if (method === 'GET' && existing && url.endsWith(`/knowledge-bases/${existing.id}`))
      return json(existing);
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location">{location.pathname + location.search}</span>;
}

function mount(entry = '/knowledge/new') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[entry]}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/knowledge/new" element={<KnowledgeNewPage />} />
              <Route path="/knowledge/:id" element={<p>Detail page</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const finishButton = () => screen.getAllByRole('button', { name: /^Finish$|Finishing/ })[0];
const step = (n: number) => screen.getByTestId(`step-${n}`);

/** Step 1: type a name and save it, which creates the draft. */
async function saveName(name = 'Support docs') {
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: name } });
  fireEvent.click(screen.getByRole('button', { name: 'Save and continue' }));
  await screen.findByText('Draft');
}

/** Steps 1–3, so step 4 (what's going in) is open. */
async function reachContentStep() {
  await saveName();
  fireEvent.click(await screen.findByRole('button', { name: /Start from the defaults/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Team connection' }));
  await vi.waitFor(() => expect(step(4)).not.toBeDisabled());
}

function calls(fetchMock: ReturnType<typeof stubApi>, method: string, match: (url: string) => boolean) {
  return fetchMock.mock.calls.filter(
    ([u, init]) => ((init as RequestInit)?.method ?? 'GET') === method && match(String(u)),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('KnowledgeNewPage', () => {
  /* The page's own name is the only <h1>; the shell bar is a breadcrumb because
     `back` is set. */
  it('renders exactly one <h1>', () => {
    stubApi();
    mount();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('starts with the name, a plain field nothing fills in for you', async () => {
    stubApi();
    mount();
    const name = screen.getByLabelText('Name') as HTMLInputElement;
    expect(name.value).toBe('');
    expect(step(1)).not.toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save and continue' })).toBeDisabled();
  });

  it('shows every step, numbered, with the later ones locked', async () => {
    stubApi();
    mount();
    for (const n of [1, 2, 3, 4, 5]) {
      expect(screen.getByTestId(`step-${n}-marker`)).toHaveTextContent(String(n));
    }
    expect(screen.getByText('What is this knowledge for?')).toBeInTheDocument();
    expect(screen.getByText('What’s going in?')).toBeInTheDocument();
    for (const n of [2, 3, 4, 5]) expect(step(n)).toBeDisabled();
    expect(within(step(2)).getByText('Finish step 1 to continue here.')).toBeInTheDocument();
    expect(finishButton()).toBeDisabled();
  });

  it('saves a draft from the name, and opens the next step', async () => {
    const fetchMock = stubApi();
    mount();
    await saveName('Support docs');

    const [, init] = calls(fetchMock, 'POST', (u) => u.endsWith('/knowledge-bases'))[0];
    expect(JSON.parse(String((init as RequestInit).body))).toMatchObject({
      name: 'Support docs',
      status: 'draft',
    });
    await vi.waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/knowledge/new?draft=kb-created'),
    );
    expect(screen.getByTestId('step-1-marker')).toHaveAttribute('data-state', 'done');
    expect(step(2)).not.toBeDisabled();
    expect(step(3)).toBeDisabled();
  });

  it('says so when the name is taken', async () => {
    stubApi(SOURCES, [], { nameTaken: true });
    mount();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Handbook' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save and continue' }));
    expect(await screen.findByText(/already exists/)).toBeInTheDocument();
    expect(step(2)).toBeDisabled();
  });

  it('opens step 3 once step 2 has an answer, “Start from the defaults” included', async () => {
    stubApi();
    mount();
    await saveName();
    expect(step(3)).toBeDisabled();
    fireEvent.click(await screen.findByRole('button', { name: /Start from the defaults/ }));
    expect(step(3)).not.toBeDisabled();
    expect(step(4)).toBeDisabled();
  });

  it('renders a tile per installed source, plus the two intrinsic ones', async () => {
    stubApi();
    mount();
    await reachContentStep();
    expect(await screen.findByText('A web page')).toBeInTheDocument();
    expect(screen.getByText('Upload files')).toBeInTheDocument();
    expect(screen.getByText('Paste text')).toBeInTheDocument();
    expect(screen.getByText('Acme Tickets')).toBeInTheDocument();
  });

  it('still offers upload and paste when the inventory cannot be reached', async () => {
    const fetchMock = stubApi();
    const inner = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('family=knowledge_sources')
        ? Promise.resolve(new Response('nope', { status: 500 }))
        : inner(input, init),
    );
    mount();
    await reachContentStep();
    expect(await screen.findByText('Couldn’t load the installed sources')).toBeInTheDocument();
    expect(screen.getByText('Upload files')).toBeInTheDocument();
  });

  it('uploads files to Assets › knowledge, and only then lets you finish', async () => {
    const fetchMock = stubApi();
    mount();
    await reachContentStep();
    fireEvent.click(screen.getByText('Upload files'));
    expect(screen.getByText('Uploads are kept for 24 hours')).toBeInTheDocument();
    expect(screen.getByText(/deleted\s+24 hours after upload/)).toBeInTheDocument();
    expect(screen.getByTestId('step-4-marker')).not.toHaveAttribute('data-state', 'done');
    expect(finishButton()).toBeDisabled();

    const input = screen.getByLabelText('Choose documents') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(['# Leave'], 'handbook.md', { type: 'text/markdown' })] },
    });

    expect(await screen.findByText('In Assets')).toBeInTheDocument();
    const [, upload] = calls(fetchMock, 'POST', (u) => u.endsWith('/api/assets'))[0];
    expect(((upload as RequestInit).body as FormData).get('folder')).toBe('knowledge');
    await vi.waitFor(() => expect(finishButton()).toBeEnabled());
  });

  it('sends a change still waiting to be saved when you leave', async () => {
    const fetchMock = stubApi();
    const view = mount();
    await reachContentStep();
    fireEvent.click(screen.getByText('Upload files'));
    fireEvent.change(screen.getByLabelText('Choose documents'), {
      target: { files: [new File(['# Leave'], 'handbook.md', { type: 'text/markdown' })] },
    });
    await screen.findByText('In Assets');
    expect(screen.getByText('Saving…')).toBeInTheDocument();
    view.unmount(); // inside the debounce

    await vi.waitFor(() => {
      const bodies = calls(fetchMock, 'PATCH', (u) => u.includes('/knowledge-bases/')).map(
        ([, init]) => JSON.parse(String((init as RequestInit).body)),
      );
      expect(bodies.some((b) => b.draft?.files?.[0]?.asset_id === 'asset-1')).toBe(true);
    });
  });

  it('finishes by publishing, then queues each uploaded file by its asset', { timeout: 15_000 }, async () => {
    const fetchMock = stubApi();
    mount();
    await reachContentStep();
    fireEvent.click(screen.getByText('Upload files'));
    fireEvent.change(screen.getByLabelText('Choose documents'), {
      target: { files: [new File(['# Leave'], 'handbook.md', { type: 'text/markdown' })] },
    });
    // Upload, publish, queue and navigate are several async hops; under a
    // loaded full-suite run they overran the 1 s default waits.
    await screen.findByText('In Assets', undefined, { timeout: SLOW_FLOW_MS });
    await vi.waitFor(() => expect(finishButton()).toBeEnabled(), { timeout: SLOW_FLOW_MS });
    fireEvent.click(finishButton());

    await vi.waitFor(
      () => expect(screen.getByTestId('location')).toHaveTextContent('/knowledge/kb-created'),
      { timeout: SLOW_FLOW_MS },
    );
    const publish = calls(fetchMock, 'POST', (u) => u.endsWith('/publish'));
    const documents = calls(fetchMock, 'POST', (u) => u.includes('/documents'));
    expect(publish).toHaveLength(1);
    expect(JSON.parse(String((documents[0][1] as RequestInit).body))).toMatchObject({
      source_kind: 'upload',
      asset_id: 'asset-1',
      filename: 'handbook.md',
    });
    // Publish first: a draft refuses documents.
    const order = fetchMock.mock.calls.map(([u]) => String(u));
    expect(order.findIndex((u) => u.endsWith('/publish'))).toBeLessThan(
      order.findIndex((u) => u.includes('/documents')),
    );
  });

  it('posts pasted text as an upload document', async () => {
    const fetchMock = stubApi();
    mount();
    await reachContentStep();
    fireEvent.click(screen.getByText('Paste text'));
    fireEvent.change(screen.getByLabelText('Content'), {
      target: { value: 'Refunds are issued within 14 days.' },
    });
    await vi.waitFor(() => expect(finishButton()).toBeEnabled());
    fireEvent.click(finishButton());
    await vi.waitFor(() => expect(calls(fetchMock, 'POST', (u) => u.includes('/documents'))).toHaveLength(1));
    const [, init] = calls(fetchMock, 'POST', (u) => u.includes('/documents'))[0];
    expect(JSON.parse(String((init as RequestInit).body))).toMatchObject({
      source_kind: 'upload',
      text: 'Refunds are issued within 14 days.',
    });
  });

  it('lets you finish with no content yet', async () => {
    const fetchMock = stubApi();
    mount();
    await reachContentStep();
    fireEvent.click(screen.getByRole('button', { name: 'I’ll add content later' }));
    await vi.waitFor(() => expect(finishButton()).toBeEnabled());
    fireEvent.click(finishButton());
    await vi.waitFor(() => expect(calls(fetchMock, 'POST', (u) => u.endsWith('/publish'))).toHaveLength(1));
    expect(calls(fetchMock, 'POST', (u) => u.includes('/documents'))).toHaveLength(0);
  });

  it('saves the binding and the draft state as you go', async () => {
    const fetchMock = stubApi();
    mount();
    await reachContentStep();
    await vi.waitFor(
      () => {
        const patches = calls(fetchMock, 'PATCH', (u) => u.includes('/knowledge-bases/kb-created'));
        const bodies = patches.map(([, init]) => JSON.parse(String((init as RequestInit).body)));
        expect(bodies.some((b) => b.vector_store_connection_id === 'conn-1')).toBe(true);
        expect(bodies.at(-1)?.draft).toMatchObject({ use_case: 'custom', step: 3 });
      },
      { timeout: 3000 },
    );
  });

  it('picks a draft up where it was left', async () => {
    stubApi(SOURCES, [], {
      existing: {
        ...DRAFT,
        id: 'kb-draft',
        name: 'Half done',
        backing: 'vector_store',
        vector_store: 'memory',
        vector_store_connection_id: 'conn-1',
        draft: {
          step: 4,
          use_case: 'custom',
          source_kind: 'upload',
          files: [{ asset_id: 'asset-1', name: 'handbook.md', size_bytes: 120, mime_type: 'text/markdown' }],
        },
      },
    });
    mount('/knowledge/new?draft=kb-draft');
    expect(await screen.findByDisplayValue('Half done')).toBeInTheDocument();
    expect(screen.getByText('Draft')).toBeInTheDocument();
    expect(await screen.findByText('In Assets')).toBeInTheDocument();
    for (const n of [1, 2, 3, 4]) {
      expect(screen.getByTestId(`step-${n}-marker`)).toHaveAttribute('data-state', 'done');
    }
    expect(finishButton()).toBeEnabled();
  });

  it('sends a published base to its own page', async () => {
    stubApi(SOURCES, [], { existing: { ...DRAFT, id: 'kb-done', status: 'active', draft: {} } });
    mount('/knowledge/new?draft=kb-done');
    expect(await screen.findByText('Detail page')).toBeInTheDocument();
  });

  it('names the embedding model with the store, in step 3 (journey review 5c)', async () => {
    // It sat folded in step 5, so the rail named a model nobody had chosen.
    stubApi();
    mount();
    expect(within(step(3)).getByLabelText('Embedding model')).toBeInTheDocument();
    expect(screen.queryByText('How should it work?')).toBeNull();
  });

  it('has one Finish, at the end of the steps (journey review 5d)', async () => {
    stubApi();
    mount();
    expect(screen.getAllByRole('button', { name: /^Finish$/ })).toHaveLength(1);
    expect(screen.getByTestId('wizard-progress')).toHaveTextContent('0 of 5 steps done');
  });

  it('copies the Embedding collection’s head into the field', async () => {
    stubApi(SOURCES, [EMBEDDING_COLLECTION]);
    mount();
    await vi.waitFor(() =>
      expect(screen.getByLabelText('Embedding model')).toHaveTextContent('vectors-primary'),
    );
  });

  it('offers the hero back control instead of a Cancel', async () => {
    stubApi();
    mount();
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
    expect(
      screen.getByRole('link', { name: 'Back to Knowledge' }).getAttribute('href'),
    ).toBe('/knowledge');
  });

  /* Nothing has been indexed, and the rail says so — a figure that has not
     been measured is an empty state, not a zero. */
  it('renders the detail rail in its empty state', async () => {
    stubApi();
    mount();
    expect(
      await screen.findByText('Nothing indexed until the first document lands'),
    ).toBeInTheDocument();
  });
});

describe('KnowledgeNewPage — what it is for, where it lives (knowledge-plugins F1)', () => {
  const extension = (family: string, name: string, extra: Record<string, unknown> = {}) => ({
    name,
    family,
    tier: 'code',
    declared: true,
    plugin: 'p',
    enabled: true,
    capabilities: null,
    manifest: {
      name,
      display_name: name,
      description: '',
      icon: null,
      tier: 'code',
      group_label: null,
      badges: [],
      params: [],
      credentials: [],
      supports_probe: false,
      docs_url: null,
    },
    ...extra,
  });

  /** The page's stub, with some families answering. */
  function stubFamilies(families: Record<string, unknown[]>) {
    const base = stubApi();
    const inner = base.getMockImplementation()!;
    base.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      for (const [family, items] of Object.entries(families)) {
        if (url.includes(`family=${family}`)) {
          return Promise.resolve(
            new Response(JSON.stringify({ items }), {
              headers: { 'Content-Type': 'application/json' },
            }),
          );
        }
      }
      return inner(input, init);
    });
    return base;
  }

  it('locks only what cannot work yet, folded away, and says what would improve the rest (journey review 5a)', async () => {
    stubApi();
    mount();
    await saveName();
    const cards = await screen.findByTestId('use-cases');
    // The obvious fit for an HR handbook works on a plain install now.
    expect(await screen.findByRole('button', { name: /Policies and contracts/ })).toBeEnabled();
    expect(cards).toHaveTextContent('Better with a layout-aware document parser and a contextual enricher.');
    // What genuinely needs an extension is folded under its own heading.
    const locked = screen.getByTestId('use-cases-locked');
    expect(locked.closest('details')?.open).toBe(false);
    expect(screen.getByText(/With an extension \(\d+\)/)).toBeInTheDocument();
    expect(within(locked).getByRole('button', { name: /Scanned and visual documents/ })).toBeDisabled();
    expect(locked).toHaveTextContent('Needs an OCR or visual document parser.');
    // One default choice, not "Something else" beside "None of these".
    expect(screen.queryByRole('button', { name: /Something else/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Start from the defaults/ })).toBeEnabled();
  });

  it('applies the preset a card chose, and saves it with the draft', async () => {
    const fetchMock = stubFamilies({
      query_transforms: [extension('query_transforms', 'condense')],
    });
    mount();
    // The installed rewrites are read before a card can choose from them.
    await vi.waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('query_transforms'))).toBe(
        true,
      ),
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    await saveName();
    fireEvent.click(await screen.findByRole('button', { name: /Customer support and FAQs/ }));
    // Journey review 5b: the wizard prepares documents; the card's rewrite is
    // applied and saved, and set later under Settings, not shown in step 5.
    expect(screen.queryByLabelText('condense')).toBeNull();
    await vi.waitFor(
      () => {
        const bodies = calls(fetchMock, 'PATCH', (u) => u.includes('/knowledge-bases/')).map(
          ([, init]) => JSON.parse(String((init as RequestInit).body)),
        );
        expect(bodies.at(-1)).toMatchObject({
          query_pipeline: { transforms: [{ name: 'condense', params: {} }] },
          draft: { use_case: 'support' },
        });
      },
      { timeout: 3000 },
    );
  });

  it('sets the piece size in step 5, and saves it with the draft (journey review 5b)', async () => {
    const fetchMock = stubApi();
    mount();
    await saveName();
    const inline = await screen.findByTestId('inline-splitting');
    const size = within(inline).getByLabelText('Piece size (tokens)');
    expect(size).toHaveValue(800);
    fireEvent.change(size, { target: { value: '40' } });
    expect(within(inline).getByText('Between 64 and 4,000 tokens.')).toBeInTheDocument();
    fireEvent.change(size, { target: { value: '400' } });
    await vi.waitFor(
      () => {
        const bodies = calls(fetchMock, 'PATCH', (u) => u.includes('/knowledge-bases/')).map(
          ([, init]) => JSON.parse(String((init as RequestInit).body)),
        );
        expect(bodies.at(-1)).toMatchObject({ chunk_target_tokens: 400, chunk_overlap_pct: 15 });
      },
      { timeout: 3000 },
    );
  });

  it('marks the content step not needed for a provider that fills itself', async () => {
    const fetchMock = stubFamilies({
      knowledge_providers: [extension('knowledge_providers', 'websearch', { capabilities: {} })],
    });
    mount();
    await saveName('The web');
    fireEvent.click(await screen.findByRole('button', { name: /Start from the defaults/ }));
    fireEvent.click(await screen.findByRole('radio', { name: 'A knowledge provider' }));
    fireEvent.click(await screen.findByRole('button', { name: /websearch/ }));
    expect(await screen.findByText(/Not needed/)).toBeInTheDocument();
    expect(screen.getByTestId('step-4-marker')).toHaveAttribute('data-state', 'done');
    await vi.waitFor(() => expect(finishButton()).toBeEnabled());
    fireEvent.click(finishButton());
    await vi.waitFor(() => expect(calls(fetchMock, 'POST', (u) => u.endsWith('/publish'))).toHaveLength(1));
    expect(calls(fetchMock, 'POST', (u) => u.includes('/documents'))).toHaveLength(0);
    const bodies = calls(fetchMock, 'PATCH', (u) => u.includes('/knowledge-bases/')).map(
      ([, init]) => JSON.parse(String((init as RequestInit).body)),
    );
    expect(bodies.some((b) => b.backing === 'provider' && b.provider === 'websearch')).toBe(true);
  });

  it('lets an ingest switch decide whether a provider takes documents', async () => {
    stubFamilies({
      knowledge_providers: [
        extension('knowledge_providers', 'http', {
          capabilities: { filters: true },
          manifest: {
            name: 'http',
            display_name: 'Your own service (HTTP)',
            description: '',
            icon: null,
            tier: 'code',
            group_label: 'Bring your own',
            badges: [],
            params: [{ name: 'ingest', label: 'Accepts uploads', type: 'boolean', default: false }],
            credentials: [],
            supports_probe: false,
            docs_url: null,
          },
        }),
      ],
    });
    mount();
    await saveName('Our search');
    fireEvent.click(await screen.findByRole('button', { name: /Start from the defaults/ }));
    fireEvent.click(await screen.findByRole('radio', { name: 'A knowledge provider' }));
    fireEvent.click(await screen.findByRole('button', { name: /Your own service/ }));
    expect(await screen.findByText(/Not needed/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('switch', { name: 'Accepts uploads' }));
    await vi.waitFor(() => expect(screen.queryByText(/Not needed/)).not.toBeInTheDocument());
  });
});

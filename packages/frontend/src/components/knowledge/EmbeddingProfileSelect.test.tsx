import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { EmbeddingProfileSelect } from './EmbeddingProfileSelect';

interface Stub {
  profiles?: { name: string; provider: string; model: string; modality: string }[];
  providers?: {
    name: string;
    group_label: string | null;
    display_name: string;
    dim?: number;
  }[];
}

function stubApi({ profiles = [], providers = [] }: Stub) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    const json = (payload: unknown) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.includes('/api/extensions')) {
      return json({
        items: providers.map((entry) => ({
          name: entry.name,
          family: 'embedding_providers',
          tier: 'code',
          manifest: {
            name: entry.name,
            display_name: entry.display_name,
            description: '',
            icon: null,
            tier: 'code',
            group_label: entry.group_label,
            badges: [],
            params: [],
            credentials: [],
            supports_probe: false,
            docs_url: null,
          },
          declared: true,
          capabilities: entry.dim === undefined ? null : { dim: entry.dim },
          plugin: 'p',
          enabled: true,
        })),
      });
    }
    return json({
      items: profiles.map((entry, index) => ({
        id: `p${index}`,
        name: entry.name,
        provider: entry.provider,
        model: entry.model,
        params: {},
        is_default: false,
        has_credential: false,
        modality: entry.modality,
        created_at: '2026-08-01T10:00:00',
        updated_at: '2026-08-01T10:00:00',
      })),
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(value = '') {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <EmbeddingProfileSelect value={value} onChange={onChange} />
    </QueryClientProvider>,
  );
  return onChange;
}

const open = async () =>
  fireEvent.click(await screen.findByLabelText('Embedding model'));

afterEach(() => vi.unstubAllGlobals());

describe('EmbeddingProfileSelect', () => {
  it('asks the server for embedding profiles only', async () => {
    const fetchMock = stubApi({});
    mount();
    await screen.findByLabelText('Embedding model');
    await vi.waitFor(() => {
      const called = fetchMock.mock.calls.map(([u]) => String(u));
      expect(called.some((u) => u.includes('modality=embedding'))).toBe(true);
    });
  });

  it('groups the two tiers, with headings that come from the manifest', async () => {
    // Never from sniffing a provider or an api_base: that is a hardcoded vendor
    // list wearing a disguise, and it breaks the moment a second local runtime
    // exists.
    stubApi({
      profiles: [{ name: 'Hosted embeddings', provider: 'openai', model: 'e3', modality: 'embedding' }],
      providers: [
        { name: 'bundled', display_name: 'Bundled (on this machine)', group_label: 'Built-in', dim: 384 },
      ],
    });
    mount();
    await open();
    expect(await screen.findByText('Remote API')).toBeTruthy();
    expect(screen.getByText('Built-in')).toBeTruthy();
    expect(screen.getByText('Hosted embeddings')).toBeTruthy();
    expect(screen.getByText('Bundled (on this machine)')).toBeTruthy();
    // The width matters before a KB exists, not after — it is what the drift
    // guard will refuse to change later.
    expect(screen.getByText('384 dimensions')).toBeTruthy();
  });

  it('renders no code-tier section when nothing is installed', async () => {
    // No empty section and no "coming soon" placeholder.
    stubApi({
      profiles: [{ name: 'Hosted', provider: 'openai', model: 'e3', modality: 'embedding' }],
    });
    mount();
    await open();
    expect(await screen.findByText('Remote API')).toBeTruthy();
    expect(screen.queryByText('Built-in')).toBeNull();
    expect(screen.queryByText(/coming soon/i)).toBeNull();
  });

  it('keeps a value the lists no longer contain', async () => {
    // A KB created before profiles had a kind may name a profile nobody marked `embedding`.
    // Dropping it would silently rewrite the base's config on the next save.
    stubApi({ profiles: [{ name: 'Hosted', provider: 'openai', model: 'e3', modality: 'embedding' }] });
    mount('legacy-profile');
    await open();
    expect(await screen.findByText('Currently set')).toBeTruthy();
    expect(screen.getAllByText('legacy-profile').length).toBeGreaterThan(0);
  });

  it.each([
    'src/components/knowledge/EmbeddingProfileSelect.tsx',
    'src/pages/knowledge/KnowledgePage.tsx',
    'src/pages/knowledge/KnowledgeDetailPage.tsx',
  ])('names no vendor in %s', (file) => {
    // The choices are read from `GET /api/extensions` and the profiles table; a
    // vendor name in the *code* would be a hardcoded list no plugin can join.
    //
    // Comments are stripped before the scan, deliberately: the rule is about
    // what the page renders and branches on, and the most useful comment in
    // this component quotes the real provider error that motivated the whole
    // picker. Naming a vendor to explain a decision is not a vendor list.
    const source = readFileSync(file, 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/^\s*\/\/.*$/gm, '')
      .toLowerCase();
    for (const vendor of ['ollama', 'openai', 'fastembed', 'bedrock', 'anthropic', 'qdrant']) {
      expect(source).not.toContain(vendor);
    }
  });
});

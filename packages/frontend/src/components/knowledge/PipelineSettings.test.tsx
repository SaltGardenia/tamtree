/**
 * knowledge-plugins F2: the Pipeline section. What is pinned is what it edits —
 * the stored `pipeline` / `query_pipeline` shapes — and what it says: what a
 * plugin costs, what the store cannot do, and who manages a provider KB.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import type { Extension } from '../../lib/extensions';
import {
  DEFAULT_PIPELINE,
  DEFAULT_QUERY_PIPELINE,
  storedPipeline,
  storedQueryPipeline,
  type KnowledgeBase,
} from '../../lib/knowledge';
import { PipelineSettings, type PipelineDraft } from './PipelineSettings';

const ext = (family: string, name: string, overrides: Partial<Extension> = {}): Extension => ({
  name,
  family,
  tier: 'code',
  declared: true,
  capabilities: null,
  plugin: 'p',
  enabled: true,
  manifest: {
    name,
    display_name: name.charAt(0).toUpperCase() + name.slice(1),
    description: '',
    icon: null,
    version: 1,
    tier: 'code',
    group_label: null,
    badges: [],
    params: [],
    credentials: [],
    supports_probe: false,
    docs_url: null,
  },
  ...overrides,
});

const FAMILIES: Record<string, Extension[]> = {
  document_parsers: [ext('document_parsers', 'docling')],
  chunkers: [],
  chunk_enrichers: [
    ext('chunk_enrichers', 'contextual', {
      manifest: { ...ext('x', 'contextual').manifest, cost_hint: 'llm_per_chunk' },
    }),
    ext('chunk_enrichers', 'raptor'),
  ],
  query_transforms: [ext('query_transforms', 'multi_query'), ext('query_transforms', 'condense')],
  vector_stores: [
    ext('vector_stores', 'qdrant', {
      capabilities: { native_keyword: true, neighbors: true, full_context: false },
    }),
  ],
  knowledge_providers: [
    ext('knowledge_providers', 'vectara', { capabilities: { ingest: true, rerank: true } }),
  ],
};

vi.mock('../../lib/extensions', async () => {
  const actual = await vi.importActual<typeof import('../../lib/extensions')>(
    '../../lib/extensions',
  );
  return {
    ...actual,
    listExtensions: vi.fn(async (family: string) => ({ items: FAMILIES[family] ?? [] })),
  };
});

const kb = (overrides: Partial<KnowledgeBase> = {}) =>
  ({
    id: 'kb-1',
    name: 'Handbook',
    backing: 'vector_store',
    vector_store: 'qdrant',
    provider: null,
    embed_profile: 'openai-small',
    last_synced_at: null,
    ...overrides,
  }) as KnowledgeBase;

function Harness({ base, seen }: { base: KnowledgeBase; seen: (d: PipelineDraft) => void }) {
  const [value, setValue] = useState<PipelineDraft>({
    pipeline: DEFAULT_PIPELINE,
    query: DEFAULT_QUERY_PIPELINE,
  });
  return (
    <PipelineSettings
      kb={base}
      value={value}
      onChange={(next) => {
        seen(next);
        setValue(next);
      }}
    />
  );
}

function mount(base: KnowledgeBase = kb()) {
  const seen = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Harness base={base} seen={seen} />
    </QueryClientProvider>,
  );
  return seen;
}

const last = (seen: ReturnType<typeof vi.fn>) => seen.mock.calls.at(-1)?.[0] as PipelineDraft;

describe('PipelineSettings (knowledge-plugins F2)', () => {
  it('builds an ordered pipeline from installed stages, with their costs', async () => {
    const seen = mount();
    fireEvent.click(await screen.findByRole('combobox', { name: 'Add an enricher' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Contextual' }));
    fireEvent.click(await screen.findByRole('combobox', { name: 'Add an enricher' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Raptor' }));
    fireEvent.click(screen.getByRole('button', { name: 'Move raptor up' }));

    expect(last(seen).pipeline.enrichers.map((e) => e.name)).toEqual(['raptor', 'contextual']);
    const list = screen.getByTestId('enricher-list');
    expect(within(list).getByText('One model call per piece')).toBeTruthy();
  });

  it('keeps condense first among the question rewrites', async () => {
    const seen = mount();
    fireEvent.click(await screen.findByLabelText('Multi_query'));
    fireEvent.click(screen.getByLabelText('Condense'));
    expect(last(seen).query.transforms.map((t) => t.name)).toEqual(['condense', 'multi_query']);
  });

  it('asks which model the rewrites use once one is on (4.6)', async () => {
    mount();
    await screen.findByLabelText('Condense');
    expect(screen.queryByLabelText('Model for question rewrites')).toBeNull();
    fireEvent.click(screen.getByLabelText('Condense'));
    expect(await screen.findByText('Model for question rewrites')).toBeTruthy();
  });

  it('says what the store cannot do', async () => {
    mount();
    expect(await screen.findByTestId('store-features')).toHaveTextContent(
      'Supports keyword search, surrounding text. Not available with this store: sending the whole knowledge base.',
    );
  });

  it('shows a provider-backed base as managed by its provider', async () => {
    mount(kb({ backing: 'provider', provider: 'vectara', vector_store: '' }));
    expect(await screen.findByText('Managed by Vectara')).toBeTruthy();
    expect(screen.getByTestId('managed-by')).toHaveTextContent('re-ranks its own results');
    expect(screen.queryByRole('combobox', { name: 'Parse' })).toBeNull();
  });

  it('stores null for the built-in stages, so an untouched KB says so', () => {
    expect(storedPipeline(DEFAULT_PIPELINE)).toBeNull();
    expect(storedQueryPipeline(DEFAULT_QUERY_PIPELINE)).toBeNull();
    expect(storedPipeline({ ...DEFAULT_PIPELINE, on_error: 'fail' })).not.toBeNull();
  });

  it('offers restriction only where it can work, or where it is already on (5.8)', async () => {
    const label = 'Only answer for people allowed to see each passage';
    const draft = (restricted: boolean): PipelineDraft => ({
      pipeline: DEFAULT_PIPELINE,
      query: DEFAULT_QUERY_PIPELINE,
      restricted,
    });
    const view = (restricted: boolean) => (
      <QueryClientProvider client={new QueryClient()}>
        <PipelineSettings kb={kb()} value={draft(restricted)} onChange={vi.fn()} />
      </QueryClientProvider>
    );
    const { rerender } = render(view(false));
    await screen.findByText('Before searching');
    expect(screen.queryByText(label)).toBeNull();
    rerender(view(true));
    expect(screen.getByText(label)).toBeTruthy();
  });
});

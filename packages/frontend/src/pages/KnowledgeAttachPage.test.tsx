import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';
import { HeaderHarness } from '../test/header-harness';

vi.mock('../lib/vectorStores', async () => {
  const actual = await vi.importActual<typeof import('../lib/vectorStores')>('../lib/vectorStores');
  return {
    ...actual,
    listVectorStoreConnections: vi.fn(async () => ({
      items: [{ id: 'conn-1', name: 'Qdrant prod', provider: 'qdrant', params: {} }],
    })),
    listConnectionCollections: vi.fn(async () => ({ items: ['handbook'] })),
    describeConnectionCollection: vi.fn(async () => ({
      name: 'handbook',
      dim: 1536,
      metric: 'cosine',
      count: 4210,
      fields: ['page_content', 'title', 'source', 'team'],
      vectors: [],
    })),
  };
});
vi.mock('../lib/knowledge', async () => {
  const actual = await vi.importActual<typeof import('../lib/knowledge')>('../lib/knowledge');
  return {
    ...actual,
    createKnowledgeBase: vi.fn(async () => ({ id: 'kb-9', name: 'Handbook' })),
  };
});

const { createKnowledgeBase } = await import('../lib/knowledge');
const { guessMapping, KnowledgeAttachPage } = await import('./KnowledgeAttachPage');

beforeAll(() => {
  Object.assign(Element.prototype, {
    hasPointerCapture: () => false,
    releasePointerCapture: () => undefined,
    scrollIntoView: () => undefined,
  });
});
afterEach(() => vi.clearAllMocks());

async function choose(trigger: string, option: string) {
  fireEvent.pointerDown(await screen.findByLabelText(trigger), { button: 0, pointerType: 'mouse' });
  fireEvent.click(await screen.findByRole('option', { name: option }));
}

describe('guessMapping (ADR D3)', () => {
  it('maps common payload names and keeps the rest as metadata', () => {
    expect(guessMapping('c', ['Content', 'url', 'heading', 'lang', 'doc_id'], ['dense'])).toEqual({
      collection: 'c',
      vector: 'dense',
      text_field: 'Content',
      title_field: 'heading',
      uri_field: 'url',
      id_field: 'doc_id',
      metadata_fields: ['lang'],
    });
  });
});

describe('KnowledgeAttachPage (ADR D3)', () => {
  it('attaches a collection with the mapping it guessed', async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/knowledge/attach']}>
            <HeaderHarness>
              <Routes>
                <Route path="/knowledge/attach" element={<KnowledgeAttachPage />} />
                <Route path="/knowledge/:id" element={<p>detail page</p>} />
              </Routes>
            </HeaderHarness>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Handbook' } });
    await choose('Connection', 'Qdrant prod');
    await choose('Collection', 'handbook');

    expect(await screen.findByText('4,210')).toBeTruthy(); // the rail's point count
    expect(screen.getByLabelText('Text').textContent).toContain('page_content');
    fireEvent.click(screen.getByRole('button', { name: 'Attach' }));

    await waitFor(() => expect(createKnowledgeBase).toHaveBeenCalled());
    expect(vi.mocked(createKnowledgeBase).mock.calls[0][0]).toMatchObject({
      name: 'Handbook',
      backing: 'vector_store',
      vector_store_connection_id: 'conn-1',
      mode: 'attached',
      attached: {
        collection: 'handbook',
        text_field: 'page_content',
        title_field: 'title',
        uri_field: 'source',
        metadata_fields: ['team'],
      },
    });
    expect(await screen.findByText('detail page')).toBeTruthy();
  });
});

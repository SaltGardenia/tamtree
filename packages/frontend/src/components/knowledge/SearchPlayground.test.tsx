/**
 * Playground tests. The behaviour worth pinning is what the card *claims*:
 * that it searches the way an agent would, that the tuning controls reach the
 * request, and that the two easily-misread numbers (match %, explain ranks) say
 * what they mean.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { KnowledgeBase, KnowledgeSearchResult, SearchChunk } from '../../lib/api/knowledge';
import { SearchPlayground } from './SearchPlayground';

const KB_ID = '01980000-0000-7000-8000-000000000001';

vi.mock('../../lib/api/knowledge', async () => {
  const actual = await vi.importActual<typeof import('../../lib/api/knowledge')>('../../lib/api/knowledge');
  return {
    ...actual,
    searchKnowledgeBase: vi.fn(),
    listKnowledgeBases: vi.fn(async () => ({ items: [] })),
  };
});

const { listKnowledgeBases, searchKnowledgeBase } = await import('../../lib/api/knowledge');
const searchMock = vi.mocked(searchKnowledgeBase);
const listMock = vi.mocked(listKnowledgeBases);

const kb = (overrides: Partial<KnowledgeBase> = {}): KnowledgeBase => ({
  status: 'active',
  draft: {},
  id: KB_ID,
  name: 'Handbook',
  description: '',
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

const chunk = (overrides: Partial<SearchChunk> = {}): SearchChunk => ({
  id: 'c1',
  document_id: 'd1',
  document_title: 'policy.txt',
  ord: 0,
  text: 'Refunds are issued within 30 days of purchase.',
  score: 0.03,
  metadata: {},
  dense_rank: null,
  keyword_rank: null,
  is_context: false,
  ...overrides,
});

const result = (overrides: Partial<KnowledgeSearchResult> = {}): KnowledgeSearchResult => ({
  chunks: [chunk()],
  used: {
    mode: 'hybrid',
    k: 5,
    alpha: null,
    distance_metric: 'cosine',
    embed_profile: 'fake',
    vector_store: 'pgvector',
    neighbor_radius: 0,
    reranked: false,
    degraded: null,
  },
  ...overrides,
});

function renderPlayground(base: KnowledgeBase = kb()) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SearchPlayground kb={base} />
    </QueryClientProvider>,
  );
}

async function runSearch(text = 'refunds') {
  fireEvent.change(screen.getByLabelText('Question'), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Search' }));
  await waitFor(() => expect(searchMock).toHaveBeenCalled());
}

afterEach(() => {
  vi.clearAllMocks();
});

describe('SearchPlayground', () => {
  it('renders the card and cannot search on an empty question', () => {
    renderPlayground();
    expect(screen.getByText('Test a question')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Search' })).toBeDisabled();
  });

  it('submits on Enter as well as the button', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    const input = screen.getByLabelText('Question');
    fireEvent.change(input, { target: { value: 'refunds' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(searchMock).toHaveBeenCalledTimes(1));
    expect(searchMock.mock.calls[0][1].query).toBe('refunds');
  });

  it('sends the KB defaults when nothing is tuned', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_top_k: 7, retriever_mode: 'hybrid' }));
    await runSearch();
    expect(searchMock.mock.calls[0][1]).toMatchObject({
      query: 'refunds',
      mode: 'hybrid',
      k: 7,
      explain: false,
    });
  });

  it('sends tuned parameters, including the balance, from the tuning row', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    fireEvent.change(screen.getByLabelText('Results'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '0.01' } });
    fireEvent.click(screen.getByLabelText('Show why each result matched'));
    await runSearch();
    expect(searchMock.mock.calls[0][1]).toMatchObject({
      k: 3,
      threshold: 0.01,
      explain: true,
      alpha: 0.5,
    });
  });

  it('shows the balance slider only for hybrid, and sends no balance otherwise', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_mode: 'dense' }));
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    // Only hybrid fuses two lists, so a balance in dense/keyword mode would be
    // a setting with nowhere to apply.
    expect(screen.queryByLabelText('Keywords to Meaning')).not.toBeInTheDocument();
    await runSearch();
    expect(searchMock.mock.calls[0][1].alpha).toBeNull();
  });

  it('starts from the KB’s own filters and sends them', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_filters: { country: 'LK' } }));
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    expect(screen.getByLabelText('Field')).toHaveTextContent('country');
    await runSearch();
    expect(searchMock.mock.calls[0][1].filters).toEqual({ country: 'LK' });
  });

  it('sends no filters at all when there are none', async () => {
    // An empty object filters to everything by luck; saying nothing is what
    // makes the `used` echo report an unfiltered search honestly.
    searchMock.mockResolvedValue(result());
    renderPlayground();
    await runSearch();
    expect(searchMock.mock.calls[0][1].filters).toBeUndefined();
  });

  it('drops a filter the user removed in the tuning row', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_filters: { country: 'LK' } }));
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    fireEvent.click(screen.getByLabelText('Remove filter country'));
    await runSearch();
    expect(searchMock.mock.calls[0][1].filters).toBeUndefined();
  });

  it('shows the balance slider for hybrid', () => {
    renderPlayground(kb({ retriever_mode: 'hybrid' }));
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    expect(screen.getByLabelText('Keywords to Meaning')).toBeInTheDocument();
  });

  it('scores results as a match percentage relative to the best hit', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [
          chunk({ id: 'a', score: 0.04, text: 'best' }),
          chunk({ id: 'b', score: 0.02, text: 'half as good' }),
          chunk({ id: 'c', score: 0.01, text: 'quarter' }),
        ],
      }),
    );
    renderPlayground();
    await runSearch();
    // Relative to the top hit, so the best is always 100% — an RRF score has no
    // absolute meaning to report.
    await screen.findByText('100% match');
    expect(screen.getByText('50% match')).toBeInTheDocument();
    expect(screen.getByText('25% match')).toBeInTheDocument();
    // Never "confidence": the number cannot support that reading.
    expect(screen.queryByText(/confidence/i)).not.toBeInTheDocument();
  });

  it('renders explain bars from the ranks and names an absent rank', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [chunk({ id: 'a', dense_rank: 2, keyword_rank: null })],
      }),
    );
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    fireEvent.click(screen.getByLabelText('Show why each result matched'));
    await runSearch();
    await screen.findByText('#2');
    // A missing rank is stated, not hidden — "no keyword match at all" is the
    // most useful thing the explain view can say.
    expect(screen.getByText('not matched by keywords')).toBeInTheDocument();
    expect(screen.getByTestId('rank-bar-meaning')).toBeInTheDocument();
  });

  it('highlights query terms in the chunk text', async () => {
    searchMock.mockResolvedValue(
      result({ chunks: [chunk({ text: 'Refunds are issued within 30 days.' })] }),
    );
    const { container } = renderPlayground();
    await runSearch('refunds');
    await waitFor(() => expect(container.querySelector('mark')).not.toBeNull());
    expect(container.querySelector('mark')?.textContent?.toLowerCase()).toBe('refunds');
  });

  it('does not crash on a query containing regex metacharacters', async () => {
    searchMock.mockResolvedValue(result({ chunks: [chunk({ text: 'C++ is supported.' })] }));
    renderPlayground();
    await runSearch('c++ (unclosed');
    expect(await screen.findByText(/is supported/)).toBeInTheDocument();
  });

  it('suggests lowering the floor when nothing matched', async () => {
    searchMock.mockResolvedValue(result({ chunks: [] }));
    renderPlayground();
    await runSearch();
    expect(
      await screen.findByText('No matches — try lowering the relevance floor.'),
    ).toBeInTheDocument();
  });

  it('echoes the config the search actually used', async () => {
    searchMock.mockResolvedValue(
      result({
        used: {
          mode: 'dense',
          k: 3,
          alpha: 0.8,
          distance_metric: 'l2',
          embed_profile: 'bge-small',
          vector_store: 'pgvector',
          neighbor_radius: 0,
          reranked: false,
          degraded: null,
        },
      }),
    );
    renderPlayground();
    await runSearch();
    const summary = await screen.findByText(/Searched with/);
    expect(summary.textContent).toContain('Meaning (semantic)');
    expect(summary.textContent).toContain('top 3');
    expect(summary.textContent).toContain('Euclidean distance');
    expect(summary.textContent).toContain('80% meaning');
  });

  // -- Metadata as a citation --------------------------------------------

  it('renders where a chunk came from as a citation, not as raw keys', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [
          chunk({
          metadata: {
            headings_path: ['Handbook', 'Travel'],
            page: 12,
            url: 'https://example.com/handbook',
            tags: ['hr'],
            // Plumbing every chunk carries: three rows of noise per result that
            // tell the reader nothing they did not already know.
            source_kind: 'url',
            mime: 'text/html',
            title: 'policy.txt',
          },
        }),
        ],
      }),
    );
    renderPlayground();
    await runSearch();

    expect(await screen.findByText('Section: Handbook › Travel')).toBeTruthy();
    expect(screen.getByText('p. 12')).toBeTruthy();
    expect(screen.getByRole('link', { name: /Open source/ })).toHaveAttribute(
      'href',
      'https://example.com/handbook',
    );
    expect(screen.getByText('tags: hr')).toBeTruthy();
    expect(screen.queryByText(/source_kind/)).toBeNull();
    expect(screen.queryByText(/mime/)).toBeNull();
  });

  it('shows no chip row at all for a chunk with nothing worth citing', async () => {
    searchMock.mockResolvedValue(
      result({ chunks: [chunk({ metadata: { source_kind: 'upload', mime: 'text/plain' } })] }),
    );
    renderPlayground();
    await runSearch();
    await screen.findByText(/% match/);
    expect(screen.queryByText(/upload/)).toBeNull();
  });

  // -- Re-ranking ---------------------------------------------------------

  it('starts re-ranking on for a KB that has it configured', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ rerank_profile: 'reranker' }));
    await runSearch();
    expect(searchMock.mock.calls[0][1].rerank).toBe(true);
  });

  it('leaves it off for a KB that does not', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    await runSearch();
    expect(searchMock.mock.calls[0][1].rerank).toBe(false);
  });

  it('turns re-ranking on from the tuning row', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    fireEvent.click(screen.getByLabelText('Re-rank the results'));
    await runSearch();
    expect(searchMock.mock.calls[0][1].rerank).toBe(true);
  });

  it('says a search was re-ranked only when it actually was', async () => {
    // The one claim this echo must never make is that an unchanged ordering
    // was reordered.
    searchMock.mockResolvedValue(result());
    renderPlayground();
    await runSearch();
    expect(await screen.findByText(/Searched with/)).toBeTruthy();
    expect(screen.queryByText(/re-ranked/)).toBeNull();
  });

  it('reports a re-ranked search in the used summary', async () => {
    searchMock.mockResolvedValue(
      result({
        used: {
          mode: 'hybrid',
          k: 5,
          alpha: null,
          distance_metric: 'cosine',
          embed_profile: 'fake',
          vector_store: 'pgvector',
          neighbor_radius: 0,
          reranked: true,
          degraded: null,
        },
      }),
    );
    renderPlayground();
    await runSearch();
    expect(await screen.findByText(/re-ranked/)).toBeTruthy();
  });

  it('surfaces a server error inline', async () => {
    searchMock.mockRejectedValue(new Error('embedding profile not found'));
    renderPlayground();
    await runSearch();
    expect(await screen.findByText('embedding profile not found')).toBeInTheDocument();
  });

  it('offers surrounding text as an amount, not a radius', async () => {
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    expect(screen.getByLabelText('Include surrounding text')).toBeInTheDocument();
    // "±1" is a retrieval term; "one piece either side" is what it does.
    expect(screen.getByText('Off')).toBeInTheDocument();
  });

  it('renders a context chunk attached to its match, with no match percentage', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [
          chunk({ id: 'hit', text: 'The refund window is 30 days.', score: 0.9 }),
          chunk({ id: 'ctx', text: 'Exceptions are listed below.', score: 0, is_context: true }),
        ],
        used: {
          mode: 'hybrid',
          k: 5,
          alpha: null,
          distance_metric: 'cosine',
          embed_profile: 'fake',
          vector_store: 'pgvector',
          neighbor_radius: 1,
          reranked: false,
          degraded: null,
        },
      }),
    );
    renderPlayground();
    await runSearch();

    expect(await screen.findByText('Surrounding text')).toBeInTheDocument();
    expect(screen.getByText('Context')).toBeInTheDocument();
    // A context chunk was never ranked. Showing "0% match" beside real text
    // would read as "a bad match" rather than "not a match at all".
    expect(screen.queryByText('0% match')).toBeNull();
    // And the numbering counts matches only, so the one hit is still "1.".
    expect(screen.getByText(/^1\./)).toBeInTheDocument();
  });

  it('says so when hybrid ran as meaning-only', async () => {
    // Keyed off the store's declared capability, so it holds for
    // adapters that do not exist yet. Silent degradation reads as a ranking
    // problem rather than a storage one, and people debug the wrong thing.
    searchMock.mockResolvedValueOnce(
      result({ used: { ...result().used, degraded: 'dense-only' } }),
    );
    renderPlayground();
    await runSearch();

    expect(await screen.findByText(/doesn.t support keyword search/i)).toBeTruthy();
  });

});


describe('SearchPlayground — the retrieval engine on show', () => {
  const OTHER = '01980000-0000-7000-8000-000000000002';

  it('searches other knowledge bases with this one and says what each contributed', async () => {
    listMock.mockResolvedValue({
      items: [kb(), kb({ id: OTHER, name: 'Policies' }), kb({ id: 'unbound', name: 'Draft', backing: null })],
    });
    searchMock.mockResolvedValue(
      result({
        chunks: [
          chunk({ id: 'a', kb_id: KB_ID }),
          chunk({ id: 'b', kb_id: OTHER, text: 'Returns need a receipt.' }),
        ],
      }),
    );
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    // An unbound knowledge base cannot be searched, so it is not offered.
    const policies = await screen.findByLabelText('Policies');
    expect(screen.queryByLabelText('Draft')).not.toBeInTheDocument();
    fireEvent.click(policies);
    await runSearch();

    expect(searchMock.mock.calls[0][1].also_search).toEqual([OTHER]);
    expect(await screen.findByTestId('contributions')).toHaveTextContent('Handbook: 1 · Policies: 1');
    expect(screen.getByText('From Policies')).toBeInTheDocument();
  });

  it('shows the questions searched, the stage trace and a named missing base', async () => {
    listMock.mockResolvedValue({ items: [kb(), kb({ id: OTHER, name: 'Policies' })] });
    searchMock.mockResolvedValue(
      result({
        used: {
          ...result().used,
          degraded: `source_unavailable:${OTHER}`,
          stages: [
            {
              name: 'transform',
              duration_ms: 120,
              input_count: 1,
              output_count: 2,
              detail: { queries: ['refunds', 'money back'] },
            },
            { name: 'retrieve', duration_ms: 30, input_count: 2, output_count: 5, detail: {} },
            { name: 'cite', duration_ms: 0, input_count: 1, output_count: 1, detail: {} },
          ],
        },
      }),
    );
    renderPlayground();
    fireEvent.click(screen.getByRole('button', { name: 'Tuning' }));
    await screen.findByLabelText('Policies');
    await runSearch();

    expect(await screen.findByText('money back')).toBeInTheDocument();
    expect(screen.getByTestId('stage-trace')).toHaveTextContent('Rewrote the question · 1 → 2');
    expect(
      screen.getByText('Policies was unreachable, so its results are missing.'),
    ).toBeInTheDocument();
  });
});

describe('SearchPlayground — restricted bases', () => {
  it('asks who to search as, and sends it', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ restricted: true }));
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'salaries' } });
    expect(screen.getByRole('button', { name: 'Search' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Search as'), { target: { value: 'alice' } });
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    await waitFor(() => expect(searchMock).toHaveBeenCalled());
    expect(searchMock.mock.calls[0][1].principal).toBe('alice');
  });
});

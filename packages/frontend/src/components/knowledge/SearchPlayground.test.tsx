/**
 * P1.3 playground tests. The behaviour worth pinning is what the card *claims*:
 * that it searches the way an agent would, that the tuning controls reach the
 * request, and that the two easily-misread numbers (match %, explain ranks) say
 * what they mean.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { KnowledgeBase, KnowledgeSearchResult, SearchChunk } from '../../lib/knowledge';
import { readRecent, rememberRecent, SearchPlayground } from './SearchPlayground';

const KB_ID = '01980000-0000-7000-8000-000000000001';

vi.mock('../../lib/knowledge', async () => {
  const actual = await vi.importActual<typeof import('../../lib/knowledge')>('../../lib/knowledge');
  return {
    ...actual,
    searchKnowledgeBase: vi.fn(),
    listKnowledgeBases: vi.fn(async () => ({ items: [] })),
  };
});

const { listKnowledgeBases, searchKnowledgeBase } = await import('../../lib/knowledge');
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

const applyMock = vi.fn();
const showDocumentsMock = vi.fn();
const openDocumentMock = vi.fn();

/** An editor by default (4.5: `canManage`), since most tests are about what
 *  tuning sends; the viewer tests say so. */
function renderPlayground(base: KnowledgeBase = kb(), { canManage = true } = {}) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SearchPlayground
        kb={base}
        canManage={canManage}
        onApply={applyMock}
        onShowDocuments={showDocumentsMock}
        onOpenDocument={openDocumentMock}
      />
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
  it('compares the same question searched another way (4.8)', async () => {
    // Radix Select reaches for pointer capture and scrolling, which jsdom lacks.
    Object.assign(Element.prototype, {
      hasPointerCapture: () => false,
      releasePointerCapture: () => undefined,
      scrollIntoView: () => undefined,
    });
    searchMock.mockResolvedValue(result());
    renderPlayground();
    fireEvent.pointerDown(screen.getByRole('combobox', { name: 'Compare with' }), {
      button: 0,
      pointerType: 'mouse',
    });
    // Only ways that differ from how it already searches: this base is hybrid
    // and not re-ranked, so neither is offered as the second column.
    expect(await screen.findByRole('option', { name: 'Keywords only' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /^Hybrid/ })).toBeNull();
    expect(screen.queryByRole('option', { name: 'Not re-ranked' })).toBeNull();
    fireEvent.click(screen.getByRole('option', { name: 'Re-ranked' }));
    await runSearch();
    await waitFor(() => expect(searchMock).toHaveBeenCalledTimes(2));
    expect(searchMock.mock.calls[0][1]).not.toHaveProperty('rerank');
    expect(searchMock.mock.calls[1][1]).toMatchObject({ query: 'refunds', rerank: true });
    expect(await screen.findByTestId('compare-results')).toBeInTheDocument();
  });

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

  it('searches exactly as an agent would when nothing is tuned (4.5)', async () => {
    // Sending the base's settings back as overrides would bypass its query
    // pipeline and freeze them at mount; sending nothing lets the server apply
    // them, as it does for an agent.
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_top_k: 7, retriever_mode: 'hybrid' }));
    expect(screen.getByLabelText('Results')).toHaveValue(7);
    await runSearch();
    const body = searchMock.mock.calls[0][1];
    expect(body).toMatchObject({ query: 'refunds', explain: false });
    for (const key of ['mode', 'k', 'threshold', 'alpha', 'filters', 'rerank', 'no_floor']) {
      expect(body).not.toHaveProperty(key);
    }
  });

  it('sends tuned parameters, including the balance, from the tuning row', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    fireEvent.change(screen.getByLabelText('Results'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '0.01' } });
    fireEvent.click(screen.getByLabelText('Show why each result matched'));
    await runSearch();
    expect(searchMock.mock.calls[0][1]).toMatchObject({
      k: 3,
      threshold: 0.01,
      explain: true,
    });
    // Untouched, so the base's own balance applies.
    expect(searchMock.mock.calls[0][1]).not.toHaveProperty('alpha');
  });

  it('shows the balance slider only for hybrid, and sends no balance otherwise', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_mode: 'dense' }));
    // Only hybrid fuses two lists, so a balance in dense/keyword mode would be
    // a setting with nowhere to apply.
    expect(screen.queryByLabelText('Keywords to Meaning')).not.toBeInTheDocument();
    await runSearch();
    expect(searchMock.mock.calls[0][1].alpha).toBeUndefined();
  });

  it('shows the KB’s own filters, and leaves them to the server (P4.2, 4.5)', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_filters: { country: 'LK' } }));
    expect(screen.getByLabelText('Field')).toHaveTextContent('country');
    await runSearch();
    expect(searchMock.mock.calls[0][1].filters).toBeUndefined();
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
    fireEvent.click(screen.getByLabelText('Remove filter country'));
    await runSearch();
    // Replace, or the server would merge the removed filter straight back.
    expect(searchMock.mock.calls[0][1]).toMatchObject({ filters: {}, filters_mode: 'replace' });
  });

  it('shows the balance slider for hybrid', () => {
    renderPlayground(kb({ retriever_mode: 'hybrid' }));
    expect(screen.getByLabelText('Keywords to Meaning')).toBeInTheDocument();
  });

  it('leads with the match verdict, and keeps the raw score for the explain view (journey review)', async () => {
    // "% of top" scored every first result as perfect, a passage that answered
    // nothing included. Whether anything matched is the server's verdict now.
    searchMock.mockResolvedValue(
      result({
        chunks: [
          chunk({ id: 'a', score: 0.04, text: 'best' }),
          chunk({ id: 'b', score: 0.02, text: 'half as good' }),
        ],
        match: {
          strength: 'strong',
          reason: 'close_in_meaning',
          meaning: 0.67,
          floor: 0.55,
          shared_words: 1,
        },
      }),
    );
    renderPlayground();
    await runSearch();
    expect(await screen.findByTestId('match-strong')).toHaveTextContent('close in meaning');
    expect(screen.queryByText(/% of top/)).toBeNull();
    expect(screen.queryByText(/score 0\.040/)).toBeNull();
    // Never "confidence": the number cannot support that reading.
    expect(screen.queryByText(/confidence/i)).not.toBeInTheDocument();
    // 4.5: the raw score, which is what the floor is set in, in the explain view.
    fireEvent.click(screen.getByLabelText('Show why each result matched'));
    await runSearch();
    expect(await screen.findByText(/score 0\.040/)).toBeInTheDocument();
  });

  it('says plainly when nothing matches strongly (journey review)', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [chunk({ id: 'a', score: 0.017, text: 'Alcohol, fines, and first-class travel.' })],
        match: {
          strength: 'weak',
          reason: 'not_close',
          meaning: 0.46,
          floor: 0.55,
          shared_words: 0,
        },
      }),
    );
    renderPlayground();
    await runSearch('where can I park my car?');
    const notice = await screen.findByTestId('match-weak');
    expect(notice).toHaveTextContent('No strong match');
    expect(notice).toHaveTextContent('0.46 in meaning, under the 0.55');
    // The passages still show: they are what an agent would get.
    expect(screen.getByText(/first-class travel/)).toBeInTheDocument();
  });

  it('renders explain bars from the ranks and names an absent rank', async () => {
    searchMock.mockResolvedValue(
      result({
        chunks: [chunk({ id: 'a', dense_rank: 2, keyword_rank: null })],
      }),
    );
    renderPlayground();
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

  it('says the floor emptied the results, and offers to search without it (4.5)', async () => {
    const empty = result({ chunks: [] });
    searchMock.mockResolvedValue({
      ...empty,
      used: {
        ...empty.used,
        stages: [
          { name: 'threshold', duration_ms: 0, input_count: 4, output_count: 0, detail: {} },
        ],
      },
    });
    renderPlayground(kb({ retriever_min_score: 0.5 }));
    await runSearch();
    expect(await screen.findByTestId('search-empty')).toHaveTextContent(
      'The relevance floor of 0.5 removed 4 results.',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Search without the floor' }));
    expect(screen.getByText('Testing unsaved settings')).toBeInTheDocument();
  });

  it('says up front there is nothing to search yet, and does not search (4.5)', async () => {
    renderPlayground(kb({ document_count: 0 }));
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'refunds' } });
    expect(screen.getByRole('button', { name: 'Search' })).toBeDisabled();
    expect(searchMock).not.toHaveBeenCalled();
    expect(screen.getByTestId('search-empty')).toHaveTextContent(
      'This knowledge base has no documents yet.',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Add some' }));
    expect(showDocumentsMock).toHaveBeenCalled();
  });

  it('says when documents are still being indexed (4.5)', async () => {
    searchMock.mockResolvedValue(result({ chunks: [] }));
    renderPlayground(kb({ active_document_count: 3 }));
    await runSearch();
    expect(await screen.findByTestId('search-empty')).toHaveTextContent(
      '3 documents are still being indexed',
    );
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

  // -- P4.3: metadata as a citation --------------------------------------------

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
    await screen.findByText(/^1\./);
    expect(screen.queryByText(/upload/)).toBeNull();
  });

  // -- P5.2: re-ranking ---------------------------------------------------------

  it('shows re-ranking on for a KB that has it configured, and inherits it', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ rerank_profile: 'reranker' }));
    expect(screen.getByLabelText('Re-rank the results')).toBeChecked();
    await runSearch();
    expect(searchMock.mock.calls[0][1].rerank).toBeUndefined();
  });

  it('sends re-ranking only once it is switched for this test', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
    expect(screen.getByLabelText('Re-rank the results')).not.toBeChecked();
    fireEvent.click(screen.getByLabelText('Re-rank the results'));
    await runSearch();
    expect(searchMock.mock.calls[0][1].rerank).toBe(true);
  });

  it('turns re-ranking on from the tuning row', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground();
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

  it('offers surrounding text as an amount, not a radius (P3.2)', async () => {
    renderPlayground();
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
    expect(screen.queryByText(/^0% of top/)).toBeNull();
    // And the numbering counts matches only, so the one hit is still "1.".
    expect(screen.getByText(/^1\./)).toBeInTheDocument();
  });

  it('says so when hybrid ran as meaning-only', async () => {
    // P8.2 (D-K12): keyed off the store's declared capability, so it holds for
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


describe('SearchPlayground — the retrieval engine on show (knowledge-plugins F3)', () => {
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
    await screen.findByLabelText('Policies');
    await runSearch();

    expect(await screen.findByText('money back')).toBeInTheDocument();
    expect(screen.getByTestId('stage-trace')).toHaveTextContent('Rewrote the question · 1 → 2');
    expect(
      screen.getByText('Policies was unreachable, so its results are missing.'),
    ).toBeInTheDocument();
  });
});

describe('SearchPlayground — restricted bases (knowledge-plugins G2)', () => {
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

  // -- 4.5: an honest playground ---------------------------------------------

  it('folds all but mode and results, and counts what it folds that changed (journey review)', async () => {
    renderPlayground();
    const fold = screen.getByText('More tuning').closest('details')!;
    expect(fold.open).toBe(false);
    // Mode and results stay outside the fold; the rest is inside it.
    expect(fold.contains(screen.getByLabelText('Results'))).toBe(false);
    expect(fold.contains(screen.getByLabelText('Relevance floor'))).toBe(true);
    expect(fold.contains(screen.getByLabelText('Show why each result matched'))).toBe(true);
    expect(screen.queryByTestId('more-tuning-changed')).toBeNull();

    fireEvent.click(screen.getByLabelText('Show why each result matched'));
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '0.2' } });
    expect(screen.getByTestId('more-tuning-changed')).toHaveTextContent('2 changed');
  });

  it('marks tuned searches, and resets back to the base', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_top_k: 5 }));
    expect(screen.queryByText('Testing unsaved settings')).toBeNull();
    fireEvent.change(screen.getByLabelText('Results'), { target: { value: '9' } });
    expect(screen.getByText('Testing unsaved settings')).toBeInTheDocument();
    expect(screen.getByText(/Changed for this test/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    expect(screen.queryByText('Testing unsaved settings')).toBeNull();
    expect(screen.getByLabelText('Results')).toHaveValue(5);
  });

  it('hands the tuning to Settings with Apply', async () => {
    renderPlayground();
    fireEvent.change(screen.getByLabelText('Results'), { target: { value: '9' } });
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '0.2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply to knowledge base' }));
    expect(applyMock).toHaveBeenCalledWith({ k: 9, threshold: 0.2 });
  });

  it('clearing a floor the base has means "no floor", for an editor', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_min_score: 0.3 }));
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '' } });
    await runSearch();
    expect(searchMock.mock.calls[0][1]).toMatchObject({ no_floor: true });
    expect(searchMock.mock.calls[0][1]).not.toHaveProperty('threshold');
  });

  it('keeps a viewer inside the base’s scoping', async () => {
    searchMock.mockResolvedValue(result());
    renderPlayground(kb({ retriever_filters: { country: 'LK' }, retriever_min_score: 0.3 }), {
      canManage: false,
    });
    // The filters are shown, not editable, and there is no Apply.
    expect(screen.getByText('country = LK')).toBeInTheDocument();
    expect(screen.queryByLabelText('Field')).toBeNull();
    fireEvent.change(screen.getByLabelText('Relevance floor'), { target: { value: '' } });
    expect(screen.queryByText('Testing unsaved settings')).toBeNull();
    await runSearch();
    expect(searchMock.mock.calls[0][1]).not.toHaveProperty('no_floor');
  });

  it('asks only an editor who to search as', () => {
    renderPlayground(kb({ restricted: true }), { canManage: false });
    expect(screen.queryByLabelText('Search as')).toBeNull();
    expect(screen.getByText(/Only someone who can change it can test it/)).toBeInTheDocument();
  });

  it('turns an error code into what to do about it', async () => {
    const { ApiError } = await import('../../lib/api');
    searchMock.mockRejectedValue(
      new ApiError(503, { code: 'store_unavailable', message: 'qdrant: connection refused' }),
    );
    renderPlayground();
    await runSearch();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Couldn’t reach the vector store. Check its connection in Settings, then try again.',
    );
  });

  it('opens a result in its document (4.3)', async () => {
    searchMock.mockResolvedValue(result({ chunks: [chunk({ id: 'hit', document_id: 'doc-7' })] }));
    renderPlayground();
    await runSearch();
    fireEvent.click(await screen.findByRole('button', { name: 'Open in document' }));
    expect(openDocumentMock).toHaveBeenCalledWith('doc-7', 'hit');
  });

  it('sends a token budget, and remembers the question for next time (4.6, 4.7)', async () => {
    window.localStorage.clear();
    searchMock.mockResolvedValue(result());
    renderPlayground();
    fireEvent.change(screen.getByLabelText('Token budget'), { target: { value: '4000' } });
    await runSearch('refund window');
    expect(searchMock.mock.calls[0][1]).toMatchObject({ token_budget: 4000 });
    expect(searchMock.mock.calls[0][1].transforms).toBeUndefined();
    expect(searchMock.mock.calls[0][1].max_rounds).toBeUndefined();
    const recent = await screen.findByRole('button', { name: 'refund window' });
    expect(recent.closest('[aria-label="Recent questions"]')).not.toBeNull();
    expect(readRecent(kb().id)).toEqual(['refund window']);
  });

  it('keeps recent questions newest first, once each, and survives a bad store', () => {
    window.localStorage.clear();
    rememberRecent('kb-x', 'a');
    rememberRecent('kb-x', 'b');
    expect(rememberRecent('kb-x', 'a')).toEqual(['a', 'b']);
    window.localStorage.setItem('tamtree.kb.kb-x.recent-questions', '{not json');
    expect(readRecent('kb-x')).toEqual([]);
  });
});

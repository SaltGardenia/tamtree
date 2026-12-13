/**
 * Knowledge indexing 4.4, 4.6 and 4.7: the splitting preview, the answer
 * preview and the test-question panel, each against a stubbed API.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { KbDocument } from '../../lib/knowledge';
import { ToastProvider } from '../ui';
import { AnswerPreview } from './AnswerPreview';
import { SplitPreview } from './SplitPreview';
import { compareLabel, TestSetPanel } from './TestSetPanel';

const KB = 'kb-1';

const doc = (overrides: Partial<KbDocument> = {}): KbDocument => ({
  id: 'doc-1',
  kb_id: KB,
  source_kind: 'upload',
  uri: 'handbook.md',
  title: 'Handbook',
  tags: [],
  mime_type: 'text/markdown',
  status: 'ready',
  error: '',
  chunk_count: 4,
  ingest_stage: '',
  warning: '',
  parent_document_id: null,
  source_version: null,
  run_id: null,
  created_at: '2026-12-12T00:00:00Z',
  updated_at: '2026-12-12T00:00:00Z',
  ...overrides,
});

function stub(routes: Record<string, unknown>) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    const key = Object.keys(routes).find((route) => url.includes(route));
    return Promise.resolve(
      new Response(JSON.stringify(key ? routes[key] : { items: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>{node}</ToastProvider>
    </QueryClientProvider>,
  );
}

const body = (fetchMock: ReturnType<typeof vi.fn>, route: string) => {
  const call = fetchMock.mock.calls.find(([u]) => String(u).includes(route));
  return call ? JSON.parse(String((call[1] as RequestInit).body)) : undefined;
};

afterEach(() => vi.unstubAllGlobals());

describe('SplitPreview (4.4)', () => {
  it('splits a kept upload with the settings on screen and shows the pieces', async () => {
    const fetchMock = stub({
      '/split-preview': {
        pieces: [{ ord: 0, text: 'Leave is 25 days.', tokens: 6, headings_path: ['Handbook', 'Leave'], page: null }],
        total_pieces: 3,
        total_tokens: 40,
        strategy: 'fixed',
        target_tokens: 200,
        overlap_pct: 10,
        warnings: ['This knowledge base reads or splits documents with its own pipeline step.'],
      },
    });
    mount(
      <SplitPreview
        kbId={KB}
        documents={[doc(), doc({ id: 'url-1', source_kind: 'url' })]}
        settings={{ chunk_strategy: 'fixed', chunk_target_tokens: 200 }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }));
    expect(await screen.findByText(/3 pieces, about 40 tokens \(showing the first 1\)/)).toBeInTheDocument();
    expect(screen.getByText(/Handbook › Leave/)).toBeInTheDocument();
    expect(screen.getByText(/its own pipeline step/)).toBeInTheDocument();
    expect(body(fetchMock, '/split-preview')).toEqual({
      chunk_strategy: 'fixed',
      chunk_target_tokens: 200,
      document_id: 'doc-1',
    });
  });

  it('asks for a sample when the base has no upload to read back', () => {
    stub({});
    mount(<SplitPreview kbId={KB} documents={[doc({ source_kind: 'url' })]} settings={{}} />);
    expect(screen.getByRole('button', { name: 'Choose file' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Preview' })).toBeDisabled();
  });
});

describe('AnswerPreview (4.6)', () => {
  it('sends the search as run, with the chosen model, and marks what it cites', async () => {
    const fetchMock = stub({
      '/api/models': { items: [] },
      '/answer': {
        answer: 'Leave is 25 days [2]. Nothing about [7].',
        citations: [
          { n: 2, chunk_id: 'c2', document_id: 'd2', document_title: 'Handbook', text: 'Leave is 25 days.' },
        ],
        passages: 3,
        search: { chunks: [], used: {} },
      },
    });
    mount(<AnswerPreview kbId={KB} request={() => ({ query: 'leave', mode: 'dense' })} />);
    fireEvent.click(screen.getByRole('button', { name: 'Answer' }));
    const answer = await screen.findByTestId('answer');
    expect(within(answer).getByText('Handbook')).toBeInTheDocument();
    expect(answer.querySelector('sup')?.textContent).toBe('[2]');
    expect(answer.textContent).toContain('Nothing about [7]');
    expect(within(answer).getByText(/From 3 passages/)).toBeInTheDocument();
    expect(body(fetchMock, '/answer')).toEqual({ query: 'leave', mode: 'dense', profile: '' });
  });
});

describe('TestSetPanel (4.7)', () => {
  const questions = {
    items: [
      { id: 'q1', question: 'How much leave?', expected_document_id: 'doc-1', expected_document_title: 'Handbook', created_at: '' },
      { id: 'q2', question: 'Where is the office?', expected_document_id: null, expected_document_title: '', created_at: '' },
    ],
  };

  it('runs the set as configured and beside a second configuration', async () => {
    const fetchMock = stub({
      '/test-questions/run': {
        runs: [
          { label: 'As configured', k: 5, scored: 1, hit_rate: 1, recall_at_k: 1, results: [{ question_id: 'q1', rank: 1 }] },
          { label: 'Keywords only', k: 5, scored: 1, hit_rate: 0, recall_at_k: 0, results: [{ question_id: 'q1', rank: null }] },
        ],
      },
      '/test-questions': questions,
    });
    mount(<TestSetPanel kbId={KB} documents={[doc()]} canManage />);
    expect(await screen.findByText('How much leave?')).toBeInTheDocument();
    expect(compareLabel('keyword', '__off__')).toBe('Keywords only');
    expect(compareLabel('__off__', 'on')).toBe('Re-ranked');

    fireEvent.click(screen.getByRole('button', { name: 'Run test set' }));
    const summary = await screen.findByTestId('test-run-summary');
    expect(summary.textContent).toContain('As configured: top result 100%, in the top 5 100%');
    expect(screen.getByText('#1')).toBeInTheDocument();
    expect(body(fetchMock, '/test-questions/run')).toEqual({ configs: [{ label: 'As configured' }] });
  });

  it('marks the right document found by a weak match, which counts as a miss (journey review)', async () => {
    stub({
      '/test-questions/run': {
        runs: [
          {
            label: 'As configured',
            k: 5,
            scored: 1,
            hit_rate: 0,
            recall_at_k: 0,
            results: [{ question_id: 'q1', rank: 1, match: 'weak' }],
          },
        ],
      },
      '/test-questions': questions,
    });
    mount(<TestSetPanel kbId={KB} documents={[doc()]} canManage />);
    await screen.findByText('How much leave?');
    fireEvent.click(screen.getByRole('button', { name: 'Run test set' }));
    const weak = await screen.findByText('#1 · weak');
    expect(weak).toHaveAttribute('title', expect.stringContaining('counts as a miss'));
  });

  it('keeps a drafted question with the document it was drawn from', async () => {
    const fetchMock = stub({
      '/golden-set': { cases: [{ name: 'c1', input: 'What is the refund window?', source_document_id: 'doc-1' }] },
      '/test-questions': { items: [] },
    });
    mount(<TestSetPanel kbId={KB} documents={[doc()]} canManage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Draft questions' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Keep' }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([u, init]) =>
            String(u).endsWith('/test-questions') && (init as RequestInit)?.method === 'POST',
        ),
      ).toBe(true),
    );
    const posted = fetchMock.mock.calls.find(
      ([u, init]) => String(u).endsWith('/test-questions') && (init as RequestInit)?.method === 'POST',
    );
    expect(JSON.parse(String((posted![1] as RequestInit).body))).toEqual({
      question: 'What is the refund window?',
      expected_document_id: 'doc-1',
    });
  });

  it('shows a viewer the questions without the controls', async () => {
    stub({ '/test-questions': questions });
    mount(<TestSetPanel kbId={KB} documents={[doc()]} canManage={false} />);
    expect(await screen.findByText('How much leave?')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Run test set' })).toBeNull();
    expect(screen.queryByLabelText('New test question')).toBeNull();
  });
});

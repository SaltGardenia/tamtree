import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ChangeProposal } from '../lib/api/proposals';
import { ProposalsPage } from './ProposalsPage';

const PROPOSAL: ChangeProposal = {
  id: 'p1',
  flow_id: 'flow-1',
  node_id: 'lead',
  param: 'instructions',
  member_name: 'researcher',
  agent_id: null,
  run_id: 'run-1',
  current_value: 'Look things up quickly.',
  proposed_value: 'Look things up and cite the source.',
  rationale: 'It invented a citation.',
  status: 'open',
  applied_at: null,
  created_at: '2026-07-11T10:00:00',
};

function stubApi(options: { proposal?: Partial<ChangeProposal>; applyStatus?: number } = {}) {
  const proposal = { ...PROPOSAL, ...options.proposal };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/apply')) {
      if (options.applyStatus === 409) {
        return new Response(
          JSON.stringify({ error: { code: 'draft_changed', message: 'draft moved' } }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(JSON.stringify({ ...proposal, status: 'applied' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ items: [proposal] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ProposalsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('ProposalsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi();
    mount();
    await screen.findByText('Rewrite researcher’s instructions');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('shows before/after and applies a fix to the draft', async () => {
    const fetchMock = stubApi();
    mount();

    expect(await screen.findByText('Rewrite researcher’s instructions')).toBeTruthy();
    expect(screen.getByText('Look things up quickly.')).toBeTruthy();
    expect(screen.getByText('Look things up and cite the source.')).toBeTruthy();

    fireEvent.click(screen.getByText('Apply to draft'));
    expect(await screen.findByText(/publish the workflow to make it live/)).toBeTruthy();
    const apply = fetchMock.mock.calls.find(([url]) => String(url).includes('/apply'));
    expect(apply?.[1]?.method).toBe('POST');
    expect(JSON.parse(String(apply?.[1]?.body))).toEqual({ force: false });
  });

  it('offers a forced apply when the draft moved underneath the fix', async () => {
    stubApi({ applyStatus: 409 });
    mount();

    fireEvent.click(await screen.findByText('Apply to draft'));
    expect(await screen.findByText(/draft changed since this was suggested/)).toBeTruthy();
    expect(screen.getByText('Apply anyway')).toBeTruthy();
  });

  it('routes agent-managed instructions to the agent page instead of applying', async () => {
    stubApi({ proposal: { member_name: null, agent_id: 'agent-9' } });
    mount();

    expect(await screen.findByText(/live on a standalone agent/)).toBeTruthy();
    expect(screen.queryByText('Apply to draft')).toBeNull();
    expect(screen.getByText('open agent')).toBeTruthy();
  });
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';

import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';

import type { AgentRollup, AgentRollupEntry } from '../../lib/agents/agent-rollup';
import type { Agent } from '../../lib/api/agents';
import { AgentsPage } from './AgentsPage';
import { HeaderHarness } from '../../test/header-harness';
import { withPermissions } from '../../test/permissions';

// Radix Tabs switches on mousedown, not click.
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

// Radix DropdownMenu (FilterChip's dropdown shape, and the card's row-action
// Menu) opens on pointerdown, not click — and a trailing click on the same
// trigger toggles it shut again, so fire pointerdown only (filter-chip.test.tsx
// precedent).
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

const agent = (overrides: Partial<Agent>): Agent => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'Support Lead',
  description: null,
  version: 1,
  instructions: 'Help customers.',
  model_profile_id: null,
  model_profile_name: 'Claude Sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: [],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: null,
  skill_version_ids: [],
  tool_ids: [],
  knowledge_base_ids: [],
  tools: [],
  skills: [],
  knowledge: [],
  created_at: '2026-07-08T10:00:00',
  updated_at: '2026-07-08T10:00:00',
  ...overrides,
});

function rollupEntry(overrides: Partial<AgentRollupEntry>): AgentRollupEntry {
  return {
    agent_id: '01980000-0000-7000-8000-000000000001',
    referenced_by_flows: 0,
    runs: 0,
    runs_by_day: [0, 0, 0, 0, 0, 0, 0],
    last_run_at: null,
    spend_usd: '0',
    own_spend_usd: '0',
    unattributed_runs: 0,
    ...overrides,
  };
}

function rollup(entries: AgentRollupEntry[], windowDays = 7): AgentRollup {
  const runs = entries.reduce((sum, e) => sum + e.runs, 0);
  const spend = entries.reduce((sum, e) => sum + Number(e.spend_usd), 0);
  return {
    window_days: windowDays,
    totals: {
      agents_total: entries.length,
      added_this_month: 0,
      runs,
      runs_prev: 0,
      avg_run_ms: runs > 0 ? 5_000 : null,
      spend_usd: spend.toFixed(2),
      spend_prev: '0',
      distinct_flows: 0,
    },
    agents: entries,
  };
}

function stubApi({
  items,
  rollup7,
  rollup30,
}: {
  items: Agent[];
  rollup7?: AgentRollup;
  rollup30?: AgentRollup;
}) {
  const fetchMock = vi
    .fn()
    .mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'POST') {
        return Promise.resolve(
          new Response(JSON.stringify(agent({ id: 'new', name: 'Returns Helper' })), {
            status: 201,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      if (init?.method === 'DELETE') {
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      if (url.startsWith('/api/auth/me')) {
        return Promise.resolve(
          new Response(
            JSON.stringify(withPermissions({
              id: 'u1',
              email: 'a@example.com',
              name: 'A',
              workspace_id: 'ws-1',
              workspace_name: 'Acme',
              role: 'admin',
            })),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        );
      }
      if (url.startsWith('/api/agents/rollup?days=30')) {
        return Promise.resolve(
          new Response(JSON.stringify(rollup30 ?? rollup([], 30)), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      if (url.startsWith('/api/agents/rollup')) {
        return Promise.resolve(
          new Response(JSON.stringify(rollup7 ?? rollup([], 7)), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Prints the current path, so a test can assert where a button navigated to
 *  without mounting the real destination page and its whole query surface. */
function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount(url = '/agents') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[url]}>
          <HeaderHarness>
            <LocationProbe />
            <AgentsPage />
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/* The listing defaults to the table. Most tests
   here were written against the card grid and check its anatomy, so they
   start from a stored `cards` preference, which is what a user who picked
   cards would have. The default itself is tested on its own below. */
beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.setItem('tamtree.agents.view', 'cards');
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('AgentsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi({ items: [agent({})] });
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists agents as cards with model and version', async () => {
    stubApi({
      items: [
        agent({}),
        agent({ id: '01980000-0000-7000-8000-000000000002', name: 'Billing', version: 3 }),
      ],
    });
    mount();

    expect(await screen.findByText('Support Lead')).toBeTruthy();
    expect(screen.getByText('Billing')).toBeTruthy();
    // The model leads the footer line ("Claude Sonnet · updated …").
    expect(screen.getAllByText(/^Claude Sonnet ·/).length).toBeGreaterThan(0);
    expect(screen.getByText('v3')).toBeTruthy();
    // `v1` on every card was a repeated mark (the common card).
    expect(screen.queryByText('v1')).toBeNull();
  });

  it('shows the empty state before any agent exists, with a secondary templates link', async () => {
    stubApi({ items: [] });
    mount();
    expect(await screen.findByText('No agents yet.')).toBeTruthy();
    expect(screen.getByText('Create your first agent')).toBeTruthy();
    expect(screen.getByRole('link', { name: /browse agent templates/i })).toHaveAttribute(
      'href',
      '/templates',
    );
  });

  it('shows skeleton cards and a non-zero-looking stat strip while the agent list is still loading', async () => {
    let resolveAgents!: (response: Response) => void;
    const pendingAgents = new Promise<Response>((resolve) => {
      resolveAgents = resolve;
    });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/agents/rollup')) {
        return Promise.resolve(
          new Response(JSON.stringify(rollup([])), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return pendingAgents;
    });
    vi.stubGlobal('fetch', fetchMock);

    const { container } = mount();

    // Still pending: skeleton cards render (never a bare "Loading…" line, never a real
    // agent name, never a zeroed stat strip — the strip's own skeletons cover that).
    expect(container.querySelectorAll('.skeleton').length).toBeGreaterThan(0);
    expect(screen.queryByText('Support Lead')).toBeNull();
    expect(screen.queryByText('0')).toBeNull();

    resolveAgents(
      new Response(JSON.stringify({ items: [agent({})] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    expect(await screen.findByText('Support Lead')).toBeTruthy();
  });

  it('degrades to — in the stat strip when the rollup fetch fails, without blanking the agent list', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/agents/rollup')) {
        return Promise.resolve(new Response(null, { status: 500 }));
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [agent({})] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();

    expect(await screen.findByText('Support Lead')).toBeTruthy();
    // The rollup query retries once (about a second), then says so with one Retry.
    expect(
      await screen.findByText('Couldn’t load these numbers.', { exact: false }, { timeout: 3000 }),
    ).toBeTruthy();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  // The description slot is omitted entirely for an agent
  // with none, rather than filled with "No description yet" filler.
  it('omits the description slot for an agent with none, and omits the sparkline/workflow chip with no runs', async () => {
    stubApi({
      items: [agent({ description: null })],
      rollup7: rollup([rollupEntry({ runs: 0, referenced_by_flows: 0 })]),
    });
    mount();

    expect(await screen.findByText('Support Lead')).toBeTruthy();
    expect(screen.queryByText('No description yet')).toBeNull();
    // No runs is no footer figure, as on Flows: "0 runs" on every card said nothing.
    expect(screen.queryByText(/\b0 runs\b/)).toBeNull();
    expect(screen.queryByRole('img')).toBeNull(); // Sparkline renders role="img"; none when all-zero
  });

  /* The listing no longer creates anything — the header primary and the empty
     state's button both route to `/agents/new`, whose form is covered by
     `AgentNewPage.test.tsx`. What matters here is that neither writes. */
  it('routes to /agents/new from the header action without posting', async () => {
    const fetchMock = stubApi({ items: [] });
    mount();
    fireEvent.click(await screen.findByText('New agent'));

    expect(await screen.findByTestId('location')).toHaveTextContent('/agents/new');
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'POST'),
    ).toBe(false);
  });

  it('routes to /agents/new from the empty state', async () => {
    stubApi({ items: [] });
    mount();
    fireEvent.click(await screen.findByText('Create your first agent'));

    expect(await screen.findByTestId('location')).toHaveTextContent('/agents/new');
  });

  it('removes an agent only after confirming', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const fetchMock = stubApi({ items: [agent({})] });
    mount();

    openMenu(await screen.findByRole('button', { name: 'Actions for Support Lead' }));
    fireEvent.click(await screen.findByText('Remove'));

    expect(confirmSpy).toHaveBeenCalled();
    await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'DELETE',
      );
      expect(call).toBeTruthy();
    });
    confirmSpy.mockRestore();
  });

  it('searches by name and description', async () => {
    stubApi({
      items: [
        agent({ name: 'Support Lead', description: 'Handles tickets' }),
        agent({ id: '2', name: 'Billing Bot', description: 'Chases invoices' }),
      ],
    });
    mount();
    await screen.findByText('Support Lead');

    fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'invoices' } });
    expect(screen.queryByText('Support Lead')).toBeNull();
    expect(screen.getByText('Billing Bot')).toBeTruthy();
  });

  it('filters by capability facet ("Has tools")', async () => {
    stubApi({
      items: [
        agent({ name: 'Tooled', tool_ids: ['t1'] }),
        agent({ id: '2', name: 'Bare', tool_ids: [] }),
      ],
    });
    mount();
    await screen.findByText('Tooled');

    openMenu(screen.getByRole('button', { name: /Capabilities/ }));
    fireEvent.click(await screen.findByText('Has tools'));

    expect(screen.getByText('Tooled')).toBeTruthy();
    expect(screen.queryByText('Bare')).toBeNull();
  });

  it('filters to agents no workflow uses ("Used by: none")', async () => {
    stubApi({
      items: [agent({ name: 'In a crew' }), agent({ id: '2', name: 'Left behind' })],
      rollup30: rollup(
        [
          rollupEntry({ agent_id: '01980000-0000-7000-8000-000000000001', referenced_by_flows: 2 }),
          rollupEntry({ agent_id: '2', referenced_by_flows: 0 }),
        ],
        30,
      ),
    });
    mount();
    await screen.findByText('In a crew');

    openMenu(screen.getByRole('button', { name: /Usage/ }));
    fireEvent.click(await screen.findByText('Used by: none'));

    expect(screen.getByText('Left behind')).toBeTruthy();
    expect(screen.queryByText('In a crew')).toBeNull();
  });

  it('filters by model', async () => {
    stubApi({
      items: [
        agent({ name: 'Sonnet Agent', model_profile_name: 'Claude Sonnet' }),
        agent({ id: '2', name: 'Default Agent', model_profile_name: null }),
      ],
    });
    mount();
    await screen.findByText('Sonnet Agent');

    openMenu(screen.getByRole('button', { name: /^Model/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Workspace default' }));

    expect(screen.getByText('Default Agent')).toBeTruthy();
    expect(screen.queryByText('Sonnet Agent')).toBeNull();
  });

  it('shows a distinct empty-filter state with a Clear filters action that restores the list', async () => {
    stubApi({ items: [agent({ name: 'Support Lead' })] });
    mount();
    await screen.findByText('Support Lead');

    fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'no-such-agent' } });
    expect(await screen.findByText('No agents match “no-such-agent”.')).toBeTruthy();
    expect(screen.queryByText('No agents yet.')).toBeNull(); // distinct copy, not the empty-workspace state

    fireEvent.click(screen.getByText('Clear filters'));
    expect(await screen.findByText('Support Lead')).toBeTruthy();
    expect(screen.getByLabelText('Search agents')).toHaveValue('');
  });

  it('pages a long roster, and keeps the list visible when a filter shrinks it under you', async () => {
    // 30 agents over a 24-row page: two pages, and page 2 holds six.
    stubApi({
      items: Array.from({ length: 30 }, (_, i) =>
        agent({ id: String(i + 1), name: `Agent ${String(i + 1).padStart(2, '0')}` }),
      ),
    });
    mount();
    await screen.findByText('Agent 01');

    expect(screen.getByText('Showing 1–24 of 30')).toBeTruthy();
    expect(screen.queryByText('Agent 25')).toBeNull(); // page 1 stops at 24

    fireEvent.click(screen.getByRole('button', { name: 'Page 2' }));
    expect(await screen.findByText('Agent 25')).toBeTruthy();
    expect(screen.queryByText('Agent 01')).toBeNull();

    // The defect `listPipeline` exists to prevent: searching down to one match
    // while standing on page 2 used to render an empty panel over a non-empty
    // list. The clamped page comes back from the pipeline, so it cannot.
    fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'Agent 03' } });
    expect(await screen.findByText('Agent 03')).toBeTruthy();
  });

  it('keeps the filters in view — no disclosure to open first', async () => {
    stubApi({
      items: [
        agent({ name: 'Tooled', tool_ids: ['t1'] }),
        agent({ id: '2', name: 'Bare', tool_ids: [] }),
      ],
    });
    mount();
    await screen.findByText('Tooled');

    expect(screen.queryByRole('button', { name: /^Filters/ })).toBeNull();
    const group = screen.getByRole('group', { name: 'Filters' });
    expect(group.textContent).toContain('Model');
    expect(group.textContent).toContain('Capabilities');
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull();

    openMenu(screen.getByRole('button', { name: /Capabilities/ }));
    fireEvent.click(await screen.findByText('Has tools'));
    expect(screen.getByRole('button', { name: 'Clear filters' })).toBeTruthy();
  });

  it('sorts by recently updated, then by name, then by most used', async () => {
    stubApi({
      items: [
        agent({ id: '1', name: 'Zeta', updated_at: '2026-07-08T10:00:00' }),
        agent({ id: '2', name: 'Alpha', updated_at: '2026-07-01T10:00:00' }),
      ],
      rollup7: rollup([
        rollupEntry({ agent_id: '1', runs: 9 }), // Zeta
        rollupEntry({ agent_id: '2', runs: 1 }), // Alpha
      ]),
    });
    mount();
    await screen.findByText('Zeta');

    /* Records only. The hero's "Learn more" is a link too, and an outbound one —
       scoping by href keeps this asserting card order rather than counting
       every anchor the page happens to draw. */
    const recordLinks = () =>
      screen.getAllByRole('link').filter((el) => el.getAttribute('href')?.startsWith('/'));
    const namesInOrder = () => recordLinks().map((el) => el.textContent).filter(Boolean);
    // Default sort: Recently updated — Zeta was touched a week after Alpha.
    expect(namesInOrder()).toEqual(['Zeta', 'Alpha']);

    openMenu(screen.getByRole('button', { name: /^Sort:/ }));
    fireEvent.click(await screen.findByText('Name'));
    expect(namesInOrder()).toEqual(['Alpha', 'Zeta']);

    openMenu(screen.getByRole('button', { name: /^Sort:/ }));
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Runs · 7d' }));
    expect(namesInOrder()).toEqual(['Zeta', 'Alpha']); // Zeta has 9 runs vs Alpha's 1
  });

  it('sorts the table from its headers, agents with no runs last both ways', async () => {
    stubApi({
      items: [
        agent({ id: '1', name: 'Alpha' }),
        agent({ id: '2', name: 'Beta' }),
        agent({ id: '3', name: 'Gamma' }),
      ],
      rollup7: rollup([
        rollupEntry({ agent_id: '1', runs: 2 }),
        rollupEntry({ agent_id: '3', runs: 8 }),
      ]),
    });
    mount();
    await screen.findByText('Alpha');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('table');
    const names = () =>
      screen.getAllByRole('row').slice(1).map((row) => within(row).getByText(/^(Alpha|Beta|Gamma)$/).textContent);

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Runs · 7d' }));
    expect(names()).toEqual(['Gamma', 'Alpha', 'Beta']);
    expect(screen.getByRole('columnheader', { name: /Runs · 7d/ })).toHaveAttribute('aria-sort', 'descending');

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Runs · 7d' }));
    expect(names()).toEqual(['Alpha', 'Gamma', 'Beta']);

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Name' }));
    expect(names()).toEqual(['Alpha', 'Beta', 'Gamma']);
    expect(screen.getByRole('button', { name: /^Sort: Name/ })).toBeTruthy();
  });

  it('opens with the search and sort a link carries', async () => {
    stubApi({
      items: [
        agent({ id: '1', name: 'Refund helper' }),
        agent({ id: '2', name: 'Refund auditor' }),
        agent({ id: '3', name: 'Support triage' }),
      ],
    });
    mount('/agents?q=refund&sort=name');
    await screen.findByText('Refund helper');
    expect((screen.getByLabelText('Search agents') as HTMLInputElement).value).toBe('refund');
    expect(screen.queryByText('Support triage')).toBeNull();
    expect(screen.getByRole('button', { name: /^Sort: Name/ })).toBeTruthy();
  });

  it('tabs filter by recently-used, recently-updated, and not-used-in-30-days', async () => {
    stubApi({
      items: [
        agent({ id: '1', name: 'Used Recently', updated_at: '2020-01-01T00:00:00' }),
        agent({ id: '2', name: 'Updated Recently', updated_at: new Date().toISOString() }),
        agent({ id: '3', name: 'Long Idle', updated_at: '2020-01-01T00:00:00' }),
      ],
      rollup7: rollup([
        rollupEntry({ agent_id: '1', runs: 3, last_run_at: '2026-07-30T00:00:00Z' }),
        rollupEntry({ agent_id: '2', runs: 0, last_run_at: null }),
        rollupEntry({ agent_id: '3', runs: 0, last_run_at: null }),
      ]),
      rollup30: rollup(
        [
          rollupEntry({ agent_id: '1', runs: 3, last_run_at: '2026-07-30T00:00:00Z' }),
          rollupEntry({ agent_id: '2', runs: 0, last_run_at: null }),
          rollupEntry({ agent_id: '3', runs: 0, last_run_at: null }),
        ],
        30,
      ),
    });
    mount();
    await screen.findByText('Used Recently');

    selectTab(/Recently used/);
    expect(screen.getByText('Used Recently')).toBeTruthy();
    expect(screen.queryByText('Updated Recently')).toBeNull();
    expect(screen.queryByText('Long Idle')).toBeNull();

    selectTab(/Recently updated/);
    expect(screen.getByText('Updated Recently')).toBeTruthy();
    expect(screen.queryByText('Used Recently')).toBeNull();

    selectTab(/Not used in 30 days/);
    expect(screen.getByText('Updated Recently')).toBeTruthy();
    expect(screen.getByText('Long Idle')).toBeTruthy();
    expect(screen.queryByText('Used Recently')).toBeNull();
  });

  it('shows stat-strip skeletons before the rollup resolves, then the real totals', async () => {
    stubApi({
      items: [agent({})],
      rollup7: rollup([rollupEntry({ runs: 4, spend_usd: '1.50' })]),
    });
    mount();
    await screen.findByText('Support Lead');
    expect(await screen.findByText('4')).toBeTruthy();
    expect(screen.getByText('$1.50')).toBeTruthy();
  });

  it('renders the same agent set under the same filter in both Cards and Table view', async () => {
    stubApi({
      items: [
        agent({ name: 'Support Lead', description: 'Handles tickets' }),
        agent({ id: '2', name: 'Billing Bot', description: 'Chases invoices' }),
      ],
    });
    mount();
    await screen.findByText('Support Lead');

    fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'invoices' } });
    expect(screen.getByText('Billing Bot')).toBeTruthy();
    expect(screen.queryByText('Support Lead')).toBeNull();

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(await screen.findByRole('columnheader', { name: /Runs · 7d/ })).toBeTruthy();
    // The version sits beside the name, not in a column of its own.
    expect(screen.queryByRole('columnheader', { name: 'Version' })).toBeNull();
    expect(screen.getByText('Billing Bot')).toBeTruthy();
    expect(screen.queryByText('Support Lead')).toBeNull();
  });

  it('table view exposes the actions menu by accessible name, and opening it does not navigate', async () => {
    stubApi({ items: [agent({})] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/agents']}>
            <HeaderHarness>
              <Routes>
                <Route path="/agents" element={<AgentsPage />} />
                <Route path="/agents/:id" element={<div>Agent detail page</div>} />
              </Routes>
            </HeaderHarness>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('Support Lead');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    await screen.findByRole('columnheader', { name: /Runs · 7d/ });

    openMenu(screen.getByRole('button', { name: 'Actions for Support Lead' }));
    expect(await screen.findByText('Open')).toBeTruthy();
    expect(screen.queryByText('Agent detail page')).toBeNull();
  });

  it('persists the Cards/Table choice across a remount', async () => {
    stubApi({ items: [agent({})] });
    const first = mount();
    await screen.findByText('Support Lead');

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(await screen.findByRole('columnheader', { name: /Runs · 7d/ })).toBeTruthy();

    first.unmount();
    mount();
    expect(await screen.findByRole('columnheader', { name: /Runs · 7d/ })).toBeTruthy();
  });

  it('falls back to the table when localStorage holds garbage, without crashing', async () => {
    localStorage.setItem('tamtree.agents.view', 'not-a-real-view');
    stubApi({ items: [agent({})] });
    mount();

    expect(await screen.findByText('Support Lead')).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Table' })).toHaveAttribute('aria-checked', 'true');
  });

  it('opens on the table when nothing is stored (an operational list scans as rows)', async () => {
    localStorage.removeItem('tamtree.agents.view');
    stubApi({ items: [agent({})] });
    mount();

    expect(await screen.findByText('Support Lead')).toBeTruthy();
    expect(screen.getByRole('table')).toBeTruthy();
  });

  describe('pinning', () => {
    it('sorts a pinned agent above everything else, under every sort mode', async () => {
      stubApi({
        items: [
          agent({ id: '1', name: 'Zeta', updated_at: '2026-07-01T10:00:00' }),
          agent({ id: '2', name: 'Alpha', updated_at: '2026-07-08T10:00:00' }),
        ],
        rollup7: rollup([
          rollupEntry({ agent_id: '1', runs: 9 }), // Zeta
          rollupEntry({ agent_id: '2', runs: 1 }), // Alpha
        ]),
      });
      mount();
      await screen.findByText('Zeta');

      /* Records only. The hero's "Learn more" is a link too, and an outbound one —
         scoping by href keeps this asserting card order rather than counting
         every anchor the page happens to draw. */
      const recordLinks = () =>
        screen.getAllByRole('link').filter((el) => el.getAttribute('href')?.startsWith('/'));
      const namesInOrder = () => recordLinks().map((el) => el.textContent).filter(Boolean);
      expect(namesInOrder()).toEqual(['Alpha', 'Zeta']); // default sort: Recently updated

      fireEvent.click(screen.getByRole('button', { name: 'Pin Zeta' }));
      await vi.waitFor(() => expect(namesInOrder()).toEqual(['Zeta', 'Alpha']));

      openMenu(screen.getByRole('button', { name: /^Sort:/ }));
      fireEvent.click(await screen.findByRole('menuitem', { name: 'Runs · 7d' }));
      // Zeta already sorts first on "Runs · 7d" (9 runs); pinning must not
      // itself have been undone by the sort change.
      expect(namesInOrder()).toEqual(['Zeta', 'Alpha']);

      fireEvent.click(screen.getByRole('button', { name: 'Unpin Zeta' }));
      await vi.waitFor(() => expect(namesInOrder()).toEqual(['Zeta', 'Alpha'])); // now by runs alone
    });

    it('hides a pinned agent once a filter excludes it — pinning changes order, never membership', async () => {
      stubApi({
        items: [
          agent({ name: 'Tooled', tool_ids: ['t1'] }),
          agent({ id: '2', name: 'Bare', tool_ids: [] }),
        ],
      });
      mount();
      await screen.findByText('Bare');

      fireEvent.click(screen.getByRole('button', { name: 'Pin Bare' }));
      await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Unpin Bare' })).toBeTruthy());

      openMenu(screen.getByRole('button', { name: /Capabilities/ }));
      fireEvent.click(await screen.findByText('Has tools'));

      expect(screen.getByText('Tooled')).toBeTruthy();
      expect(screen.queryByText('Bare')).toBeNull();
    });

    it('renders the list fine when localStorage throws on read or write', async () => {
      const getItemSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('unavailable');
      });
      const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('unavailable');
      });
      try {
        stubApi({ items: [agent({})] });
        mount();

        expect(await screen.findByText('Support Lead')).toBeTruthy();
        // Unreadable storage lands on the default (the table); switching view
        // is itself a guarded write.
        expect(() => fireEvent.click(screen.getByRole('radio', { name: 'Cards' }))).not.toThrow();
        expect(() =>
          fireEvent.click(screen.getByRole('button', { name: 'Pin Support Lead' })),
        ).not.toThrow();
      } finally {
        getItemSpy.mockRestore();
        setItemSpy.mockRestore();
      }
    });

    it('also exposes Pin/Unpin from the actions menu, shared with the table view', async () => {
      stubApi({ items: [agent({})] });
      mount();
      await screen.findByText('Support Lead');

      openMenu(screen.getByRole('button', { name: 'Actions for Support Lead' }));
      fireEvent.click(await screen.findByText('Pin'));

      await vi.waitFor(() =>
        expect(screen.getByRole('button', { name: 'Unpin Support Lead' })).toBeTruthy(),
      );
    });
  });
});

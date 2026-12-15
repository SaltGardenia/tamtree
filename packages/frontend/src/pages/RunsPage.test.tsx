import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type {
  StudioConversationGroup,
  StudioRun,
  StudioRunGroupItem,
  TriggerAttention,
} from '../lib/api/flows';
import { RunsPage } from './RunsPage';

const run = (overrides: Partial<StudioRun>): StudioRun => ({
  id: '01980000-0000-7000-8000-000000000001',
  flow_id: 'flow-1',
  flow_version: 0,
  status: 'succeeded',
  error: null,
  created_at: '2026-07-06T10:00:00',
  started_at: '2026-07-06T10:00:01',
  completed_at: '2026-07-06T10:00:03',
  flow_name: 'Support Assistant',
  trigger_type: 'api',
  step_count: 2,
  tokens_in: 0,
  tokens_out: 0,
  total_cost_usd: 0,
  trust_status: 'clean',
  trace_id: '0'.repeat(32),
  output_ref: null,
  ...overrides,
});

const attentionItem = (overrides: Partial<TriggerAttention> = {}): TriggerAttention => ({
  trigger_id: 'trigger-1',
  flow_id: 'flow-9',
  flow_name: 'Order feed',
  kind: 'polling',
  node_id: 'poll',
  last_fire_at: '2026-07-06T10:00:00',
  last_status: 'error',
  last_error: 'the endpoint could not be reached',
  ...overrides,
});

/** Route the stubbed fetch by URL: the page loads runs *and* the workspace
 *  "needs attention" strip, so the two endpoints must answer independently. */
/**
 * The filters are `FilterChip`s in the toolbar, not native `<select>`s —
 * open the chip's menu, pick the item. The state they write is unchanged: the
 * URL search params.
 */
function pickFilter(chip: RegExp, option: string | RegExp) {
  fireEvent.pointerDown(screen.getByRole('button', { name: chip }), {
    button: 0,
    pointerType: 'mouse',
  });
  fireEvent.click(screen.getByRole('menuitem', { name: option }));
}

/** Checks, Time range and the like wait behind `+ Filter` until picked. */
function addFilter(name: string) {
  fireEvent.pointerDown(screen.getByRole('button', { name: /^\+ Filter/ }), {
    button: 0,
    pointerType: 'mouse',
  });
  fireEvent.click(screen.getByRole('menuitem', { name }));
}

const conversation = (overrides: Partial<StudioConversationGroup> = {}): StudioConversationGroup => ({
  conversation_id: '01980000-0000-7000-8000-0000000000c1',
  flow_id: 'crew-1',
  flow_name: 'Support Crew',
  turns: 3,
  matching_turns: 3,
  failed_turns: 1,
  first_at: '2026-07-06T09:00:00',
  last_active_at: '2026-07-06T11:00:00',
  latest: run({ id: 'turn-3', flow_name: 'Support Crew', trigger_type: 'chat', turn: 3 }),
  total_cost_usd: 0.42,
  tokens_in: 10,
  tokens_out: 5,
  ...overrides,
});

/** `/api/runs/grouped` answers `groups` when given, else the plain `runs`
 *  wrapped as `kind: "run"` items — so every flat-list case below also holds
 *  for the grouped list a viewer gets by default. `turns` answers
 *  `?conversation_id=` (newest first, as the API does). */
function stubApi(
  opts: {
    runs?: StudioRun[];
    groups?: StudioRunGroupItem[];
    turns?: StudioRun[];
    attention?: TriggerAttention[];
    flows?: Array<{ id: string; name: string }>;
  } = {},
) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString();
    const body = url.includes('/api/triggers/attention')
      ? { items: opts.attention ?? [] }
      : url.includes('/api/flows')
        ? { items: opts.flows ?? [] }
        : url.includes('/api/runs/grouped')
          ? {
              items: opts.groups ?? (opts.runs ?? []).map((item) => ({ kind: 'run', run: item })),
              next_cursor: null,
            }
          : url.includes('conversation_id=')
            ? { items: opts.turns ?? [], next_cursor: null }
            : { items: opts.runs ?? [], next_cursor: null };
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(entry = '/runs') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/runs" element={<RunsPage />} />
          <Route path="/runs/:id" element={<p>run page</p>} />
          <Route path="/conversations/:id" element={<p>conversation page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** The `/api/runs` request the page actually made, as a URL. */
function runsRequest(fetchMock: ReturnType<typeof stubApi>): URL {
  const call = [...fetchMock.mock.calls]
    .reverse()
    .find(([input]) => String(input).includes('/api/runs'));
  return new URL(String(call?.[0]), 'http://test');
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('RunsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi({ runs: [run({})] });
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists runs with workflow name, status, trigger, and duration', async () => {
    stubApi({
      runs: [
        run({}),
        run({
          id: '01980000-0000-7000-8000-000000000002',
          status: 'failed',
          flow_name: 'Invoice sync',
          step_count: 1,
          completed_at: '2026-07-06T10:00:13',
        }),
      ],
    });
    mount();

    expect(await screen.findByText('Support Assistant')).toBeTruthy();
    // Scoped to the table: the status filter offers the same words as
    // the badges, so an unscoped query now matches the dropdown too.
    const table = screen.getByRole('table');
    expect(within(table).getByText('Invoice sync')).toBeTruthy();
    expect(within(table).getByText('Done')).toBeTruthy();
    expect(within(table).getByText('Failed')).toBeTruthy();
    expect(within(table).getAllByText('Manual test')).toHaveLength(2); // flow_version 0
    expect(screen.getByText('2.0 s')).toBeTruthy(); // 10:00:01 → 10:00:03
    expect(screen.getByText('12 s')).toBeTruthy(); // 10:00:01 → 10:00:13
  });

  it('shows only the columns a run history is scanned by', async () => {
    stubApi({ runs: [run({})] });
    mount();

    await screen.findByText('Support Assistant');
    const headers = within(screen.getByRole('table'))
      .getAllByRole('columnheader')
      .map((th) => th.textContent?.trim())
      .filter(Boolean);
    expect(headers).toEqual(['Workflow', 'Status', 'Started by', 'Started', 'Duration', 'Cost']);
  });

  it('shows what the checks did beside the status, not in a column of their own', async () => {
    stubApi({ runs: [run({ status: 'succeeded', trust_status: 'blocked' })] });
    mount();

    const table = await screen.findByRole('table');
    expect(within(table).queryByRole('columnheader', { name: 'Checks' })).toBeNull();
    expect(within(table).getByText('Done').closest('td')?.textContent).toMatch(/Done.*Blocked/);
  });

  it('names the version each run executed, or Draft for a test run', async () => {
    stubApi({
      runs: [
        run({}),
        run({ id: '01980000-0000-7000-8000-000000000002', flow_version: 3, trigger_type: 'schedule' }),
      ],
    });
    mount();

    await screen.findAllByText('Support Assistant');
    const table = screen.getByRole('table');
    // Beside the workflow name, not a column of its own.
    expect(within(table).queryByRole('columnheader', { name: 'Version' })).toBeNull();
    expect(within(table).getByRole('img', { name: 'Ran the draft' })).toBeInTheDocument();
    expect(within(table).getByRole('img', { name: 'Ran published v3' })).toBeInTheDocument();
    expect(within(table).getByText('v3')).toBeInTheDocument();
  });

  it('shows the empty state before any run exists', async () => {
    stubApi({});
    mount();
    expect(await screen.findByText('No runs yet.')).toBeTruthy();
    expect(screen.getByText('Go to workflows')).toBeTruthy();
  });

  it('warns above the list when a workflow has stopped triggering', async () => {
    stubApi({
      runs: [run({})],
      attention: [attentionItem()],
    });
    mount();

    expect(await screen.findByText('Needs your attention')).toBeTruthy();
    // The failing trigger's flow + sanitized reason are shown, linking to its editor.
    expect(screen.getByText('Order feed')).toBeTruthy();
    expect(screen.getByText(/the endpoint could not be reached/)).toBeTruthy();
    const link = screen.getByText('Order feed').closest('a');
    expect(link?.getAttribute('href')).toBe('/flows/flow-9/edit');
  });

  it('does not render the attention strip when every trigger is healthy', async () => {
    stubApi({ runs: [run({})], attention: [] });
    mount();
    expect(await screen.findByText('Support Assistant')).toBeTruthy();
    expect(screen.queryByText('Needs your attention')).toBeNull();
  });

  it('separates "my config broke" from "the platform had a bad day"', async () => {
    stubApi({
      runs: [
        run({
          id: '01980000-0000-7000-8000-00000000000a',
          status: 'failed',
          error: { code: 'workflow.invalid_expression', message: 'bad expression', node_id: 'greet' },
        }),
        run({
          id: '01980000-0000-7000-8000-00000000000b',
          status: 'failed',
          flow_name: 'Invoice sync',
          error: { code: 'platform.schema_drift', message: 'internal error', ref: 'ERR-1' },
        }),
        run({ id: '01980000-0000-7000-8000-00000000000c', status: 'succeeded' }),
      ],
    });
    mount();

    const table = await screen.findByRole('table');
    const chips = within(table).getAllByTestId('run-failure-chip');
    expect(chips.map((chip) => chip.textContent)).toEqual(['Workflow', 'Platform']);
    // The code is the tooltip, not the label — nobody reads a page of history
    // in taxonomy codes, and the one person who needs it hovers.
    expect(chips[0]!.getAttribute('title')).toBe('workflow.invalid_expression');
  });

  it('leaves a failed run unlabelled rather than mislabelled', async () => {
    // Pre-taxonomy rows exist: runs that failed before the classifier shipped
    // carry a bare message. A guessed chip on those would be worse than none.
    stubApi({ runs: [run({ status: 'failed', error: { message: 'boom' } })] });
    mount();

    expect(await screen.findByText('Support Assistant')).toBeTruthy();
    expect(screen.queryByTestId('run-failure-chip')).toBeNull();
  });
});

describe('runs explorer filters', () => {
  it('defaults to the last 30 days and asks the server for exactly that', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount();
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('since')).toBe('30');
    expect(runsRequest(fetchMock).searchParams.get('status')).toBeNull();
  });

  it('reads its filters out of the URL, so a filtered list is a shareable link', async () => {
    const fetchMock = stubApi({ runs: [run({ status: 'failed' })] });
    mount('/runs?status=failed&since=7&flow=flow-1');
    await screen.findByText('Support Assistant');

    const query = runsRequest(fetchMock).searchParams;
    expect(query.get('status')).toBe('failed');
    expect(query.get('since')).toBe('7');
    expect(query.get('flow_id')).toBe('flow-1');
  });

  it('writes a chosen filter back to the URL', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount();
    await screen.findByText('Support Assistant');

    pickFilter(/^Any status/, 'Failed');

    await vi.waitFor(() => {
      expect(runsRequest(fetchMock).searchParams.get('status')).toBe('failed');
    });
  });

  it('drops the time bound entirely for "Any time"', async () => {
    // Absence of the param, not a huge number — the server then applies none.
    const fetchMock = stubApi({ runs: [run({})] });
    mount('/runs?since=');
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('since')).toBeNull();
  });

  it('makes "only runs that failed" win over the status dropdown', async () => {
    // One shortcut over one filter: the two can never disagree about what the
    // server was asked for.
    const fetchMock = stubApi({ runs: [run({ status: 'failed' })] });
    mount('/runs?status=succeeded&failures=1');
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('status')).toBe('failed');
    // The status chip reads back the *effective* status, so the shortcut and
    // the filter cannot show two different answers. (The old select expressed
    // that by disabling itself; a chip says it by what it is set to.)
    expect(screen.getByRole('button', { name: /^Failed/ })).toBeTruthy();
  });

  it('shows the cost of a finished run, and no guess for a moving one', async () => {
    stubApi({
      runs: [
        run({ total_cost_usd: 0.0031 }),
        run({
          id: '01980000-0000-7000-8000-000000000002',
          flow_name: 'Invoice sync',
          status: 'running',
          completed_at: null,
          total_cost_usd: 0,
        }),
      ],
    });
    mount();
    await screen.findByText('Support Assistant');

    expect(screen.getByText('$0.0031')).toBeTruthy();
    // A run still going has not rolled up its usage; "$0.00" would be a lie.
    const movingRow = screen.getByText('Invoice sync').closest('tr');
    expect(movingRow?.textContent).toContain('—');
  });

  it('distinguishes "nothing matched" from "nothing exists"', async () => {
    stubApi({ runs: [] });
    mount('/runs?status=failed');

    expect(await screen.findByText('No runs match these filters.')).toBeTruthy();
    expect(screen.queryByText('No runs yet.')).toBeNull();
  });

  it('shows what the checks did, and nothing at all for a clean run', async () => {
    stubApi({
      runs: [
        run({ trust_status: 'blocked', flow_name: 'Support Assistant' }),
        run({
          id: '01980000-0000-7000-8000-000000000002',
          flow_name: 'Invoice sync',
          trust_status: 'clean',
        }),
      ],
    });
    mount();
    await screen.findByText('Support Assistant');

    const table = screen.getByRole('table');
    expect(within(table).getByText('Blocked')).toBeTruthy();
    // A clean run's cell carries no badge: the column is for the few runs the
    // checks acted on, not a label on every row.
    const cleanRow = within(table).getByText('Invoice sync').closest('tr');
    expect(cleanRow?.textContent).not.toContain('Blocked');
    expect(cleanRow?.textContent).not.toContain('Clean');
  });

  it('a blocked run still reports how it ended', async () => {
    // The two questions are independent — the platform substituted a refusal
    // and the flow finished. One badge for each, never one badge for both.
    stubApi({ runs: [run({ status: 'succeeded', trust_status: 'blocked' })] });
    mount();
    await screen.findByText('Support Assistant');

    const row = screen.getByText('Support Assistant').closest('tr');
    expect(row?.textContent).toContain('Done');
    expect(row?.textContent).toContain('Blocked');
  });

  it('asks the server for the trust rungs the checks filter names', async () => {
    const fetchMock = stubApi({ runs: [run({ trust_status: 'escalated' })] });
    mount();
    await screen.findByText('Support Assistant');

    addFilter('Checks');
    pickFilter(/^Any checks/, 'Checks acted');
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('trust_status')).toBe(
      'flagged,redacted,regenerated,escalated,blocked',
    );
  });

  it('reads the checks filter out of the URL, so a filtered list is a link', async () => {
    const fetchMock = stubApi({ runs: [run({ trust_status: 'blocked' })] });
    mount('/runs?trust=blocked');
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('trust_status')).toBe('blocked');
    // The chip reads its value out of the URL, which is what makes the list a
    // link you can send someone.
    expect(screen.getByRole('button', { name: /^Blocked/ })).toBeTruthy();
    // ...and it counts as a filter, so "clear filters" is offered.
    expect(screen.getAllByText('Clear filters').length).toBeGreaterThan(0);
  });
});

describe('RunsPage — chats grouped by conversation', () => {
  const chat = conversation();
  const groups: StudioRunGroupItem[] = [
    { kind: 'conversation', conversation: chat },
    { kind: 'run', run: run({ id: 'hook-1', flow_name: 'Order feed', trigger_type: 'webhook' }) },
  ];

  it('groups chats by default, one row per conversation', async () => {
    const fetchMock = stubApi({ groups });
    mount();

    expect(await screen.findByText('Chat · 3 turns')).toBeInTheDocument();
    expect(screen.getByText('Order feed')).toBeInTheDocument();
    expect(runsRequest(fetchMock).pathname).toBe('/api/runs/grouped');
    expect(screen.getByRole('checkbox', { name: 'Group chats' })).toBeChecked();
    // Unfiltered, every turn matched — saying so would be noise.
    expect(screen.queryByText(/of 3 turns/)).not.toBeInTheDocument();
  });

  it('words a chat’s total from its turns’ counts, never free when unpriced', async () => {
    stubApi({
      groups: [
        {
          kind: 'conversation',
          conversation: conversation({
            total_cost_usd: 0,
            metered_steps: 4,
            pinned_steps: 0,
            unpriced_steps: 4,
          }),
        },
      ],
    });
    mount();

    const row = (await screen.findByText('Chat · 3 turns')).closest('tr');
    expect(row?.textContent?.toLowerCase()).not.toContain('free');
    expect(row?.lastElementChild?.textContent).toBe('—');
  });

  it('totals a chat’s finished time on its row', async () => {
    stubApi({
      groups: [
        { kind: 'conversation', conversation: conversation({ step_count: 14, duration_ms: 6500 }) },
      ],
    });
    mount();

    const row = (await screen.findByText('Chat · 3 turns')).closest('tr');
    const cells = Array.from(row?.querySelectorAll('td') ?? []).map((td) => td.textContent);
    expect(cells.slice(-2, -1)).toEqual(['6.5 s']);
  });

  it('says how many turns matched while a status filter is on', async () => {
    stubApi({ groups: [{ kind: 'conversation', conversation: conversation({ matching_turns: 1 }) }] });
    mount('/runs?failures=1');

    expect(await screen.findByText('1 of 3 turns failed')).toBeInTheDocument();
  });

  it('expands a chat into its turns, oldest first, each opening its own run', async () => {
    const fetchMock = stubApi({
      groups,
      turns: [3, 2, 1].map((turn) =>
        run({ id: `turn-${turn}`, flow_name: 'Support Crew', trigger_type: 'chat', turn }),
      ),
    });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /Show the 3 turns/ }));

    const labels = await screen.findAllByText(/^Turn \d$/);
    expect(labels.map((label) => label.textContent)).toEqual(['Turn 1', 'Turn 2', 'Turn 3']);
    expect(runsRequest(fetchMock).searchParams.get('conversation_id')).toBe(chat.conversation_id);
    // The chevron expands; it does not open the conversation.
    expect(screen.queryByText('conversation page')).not.toBeInTheDocument();

    fireEvent.click(labels[1]);
    expect(await screen.findByText('run page')).toBeInTheDocument();
  });

  it('opens the conversation view from the chat row itself', async () => {
    stubApi({ groups });
    mount();
    fireEvent.click(await screen.findByText('Chat · 3 turns'));

    expect(await screen.findByText('conversation page')).toBeInTheDocument();
  });

  it('turned off, lists every run flat and remembers the choice', async () => {
    const fetchMock = stubApi({ runs: [run({ trigger_type: 'chat', turn: 2 })] });
    const view = mount();
    await screen.findByText('Support Assistant');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Group chats' }));

    await vi.waitFor(() => expect(runsRequest(fetchMock).pathname).toBe('/api/runs'));
    // A chat turn in the flat list still says which turn it is.
    expect(await screen.findByText('Turn 2')).toBeInTheDocument();

    view.unmount();
    mount();
    await screen.findByText('Support Assistant');
    expect(screen.getByRole('checkbox', { name: 'Group chats' })).not.toBeChecked();
  });
});


describe('runs sort is the server’s', () => {
  it('sends no order by default, so the list stays newest first', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount();
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('order')).toBeNull();
    expect(screen.queryByTestId('sort-window-note')).toBeNull();
  });

  it('asks the server for a header’s order, largest first, then flips it', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount();
    await screen.findByText('Support Assistant');

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Cost' }));
    await vi.waitFor(() => {
      expect(runsRequest(fetchMock).searchParams.get('order')).toBe('-cost');
    });
    expect(screen.getByRole('columnheader', { name: /Cost/ })).toHaveAttribute('aria-sort', 'descending');

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Cost' }));
    await vi.waitFor(() => {
      expect(runsRequest(fetchMock).searchParams.get('order')).toBe('cost');
    });
  });

  it('reads the sort out of the URL, so a sorted list is a link', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount('/runs?sort=-duration&status=failed');
    await screen.findByText('Support Assistant');

    const query = runsRequest(fetchMock).searchParams;
    expect(query.get('order')).toBe('-duration');
    expect(query.get('status')).toBe('failed');
  });

  it('ignores a sort it does not know rather than sending it on', async () => {
    const fetchMock = stubApi({ runs: [run({})] });
    mount('/runs?sort=-name');
    await screen.findByText('Support Assistant');

    expect(runsRequest(fetchMock).searchParams.get('order')).toBeNull();
  });

  it('continues the same order on "Load more", with the server’s cursor', async () => {
    const first = run({ id: 'run-pricey', flow_name: 'Pricey', total_cost_usd: 3 });
    const second = run({ id: 'run-cheap', flow_name: 'Cheap', total_cost_usd: 1 });
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://test');
      const body = url.pathname.startsWith('/api/runs')
        ? url.searchParams.get('cursor') === 'after-pricey'
          ? { items: [{ kind: 'run', run: second }], next_cursor: null }
          : { items: [{ kind: 'run', run: first }], next_cursor: 'after-pricey' }
        : { items: [] };
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount('/runs?sort=-cost');
    await screen.findByText('Pricey');

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await screen.findByText('Cheap');

    const next = runsRequest(fetchMock).searchParams;
    expect(next.get('cursor')).toBe('after-pricey');
    expect(next.get('order')).toBe('-cost');
    const names = screen.getAllByRole('row').slice(1).map((row) => within(row).getAllByRole('cell')[0].textContent);
    expect(names[0]).toContain('Pricey');
    expect(names[1]).toContain('Cheap');
  });

  it('says "Older" only while the list is newest first', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes('/api/runs')
        ? { items: [{ kind: 'run', run: run({}) }], next_cursor: 'more' }
        : { items: [] };
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();
    expect(await screen.findByRole('button', { name: 'Older →' })).toBeInTheDocument();
  });

  it('says a cost order over "Any time" covers the last 30 days', async () => {
    stubApi({ runs: [run({})] });
    mount('/runs?since=&sort=-cost');
    await screen.findByText('Support Assistant');

    expect(screen.getByTestId('sort-window-note')).toHaveTextContent(
      'Sorted by cost over the last 30 days',
    );
  });
});

/**
 * The drawer's run list — (rows), (paging) and (states).
 *
 * `useRunList` is exercised through the view rather than on its own: the
 * questions worth asking are "does a page change keep the rows" and "does an
 * error blank the table", and both are about what is on screen.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { StudioConversationGroup, StudioRun } from '../../lib/api/flows';
import { RunListView } from './RunListView';
import { useRunList } from './useRunList';

/** The filters are `FilterChip`s in the drawer's bar — open the chip's menu
 *  (Radix opens on pointerdown), pick the item. The same gesture
 *  `RunsPage.test.tsx` makes against the same components. */
function pickFilter(chip: RegExp, option: string | RegExp) {
  fireEvent.pointerDown(screen.getByRole('button', { name: chip }), {
    button: 0,
    pointerType: 'mouse',
  });
  fireEvent.click(screen.getByRole('menuitem', { name: option }));
}

/** The URL the harness is on, so a filter's effect on it can be asserted. */
function LocationProbe() {
  return <span data-testid="search">{useLocation().search}</span>;
}

function run(overrides: Partial<StudioRun> = {}): StudioRun {
  return {
    id: '01a00f00-0000-7000-8000-0000004f21a0',
    flow_id: 'flow-1',
    flow_version: 0,
    status: 'succeeded',
    error: null,
    created_at: '2026-08-17T09:00:00Z',
    started_at: '2026-08-17T09:00:00Z',
    completed_at: '2026-08-17T09:00:02Z',
    flow_name: 'Nightly sync',
    trigger_type: 'manual',
    step_count: 4,
    tokens_in: 0,
    tokens_out: 0,
    total_cost_usd: 0,
    trust_status: 'clean',
    ...overrides,
  } as StudioRun;
}

/** Serves `/api/runs?…` from a list of pages, and records what was asked for. */
function stubRuns(pages: Array<{ items: StudioRun[]; next_cursor: string | null }>) {
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      calls.push(url);
      const cursor = new URL(url, 'http://x').searchParams.get('cursor');
      const index = cursor === null ? 0 : pages.findIndex((page) => page.next_cursor === cursor) + 1;
      const page = pages[index] ?? { items: [], next_cursor: null };
      return Promise.resolve(
        new Response(JSON.stringify(page), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }),
  );
  return calls;
}

function stubRunsFailing() {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ error: { code: 'internal', message: 'boom' } }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    ),
  );
}

/** The view plus the hook that feeds it, wired the way `FlowCanvas` wires them. */
function Harness({
  pageSize = 10,
  pinnedRunId = null,
  onSelect = () => {},
  canTestRun = false,
  groupable = false,
  liveRunId = null,
  liveConversationIds = [],
}: {
  pageSize?: number;
  pinnedRunId?: string | null;
  onSelect?: (runId: string) => void;
  canTestRun?: boolean;
  groupable?: boolean;
  liveRunId?: string | null;
  liveConversationIds?: string[];
}) {
  const list = useRunList({ flowId: 'flow-1', groupable, pageSize, enabled: true, visible: true });
  return (
    <RunListView
      flowId="flow-1"
      list={list}
      pinnedRunId={pinnedRunId}
      liveRunId={liveRunId}
      liveConversationIds={liveConversationIds}
      onSelect={onSelect}
      canTestRun={canTestRun}
    />
  );
}

function mount(ui: ReactNode, entry = '/flows/flow-1/edit') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('RunListView — rows', () => {
  it('shows every execution of this flow, and what each one did', async () => {
    stubRuns([
      {
        items: [
          run({ id: '01a00f00-0000-7000-8000-000000aaaaaa', step_count: 4 }),
          run({
            id: '01a00f00-0000-7000-8000-000000bbbbbb',
            status: 'failed',
            error: {
              code: 'workflow.invalid_expression',
              message: 'The vendor refused the request.',
              node_id: 'enrich',
              attempt: '1',
            },
          }),
        ],
        next_cursor: null,
      },
    ]);
    mount(<Harness />);

    expect(await screen.findByText('#aaaaaa')).toBeInTheDocument();
    expect(screen.getByText('Done')).toBeInTheDocument();
    expect(screen.getByText('4 steps')).toBeInTheDocument();
    // The Detail column is the point of the list: which run broke, and where.
    expect(screen.getByText('enrich —')).toBeInTheDocument();
    expect(screen.getByText('The vendor refused the request.')).toBeInTheDocument();
    // `flow_version: 0` is a manual test, in `RunsPage`'s words.
    expect(screen.getAllByText('Manual test').length).toBe(2);
  });

  it('says which definition each run executed — a version or the draft', async () => {
    stubRuns([
      {
        items: [
          run({ id: '01a00f00-0000-7000-8000-000000aaaaaa', flow_version: 0 }),
          run({ id: '01a00f00-0000-7000-8000-000000bbbbbb', flow_version: 2, trigger_type: 'schedule' }),
        ],
        next_cursor: null,
      },
    ]);
    mount(<Harness />);

    await screen.findByText('#aaaaaa');
    const table = screen.getByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'Version' })).toBeInTheDocument();
    const [, draftRow, versionRow] = within(table).getAllByRole('row');
    expect(within(draftRow).getByText('Draft')).toBeInTheDocument();
    expect(within(versionRow).getByText('v2')).toBeInTheDocument();
  });

  it('asks the row for the run, by click and by keyboard', async () => {
    stubRuns([{ items: [run({ id: '01a00f00-0000-7000-8000-000000aaaaaa' })], next_cursor: null }]);
    const onSelect = vi.fn();
    mount(<Harness onSelect={onSelect} />);

    const row = (await screen.findByText('#aaaaaa')).closest('tr') as HTMLElement;
    fireEvent.click(row);
    expect(onSelect).toHaveBeenCalledWith('01a00f00-0000-7000-8000-000000aaaaaa');

    fireEvent.keyDown(row, { key: 'Enter' });
    expect(onSelect).toHaveBeenCalledTimes(2);
  });

  it('says which row you came back from', async () => {
    stubRuns([
      {
        items: [
          run({ id: '01a00f00-0000-7000-8000-000000aaaaaa' }),
          run({ id: '01a00f00-0000-7000-8000-000000bbbbbb' }),
        ],
        next_cursor: null,
      },
    ]);
    mount(<Harness pinnedRunId="01a00f00-0000-7000-8000-000000bbbbbb" />);

    const row = (await screen.findByText('#bbbbbb')).closest('tr') as HTMLElement;
    expect(row.getAttribute('aria-current')).toBe('true');
    expect(
      (screen.getByText('#aaaaaa').closest('tr') as HTMLElement).getAttribute('aria-current'),
    ).toBeNull();
  });

  it('links out to the page that does everything this list deliberately does not', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness />);
    expect(
      (await screen.findByRole('link', { name: /See all in Runs/ })).getAttribute('href'),
    ).toBe('/runs?flow=flow-1');
  });
});

/* Keyset, so Prev/Next and no numbered pages: `/api/runs` returns no
   total, and `pagination.tsx` states the rule. The drawer cannot say "248
   runs", and that cost is accepted rather than invented around. */
describe('RunListView — paging', () => {
  it('walks pages with Prev/Next, and never offers a page number', async () => {
    const calls = stubRuns([
      { items: [run({ id: '01a00f00-0000-7000-8000-000000aaaaaa' })], next_cursor: 'cursor-1' },
      { items: [run({ id: '01a00f00-0000-7000-8000-000000bbbbbb' })], next_cursor: null },
    ]);
    mount(<Harness pageSize={1} />);

    await screen.findByText('#aaaaaa');
    expect(screen.getByRole('button', { name: /Prev/ })).toBeDisabled();
    expect(screen.queryByRole('navigation')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Next/ }));
    expect(await screen.findByText('#bbbbbb')).toBeInTheDocument();
    expect(calls.some((url) => url.includes('cursor=cursor-1'))).toBe(true);
    // The end of the list is a disabled Next, not a page count.
    await waitFor(() => expect(screen.getByRole('button', { name: /Next/ })).toBeDisabled());

    // Back replays a cursor this session already saw — the server only ever
    // hands out the *next* one.
    fireEvent.click(screen.getByRole('button', { name: /Prev/ }));
    expect(await screen.findByText('#aaaaaa')).toBeInTheDocument();
  });

  it('asks for as many runs as the drawer has room for', async () => {
    const calls = stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness pageSize={7} />);
    await screen.findByText('#4f21a0');
    expect(calls.some((url) => url.includes('limit=7'))).toBe(true);
  });
});

describe('RunListView — states', () => {
  it('says what to do when the flow has never run', async () => {
    stubRuns([{ items: [], next_cursor: null }]);
    mount(<Harness canTestRun />);
    expect(await screen.findByText('No runs yet.')).toBeInTheDocument();
    expect(
      screen.getByText('Press Plan run — every execution of this workflow lands here.'),
    ).toBeInTheDocument();
  });

  it('names the route a crew’s author has, not the button it does not', async () => {
    // A crew has no test run — the backend 409s one — so its runs arrive from
    // chat and triggers. Saying only that they "land here" is true and useless:
    // this is the one empty state whose reader cannot otherwise work out how to
    // stop it being empty.
    stubRuns([{ items: [], next_cursor: null }]);
    mount(<Harness />);
    expect(await screen.findByText('No runs yet.')).toBeInTheDocument();
    expect(
      screen.getByText(
        'Send a message from the Test panel — every execution of this workflow lands here, along with anything a trigger starts.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Press Run/)).not.toBeInTheDocument();
  });

  it('says something different when it is the filters that emptied it', async () => {
    // "Nothing matched" is a different problem from "nothing exists", and
    // telling someone to press Run would be wrong advice.
    stubRuns([{ items: [], next_cursor: null }]);
    mount(<Harness />, '/flows/flow-1/edit?runStatus=failed');
    expect(await screen.findByText('No runs match these filters.')).toBeInTheDocument();
  });

  it('offers a retry when the list will not load', async () => {
    stubRunsFailing();
    mount(<Harness />);
    expect(await screen.findByText(/Couldn’t load this workflow’s runs/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('keeps the rows it has when a later page fails', async () => {
    stubRuns([
      { items: [run({ id: '01a00f00-0000-7000-8000-000000aaaaaa' })], next_cursor: 'cursor-1' },
    ]);
    mount(<Harness pageSize={1} />);
    await screen.findByText('#aaaaaa');

    stubRunsFailing();
    fireEvent.click(screen.getByRole('button', { name: /Next/ }));

    // The error says so, and the table is still there — blanking it because
    // one refetch failed throws away what the reader was looking at.
    expect(await screen.findByText(/Couldn’t load this workflow’s runs/)).toBeInTheDocument();
    expect(screen.getByText('#aaaaaa')).toBeInTheDocument();
  });

  it('draws a table-shaped skeleton, not the word Loading', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    const { container } = mount(<Harness />);
    expect(screen.queryByText(/^Loading/)).toBeNull();
    expect(container.querySelector('[aria-hidden]')).not.toBeNull();
    await screen.findByText('#4f21a0');
  });
});

/* No sort control. The source is keyset-paginated newest-first, so a sort
   over the one page in hand misrepresents the set; an honest one needs a server
   `order` param and a per-column cursor. "See all in Runs →" is the way out. */
describe('RunListView — what it deliberately does not do', () => {
  it('offers no column sorting', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness />);
    await screen.findByText('#4f21a0');
    const head = screen.getByText('Started').closest('thead') as HTMLElement;
    expect(within(head).queryByRole('button')).toBeNull();
  });

  it('names no total it cannot count', async () => {
    stubRuns([{ items: [run()], next_cursor: 'cursor-1' }]);
    mount(<Harness />);
    await screen.findByText('#4f21a0');
    expect(screen.queryByText(/of \d+/)).toBeNull();
  });
});

/* The drawer has one type scale, and this list is the half that had to come
   down to it. The reuse is of `/runs`'s components, not of the page's size:
   this table shares 300px with an execution tree written at 12px on 26px rows,
   and the two halves reading as different products is what a user reported. */
describe('RunListView — the drawer\u2019s scale', () => {
  it('asks every shared part for the drawer\u2019s density, not the page\u2019s', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    const { container } = mount(<Harness />);
    await screen.findByText('#4f21a0');

    // The table sets it once, for every cell in it.
    expect(container.querySelector('table')?.className).toContain('text-xs');
    // …so no cell restates a size of its own. A `text-sm` here is the drift.
    for (const cell of container.querySelectorAll('tbody td')) {
      expect(cell.className).not.toContain('text-sm');
    }
    // The status badge carries its own, so the row asks for it by hand.
    expect(screen.getByText('Done').className).toContain('text-xs');
    // And the furniture around the table matches the tree's toolbar buttons.
    expect(screen.getByRole('button', { name: /^\+ Filter/ }).className).toContain('text-xs');
    expect(screen.getByRole('link', { name: /See all in Runs/ }).className).toContain('text-xs');
  });

  it('draws a skeleton the size of the table it stands in for', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    const { container } = mount(<Harness />);
    // Dense padding on the placeholder strips, so the surface does not jump a
    // row's worth of height when the data lands.
    expect(container.querySelector('[aria-hidden] div.flex')?.className).toContain('px-3');
    await screen.findByText('#4f21a0');
  });
});

/* The filters are URL params, prefixed so a filtered drawer is still a
   link and so none of them can collide with `?run=` or `?node=`. Same
   components, same vocabulary and same endpoint as `/runs`. */
describe('RunListView — filters', () => {
  it('asks the server for what the chips say, and writes it to the URL', async () => {
    const calls = stubRuns([{ items: [run()], next_cursor: null }]);
    mount(
      <>
        <Harness />
        <LocationProbe />
      </>,
    );
    await screen.findByText('#4f21a0');

    pickFilter(/Any status/, 'Failed');

    await waitFor(() => expect(calls.some((url) => url.includes('status=failed'))).toBe(true));
    expect(screen.getByTestId('search').textContent).toBe('?runStatus=failed');
  });

  it('reads the 30-day window by default, and says so only when moved', async () => {
    const calls = stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness />);
    await screen.findByText('#4f21a0');
    expect(calls.some((url) => url.includes('since=30'))).toBe(true);

    // The resting window is not a filter, so its chip is not on the bar — it
    // waits behind `+ Filter` until someone moves it.
    expect(screen.queryByRole('button', { name: /^Last 30 days/ })).toBeNull();
    fireEvent.pointerDown(screen.getByRole('button', { name: /^\+ Filter/ }), {
      button: 0,
      pointerType: 'mouse',
    });
    expect(screen.getByRole('menuitem', { name: 'Time range' })).toBeInTheDocument();
  });

  it('sends no window at all for "any time"', async () => {
    const calls = stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness />, '/flows/flow-1/edit?runSince=');
    await screen.findByText('#4f21a0');
    expect(calls.some((url) => url.includes('since='))).toBe(false);
  });

  it('leaves the editor’s own params alone', async () => {
    stubRuns([{ items: [run()], next_cursor: null }]);
    mount(
      <>
        <Harness />
        <LocationProbe />
      </>,
      '/flows/flow-1/edit?node=enrich',
    );
    await screen.findByText('#4f21a0');

    pickFilter(/Any status/, 'Failed');

    await waitFor(() =>
      expect(screen.getByTestId('search').textContent).toBe('?node=enrich&runStatus=failed'),
    );
  });
});

/* A run that starts while the list is open goes straight in. The list used to hold
   it behind a "1 new run" pill until clicked, which hid the run the reader had
   just started from this editor. */
describe('RunListView — a run that arrives while you are reading', () => {
  it('goes straight into the list, with no pill to click', async () => {
    stubRuns([
      {
        items: [run({ id: '01a00f00-0000-7000-8000-000000aaaaaa', status: 'running' })],
        next_cursor: null,
      },
    ]);
    mount(<Harness />);
    await screen.findByText('#aaaaaa');

    // A run starts. The poll picks it up, and it is simply there.
    stubRuns([
      {
        items: [
          run({ id: '01a00f00-0000-7000-8000-000000cccccc' }),
          run({ id: '01a00f00-0000-7000-8000-000000aaaaaa', status: 'running' }),
        ],
        next_cursor: null,
      },
    ]);
    expect(await screen.findByText('#cccccc', {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('marks the run this editor started', async () => {
    stubRuns([
      {
        items: [
          run({ id: '01a00f00-0000-7000-8000-000000cccccc', status: 'running' }),
          run({ id: '01a00f00-0000-7000-8000-000000aaaaaa' }),
        ],
        next_cursor: null,
      },
    ]);
    mount(<Harness liveRunId="01a00f00-0000-7000-8000-000000cccccc" />);
    const mine = (await screen.findByText('#cccccc')).closest('tr')!;
    expect(within(mine).getByText('Your test')).toBeInTheDocument();
    const other = screen.getByText('#aaaaaa').closest('tr')!;
    expect(within(other).queryByText('Your test')).toBeNull();
  });
});

describe('RunListView — a crew lists its conversations', () => {
  const chat: StudioConversationGroup = {
    conversation_id: '01a00f00-0000-7000-8000-0000000c0001',
    flow_id: 'flow-1',
    flow_name: 'Support crew',
    turns: 3,
    matching_turns: 3,
    failed_turns: 1,
    first_at: '2026-08-17T08:00:00Z',
    last_active_at: '2026-08-17T09:00:00Z',
    latest: run({ id: '01a00f00-0000-7000-8000-0000000a0003', trigger_type: 'chat', turn: 3 }),
    title: 'Market entry for oat milk in Japan',
    total_cost_usd: 0,
    tokens_in: 0,
    tokens_out: 0,
  };
  const turnId = (turn: number) => `01a00f00-0000-7000-8000-0000000a000${turn}`;

  /** Routes the grouped list, a chat's turns, and the flat list apart. */
  function stubCrew(group: StudioConversationGroup = chat) {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        calls.push(url);
        const body = url.includes('/api/runs/grouped')
          ? { items: [{ kind: 'conversation', conversation: group }], next_cursor: null }
          : url.includes('conversation_id=')
            ? {
                items: [3, 2, 1].map((turn) =>
                  run({ id: turnId(turn), trigger_type: 'chat', turn }),
                ),
                next_cursor: null,
              }
            : { items: [run({ trigger_type: 'chat', turn: 3 })], next_cursor: null };
        return Promise.resolve(
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }),
    );
    return calls;
  }

  it('shows what the crew last said, the flagged turns and the tokens', async () => {
    stubCrew({
      ...chat,
      flagged_turns: 2,
      last_reply: 'Japan’s oat-milk market is small but growing.',
      tokens_in: 9000,
      tokens_out: 200,
    });
    mount(<Harness groupable />);
    const row = await screen.findByRole('row', { name: /Conversation: Market entry/ });
    expect(within(row).getByText('Japan’s oat-milk market is small but growing.')).toBeInTheDocument();
    expect(within(row).getByText('1 failed · 2 flagged')).toBeInTheDocument();
    expect(within(row).getByText('9.2k')).toBeInTheDocument();
  });

  it('counts the turns rated up and down beside the failed ones', async () => {
    stubCrew({ ...chat, rated_up: 3, rated_down: 1 });
    mount(<Harness groupable />);
    const row = await screen.findByRole('row', { name: /Conversation: Market entry/ });
    expect(within(row).getByText('1 failed · 3 👍 · 1 👎')).toBeInTheDocument();
  });

  it('searches what was said once typing settles, and keeps it in the URL', async () => {
    const calls = stubCrew();
    let search = '';
    function Where() {
      search = useLocation().search;
      return null;
    }
    mount(
      <>
        <Harness groupable />
        <Where />
      </>,
    );
    await screen.findByRole('row', { name: /Conversation: Market entry/ });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search conversations' }), {
      target: { value: 'oat milk' },
    });
    await waitFor(() => expect(calls.some((url) => url.includes('q=oat%20milk'))).toBe(true));
    expect(new URLSearchParams(search).get('runQ')).toBe('oat milk');
  });

  it('marks the conversation open in Try it', async () => {
    stubCrew();
    mount(<Harness groupable liveConversationIds={[chat.conversation_id]} />);
    const row = await screen.findByRole('row', { name: /Conversation: Market entry/ });
    expect(within(row).getByText('Your test')).toBeInTheDocument();
  });

  it('marks no conversation when Try it has none open', async () => {
    stubCrew();
    mount(<Harness groupable />);
    await screen.findByRole('row', { name: /Conversation: Market entry/ });
    expect(screen.queryByText('Your test')).toBeNull();
  });

  it('names a chat by its first message; picking it lists its runs, and a run opens', async () => {
    const calls = stubCrew();
    const onSelect = vi.fn();
    mount(<Harness groupable onSelect={onSelect} />);

    const row = await screen.findByRole('row', {
      name: 'Conversation: Market entry for oat milk in Japan',
    });
    expect(screen.getByRole('table', { name: 'Conversations of this workflow' })).toBeInTheDocument();
    expect(calls.some((url) => url.includes('/api/runs/grouped'))).toBe(true);
    // The latest turn passed; the row still says a turn before it broke.
    expect(within(row).getByText('1 failed')).toBeInTheDocument();

    // Picking the conversation lists its runs; it opens none of them.
    fireEvent.click(row);
    expect(row).toHaveAttribute('aria-expanded', 'true');
    expect(onSelect).not.toHaveBeenCalled();
    const labels = await screen.findAllByText(/^Turn \d$/);
    expect(labels.map((label) => label.textContent)).toEqual(['Turn 1', 'Turn 2', 'Turn 3']);

    // Picking a run opens the run view, pinning that run.
    fireEvent.click(labels[0]);
    expect(onSelect).toHaveBeenCalledWith(turnId(1));

    // Picking the conversation again folds its runs away.
    fireEvent.click(row);
    expect(row).toHaveAttribute('aria-expanded', 'false');
  });

  it('calls a chat with no first message an untitled chat', async () => {
    stubCrew({ ...chat, title: null });
    mount(<Harness groupable />);
    expect(
      await screen.findByRole('row', { name: 'Conversation: Untitled chat' }),
    ).toBeInTheDocument();
  });

  it('opens the conversation in a new tab without expanding the row', async () => {
    stubCrew();
    const onSelect = vi.fn();
    mount(<Harness groupable onSelect={onSelect} />);

    const row = await screen.findByRole('row', { name: /^Conversation:/ });
    const open = within(row).getByRole('link', { name: 'Open conversation' });
    expect(open).toHaveAttribute('href', `/conversations/${chat.conversation_id}`);
    expect(open).toHaveAttribute('target', '_blank');

    fireEvent.click(open);
    expect(onSelect).not.toHaveBeenCalled();
    expect(row).toHaveAttribute('aria-expanded', 'false');
  });

  it('offers no "Group chats" toggle: a crew is always grouped', async () => {
    stubCrew();
    mount(<Harness groupable />);
    await screen.findByRole('row', { name: /^Conversation:/ });
    expect(screen.queryByRole('checkbox', { name: 'Group chats' })).not.toBeInTheDocument();
  });

  it('never groups, nor offers to, for a pipeline', async () => {
    const calls = stubRuns([{ items: [run()], next_cursor: null }]);
    mount(<Harness />);
    await screen.findAllByText(/^#/);

    expect(screen.queryByRole('checkbox', { name: 'Group chats' })).not.toBeInTheDocument();
    expect(calls.every((url) => !url.includes('/grouped'))).toBe(true);
  });
});


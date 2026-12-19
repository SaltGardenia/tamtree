import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import { registerEditorExtension, unregisterEditorExtension } from '../ext/registry';
import type { StepOut } from '../lib/api/flows';
import { crewProposalTarget, proposalTarget, RunDetailPage } from './RunDetailPage';

const RUN_ID = '01980000-0000-7000-8000-00000000000a';

const step = (overrides: Partial<StepOut>): StepOut => ({
  step_index: 0,
  node_id: 'start',
  node_type: 'tamtree.manual_trigger',
  status: 'succeeded',
  output_ref: null,
  duration_ms: 12,
  error: null,
  tokens_in: 0,
  tokens_out: 0,
  cost_usd: 0,
  cost_source: null,
  model: null,
  provider: null,
  started_at: null,
  finished_at: null,
  iteration: null,
  items_in: null,
  items_out: null,
  ports: null,
  variables: null,
  logs: null,
  ...overrides,
});

const MANIFESTS = {
  items: [
    {
      name: 'tamtree.manual_trigger',
      display_name: 'Manual trigger',
      description: '',
      category: 'Triggers',
      kind: 'trigger',
      inputs: [],
      outputs: [],
      params: [],
    },
    {
      name: 'tamtree.set',
      display_name: 'Set Fields',
      description: '',
      category: 'Data',
      kind: 'action',
      inputs: [],
      outputs: [],
      params: [],
    },
  ],
};

/** fetch stub routed by path — one map covers run, steps, manifests, output.
 *  Returns the mock so tests can assert on recorded POST bodies. */
function stubApi(routes: Record<string, unknown>) {
  stubEventSource();
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
      const hit = routes[path];
      if (hit === undefined) {
        return new Response(
          JSON.stringify({ error: { code: 'not_found', message: `no stub for ${path}` } }),
          { status: 404, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(JSON.stringify(hit), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function baseRoutes(overrides: Record<string, unknown> = {}) {
  return {
    '/api/node-types': MANIFESTS,
    [`/api/runs/${RUN_ID}`]: {
      id: RUN_ID,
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
    },
    [`/api/runs/${RUN_ID}/steps`]: {
      items: [
        step({}),
        step({ step_index: 1, node_id: 'greet', node_type: 'tamtree.set', duration_ms: 34 }),
      ],
    },
    [`/api/runs/${RUN_ID}/nodes/greet/output`]: {
      node_id: 'greet',
      output_ref: 'ref',
      ports: { main: [{ json: { greeting: 'hello' } }] },
    },
    ...overrides,
  };
}

/**
 * jsdom has no `EventSource`. This one records its listeners so a test can
 * push a frame and assert on what the page did with it.
 */
class FakeEventSource {
  static last: FakeEventSource | null = null;
  listeners = new Map<string, (event: MessageEvent<string>) => void>();
  onerror: (() => void) | null = null;
  closed = false;
  constructor(readonly url: string) {
    FakeEventSource.last = this;
  }
  addEventListener(name: string, handler: (event: MessageEvent<string>) => void) {
    this.listeners.set(name, handler);
  }
  close() {
    this.closed = true;
  }
  /** Deliver one named event, the way the server's SSE frames arrive. */
  emit(name: string, payload: unknown) {
    this.listeners.get(name)?.(new MessageEvent(name, { data: JSON.stringify(payload) }));
  }
}

function stubEventSource() {
  FakeEventSource.last = null;
  vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
  return FakeEventSource;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/runs/${RUN_ID}`]}>
        <Routes>
          <Route path="/runs/:id" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('proposalTarget', () => {
  it('maps step types to their instruction surface', () => {
    expect(
      proposalTarget(step({ node_type: 'crew.delegate', node_id: 'delegate:3:researcher' })),
    ).toEqual({ body: { member_name: 'researcher' }, label: 'researcher’s instructions' });
    expect(proposalTarget(step({ node_type: 'crew.usage', node_id: 'crew-usage:1' }))).toEqual({
      body: {},
      label: 'the crew’s instructions',
    });
    expect(proposalTarget(step({ node_type: 'tamtree.llm_chat', node_id: 'chat' }))).toEqual({
      body: { node_id: 'chat', param: 'system_prompt' },
      label: 'this step’s system prompt',
    });
    expect(proposalTarget(step({ node_type: 'tamtree.set' }))).toBeNull();
  });
});

describe('run detail usage and timeline', () => {
  const timed = (over: Partial<StepOut>) =>
    step({
      started_at: '2026-07-06T10:00:01.000Z',
      finished_at: '2026-07-06T10:00:01.500Z',
      ...over,
    });

  it('shows each step’s model, tokens and cost', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            timed({
              node_id: 'greet',
              node_type: 'tamtree.set',
              tokens_in: 1200,
              tokens_out: 300,
              cost_usd: 0.0031,
              model: 'gpt-4o',
              provider: 'openai',
            }),
          ],
        },
      }),
    );
    mount();

    /* Bucket 2's: the per-step chips are now the shared pane's own line,
       drawn off the tree node rather than off the raw row, so the drawer shows
       the same thing. Still scoped, and for the same reason as before —
       the header stat legitimately shows the same totals for a one-step run,
       and this is about the per-step figures. */
    const usage = await screen.findByTestId('step-usage');
    expect(within(usage).getByText('gpt-4o')).toBeTruthy();
    expect(within(usage).getByText(/1\.5k/)).toBeTruthy();
    expect(within(usage).getByText('$0.0031')).toBeTruthy();
  });

  it('says nothing about usage for a step that never called a model', async () => {
    stubApi(baseRoutes());
    mount();

    /* Nothing rather than zeros — and now the absence is the whole element,
       which is a stronger assertion than the three it replaces: there is no
       usage line at all under a step that called no model. */
    await screen.findByTestId('step-extras');
    expect(screen.queryByTestId('step-usage')).toBeNull();
  });

  it('orders and scales the timeline bars by when each step ran', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            timed({
              node_id: 'start',
              started_at: '2026-07-06T10:00:00.000Z',
              finished_at: '2026-07-06T10:00:01.000Z',
            }),
            timed({
              step_index: 1,
              node_id: 'greet',
              node_type: 'tamtree.set',
              started_at: '2026-07-06T10:00:03.000Z',
              finished_at: '2026-07-06T10:00:04.000Z',
            }),
          ],
        },
      }),
    );
    mount();

    const timeline = await screen.findByTestId('run-timeline');
    const bars = timeline.querySelectorAll('span[style*="width"]');
    expect(bars).toHaveLength(2);
    // A 4 s span: the first second, then a second starting three in.
    expect((bars[0] as HTMLElement).style.left).toBe('0%');
    expect((bars[0] as HTMLElement).style.width).toBe('25%');
    expect((bars[1] as HTMLElement).style.left).toBe('75%');
  });

  it('refetches the steps when the stream says one completed', async () => {
    // The page reacts to the run rather than polling it: a `step_complete`
    // frame is what pulls the new rows, with no 1 s tick involved.
    const fetchMock = stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: { ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object), status: 'running' },
      }),
    );
    mount();
    // Both the tree and the timeline name the step now; the tree is the one
    // whose arrival means the rows have been read.
    within(await screen.findByRole('tree', { name: 'Execution tree' })).getByText('Set Fields');
    const before = fetchMock.mock.calls.filter(([url]) =>
      String(url).includes(`/api/runs/${RUN_ID}/steps`),
    ).length;

    FakeEventSource.last?.emit('step_complete', { event: 'step_complete', run_id: RUN_ID });

    await vi.waitFor(() => {
      const after = fetchMock.mock.calls.filter(([url]) =>
        String(url).includes(`/api/runs/${RUN_ID}/steps`),
      ).length;
      expect(after).toBeGreaterThan(before);
    });
  });

  it('opens no stream for a run that has already finished', async () => {
    stubApi(baseRoutes()); // the base run is `succeeded`
    mount();
    within(await screen.findByRole('tree', { name: 'Execution tree' })).getByText('Set Fields');

    // It may have opened one before the run query resolved; it must not stay.
    expect(FakeEventSource.last === null || FakeEventSource.last.closed).toBe(true);
  });

  it('badges what the checks did to the run, alongside how it ended', async () => {
    // Independent questions: this run succeeded *and* something was blocked
    // in it. A single badge would have to drop one of the two facts.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as Record<string, unknown>),
          trust_status: 'blocked',
        },
      }),
    );
    mount();

    // Scoped to the header: "Done" is also every step's badge below, and
    // the fold now says "Blocked" a second time, with what it means.
    // `closest('header')` rather than the nearest div — the hero's title now
    // sits in a row of its own alongside the back control, and the nearest div
    // is that row rather than the column holding the eyebrow.
    const header = (await screen.findByRole('heading', { name: 'Support Assistant' })).closest(
      'header',
    );
    expect(header?.textContent).toContain('Done');
    expect(header?.textContent).toContain('Blocked');
    // The verdict now has somewhere to say what it *did*, which
    // a badge in an eyebrow never could.
    expect(screen.getByText('A guardrail blocked content on this run.')).toBeTruthy();
  });

  it('links a workflow run to its editor, and an Ask run to nothing', async () => {
    stubApi(baseRoutes());
    const first = mount();
    expect(await screen.findByRole('link', { name: /Open workflow/ })).toBeTruthy();
    first.unmount();

    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as Record<string, unknown>),
          flow_name: 'Ask',
          generated_flow: true,
        },
      }),
    );
    mount();
    await screen.findByRole('heading', { name: 'Ask' });
    expect(screen.queryByRole('link', { name: /Open workflow/ })).toBeNull();
    expect(screen.queryByRole('link', { name: /workflow →/ })).toBeNull();
    expect(screen.queryByRole('link', { name: /version history/ })).toBeNull();
  });

  it('says nothing about checks on a clean run', async () => {
    stubApi(baseRoutes());
    mount();

    const header = (await screen.findByRole('heading', { name: 'Support Assistant' })).closest(
      'header',
    );
    // Nothing in the hero: most runs are clean, and a badge on every one of
    // them spends the reader's attention on the runs that need none.
    expect(header?.textContent).not.toContain('Clean');
    expect(screen.queryByText('Blocked')).toBeNull();
    // The fold still answers the question, because that is what a fold is for.
    expect(screen.getByText('Nothing was flagged on this run.')).toBeTruthy();
  });

  it('draws no separator around a clean run\'s missing badge', async () => {
    stubApi(baseRoutes());
    mount();

    const header = (await screen.findByRole('heading', { name: 'Support Assistant' })).closest(
      'header',
    );
    // The badge is an element that renders nothing for `clean`; left in the
    // row it would sit between two dots: `Done · · Started by …`.
    expect(header?.textContent?.replace(/\s/g, '')).not.toContain('··');
  });

  it('copies the full run id, not the short one it shows', async () => {
    stubApi(baseRoutes());
    const writeText = vi.fn(async () => {});
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    mount();

    await screen.findByRole('heading', { name: 'Support Assistant' });
    expect(screen.getByText(`run_${RUN_ID.slice(0, 8)}`)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Copy the full run ID' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(RUN_ID));
  });

  it('draws no timeline at all when the run recorded no steps', async () => {
    // A crew chat run is the real case: it writes no `run_steps` rows, so
    // there is no wall-clock to apportion and the strip must stay away.
    stubApi(baseRoutes({ [`/api/runs/${RUN_ID}/steps`]: { items: [] } }));
    mount();

    await screen.findByText('No steps were recorded for this run.');
    expect(screen.queryByTestId('run-timeline')).toBeNull();
    // The whole section, not just the bars: with no steps there is neither a
    // map nor a timeline to head. (It used to name the old swapping heading,
    // which after the search change would have passed whatever the page did.)
    expect(screen.queryByText('The run, start to finish')).toBeNull();
  });

  it('shows a stepless run’s agent trace at run level', async () => {
    // A crew flow only runs through a conversation and records no steps, so
    // there is no StepInspector to nest the trace inside. Without a run-level
    // panel the agent's whole story would be unreachable for exactly the runs
    // the panel was written for.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: { items: [] },
        [`/api/runs/${RUN_ID}/events`]: {
          items: [
            {
              seq: 1,
              event: 'act',
              member: null,
              iteration: 1,
              step_id: 'crew',
              created_at: '2026-07-06T10:00:01Z',
              payload: { act_type: 'tool', target: 'send_refund' },
            },
            {
              seq: 2,
              event: 'observe',
              member: null,
              iteration: 1,
              step_id: 'crew',
              created_at: '2026-07-06T10:00:02Z',
              payload: { summary: 'Refund sent.' },
            },
          ],
          next_after_seq: null,
        },
      }),
    );
    mount();

    // The drawer's crew pane (step tree + inspector), not the old
    // transcript, and no "Step by step" under it: a stepless run with events
    // is a crew until its definition says otherwise.
    const pane = await screen.findByTestId('crew-run-body');
    expect(within(pane).getAllByText(/send_refund/).length).toBeGreaterThan(0);
    expect(screen.queryByTestId('agent-trace')).toBeNull();
    expect(screen.queryByText('Step by step')).toBeNull();
    expect(screen.queryByText('No steps were recorded for this run.')).toBeNull();
    expect(screen.queryByRole('tree', { name: 'Execution tree' })).toBeNull();
  });
});

describe('crewProposalTarget', () => {
  const node = (over: object) =>
    ({ id: '1', kind: 'call', depth: 1, member: null, ...over }) as Parameters<
      typeof crewProposalTarget
    >[0];
  it('targets the member for its own steps and the delegation that asked it', () => {
    expect(crewProposalTarget(node({ depth: 2, member: 'researcher' })).body).toEqual({
      member_name: 'researcher',
    });
    expect(
      crewProposalTarget(node({ kind: 'delegation', member: 'researcher' })).label,
    ).toBe('researcher’s instructions');
  });
  it('targets the crew for the lead and the turn', () => {
    expect(crewProposalTarget(node({})).body).toEqual({});
    expect(crewProposalTarget(node({ kind: 'turn', depth: 0 })).label).toBe(
      'the crew’s instructions',
    );
  });
});

describe('trace-to-fix actions', () => {
  it('a crew run reads in the crew pane, and a fix goes to the member picked', async () => {
    // The bookkeeping rows ("delegate:…") used to fill a "Step by step" of
    // their own; the definition says crew, so the crew pane replaces it.
    const ev = (seq: number, event: string, member: string | null, payload: object) => ({
      seq,
      event,
      member,
      iteration: 1,
      step_id: 'crew',
      created_at: '2026-07-06T10:00:01Z',
      payload,
    });
    const fetchMock = stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/definition`]: {
          source: 'version',
          flow_version: 3,
          definition: { api_version: 'tamtree.dev/v1', flow_type: 'crew', nodes: [], connections: [] },
        },
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [step({ node_type: 'crew.delegate', node_id: 'delegate:1:researcher' })],
        },
        [`/api/runs/${RUN_ID}/events`]: {
          items: [
            ev(1, 'act', null, { act_type: 'delegate', target: 'researcher', call_id: 'c1' }),
            ev(2, 'act', 'researcher', {
              act_type: 'tool',
              target: 'web_search',
              call_id: 'c2',
              delegation_id: 'c1',
            }),
            ev(3, 'observe', 'researcher', { summary: 'Found it.', call_id: 'c2', delegation_id: 'c1' }),
            ev(4, 'observe', null, { summary: 'Done.', call_id: 'c1' }),
          ],
          next_after_seq: null,
        },
        '/api/change-proposals': { id: 'p1', status: 'open' },
      }),
    );
    mount();

    const pane = await screen.findByTestId('crew-run-body');
    expect(screen.queryByText('Step by step')).toBeNull();
    fireEvent.click(await within(pane).findByText('Asked researcher'));
    fireEvent.click(within(pane).getByText('Suggest a fix'));
    fireEvent.change(
      await screen.findByLabelText(/What should researcher’s instructions say instead\?/),
      { target: { value: 'Cite it.' } },
    );
    fireEvent.click(screen.getByText('Save suggestion'));

    expect(await screen.findByText(/Suggestion saved/)).toBeTruthy();
    const created = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/api/change-proposals') && init?.method === 'POST',
    );
    expect(JSON.parse(String(created?.[1]?.body))).toMatchObject({
      run_id: RUN_ID,
      member_name: 'researcher',
    });
  });

  it('adds the selected step as an eval case in a chosen suite', async () => {
    const fetchMock = stubApi(
      baseRoutes({
        '/api/eval-suites': { items: [{ id: 's1', name: 'Refund answers', case_count: 2 }] },
        [`/api/eval-suites/s1/cases/from-run/${RUN_ID}`]: { id: 'c1', suite_id: 's1' },
      }),
    );
    mount();

    // The last step ("greet") is auto-selected; a data node still seeds cases.
    fireEvent.click(await screen.findByText('Add to eval suite'));
    await screen.findByText('Refund answers'); // suites loaded into the picker
    fireEvent.change(screen.getByLabelText('Which suite should test it?'), {
      target: { value: 's1' },
    });
    fireEvent.click(screen.getByText('Save as test case'));

    expect(await screen.findByText(/now a test case in/)).toBeTruthy();
    const seed = fetchMock.mock.calls.find(([url]) =>
      String(url).includes(`/api/eval-suites/s1/cases/from-run/${RUN_ID}`),
    );
    expect(seed).toBeTruthy();
    expect(seed?.[1]?.method).toBe('POST');
    expect(JSON.parse(String(seed?.[1]?.body))).toEqual({ node_id: 'greet' });
  });

  it('suggests a member instruction fix from a crew delegation step', async () => {
    const fetchMock = stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            step({
              node_type: 'crew.delegate',
              node_id: 'delegate:3:researcher',
              duration_ms: 900,
            }),
          ],
        },
        [`/api/runs/${RUN_ID}/nodes/delegate:3:researcher/output`]: {
          node_id: 'delegate:3:researcher',
          output_ref: null,
          ports: {},
        },
        '/api/change-proposals': { id: 'p1', status: 'open' },
      }),
    );
    mount();

    fireEvent.click(await screen.findByText('Suggest a fix'));
    fireEvent.change(
      await screen.findByLabelText(/What should researcher’s instructions say instead\?/),
      { target: { value: 'Always cite the source.' } },
    );
    fireEvent.click(screen.getByText('Save suggestion'));

    expect(await screen.findByText(/Suggestion saved/)).toBeTruthy();
    const created = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/api/change-proposals') && init?.method === 'POST',
    );
    expect(created).toBeTruthy();
    expect(JSON.parse(String(created?.[1]?.body))).toEqual({
      run_id: RUN_ID,
      proposed_value: 'Always cite the source.',
      rationale: '',
      member_name: 'researcher',
    });
  });
});

describe('RunDetailPage', () => {
  /**
   * The acceptance criterion, and the reason the workspace has a fixed height.
   *
   * The layout this replaced put a detail card beside the step list in a page
   * grid, so the card grew or shrank with whatever the step had produced and the
   * whole page re-laid out under the reader — picking step 4 to read it could
   * push step 4 off screen. The design asks for `423 → 423`;
   * this is that assertion.
   *
   * jsdom does not lay out, so the height cannot be measured here — what *is*
   * testable is the mechanism that moved the page: `scrollIntoView` and
   * `focus()` both walk every scrollable ancestor, and on a page the outermost
   * one is the document. `RunTree` now scrolls its own scroller and focuses with
   * `preventScroll`, so neither reaches the window.
   */
  it('does not move the page when a step is selected', async () => {
    const scrolled: unknown[] = [];
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    vi.spyOn(window, 'scrollTo').mockImplementation((...args: unknown[]) => {
      scrolled.push(args);
    });

    stubApi(baseRoutes());
    mount();

    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    const rows = within(tree).getAllByRole('treeitem');
    expect(rows.length).toBeGreaterThan(1);

    const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus');
    fireEvent.click(rows[rows.length - 1]);
    fireEvent.keyDown(rows[rows.length - 1], { key: 'ArrowUp' });

    // Nothing asked the document to scroll, and nothing asked the browser to
    // scroll an element into view by walking its ancestors.
    expect(scrolled).toEqual([]);
    expect(scrollIntoView).not.toHaveBeenCalled();
    // Keyboard navigation focuses the next row, and does it without scrolling.
    expect(focusSpy).toHaveBeenCalled();
    for (const call of focusSpy.mock.calls) {
      expect(call[0]).toEqual({ preventScroll: true });
    }
  });

  /* The error state used to be a bare sentence in a `p-8` div, so a
     transient fetch failure was indistinguishable from a permanent one and the
     only way out was the browser's back button. */
  it('offers a Retry when the run will not load, and re-asks for it', async () => {
    const routes = baseRoutes();
    delete (routes as Record<string, unknown>)[`/api/runs/${RUN_ID}`];
    const fetchMock = stubApi(routes);
    mount();

    expect(await screen.findByText(/Couldn’t load this run/)).toBeTruthy();

    const runCalls = () =>
      fetchMock.mock.calls.filter(([input]) => String(input).endsWith(`/api/runs/${RUN_ID}`)).length;
    const before = runCalls();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await vi.waitFor(() => expect(runCalls()).toBeGreaterThan(before));
  });

  it('names each step after the step, and says what kind of step it is', async () => {
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    /* Made the flat list's `1 · Manual trigger` rows a tree, and later moved
       naming into the model — one `describe` on the page, and the tree and the
       pane's sentence read it alike.

       The name is the **step's**, humanised from its id, not its type's. A
       browser check of the first cut showed why: a flow with two Set Fields
       steps drew two identical rows, because a manifest name belongs to a node
       type. The flat list hid it behind its `1 ·` / `2 ·` numbering. */
    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    expect(within(tree).getByText('Start')).toBeTruthy();
    expect(within(tree).getByText('Greet')).toBeTruthy();
    // The type has not been lost — it moved to the line under the name, which
    // is the half a *type* genuinely knows.
    expect(within(tree).getAllByText(/trigger|fields/i).length).toBeGreaterThan(0);
    // The sentence speaks the same words, and the raw id survives in the
    // row's title rather than being replaced by them.
    expect(await screen.findByText(/^Greet /)).toBeTruthy();
    expect(within(tree).getByText('Start').closest('[role="treeitem"]')?.getAttribute('title'))
      .toContain('(start)');
    /* The last step is auto-selected and its persisted output is shown — as a
       record, field name beside value, rather than the `JSON.stringify` dump
       this page used to print. The literal
       `"greeting": "hello"` now lives behind the JSON tab. */
    expect(await screen.findByText('greeting')).toBeTruthy();
    expect(screen.getByText('hello')).toBeTruthy();
  });

  /* The page-level **Output** section is gone, and this is the test that says
     so rather than the one that has quietly stopped asserting anything: an
     assembled output no longer draws a second copy of the run's JSON above the
     map. What it still does is enable the hero's *Download the output*, which
     is what the fetch is now for. */
  it('draws no page-level Output section, even with an assembled output', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/output`]: {
          output_ref: 'ws/w/runs/r/steps/greet/output.json',
          ports: { main: [{ json: { greeting: 'hello' } }] },
        },
      }),
    );
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByText('What this run produced.')).toBeNull();
    expect(
      await screen.findByRole('button', { name: /Download the output/i }),
    ).not.toHaveAttribute('disabled');
  });

  it('auto-selects the failed step and shows its error', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            step({}),
            step({
              step_index: 1,
              node_id: 'greet',
              node_type: 'tamtree.set',
              status: 'failed',
              error: { message: 'boom: bad expression' },
            }),
          ],
        },
        [`/api/runs/${RUN_ID}/nodes/greet/output`]: {
          node_id: 'greet',
          output_ref: null,
          ports: {},
        },
      }),
    );
    mount();

    /* The tree opens itself on the failure — `useRunTree` does it, and it
       walks into sub-flows, which `autoPickStep` never could. The pane leads
       with a sentence rather than a `Step 2 · …` header. */
    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    expect(within(tree).getByRole('treeitem', { selected: true })).toBeTruthy();
    // One line of the failure's trace block now, not an element of its own.
    expect(await screen.findByText(/boom: bad expression/)).toBeTruthy();
  });

  it('lays out an expression failure so the author knows what to change', async () => {
    // The error bag the worker writes: the sentence, plus the coordinates
    // that turn it into a fix — which parameter, the expression as written, and
    // the next move. Each is its own line because each answers a different
    // question; running them together is what sent people to the logs.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            step({
              node_id: 'greet',
              status: 'failed',
              error: {
                code: 'EXPR_ERROR',
                field: 'url',
                expression: " $json['data']['items'] ",
                message: "$json['data'] is empty (null), so ['items'] cannot be read from it",
                hint: "Check that an earlier step actually produces $json['data'].",
              },
            }),
          ],
        },
        [`/api/runs/${RUN_ID}/nodes/greet/output`]: {
          node_id: 'greet',
          output_ref: null,
          ports: {},
        },
      }),
    );
    mount();

    expect(await screen.findByText(/Problem with the “url” setting/)).toBeTruthy();
    expect(screen.getByText(/is empty \(null\), so \['items'\] cannot be read/)).toBeTruthy();
    /* Shown back in the braces the author typed, so it is findable by eye in
       the parameter they are about to open.: the shared pane prints it as a
       line of the failure's trace block — `at step "…"` above it — rather than
       as a bare element of its own. */
    expect(screen.getByText(/expression \{\{ \$json\['data'\]\['items'\] \}\}/)).toBeTruthy();
    expect(screen.getByText(/Check that an earlier step/)).toBeTruthy();
    // Nothing from the interpreter reaches the page.
    expect(document.body.textContent).not.toContain('NoneType');
  });

  // --- The failure banner ------------------------------------------------

  /** A failed run row carrying the classified error, as `runs.error` stores it
   *  (jsonb written by the worker: every value a string). */
  const failedRun = (error: Record<string, string>) => ({
    ...(baseRoutes()[`/api/runs/${RUN_ID}`] as Record<string, unknown>),
    status: 'failed',
    error,
  });

  it('tells the reader a platform failure was not their workflow, and leaks nothing', async () => {
    // The motivating incident: an unapplied migration, which the tenant can do
    // nothing about and must never be shown the SQL for.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: failedRun({
          code: 'platform.schema_drift',
          category: 'platform',
          message:
            'An internal error occurred while running this workflow. This is not caused by ' +
            'your workflow configuration. Ref: ERR-0199.',
          ref: 'ERR-0199',
          attempt: '1',
          node_id: '',
        }),
      }),
    );
    const { container } = mount();

    const banner = await screen.findByTestId('run-failure-banner');
    expect(banner.getAttribute('data-category')).toBe('platform');
    expect(within(banner).getByText(/internal platform error/i)).toBeTruthy();
    expect(within(banner).getByText('ERR-0199')).toBeTruthy();
    for (const leak of ['allow_autonomous', 'UndefinedColumn', 'SELECT', 'Traceback', 'asyncpg']) {
      expect(container.textContent).not.toContain(leak);
    }
    // Nothing to open: a platform fault has no step for the tenant to go fix.
    expect(screen.queryByRole('link', { name: /Open the step/ })).toBeNull();
  });

  it('sends a workflow failure to the step that caused it', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: failedRun({
          code: 'workflow.invalid_expression',
          category: 'workflow',
          message: 'The expression in "greet" refers to a step that has not run.',
          ref: 'ERR-0200',
          attempt: '1',
          node_id: 'greet',
        }),
      }),
    );
    mount();

    const banner = await screen.findByTestId('run-failure-banner');
    expect(banner.getAttribute('data-category')).toBe('workflow');
    // Their fault, their words: the worker's own sentence is domain language.
    expect(within(banner).getByTestId('run-failure-message').textContent).toContain('"greet"');
    /* the other half: the header's own way into the editor carries the run
       too. It used to link to `/flows/:id/edit` bare, so a reader who pressed
       "Open workflow" from *this* run arrived on a canvas painted from another
       one, with nothing on screen saying so. */
    expect(screen.getByRole('link', { name: 'Open workflow' }).getAttribute('href')).toBe(
      `/flows/flow-1/edit?run=${RUN_ID}`,
    );
    const link = screen.getByRole('link', { name: 'Open the step that failed' });
    /* With the run on it. Without `?run=`, this link named the right step
       on a canvas painted from whatever had run most recently — so the step
       that failed *here* could be shown with a green ring from another run,
       inspector open on it. The one screen the link exists to produce was the
       one it could get wrong. */
    expect(link.getAttribute('href')).toBe(`/flows/flow-1/edit?node=greet&run=${RUN_ID}`);
  });

  // --- the loop ramp: what a many-item failure cost, and what to do about it ----

  /** A failed run whose failed step was carrying `items`, as the worker records
   *  it on `run_steps.error` (jsonb, every value a string). */
  const failedWithItems = (items: string | null, category = 'workflow') =>
    baseRoutes({
      [`/api/runs/${RUN_ID}`]: failedRun({
        code: `${category}.invalid_expression`,
        category,
        message: 'The vendor refused the request.',
        ref: 'ERR-0300',
        attempt: '1',
        node_id: 'greet',
      }),
      [`/api/runs/${RUN_ID}/steps`]: {
        items: [
          step({}),
          step({
            step_index: 1,
            node_id: 'greet',
            node_type: 'tamtree.set',
            status: 'failed',
            error: {
              code: 'RuntimeError',
              message: 'boom',
              ...(items === null ? {} : { input_items: items }),
            },
          }),
        ],
      },
    });

  it('says how much a many-item step lost, and names the action that would keep it', async () => {
    stubApi(failedWithItems('50'));
    mount();

    const hint = await screen.findByTestId('run-failure-batch-loss');
    expect(hint.textContent).toContain('50 items');
    expect(hint.textContent).toContain('all 50 were lost');
    // The fix is a button in the editor this banner already links to, so the
    // sentence names it rather than sending the reader off to read a page.
    expect(hint.textContent).toContain('Move into a loop');
  });

  it('stays quiet for a step that was only carrying one item', async () => {
    // One item lost is one item lost — there is no batch to save, so the
    // suggestion would be noise on the banner that matters.
    stubApi(failedWithItems('1'));
    mount();

    await screen.findByTestId('run-failure-banner');
    expect(screen.queryByTestId('run-failure-batch-loss')).toBeNull();
  });

  it('says it on a platform fault too — 50 items is 50 items, whoever is to blame', async () => {
    // Losing the batch is a statement about blast radius, not about fault. And
    // the commonest many-item failure there is — a vendor that will not answer
    // — lands as `platform.unexpected` today (httpx's `ConnectError` misses
    // `classify`'s `transient.network` arm), so suppressing here would have
    // hidden the hint from exactly the runs that most need it.
    stubApi(failedWithItems('50', 'platform'));
    mount();

    const hint = await screen.findByTestId('run-failure-batch-loss');
    expect(hint.textContent).toContain('all 50 were lost');
  });

  it('stays quiet for a run from before the count was recorded', async () => {
    stubApi(failedWithItems(null));
    mount();

    await screen.findByTestId('run-failure-banner');
    expect(screen.queryByTestId('run-failure-batch-loss')).toBeNull();
  });

  // --- The operator's capture, when the deployment serves it ------

  it('keeps the technical details collapsed under the banner when they are served', async () => {
    // `TAMTREE_SHOW_ERROR_DETAILS` on a dev box: the same incident, read by the
    // person who can actually fix it. Blame still leads; the traceback is a
    // click below it.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...failedRun({
            code: 'platform.schema_drift',
            category: 'platform',
            message: 'An internal error occurred while running this workflow. Ref: ERR-0201.',
            ref: 'ERR-0201',
            attempt: '1',
            node_id: '',
          }),
          error_details: {
            ref: 'ERR-0201',
            captured_at: '2026-08-03T01:02:03Z',
            activity: 'run_crew_segment',
            attempt: 1,
            exception_class: 'asyncpg.exceptions.UndefinedColumnError',
            message: 'column at.allow_autonomous does not exist',
            traceback: 'Traceback (most recent call last):\n  SELECT at.allow_autonomous\n',
            context: { chain: ['sqlalchemy.exc.ProgrammingError'] },
          },
        },
      }),
    );
    mount();

    const details = await screen.findByTestId('run-failure-details');
    // Collapsed: the flag says who is reading, not that a traceback should be
    // the first thing they meet.
    expect((details as HTMLDetailsElement).open).toBe(false);
    expect(details.textContent).toContain('asyncpg.exceptions.UndefinedColumnError');
    expect(details.textContent).toContain('allow_autonomous');
    expect(details.textContent).toContain('run_crew_segment');
    // The banner above it is unchanged — still the sanitized sentence.
    const banner = await screen.findByTestId('run-failure-banner');
    expect(within(banner).getByText(/internal platform error/i)).toBeTruthy();
  });

  it('renders no details section on a deployment that does not serve them', async () => {
    // The default, and the shape of every multi-tenant install: the field is
    // absent because the API holds no connection that can read it.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: failedRun({
          code: 'platform.schema_drift',
          category: 'platform',
          message: 'An internal error occurred while running this workflow. Ref: ERR-0202.',
          ref: 'ERR-0202',
          attempt: '1',
          node_id: '',
        }),
      }),
    );
    mount();

    expect(await screen.findByTestId('run-failure-banner')).toBeTruthy();
    expect(screen.queryByTestId('run-failure-details')).toBeNull();
  });

  it('shows no banner for a run that ended any other way', async () => {
    stubApi(
      baseRoutes({
        // A cancel writes its reason to the same column — it is an outcome, not
        // a fault, and dressing it up as one would misreport what happened.
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as Record<string, unknown>),
          status: 'cancelled',
          error: { message: 'budget_exceeded', node_id: '' },
        },
      }),
    );
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByTestId('run-failure-banner')).toBeNull();
  });

  // --- Vendor deep links ---------------------------------------------

  it('offers a link to each platform that can address this trace', async () => {
    // The links come from the editor registry (M2-a): per-workspace trace
    // export is the enterprise edition's, which fills the slot.
    registerEditorExtension({
      name: 'trace-links-test',
      runTraceLinks: async () => [
        { id: 'c1', name: 'Our Langfuse', url: 'https://lf.example.com/project/p1/traces/abc123' },
      ],
    });
    onTestFinished(() => unregisterEditorExtension('trace-links-test'));
    stubApi(baseRoutes());
    mount();

    /* Moved these out of the hero cluster and into the fold's Related,
       where a link to somebody else's product reads as somewhere to go next
       rather than as one of the run's own actions. */
    const link = await screen.findByRole('link', { name: /Detailed trace in Our Langfuse/ });
    expect(link.getAttribute('href')).toBe('https://lf.example.com/project/p1/traces/abc123');
    // A third-party tab, and never a referrer carrying our URL.
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
  });

  it('shows no link when the workspace exports nowhere addressable', async () => {
    // No extension fills the trace-link slot: the community edition's answer.
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByRole('link', { name: /Detailed trace/ })).toBeNull();
    expect(screen.getByText('No trace platform is connected to this workspace.')).toBeTruthy();
    expect(screen.queryByText(/no stub for|not_found/)).toBeNull();
  });
});

// --- The approval gate ---------------------------------------------

const APPROVAL_EVENT = {
  seq: 4,
  event: 'awaiting_human',
  member: null,
  iteration: null,
  step_id: 'gate',
  created_at: '2026-07-06T10:00:02',
  payload: {
    event: 'awaiting_human',
    kind: 'approval',
    prompt: 'Refund 40?',
    payload: { node_id: 'gate', step_id: 'gate', message: 'Refunds go out tonight.' },
  },
};

function parkedRoutes(overrides: Record<string, unknown> = {}) {
  const base = baseRoutes();
  return {
    ...base,
    [`/api/runs/${RUN_ID}`]: { ...(base[`/api/runs/${RUN_ID}`] as object), status: 'awaiting_human' },
    [`/api/runs/${RUN_ID}/events`]: { items: [APPROVAL_EVENT], next_after_seq: null },
    ...overrides,
  };
}

/** `stubApi`, plus a chosen status for the cancel POST. */
function stubApiWithCancel(routes: Record<string, unknown>, cancelStatus = 202) {
  const fetchMock = stubApi(routes);
  const passthrough = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    if (init?.method === 'POST' && path === `/api/runs/${RUN_ID}/cancel`) {
      const body =
        cancelStatus === 202
          ? { run_id: RUN_ID }
          : { error: { code: 'conflict', message: 'run has already finished' } };
      return new Response(JSON.stringify(body), {
        status: cancelStatus,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return passthrough(input, init);
  });
  return fetchMock;
}

describe('stopping a run', () => {
  it('offers no Stop button once a run has finished', async () => {
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Stop run' })).toBeNull();
  });

  it('confirms, then requests the cancel, for a run still in progress', async () => {
    const fetchMock = stubApiWithCancel(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
          status: 'running',
        },
      }),
    );
    mount();

    fireEvent.click(await screen.findByRole('button', { name: 'Stop run' }));
    expect(screen.getByText('Stop this run?')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await vi.waitFor(() => {
      const posted = fetchMock.mock.calls.find(
        ([input, init]) =>
          init?.method === 'POST' && String(input).endsWith(`/api/runs/${RUN_ID}/cancel`),
      );
      expect(posted).toBeTruthy();
    });
  });

  it('says so when a run has already finished underneath the request', async () => {
    stubApiWithCancel(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
          status: 'running',
        },
      }),
      409,
    );
    mount();

    fireEvent.click(await screen.findByRole('button', { name: 'Stop run' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    expect(await screen.findByText('run has already finished')).toBeTruthy();
  });
});

/** `stubApi`, plus a chosen status for the decision POST. */
function stubApiWithDecision(routes: Record<string, unknown>, decisionStatus = 202) {
  const fetchMock = stubApi(routes);
  const passthrough = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
    if (init?.method === 'POST' && path === `/api/runs/${RUN_ID}/human`) {
      const body =
        decisionStatus === 202
          ? { run_id: RUN_ID }
          : { error: { code: 'conflict', message: 'run is not waiting for anyone' } };
      return new Response(JSON.stringify(body), {
        status: decisionStatus,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return passthrough(input, init);
  });
  return fetchMock;
}

describe('the approval banner', () => {
  it('mounts the shared banner on a parked run, and sends its decision', async () => {
    // The banner's own cases live in `components/runs/ApprovalBanner.test.tsx`;
    // what this asserts is the page's wiring — the right run, the right gate.
    const fetchMock = stubApiWithDecision(parkedRoutes());
    mount();

    expect(await screen.findByText('Refund 40?')).toBeTruthy();
    expect(screen.getByText(/Refunds go out tonight\./)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Yes, approve' }));

    await vi.waitFor(() => {
      const posted = fetchMock.mock.calls.find(
        ([input, init]) =>
          init?.method === 'POST' &&
          String(input).endsWith(`/api/runs/${RUN_ID}/human`),
      );
      expect(posted).toBeTruthy();
      expect(JSON.parse(String(posted![1]!.body))).toEqual({
        node_id: 'gate',
        decision: 'approve',
        message: '',
      });
    });
  });

  it('is absent on a run nobody is waiting on', async () => {
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Yes, approve' })).toBeNull();
  });

  it('does not tell a parked run that all its steps finished', async () => {
    // Found in a browser, on the first run that ever parked on a gate: the
    // progress tile special-cased running/queued and failed, so `awaiting_human`
    // fell through to the terminal wording while the gate step was still open.
    stubApi(parkedRoutes());
    mount();

    expect(await screen.findByText('waiting on your decision')).toBeTruthy();
    expect(screen.queryByText('all steps finished')).toBeNull();
  });
});

describe('the hero\u2019s one primary \u2014 \u00a75', () => {
  it('offers a finished run the one thing left worth doing to it', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}/output`]: {
          output_ref: 'ws/w/runs/r/steps/greet/output.json',
          ports: { main: [{ json: { greeting: 'hello' } }] },
        },
      }),
    );
    mount();

    const save = await screen.findByRole('button', { name: 'Download the output' });
    await vi.waitFor(() => expect(save).toBeEnabled());
  });

  it('keeps the primary in place, disabled, for a run that assembled nothing', async () => {
    // The skill's rule: a primary that comes and goes moves every button beside
    // it. A cancelled run and a flow shape with no assembled output are both
    // this case, and neither is an error.
    stubApi(baseRoutes({ [`/api/runs/${RUN_ID}/output`]: { output_ref: null, ports: {} } }));
    mount();

    expect(await screen.findByRole('button', { name: 'Download the output' })).toBeDisabled();
  });

  it('sends a failed run to its failure instead', async () => {
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
          status: 'failed',
        },
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            step({}),
            step({
              step_index: 1,
              node_id: 'greet',
              node_type: 'tamtree.set',
              status: 'failed',
              error: { message: 'boom' },
            }),
          ],
        },
      }),
    );
    mount();

    const jump = await screen.findByRole('button', { name: 'Take me to the problem' });
    fireEvent.click(jump);
    // It selects the row that failed \u2014 which the tree had already opened
    // itself on, so what this asserts is that the button does not undo it.
    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    expect(within(tree).getByRole('treeitem', { selected: true })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Download the output' })).toBeNull();
  });

  it('makes the decision the primary on a parked run, and keeps Stop beside it', async () => {
    stubApi(parkedRoutes());
    mount();

    // The page exists to answer the question; stopping is still possible, but
    // it is not what a reader of a parked run came for.
    expect(await screen.findByRole('button', { name: 'Review the decision' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Stop run' })).toBeTruthy();
  });

  it('counts what the gate is holding, and can count to one', async () => {
    // "Review the 1 items" is what the browser showed. A gate over one item and
    // a gate over four hundred are different decisions, which is the whole
    // reason the count is in the label.
    const withCount = (items: number) => ({
      ...APPROVAL_EVENT,
      payload: {
        ...APPROVAL_EVENT.payload,
        payload: { ...APPROVAL_EVENT.payload.payload, items_count: items },
      },
    });
    stubApi(
      parkedRoutes({
        [`/api/runs/${RUN_ID}/events`]: { items: [withCount(1)], next_after_seq: null },
      }),
    );
    const view = mount();
    expect(await screen.findByRole('button', { name: 'Review the item' })).toBeTruthy();
    view.unmount();

    stubApi(
      parkedRoutes({
        [`/api/runs/${RUN_ID}/events`]: { items: [withCount(3)], next_after_seq: null },
      }),
    );
    mount();
    expect(await screen.findByRole('button', { name: 'Review the 3 items' })).toBeTruthy();
  });

  it('does not tell a parked run it is a permanent record', async () => {
    /* The page opens no live stream, so the tree's context fell back to "no
       stream, therefore finished" and the pane's footer called a run that is
       waiting for you an unchangeable record. */
    stubApi(parkedRoutes());
    mount();

    // Explicitly on the run root, rather than whatever the page landed on:
    // this is a claim about the run, and the run is a row you can click.
    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    fireEvent.click(within(tree).getAllByRole('treeitem')[0]);
    expect(await screen.findByText(/carries on once you answer/)).toBeTruthy();
    expect(screen.queryByText(/permanent record/)).toBeNull();
  });

  it('never offers to run anything again \u2014 \u00a75\u2019s whole point', async () => {
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /run (it )?again/i })).toBeNull();
  });
});

// --- What the run says out loud --------------------------------

describe('the live region', () => {
  const announcer = () => screen.getByTestId('run-announcer');

  it('says nothing about the run the reader arrived at', async () => {
    // Opening a finished run must not announce that it finished. The hero, the
    // badge and the stat strip all say so already, and reading it aloud on load
    // reports as news something that happened before anyone was here.
    stubApi(baseRoutes());
    mount();

    expect(await screen.findByRole('heading', { name: 'Support Assistant' })).toBeTruthy();
    expect(announcer()).toHaveAttribute('aria-live', 'polite');
    expect(announcer()).toHaveTextContent('');
  });

  it('announces the decision when a run parks while it is being read', async () => {
    // The case the region exists for: nothing on this page moves again until
    // someone answers, and a reader who cannot see the banner appear has no
    // other way to learn that.
    const routes = baseRoutes({
      [`/api/runs/${RUN_ID}`]: {
        ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
        status: 'running',
      },
      [`/api/runs/${RUN_ID}/steps`]: {
        items: [step({}), step({ step_index: 1, node_id: 'gate', node_type: 'tamtree.approval', status: 'running' })],
      },
    });
    stubApi(routes);
    mount();

    await screen.findByRole('tree', { name: 'Execution tree' });
    expect(announcer()).toHaveTextContent('');

    Object.assign(routes, {
      [`/api/runs/${RUN_ID}`]: {
        ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
        status: 'awaiting_human',
      },
      [`/api/runs/${RUN_ID}/events`]: { items: [APPROVAL_EVENT], next_after_seq: null },
    });
    FakeEventSource.last?.emit('awaiting_human', { event: 'awaiting_human', run_id: RUN_ID });

    // The gate's own prompt, which is the question — not the step's name, which
    // would only say where the run stopped.
    await vi.waitFor(() =>
      expect(announcer()).toHaveTextContent('Waiting for you. Refund 40? needs a decision.'),
    );
  });

  it('announces a run that finishes under the reader', async () => {
    const routes = baseRoutes({
      [`/api/runs/${RUN_ID}`]: {
        ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
        status: 'running',
      },
      [`/api/runs/${RUN_ID}/steps`]: {
        items: [step({}), step({ step_index: 1, node_id: 'greet', node_type: 'tamtree.set', status: 'running' })],
      },
    });
    stubApi(routes);
    mount();

    await screen.findByRole('tree', { name: 'Execution tree' });
    expect(announcer()).toHaveTextContent('');

    Object.assign(routes, {
      [`/api/runs/${RUN_ID}`]: baseRoutes()[`/api/runs/${RUN_ID}`],
      [`/api/runs/${RUN_ID}/steps`]: {
        items: [step({}), step({ step_index: 1, node_id: 'greet', node_type: 'tamtree.set' })],
      },
    });
    FakeEventSource.last?.emit('run_complete', { event: 'run_complete', run_id: RUN_ID });

    await vi.waitFor(() => expect(announcer()).toHaveTextContent('Done. 2 steps finished.'));
  });
});

// --- The workflow that actually ran ---------------------------

const DEFINITION = {
  api_version: 'tamtree.dev/v1',
  flow_type: 'pipeline',
  nodes: [
    { id: 'start', type: 'tamtree.manual_trigger', type_version: 1, params: {}, position: [0, 0], settings: {}, credentials: {} },
    { id: 'greet', type: 'tamtree.set', type_version: 1, params: {}, position: [240, 0], settings: {}, credentials: {} },
  ],
  connections: [{ from_node: 'start', from_port: 'main', to_node: 'greet', to_port: 'main' }],
  nodes_in_order: ['start', 'greet'],
};

describe('the workflow that ran', () => {
  /** `GET /api/runs/{id}/definition` — one route for both a published version
   *  and a draft test-run's snapshot. The page used to ask in two halves and
   *  could only answer one. */
  const ranDefinition = (definition: unknown, source = 'version', flow_version = 3) => ({
    [`/api/runs/${RUN_ID}/definition`]: { source, flow_version, definition },
  });

  it('reads the workflow the run executed, and the pane can say where a step’s input came from', async () => {
    // Until recently the page passed no canvas node ids at all, so **every row had an
    // empty `stepId`** — and `Input`'s first branch is `if (!node.stepId)`, the
    // one written for a row inside a sub-flow. So the second step of a two-step
    // run was told "this row ran inside another flow, so its input is not on
    // this canvas", on the page whose entire subject is that flow. Not a
    // missing feature: a false sentence.
    const fetchMock = stubApi(
      baseRoutes({
        ...ranDefinition(DEFINITION),
        [`/api/runs/${RUN_ID}/steps`]: {
          items: [
            step({}),
            step({ step_index: 1, node_id: 'greet', node_type: 'tamtree.set', items_in: 1 }),
          ],
        },
        [`/api/runs/${RUN_ID}/nodes/start/output`]: {
          node_id: 'start',
          output_ref: 'ref',
          ports: { main: [{ json: { hello: 'world' } }] },
        },
      }),
    );
    mount();

    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    fireEvent.click(within(tree).getByText('Greet'));
    fireEvent.mouseDown(await screen.findByRole('tab', { name: 'Input' }), { button: 0 });

    // Both halves in the reader's words: the sentence names the source too, so the
    // sentence does not read `Greet received 1 item from start.` under a header
    // saying *Start*.
    expect(await screen.findByText('Greet received 1 item from Start.')).toBeTruthy();
    expect(screen.queryByText(/ran inside another flow/)).toBeNull();
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).endsWith(`/api/runs/${RUN_ID}/definition`)),
    ).toBe(true);
  });

  it('asks one route, never the flow it belongs to', async () => {
    // The old page asked `/api/flows/{id}` for a draft test run — the live
    // draft, which may have been edited any number of times since. That request
    // is the bug, not a fallback: whatever it returned, the page could not say
    // it was the workflow that ran.
    const fetchMock = stubApi(baseRoutes(ranDefinition(DEFINITION, 'snapshot', 0)));
    mount();

    await screen.findByRole('tree', { name: 'Execution tree' });
    await vi.waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).endsWith(`/api/runs/${RUN_ID}/definition`)),
      ).toBe(true),
    );
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/api/flows/flow-1'))).toBe(
      false,
    );
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/versions/'))).toBe(false);
  });

  /** `start → gate`, and the gate's two ports going to `pay` and `refuse`. */
  const BRANCHED = {
    ...DEFINITION,
    nodes: [
      ...DEFINITION.nodes,
      { id: 'gate', type: 'tamtree.if', type_version: 1, params: {}, position: [480, 0], settings: {}, credentials: {} },
      { id: 'pay', type: 'tamtree.set', type_version: 1, params: {}, position: [720, -80], settings: {}, credentials: {} },
      { id: 'refuse', type: 'tamtree.set', type_version: 1, params: {}, position: [720, 80], settings: {}, credentials: {} },
    ],
    connections: [
      ...DEFINITION.connections,
      { from_node: 'greet', from_port: 'main', to_node: 'gate', to_port: 'main' },
      { from_node: 'gate', from_port: 'true', to_node: 'pay', to_port: 'main' },
      { from_node: 'gate', from_port: 'false', to_node: 'refuse', to_port: 'main' },
    ],
  };

  /** The run that took the `true` branch: nothing at all was recorded for
   *  `refuse`, which is exactly what never-ran rows exist to draw. */
  const BRANCHED_STEPS = {
    items: [
      step({}),
      step({ step_index: 1, node_id: 'greet', node_type: 'tamtree.set' }),
      step({
        step_index: 2,
        node_id: 'gate',
        node_type: 'tamtree.if',
        ports: { true: 1, false: 0 },
      }),
      step({ step_index: 3, node_id: 'pay', node_type: 'tamtree.set' }),
    ],
  };

  it('draws the step the run went around, because it knows the graph that ran', async () => {
    // The synthesised rows are gated on `versionMatches`, which the editor can
    // only hope for — its canvas *is* the draft — and which is a fact here,
    // because the page fetched the workflow the run executed. Without the row,
    // a branch a run never took simply is not in the tree, and the reader is
    // left to notice an absence.
    stubApi(
      baseRoutes({
        ...ranDefinition(BRANCHED),
        [`/api/runs/${RUN_ID}/steps`]: BRANCHED_STEPS,
      }),
    );
    mount();

    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    await vi.waitFor(() => expect(within(tree).getByText('Refuse')).toBeTruthy());
    expect(within(tree).getByText('Pay')).toBeTruthy();
  });

  it('draws the untaken branch for a draft test run too, from its snapshot', async () => {
    // This is the inversion the snapshot route bought. A draft run's definition
    // used to be read from the *live* draft, which may have moved on — so the
    // page refused to synthesise a row it could not stand behind. The snapshot
    // is what the worker was handed, so the claim is as good as a version's and
    // the run reads the same either way.
    stubApi(
      baseRoutes({
        ...ranDefinition(BRANCHED, 'snapshot', 0),
        [`/api/runs/${RUN_ID}/steps`]: BRANCHED_STEPS,
      }),
    );
    mount();

    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    await vi.waitFor(() => expect(within(tree).getByText('Refuse')).toBeTruthy());
    expect(within(tree).getByText('Pay')).toBeTruthy();
  });

  it('draws the run anyway when the workflow it ran is gone', async () => {
    // A pruned version, or a draft run from before snapshots: the route 404s,
    // and the page's subject is the run, which is unaffected. It degrades to
    // what it drew before this query existed.
    stubApi(
      baseRoutes({
        [`/api/runs/${RUN_ID}`]: {
          ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
          flow_version: 9,
        },
      }),
    );
    mount();

    const tree = await screen.findByRole('tree', { name: 'Execution tree' });
    expect(within(tree).getByText('Greet')).toBeTruthy();
    expect(screen.queryByText(/no stub for|not_found/)).toBeNull();
  });
});

describe('a chat turn walks its conversation', () => {
  const CHAT = '01980000-0000-7000-8000-0000000000c1';
  const turnRun = (id: string, turn: number) => ({
    ...(baseRoutes()[`/api/runs/${RUN_ID}`] as object),
    id,
    trigger_type: 'chat',
    conversation_id: CHAT,
    turn,
  });

  function chatRoutes() {
    const base = baseRoutes();
    return {
      ...base,
      [`/api/runs/${RUN_ID}`]: turnRun(RUN_ID, 2),
      // `?conversation_id=` answers newest first, as the API does; the flow
      // walk is not asked for at all.
      '/api/runs': {
        items: [turnRun('turn-3', 3), turnRun(RUN_ID, 2), turnRun('turn-1', 1)],
        next_cursor: null,
      },
    };
  }

  it('says which turn of how many, and links to the conversation', async () => {
    stubApi(chatRoutes());
    mount();

    const link = await screen.findByRole('link', { name: 'conversation' });
    expect(link).toHaveAttribute('href', `/conversations/${CHAT}`);
    // The meta line, and the pager.
    expect((await screen.findAllByText(/Turn 2 of 3/)).length).toBeGreaterThan(0);
    // Said as a button too, beside Open workflow.
    expect(screen.getByRole('link', { name: 'Open conversation' })).toHaveAttribute(
      'href',
      `/conversations/${CHAT}`,
    );
  });

  it('walks the chat’s turns, not the workflow’s runs', async () => {
    const fetchMock = stubApi(chatRoutes());
    mount();

    const group = await screen.findByRole('group', { name: 'Other turns of this conversation' });
    await waitFor(() => {
      expect(within(group).getByRole('button', { name: 'Next turn' })).toBeEnabled();
    });
    expect(within(group).getByRole('button', { name: 'Previous turn' })).toBeEnabled();
    // The pager says which turn, oldest to newest, not Newer / Older.
    expect(within(group).getByText('Turn 2 of 3')).toBeInTheDocument();
    expect(within(group).queryByText('Newer')).toBeNull();
    const asked = fetchMock.mock.calls.map(([input]) => String(input));
    expect(asked.some((url) => url.includes(`conversation_id=${CHAT}`))).toBe(true);
    expect(asked.some((url) => url.includes('flow_id=flow-1'))).toBe(false);
  });
});


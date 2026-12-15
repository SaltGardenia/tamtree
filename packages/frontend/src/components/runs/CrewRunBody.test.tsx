import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import type { RunEventOut } from '../../lib/api/flows';
import { crewParts, isConversationRun } from './AgentTracePanel';
import {
  CrewRunBody,
  crewAnswer,
  crewPartStatus,
  linkedStep,
  workSummary,
  type CrewFocus,
} from './CrewRunBody';
import { ConversationPanel } from './CrewTranscript';
import { turnTree } from './step-tree';

const RUN_ID = '01980000-0000-7000-8000-00000000000a';

const event = (overrides: Partial<RunEventOut> & { event: string }): RunEventOut => ({
  seq: 1,
  member: null,
  iteration: 1,
  step_id: 'crew',
  created_at: '2026-11-04T01:44:00Z',
  payload: {},
  ...overrides,
});

/* The incident's shape: the lead asks two members; the researcher comes back,
   the fact checker is mid-fetch when the run fails. */
const EVENTS: RunEventOut[] = [
  event({ event: 'think', seq: 1, payload: { summary: 'Split the market work.' } }),
  event({
    event: 'act',
    seq: 2,
    payload: { act_type: 'delegate', target: 'researcher', call_id: 'call-1' },
  }),
  event({
    event: 'act',
    seq: 3,
    member: 'researcher',
    payload: { act_type: 'tool', target: 'web_fetch', delegation_id: 'call-1' },
  }),
  event({
    event: 'observe',
    seq: 4,
    member: 'researcher',
    payload: { summary: 'TAM is 4.2B.', call_id: 'call-1' },
  }),
  event({
    event: 'act',
    seq: 5,
    payload: { act_type: 'delegate', target: 'fact_checker', call_id: 'call-2' },
  }),
  event({
    event: 'act',
    seq: 6,
    member: 'fact_checker',
    payload: { act_type: 'tool', target: 'web_fetch', delegation_id: 'call-2' },
  }),
];

function mount(
  runStatus: string,
  events: RunEventOut[] = EVENTS,
  conversationId: string | null = null,
  onFocus?: (focus: CrewFocus) => void,
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <CrewRunBody
          runId={RUN_ID}
          events={events}
          loading={false}
          runStatus={runStatus}
          conversationId={conversationId}
          onFocus={onFocus}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('linkedStep', () => {
  it('takes the page’s own turn, or another only where a conversation is read', () => {
    expect(linkedStep('a', null, '?run=a&step=4')).toEqual({ runId: 'a', stepId: '4' });
    expect(linkedStep('a', null, '?run=b&step=4')).toBeNull();
    expect(linkedStep('a', 'conv', '?run=b&step=4')).toEqual({ runId: 'b', stepId: '4' });
    // A step without its turn is ambiguous: ignored.
    expect(linkedStep('a', 'conv', '?step=4')).toBeNull();
    expect(linkedStep('a', 'conv', '?run=a')).toBeNull();
  });
});

describe('isConversationRun', () => {
  const rows = (...ids: string[]) => ids.map((node_id) => ({ node_id }));
  const untagged = [event({ event: 'think', step_id: null })];

  it('is a run with a trace and no steps, or with crew events whatever its rows', () => {
    expect(isConversationRun([], EVENTS)).toBe(true);
    expect(isConversationRun(rows('a', 'b', 'c'), EVENTS)).toBe(true);
    expect(isConversationRun(rows('a', 'b', 'c'), [event({ event: 'think', step_id: 'agent_1' })])).toBe(false);
    expect(isConversationRun([], [])).toBe(false);
  });

  it('is a crew run by its lead’s usage row when its events carry no step id', () => {
    const crewRows = rows(
      'crew-usage:0',
      'crew-usage:m:1:call_1:0:Calculator',
      'code_run:m1.call_1.1.1',
      'delegate:1:Calculator',
      'crew-usage:1',
    );
    expect(isConversationRun(crewRows, untagged)).toBe(true);
    expect(isConversationRun(rows('crew-usage:0'), untagged)).toBe(true);
  });

  it('is not a workflow that nests a crew as a node', () => {
    expect(isConversationRun(rows('start', 'c.crew-usage:0', 'end'), untagged)).toBe(false);
  });
});

describe('crewParts', () => {
  it('is the whole conversation, then one part per delegation with its member’s story', () => {
    const parts = crewParts(EVENTS);
    expect(parts.map((part) => part.member)).toEqual([null, 'researcher', 'fact_checker']);
    const [, researcher, checker] = parts;
    // Its own step; what came back is the part's result, not one more row.
    expect(researcher.items).toHaveLength(1);
    expect(researcher.result?.payload.summary).toBe('TAM is 4.2B.');
    expect(researcher.open).toBe(false);
    expect(researcher.stepCount).toBe(1);
    // Never came back.
    expect(checker.items).toHaveLength(1);
    expect(checker.result).toBeNull();
    expect(checker.open).toBe(true);
  });

  it('reads a part’s status off the run’s', () => {
    const [whole, researcher, checker] = crewParts(EVENTS);
    expect(crewPartStatus(whole, 'failed')).toBe('failed');
    expect(crewPartStatus(researcher, 'failed')).toBe('succeeded');
    expect(crewPartStatus(checker, 'failed')).toBe('failed');
    expect(crewPartStatus(checker, 'running')).toBe('running');
    expect(crewPartStatus(checker, 'cancelled')).toBe('cancelled');
  });
});

/* Radix Tabs activate on mousedown, which fireEvent.click never sends. */
function openTab(name: string) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

describe('CrewRunBody (step tree and inspector)', () => {
  it('says the run worked as a conversation, and lists every step of the turn', () => {
    mount('succeeded');
    expect(screen.getByText('This run worked as one conversation, not as steps.')).toBeTruthy();
    expect(screen.queryByText(/No steps have been recorded/)).toBeNull();
    expect(screen.getByRole('option', { name: /This turn/ })).toHaveAttribute('aria-selected', 'true');
    const tree = screen.getByRole('listbox', { name: 'Steps of this turn' });
    expect(within(tree).getByText('Split the market work.')).toBeTruthy();
    expect(within(tree).getByText('Asked researcher')).toBeTruthy();
    expect(within(tree).getAllByText('web_fetch')).toHaveLength(2);
    // The researcher's answer is the delegation's output, not a row of its own.
    expect(within(tree).queryByText('TAM is 4.2B.')).toBeNull();
    const inspector = screen.getByTestId('step-inspector');
    expect(within(inspector).getByRole('tab', { name: 'Input' })).toBeTruthy();
    expect(within(inspector).queryByRole('tab', { name: 'Prompt' })).toBeNull();
  });

  it('opens on the step a copied link names, for that turn only', () => {
    const checker = () => screen.getByRole('option', { name: /Asked fact_checker/ });
    const seq = turnTree(EVENTS).nodes.find((node) => node.member === 'fact_checker')!.id;
    window.history.replaceState(null, '', `/flows/f/edit?run=${RUN_ID}&step=${seq}`);
    try {
      mount('succeeded');
      expect(checker()).toHaveAttribute('aria-selected', 'true');
      cleanup();
      // A stale step from another turn's link is ignored.
      window.history.replaceState(null, '', `/flows/f/edit?run=another&step=${seq}`);
      mount('succeeded');
      expect(checker()).toHaveAttribute('aria-selected', 'false');
    } finally {
      window.history.replaceState(null, '', '/');
    }
  });

  it('opens a failed run on the delegation that never came back', () => {
    mount('failed');
    const checker = screen.getByRole('option', { name: /Asked fact_checker/ });
    expect(checker).toHaveAttribute('aria-selected', 'true');
    expect(within(checker).getByText('Didn’t finish')).toBeTruthy();
    openTab('Output');
    expect(
      within(screen.getByTestId('step-inspector')).getByText(
        'fact_checker didn’t hand anything back to the lead.',
      ),
    ).toBeTruthy();
  });

  it('shows a delegation’s answer as its output, and moves with the arrows', () => {
    mount('succeeded');
    fireEvent.click(screen.getByRole('option', { name: /Asked researcher/ }));
    openTab('Output');
    const inspector = screen.getByTestId('step-inspector');
    expect(within(inspector).getByText('researcher returned')).toBeTruthy();
    expect(within(inspector).getByText(/TAM is 4.2B./)).toBeTruthy();

    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'ArrowDown' });
    const [first] = screen.getAllByRole('option', { name: /web_fetch/ });
    expect(first).toHaveAttribute('aria-selected', 'true');
    // A tool has no prompt; Output carries over.
    expect(screen.getByRole('tab', { name: 'Output' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('tab', { name: 'Prompt' })).toBeNull();
  });
});

describe('a member’s part (crew-trace-readable)', () => {
  const delegate = event({
    event: 'act',
    seq: 1,
    payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'task-1' },
  });
  const call = (seq: number, id: string, status: number) => [
    event({
      event: 'act',
      seq,
      member: 'Fact Checker',
      payload: { act_type: 'tool', target: 'web_fetch', call_id: id, delegation_id: 'task-1' },
    }),
    event({
      event: 'observe',
      seq: seq + 1,
      member: 'Fact Checker',
      payload: {
        summary: `{"output": {"url": "https://example.com/${id}", "status": ${status}}}`,
        call_id: id,
        delegation_id: 'task-1',
      },
    }),
  ];
  const check = event({
    event: 'guardrail',
    seq: 9,
    member: 'Fact Checker',
    payload: { rule: 'pii', action: 'redact', detail: 'redacted 1 span(s): secret', delegation_id: 'task-1' },
  });
  const returned = event({
    event: 'observe',
    seq: 10,
    member: 'Fact Checker',
    payload: { summary: 'Four of five claims hold.', call_id: 'task-1' },
  });

  it('counts its tool calls and the ones that went wrong', () => {
    const [, part] = crewParts([delegate, ...call(2, 'a', 200), ...call(4, 'b', 403), check, returned]);
    expect(part.toolCalls).toBe(2);
    expect(part.troubledCalls).toBe(1);
    expect(part.checks).toHaveLength(1);
    expect(workSummary(part)).toBe('2 tool calls · 1 failed or blocked');
  });

  it('says a member that used no tools answered without them', () => {
    const [, part] = crewParts([delegate, returned]);
    expect(workSummary(part)).toBe('Answered without tools');
  });

  it('reads a tool’s arguments and result, and the turn’s checks', () => {
    const withArgs = call(2, 'a', 200);
    withArgs[0] = { ...withArgs[0], payload: { ...withArgs[0].payload, arguments: '{"url": "https://example.com/a"}' } };
    mount('succeeded', [delegate, ...withArgs, check, returned]);
    openTab('Output');
    expect(within(screen.getByTestId('step-inspector')).getByText('1 check acted')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('option', { name: /web_fetch/ }));
    const inspector = screen.getByTestId('step-inspector');
    expect(within(inspector).getAllByText(/example.com\/a/).length).toBeGreaterThan(0);
    openTab('Input');
    expect(within(inspector).getByText('Asked with')).toBeInTheDocument();
    openTab('Metadata');
    expect(within(inspector).getByText('Called by')).toBeInTheDocument();
    expect(within(inspector).getByText('Fact Checker')).toBeInTheDocument();
  });

  it('says plainly when a member never handed anything back', () => {
    mount('failed', [delegate, ...call(2, 'a', 200)]);
    openTab('Output');
    const pane = screen.getByTestId('crew-run-part');
    expect(within(pane).getByText('Fact Checker didn’t hand anything back to the lead.')).toBeInTheDocument();
  });
});

describe('the lead’s answer', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reads the answer off the run output, text or structured', () => {
    expect(crewAnswer({ output_ref: 'x', ports: { main: [{ json: { answer: 'Hi!' } }] } })).toBe('Hi!');
    expect(crewAnswer({ output_ref: 'x', ports: { main: [{ json: { answer: { n: 1 } } }] } })).toBe(
      '```json\n{\n  "n": 1\n}\n```',
    );
    expect(crewAnswer({ output_ref: null, ports: {} })).toBeNull();
    expect(crewAnswer(undefined)).toBeNull();
  });

  it('is the turn’s output when the lead answered without delegating', async () => {
    // The incident: "Hello", a check, and the reply missing from the pane.
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const body = String(input).includes(`/api/runs/${RUN_ID}/output`)
        ? { output_ref: 'ref', ports: { main: [{ json: { answer: 'Hello! How can I help?' } }] } }
        : {};
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount('succeeded', [
      event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Hello' } }),
    ]);
    // A finished turn opens on its answer, not on the question again.
    const answer = await screen.findByLabelText('The lead’s answer');
    expect(within(answer).getByText('Hello! How can I help?')).toBeTruthy();
  });

  it('does not ask for an answer before the run has one', () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}'));
    vi.stubGlobal('fetch', fetchMock);
    mount('running');
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/output'))).toBe(false);
  });
});

describe('the whole conversation', () => {
  afterEach(() => vi.unstubAllGlobals());

  const FIRST_ID = '01980000-0000-7000-8000-000000000001';
  const row = (id: string, turn: number, overrides: Record<string, unknown> = {}) => ({
    id,
    turn,
    status: 'succeeded',
    created_at: `2026-11-14T10:0${turn}:00Z`,
    started_at: `2026-11-14T10:0${turn}:00Z`,
    completed_at: `2026-11-14T10:0${turn}:06Z`,
    tokens_in: 16000,
    tokens_out: 700,
    error: null,
    ...overrides,
  });
  const FIRST_EVENTS = [
    event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which novel?' } }),
    event({ event: 'act', seq: 2, payload: { act_type: 'delegate', target: 'Fact Checker', call_id: 'k' } }),
    event({
      event: 'act',
      seq: 3,
      member: 'Fact Checker',
      payload: { act_type: 'tool', target: 'web_fetch', call_id: 'c', delegation_id: 'k', arguments: '{"url": "https://httpbin.org/html"}' },
    }),
    event({ event: 'observe', seq: 4, member: 'Fact Checker', payload: { summary: 'html', call_id: 'c', delegation_id: 'k' } }),
    event({ event: 'observe', seq: 5, member: 'Fact Checker', payload: { summary: 'Moby-Dick.', call_id: 'k' } }),
    event({ event: 'think', seq: 6, payload: { said: true, summary: 'It is Moby-Dick.' } }),
  ];
  const OPEN_EVENTS = [
    event({ event: 'human_message', seq: 1, step_id: null, payload: { content: 'Which chapter?' } }),
    event({ event: 'think', seq: 2, payload: { said: true, summary: 'Chapter 112.' } }),
  ];

  function stub(rows: unknown[]) {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        const body = url.includes('conversation_id=')
          ? { items: rows, next_cursor: null }
          : url.includes(`/api/runs/${FIRST_ID}/events`)
            ? { items: FIRST_EVENTS, next_after_seq: null }
            : {};
        return Promise.resolve(
          new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }),
        );
      }),
    );
  }

  it('reads every turn in order, the opened one open, each with its strip', async () => {
    // Newest first from the server, as the Conversations table reads it.
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    mount('succeeded', OPEN_EVENTS, 'conv-1');
    await screen.findByRole('region', { name: 'Turn 1' });
    const turns = screen.getAllByTestId('transcript-turn');
    expect(turns).toHaveLength(2);
    expect(turns.map((turn) => turn.getAttribute('data-run-id'))).toEqual([FIRST_ID, RUN_ID]);
    expect(screen.getByText('Whole conversation · 2 turns · this run is turn 2')).toBeTruthy();

    const first = within(turns[0]);
    expect(await first.findByText('It is Moby-Dick.')).toBeTruthy();
    expect(first.getByText('Which novel?')).toBeTruthy();
    const strip = first.getByTestId('turn-strip');
    expect(strip).toHaveAttribute('aria-expanded', 'false');
    expect(within(strip).getByText('Fact Checker')).toBeTruthy();
    expect(within(strip).getByText('web_fetch')).toBeTruthy();
    expect(within(strip).getByText('17k tokens')).toBeTruthy();
    expect(first.queryByRole('listbox')).toBeNull();

    // The opened turn: its steps listed, the turn picked.
    const opened = within(turns[1]);
    expect(opened.getByTestId('turn-strip')).toHaveAttribute('aria-expanded', 'true');
    expect(opened.getByRole('listbox', { name: 'Steps of turn 2' })).toBeTruthy();
    expect(opened.getByRole('option', { name: /^Turn 2/ })).toHaveAttribute('aria-selected', 'true');
  });

  it('downloads the whole conversation as Markdown', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    const blobs: Blob[] = [];
    // jsdom has no object URLs; set them for this test and take them away after.
    const had = { create: URL.createObjectURL, revoke: URL.revokeObjectURL };
    URL.createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return 'blob:transcript';
    });
    URL.revokeObjectURL = vi.fn();
    onTestFinished(() => {
      URL.createObjectURL = had.create;
      URL.revokeObjectURL = had.revoke;
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    mount('succeeded', OPEN_EVENTS, 'conv-1');
    await screen.findByRole('region', { name: 'Turn 1' });
    const button = screen.getByTestId('download-transcript');
    await vi.waitFor(() => expect(button).not.toBeDisabled());
    fireEvent.click(button);
    await vi.waitFor(() => expect(blobs).toHaveLength(1));
    const md = await blobs[0].text();
    expect(md).toContain('# Conversation conv-1');
    expect(md.indexOf('> Which novel?')).toBeLessThan(md.indexOf('> Which chapter?'));
    expect(md).toContain('> It is Moby-Dick.');
    expect(md).toContain('> Chapter 112.');
    expect(md).toContain('asked Fact Checker · tools web_fetch');
    expect(click).toHaveBeenCalledTimes(1);
    click.mockRestore();
  });

  it('opens another turn and inspects one of its steps', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    mount('succeeded', OPEN_EVENTS, 'conv-1');
    const turn = await screen.findByRole('region', { name: 'Turn 1' });
    await within(turn).findByText('It is Moby-Dick.');
    fireEvent.click(within(turn).getByTestId('turn-strip'));
    fireEvent.click(within(turn).getByRole('option', { name: /web_fetch/ }));
    const inspector = screen.getByTestId('step-inspector');
    expect(within(inspector).getByText('Turn › lead › Fact Checker')).toBeTruthy();
    expect(within(inspector).getByText('Asked with')).toBeTruthy();
    // One step picked across the conversation.
    expect(screen.getAllByRole('option', { selected: true })).toHaveLength(1);
  });

  it('tells the canvas which turn is picked and who did the step', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    const onFocus = vi.fn();
    mount('succeeded', OPEN_EVENTS, 'conv-1', onFocus);
    // Opening on the turn: the pinned run, and no agent to light.
    expect(onFocus).toHaveBeenLastCalledWith(
      expect.objectContaining({ runId: RUN_ID, status: 'succeeded', agent: undefined }),
    );
    const turn = await screen.findByRole('region', { name: 'Turn 1' });
    await within(turn).findByText('It is Moby-Dick.');
    fireEvent.click(within(turn).getByTestId('turn-strip'));
    fireEvent.click(within(turn).getByRole('option', { name: /web_fetch/ }));
    const last = onFocus.mock.lastCall?.[0] as CrewFocus;
    expect(last.runId).toBe(FIRST_ID);
    expect(last.agent).toBe('Fact Checker');
    expect(last.events?.map((each) => each.seq)).toEqual(FIRST_EVENTS.map((each) => each.seq));
    fireEvent.click(within(turn).getByRole('option', { name: /Asked Fact Checker/ }));
    expect((onFocus.mock.lastCall?.[0] as CrewFocus).agent).toBe('Fact Checker');
    fireEvent.click(within(turn).getByRole('option', { name: /^Reply|It is Moby-Dick/ }));
    expect((onFocus.mock.lastCall?.[0] as CrewFocus).agent).toBeNull();
  });

  it('opens on a step a link names in another turn of the conversation (run page)', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    const seq = turnTree(FIRST_EVENTS).nodes.find((node) => node.kind === 'tool')!.id;
    // The run page's URL names its own run in the path; `?run=` the linked turn.
    window.history.replaceState(null, '', `/runs/${RUN_ID}?run=${FIRST_ID}&step=${seq}`);
    try {
      mount('succeeded', OPEN_EVENTS, 'conv-1');
      const turn = await screen.findByRole('region', { name: 'Turn 1' });
      const option = await within(turn).findByRole('option', { name: /web_fetch/ });
      expect(option).toHaveAttribute('aria-selected', 'true');
      expect(within(screen.getByTestId('step-inspector')).getByText('Asked with')).toBeTruthy();
      expect(screen.getAllByRole('option', { selected: true })).toHaveLength(1);
    } finally {
      window.history.replaceState(null, '', '/');
    }
  });

  it('opens on the default step when the linked turn is not in the conversation', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    window.history.replaceState(null, '', `/runs/${RUN_ID}?run=elsewhere&step=3`);
    try {
      mount('succeeded', OPEN_EVENTS, 'conv-1');
      await screen.findByRole('region', { name: 'Turn 1' });
      const opened = within(screen.getAllByTestId('transcript-turn')[1]);
      expect(opened.getByRole('option', { name: /^Turn 2/ })).toHaveAttribute('aria-selected', 'true');
    } finally {
      window.history.replaceState(null, '', '/');
    }
  });

  it('says why a failed turn failed, in place of a reply', async () => {
    stub([
      row(RUN_ID, 2),
      row(FIRST_ID, 1, { status: 'failed', error: { code: 'tool_timeout', message: 'web_fetch timed out after 30 s.' } }),
    ]);
    mount('succeeded', OPEN_EVENTS, 'conv-1');
    const turn = await screen.findByRole('region', { name: 'Turn 1' });
    expect(within(turn).getByText('This turn failed.')).toBeTruthy();
    expect(within(turn).getByText('web_fetch timed out after 30 s.')).toBeTruthy();
    expect(within(within(turn).getByTestId('turn-strip')).getByText('Failed')).toBeTruthy();
  });

  it('lists this run’s steps alone when the host shows the conversation (own)', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <CrewRunBody
            runId={RUN_ID}
            events={OPEN_EVENTS}
            loading={false}
            runStatus="succeeded"
            conversationId="conv-1"
            turns="own"
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText('Turn 2 of 2 · its steps')).toBeTruthy();
    expect(screen.queryAllByTestId('transcript-turn')).toHaveLength(0);
    expect(screen.getByRole('option', { name: /^Turn 2/ })).toHaveAttribute('aria-selected', 'true');
  });

  it('the conversation panel picks the open turn and opens another’s run', async () => {
    stub([row(RUN_ID, 2), row(FIRST_ID, 1)]);
    const onOpenRun = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ConversationPanel
          conversationId="conv-1"
          runId={RUN_ID}
          runStatus="succeeded"
          events={OPEN_EVENTS}
          onOpenRun={onOpenRun}
        />
      </QueryClientProvider>,
    );
    await screen.findByRole('region', { name: 'Turn 1' });
    const turns = screen.getAllByTestId('transcript-turn');
    expect(turns[1]).toHaveAttribute('aria-current', 'true');
    expect(within(turns[1]).queryByRole('listbox')).toBeNull();
    fireEvent.click(turns[1]);
    expect(onOpenRun).not.toHaveBeenCalled();
    fireEvent.click(turns[0]);
    expect(onOpenRun).toHaveBeenCalledWith(FIRST_ID);
  });
});

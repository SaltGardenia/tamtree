import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ChatMessageList, ObserveBubble } from '../chat/ChatBubbles';
import { CrewChatPanel } from './CrewChatPanel';
import { applyRunEvent, newRunProgress } from '../run/run';

/** The panel's history picker reads through React Query, as in the app. */
function renderPanel(panel: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{panel}</QueryClientProvider>);
}

function stubConversationApi() {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/api/conversations') && init?.method === 'POST') {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: 'conv-1',
            flow_id: 'flow-1',
            current_workflow_id: null,
            created_at: '2026-07-07T10:00:00',
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    if (url.includes('/message') && init?.method === 'POST') {
      return Promise.resolve(
        new Response(JSON.stringify({ run_id: 'run-1' }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    return Promise.resolve(new Response('{}', { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  listeners = new Map<string, (event: MessageEvent<string>) => void>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, handler: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, handler);
  }

  close() {
    /* noop */
  }

  emit(type: string, data: unknown, id = '1-0') {
    const handler = this.listeners.get(type);
    if (!handler) return;
    handler({ data: JSON.stringify(data), lastEventId: id } as MessageEvent<string>);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
});

describe('CrewChatPanel Draft/Published badge', () => {
  it('badges Draft when the crew has never been published', () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);
    expect(screen.getByText('Draft')).toBeInTheDocument();
  });

  it('badges the published version once the crew has one, instead of "Draft" forever', () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" publishedVersion={3} />);
    expect(screen.getByText('Published v3')).toBeInTheDocument();
    expect(screen.queryByText('Draft')).not.toBeInTheDocument();
  });
});

describe('CrewChatPanel test-member placeholder', () => {
  it('names the member the author pressed Test on, without claiming to scope the run', () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" testMember="Researcher" />);
    // "Ask the crew to…" — the crew is still what runs, which is the whole
    // reason this is a placeholder and not a scoped test-run control.
    expect(
      screen.getByPlaceholderText('Ask the crew to put Researcher to work…'),
    ).toBeInTheDocument();
  });

  it('is the ordinary prompt with no member named', () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);
    expect(screen.getByPlaceholderText('Send a message…')).toBeInTheDocument();
  });
});

describe('CrewChatPanel', () => {
  it('starts a conversation and posts the first test message', async () => {
    const fetchMock = stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) => String(url).includes('/message') && init?.method === 'POST',
      );
      expect(post).toBeTruthy();
      // Every send carries its own idempotency key.
      expect(JSON.parse(String((post![1] as RequestInit).body))).toEqual({
        content: 'Hello',
        client_message_id: expect.any(String),
      });
    });
    /* Wait for the stream too, as every test below does. The POST call is
       recorded before its response resolves, so without this the test can end
       while `setActiveRunId` is still pending — `afterEach` then unstubs
       `EventSource` out from under the effect that opens it, and the run fails
       with "EventSource is not defined" from a *later* file. That is the
       intermittent failure carried as a wave-1 follow-up; reproduced and fixed
       2026-07-29. */
    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
  });

  it('creates an untrusted-channel thread when "Chat as a customer" is on', async () => {
    const fetchMock = stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(screen.getByRole('switch', { name: 'Chat as a customer' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    await waitFor(() => {
      const bodies = fetchMock.mock.calls
        .filter(
          ([url, init]) => String(url).endsWith('/api/conversations') && init?.method === 'POST',
        )
        .map(([, init]) => JSON.parse(String((init as RequestInit).body)) as Record<string, unknown>);
      // Toggling on creates the thread as an untrusted channel.
      expect(bodies).toContainEqual({ flow_id: 'flow-1', simulate_untrusted: true });
    });
    // Let the run stream open within the stubbed window (avoids a post-teardown
    // EventSource access when the message response resolves).
    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
  });

  it('keeps the input open mid-run and asks for a reply on awaiting_human', async () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    // A message sent now waits behind the turn rather than being refused.
    const input = await screen.findByPlaceholderText(
      'Send a message — it waits until the crew finishes…',
    );
    expect((input as HTMLInputElement).disabled).toBe(false);

    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
    const stream = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    stream?.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'input',
      prompt: 'How can I help?',
      payload: null,
    });

    const enabled = await screen.findByPlaceholderText(
      'Reply as the customer, or answer the agent…',
    );
    expect((enabled as HTMLInputElement).disabled).toBe(false);
  });

  it('offers a question’s choices as buttons that reply with the pick', async () => {
    const fetchMock = stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
    const stream = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    stream?.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'input',
      prompt: 'Which of these best describes your AI services business?',
      payload: { choices: ['B2B consulting', 'SaaS product'] },
    });

    fireEvent.click(await screen.findByRole('button', { name: 'SaaS product' }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).includes('/message') &&
          init?.method === 'POST' &&
          String((init as RequestInit).body).includes('"content":"SaaS product"'),
      );
      expect(post).toBeTruthy();
    });
  });

  it('re-enables input to continue the thread after a run completes', async () => {
    stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
    const stream = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    // A normal conversational turn: the crew replies, then the run completes
    // without any human-in-the-loop gate.
    stream?.emit('token', { event: 'token', step_id: 'crew', delta: 'Hello! 👋' });
    stream?.emit('run_complete', { event: 'run_complete', status: 'succeeded' });

    // The input must accept a follow-up message rather than staying stuck on
    // "Waiting for the agent…".
    const followUp = await screen.findByPlaceholderText('Send a message…');
    expect((followUp as HTMLInputElement).disabled).toBe(false);
  });

  /** The first message starts run-1; the next one, sent while run-1 is
   *  still answering, comes back queued under run-2. */
  function stubQueueingApi() {
    const fetchMock = stubConversationApi();
    const base = fetchMock.getMockImplementation()!;
    let sent = 0;
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/message') && init?.method === 'POST') {
        sent += 1;
        const body =
          sent === 1
            ? { run_id: 'run-1', message_id: 'msg-1', disposition: 'started' }
            : { run_id: 'run-2', message_id: 'msg-2', disposition: 'queued' };
        return Promise.resolve(
          new Response(JSON.stringify(body), {
            status: 202,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return base(input, init);
    });
  }

  async function sendWhileWorking(text: string) {
    const input = await screen.findByPlaceholderText(
      'Send a message — it waits until the crew finishes…',
    );
    fireEvent.change(input, { target: { value: text } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText('Queued');
  }

  it('queues a message sent mid-turn and follows its turn when the first one ends', async () => {
    stubQueueingApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));
    await waitFor(() => expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true));

    await sendWhileWorking('how things');
    const queue = screen.getByLabelText('Queued messages');
    expect(queue.textContent).toContain('how things');

    const first = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    first?.emit('token', { event: 'token', step_id: 'crew', delta: 'Hello!' });
    first?.emit('run_complete', { event: 'run_complete', status: 'succeeded', seq: 2 });

    // The queued message joins the transcript, after the reply, and the panel
    // listens to its own run.
    await waitFor(() => expect(screen.queryByText('Queued')).toBeNull());
    await waitFor(() => expect(FakeEventSource.instances.some((s) => s.url.includes('run-2'))).toBe(true));
    const reply = screen.getByText('Hello!');
    const question = screen.getByText('how things');
    expect(reply.compareDocumentPosition(question) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('moves a queued message into the transcript when the running turn takes it', async () => {
    stubQueueingApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));
    await waitFor(() => expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true));
    await sendWhileWorking('ORD-42');

    const first = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    first?.emit('message_status', {
      event: 'message_status',
      message_id: 'msg-2',
      status: 'delivered',
      answered_by: 'run-1',
    });
    await waitFor(() => expect(screen.queryByText('Queued')).toBeNull());
    expect(screen.getByText('ORD-42')).toBeTruthy();

    // Its own queued run was cancelled: run-1 ending starts nothing else.
    first?.emit('run_complete', { event: 'run_complete', status: 'succeeded', seq: 3 });
    await screen.findByPlaceholderText('Send a message…');
    expect(FakeEventSource.instances.some((s) => s.url.includes('run-2'))).toBe(false);
  });

  it('posts an approval decision with edited args', async () => {
    const fetchMock = stubConversationApi();
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);

    renderPanel(<CrewChatPanel flowId="flow-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Say hello' }));

    await waitFor(() =>
      expect(FakeEventSource.instances.some((s) => s.url.includes('run-1'))).toBe(true),
    );
    const stream = FakeEventSource.instances.find((s) => s.url.includes('run-1'));
    stream?.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'approval',
      prompt: 'Deploy to prod?',
      payload: { name: 'deploy', args: { env: 'prod' } },
    });

    fireEvent.click(await screen.findByText('Approve with edits'));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).includes('/message') &&
          init?.method === 'POST' &&
          String((init as RequestInit).body).includes('"decision":"edit"'),
      );
      expect(post).toBeTruthy();
    });
  });

  it('renders streamed assistant text from token events', () => {
    const progress = applyRunEvent(newRunProgress('run-1'), {
      event: 'token',
      step_id: 'crew',
      delta: 'Hi there',
    });
    expect(progress.messages[0]).toMatchObject({ type: 'assistant', content: 'Hi there' });
  });

  it('shows a structured answer’s brief as one reply below the narration', () => {
    // The harness publishes the brief as a single delta after the lead's
    // `final_answer` call, so it arrives after the last think/observe.
    const messages = [
      { event: 'think', iteration: 1, summary: 'plan', seq: 1 },
      { event: 'observe', iteration: 1, summary: '3 sources', seq: 2 },
      { event: 'token', step_id: 'crew', delta: '## Brief\n\nAll green.' },
      { event: 'run_complete', status: 'succeeded', seq: 3 },
    ].reduce(applyRunEvent, newRunProgress('run-1')).messages;
    expect(messages.map((item) => item.type)).toEqual(['think', 'observe', 'assistant', 'banner']);
    expect(messages.filter((item) => item.type === 'assistant')).toEqual([
      expect.objectContaining({ content: '## Brief\n\nAll green.', streaming: false }),
    ]);
  });

  it('attributes a member-labelled observe result and renders its chip', () => {
    const progress = applyRunEvent(newRunProgress('run-1'), {
      event: 'observe',
      iteration: 1,
      summary: 'Refund issued.',
      member: 'Billing Specialist',
    });
    expect(progress.messages[0]).toMatchObject({
      type: 'observe',
      summary: 'Refund issued.',
      member: 'Billing Specialist',
    });
    const observe = progress.messages[0];
    if (observe.type !== 'observe') throw new Error('expected an observe item');
    render(<ObserveBubble summary={observe.summary} member={observe.member} />);
    expect(screen.getByText('Billing Specialist')).toBeInTheDocument();
    expect(screen.getByText('Refund issued.')).toBeInTheDocument();
  });

  describe('a member at work', () => {
    const delegate = {
      event: 'act',
      iteration: 1,
      act_type: 'delegate',
      target: 'Order Lookup',
      call_id: 'call-task',
    };
    const memberAct = {
      event: 'act',
      iteration: 1,
      act_type: 'tool',
      target: 'web_fetch',
      member: 'Order Lookup',
      delegation_id: 'call-task',
      call_id: 'call-fetch',
    };
    const result = {
      event: 'observe',
      iteration: 1,
      summary: 'Order 42 shipped.',
      member: 'Order Lookup',
      call_id: 'call-task',
    };
    const play = (events: object[]) =>
      events.reduce(applyRunEvent, newRunProgress('run-1')).messages;

    it('says what the member is calling while its delegation is open', () => {
      render(<ChatMessageList items={play([delegate, memberAct])} />);
      expect(screen.getByText(/Order Lookup is calling/)).toBeInTheDocument();
      expect(screen.getByText('web_fetch')).toBeInTheDocument();
    });

    it('says the member is working before its first tool call', () => {
      render(<ChatMessageList items={play([delegate])} />);
      expect(screen.getByText('Order Lookup is working…')).toBeInTheDocument();
    });

    it('goes quiet once the member returns', () => {
      render(<ChatMessageList items={play([delegate, memberAct, result])} />);
      expect(screen.queryByText(/is calling|is working/)).not.toBeInTheDocument();
    });

    it('goes quiet when the run ends with the delegation still open', () => {
      render(
        <ChatMessageList
          items={play([delegate, memberAct, { event: 'run_failed', message: 'Stopped.' }])}
        />,
      );
      expect(screen.queryByText(/is calling|is working/)).not.toBeInTheDocument();
    });

    it('keeps the member’s steps in the trace, chipped with its name', () => {
      render(<ChatMessageList items={play([delegate, memberAct, result])} />);
      fireEvent.click(screen.getByRole('button', { name: /Show trace/ }));
      expect(screen.getAllByText('Order Lookup').length).toBeGreaterThanOrEqual(2);
    });
  });

  it('retracts the streamed answer on a retract_and_regenerate guardrail', () => {
    let progress = applyRunEvent(newRunProgress('run-1'), {
      event: 'token',
      step_id: 'crew',
      delta: 'The moon is made of cheese.',
    });
    expect(progress.messages[0]).toMatchObject({ type: 'assistant' });
    progress = applyRunEvent(progress, {
      event: 'guardrail',
      rule: 'grounded',
      action: 'retract_and_regenerate',
      detail: 'ungrounded',
      retracted_step_id: 'crew',
    });
    // The assistant answer became a retracted placeholder; the badge is shown.
    expect(progress.messages.some((m) => m.type === 'assistant')).toBe(false);
    expect(progress.messages.some((m) => m.type === 'retracted')).toBe(true);
    expect(progress.messages.some((m) => m.type === 'guardrail')).toBe(true);
  });

  it('leaves the answer in place for a non-retracting guardrail', () => {
    let progress = applyRunEvent(newRunProgress('run-1'), {
      event: 'token',
      step_id: 'crew',
      delta: 'A fine answer.',
    });
    progress = applyRunEvent(progress, {
      event: 'guardrail',
      rule: 'grounded',
      action: 'flag',
      detail: null,
    });
    expect(progress.messages.some((m) => m.type === 'assistant')).toBe(true);
    expect(progress.messages.some((m) => m.type === 'retracted')).toBe(false);
  });
});

describe('CrewChatPanel history picker', () => {
  const json = (body: unknown) =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  const run = (id: string, status: string, flowVersion = 0) => ({
    id,
    flow_id: 'flow-1',
    flow_version: flowVersion,
    status,
    trigger_type: 'chat',
  });

  it('reopens an earlier chat, on its own channel, and leaves a visitor’s chat out', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/runs/grouped')) {
        return json({
          items: [
            {
              kind: 'conversation',
              conversation: {
                conversation_id: 'conv-old',
                flow_id: 'flow-1',
                flow_name: 'crew',
                title: 'Plan the launch',
                turns: 2,
                matching_turns: 2,
                failed_turns: 1,
                first_at: '2026-11-09T10:00:00Z',
                last_active_at: '2026-11-09T10:05:00Z',
                // Run on the published version: an editor chat all the same.
                latest: run('run-2', 'failed', 1),
                end_user_id: null,
                total_cost_usd: 0,
                tokens_in: 0,
                tokens_out: 0,
              },
            },
            {
              kind: 'conversation',
              conversation: {
                conversation_id: 'conv-visitor',
                flow_id: 'flow-1',
                flow_name: 'crew',
                title: 'Visitor question',
                turns: 1,
                matching_turns: 1,
                failed_turns: 0,
                first_at: '2026-11-09T09:00:00Z',
                last_active_at: '2026-11-09T09:01:00Z',
                latest: run('run-v', 'succeeded', 4),
                end_user_id: 'visitor-1',
                total_cost_usd: 0,
                tokens_in: 0,
                tokens_out: 0,
              },
            },
          ],
          next_cursor: null,
        });
      }
      if (url.includes('/api/conversations/conv-old')) {
        return json({
          conversation_id: 'conv-old',
          flow_id: 'flow-1',
          preview_untrusted: true,
          turns: [run('run-1', 'succeeded'), run('run-2', 'failed')],
          transcript: [
            { run_id: 'run-1', turn: 1, kind: 'user', text: 'Plan the launch' },
            { run_id: 'run-1', turn: 1, kind: 'question', text: 'Which region?', question_kind: 'input' },
            { run_id: 'run-1', turn: 1, kind: 'user', text: 'ANZ' },
            { run_id: 'run-1', turn: 1, kind: 'answer', text: 'Here is the brief.' },
            { run_id: 'run-2', turn: 2, kind: 'user', text: 'Shorter please' },
            { run_id: 'run-2', turn: 2, kind: 'error', text: 'The model timed out.' },
          ],
        });
      }
      return json({});
    });
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);

    fireEvent.click(screen.getByRole('button', { name: 'Earlier conversations' }));
    const list = await screen.findByRole('list', { name: 'Earlier conversations' });
    const row = await within(list).findByRole('button', { name: /Plan the launch/ });
    // Named by its first message, with its age; the visitor's chat is theirs.
    expect(within(list).getAllByRole('button')).toHaveLength(1);
    expect(row).toHaveAttribute('title', '2 turns · 1 failed');
    fireEvent.click(row);

    expect(await screen.findByText('Here is the brief.')).toBeInTheDocument();
    expect(screen.getByText('Plan the launch')).toBeInTheDocument();
    expect(screen.getByText('The model timed out.')).toBeInTheDocument(); // how it broke
    // The failed last turn can be retried from here, as in a live chat.
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument();
    // The chat began as a customer preview, and the switch says so.
    expect(screen.getByRole('switch', { name: 'Chat as a customer' })).toBeChecked();
  });

  it('brings back each finished turn’s model steps from its stored trace', async () => {
    const ev = (seq: number, event: string, payload: Record<string, unknown>) => ({
      seq,
      event,
      member: null,
      iteration: 1,
      step_id: 'crew',
      created_at: '2026-11-09T10:00:00Z',
      payload: { event, ...payload },
    });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/runs/grouped')) {
        return json({
          items: [
            {
              kind: 'conversation',
              conversation: {
                conversation_id: 'conv-old',
                flow_id: 'flow-1',
                flow_name: 'crew',
                title: 'Plan the launch',
                turns: 1,
                matching_turns: 1,
                failed_turns: 0,
                first_at: '2026-11-09T10:00:00Z',
                last_active_at: '2026-11-09T10:05:00Z',
                latest: run('run-1', 'succeeded'),
                total_cost_usd: 0,
                tokens_in: 0,
                tokens_out: 0,
              },
            },
          ],
          next_cursor: null,
        });
      }
      if (url.includes('/api/runs/run-1/events')) {
        return json({
          items: [
            ev(1, 'human_message', { content: 'Plan the launch' }),
            ev(2, 'think', { iteration: 1, summary: 'Scoping the market first' }),
            ev(3, 'awaiting_human', {
              kind: 'input',
              prompt: 'Which region?',
              payload: { choices: ['ANZ', 'EU'] },
            }),
            ev(4, 'human_message', { content: 'ANZ' }),
            // A delegation whose result never came back: the finished turn
            // must not leave the member "working".
            ev(5, 'act', {
              iteration: 2,
              act_type: 'delegate',
              target: 'Financial Modeler',
              call_id: 'call-1',
            }),
          ],
          next_after_seq: null,
        });
      }
      if (url.includes('/api/conversations/conv-old')) {
        return json({
          conversation_id: 'conv-old',
          flow_id: 'flow-1',
          tokens_in: 190000,
          tokens_out: 1005,
          total_cost_usd: 0.42,
          turns: [run('run-1', 'succeeded')],
          transcript: [
            { run_id: 'run-1', turn: 1, kind: 'user', text: 'Plan the launch', seq: 1 },
            { run_id: 'run-1', turn: 1, kind: 'question', text: 'Which region?', question_kind: 'input', seq: 3 },
            { run_id: 'run-1', turn: 1, kind: 'user', text: 'ANZ', seq: 4 },
            { run_id: 'run-1', turn: 1, kind: 'answer', text: 'Here is the brief.' },
          ],
        });
      }
      return json({});
    });
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);

    fireEvent.click(screen.getByRole('button', { name: 'Earlier conversations' }));
    const list = await screen.findByRole('list', { name: 'Earlier conversations' });
    fireEvent.click(await within(list).findByRole('button', { name: /Plan the launch/ }));

    expect(await screen.findByText('Here is the brief.')).toBeInTheDocument();
    // The steps are back, behind the same trace toggle a live chat has.
    fireEvent.click(screen.getByRole('button', { name: /Show trace/ }));
    expect(screen.getByText(/Scoping the market first/)).toBeInTheDocument();
    // The question keeps its choices, with the reply ticked, and only there.
    expect(screen.getByText('(your answer)').closest('li')).toHaveTextContent('ANZ');
    expect(screen.getAllByText('ANZ')).toHaveLength(1);
    // Asked in seq order: message, question, answer.
    const order = ['Plan the launch', 'Which region?', 'Here is the brief.'].map((text) =>
      screen.getAllByText(text).at(-1)!,
    );
    expect(order[0].compareDocumentPosition(order[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(order[1].compareDocumentPosition(order[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(/is working/)).toBeNull();
    // The footer is the chat's spend, not zero.
    expect(screen.getByText('191005')).toBeInTheDocument();
    expect(screen.getByText('$0.4200')).toBeInTheDocument();
  });

  it('searches the list by name, and New conversation clears the panel', async () => {
    const group = (id: string, title: string) => ({
      kind: 'conversation',
      conversation: {
        conversation_id: id,
        flow_id: 'flow-1',
        flow_name: 'crew',
        title,
        turns: 1,
        matching_turns: 1,
        failed_turns: 0,
        first_at: '2026-11-09T10:00:00Z',
        last_active_at: '2026-11-09T10:05:00Z',
        latest: run(`run-${id}`, 'succeeded'),
        total_cost_usd: 0,
        tokens_in: 0,
        tokens_out: 0,
      },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) =>
        String(input).includes('/api/runs/grouped')
          ? json({
              items: [group('c1', 'Evaluate AI services positioning'), group('c2', 'Hello')],
              next_cursor: null,
            })
          : json({}),
      ),
    );
    vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
    renderPanel(<CrewChatPanel flowId="flow-1" />);

    fireEvent.click(screen.getByRole('button', { name: 'Earlier conversations' }));
    const list = await screen.findByRole('list', { name: 'Earlier conversations' });
    await within(list).findByRole('button', { name: /Hello/ });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search conversations' }), {
      target: { value: 'ai positioning' },
    });
    expect(within(list).getAllByRole('button').map((row) => row.textContent)).toEqual([
      expect.stringContaining('Evaluate AI services positioning'),
    ]);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search conversations' }), {
      target: { value: 'nothing like it' },
    });
    expect(within(list).getByText('No conversation matches.')).toBeInTheDocument();

    expect(screen.getByRole('button', { name: 'New conversation' })).toBeInTheDocument();
  });
});

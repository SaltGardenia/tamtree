import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { StudioConversation, StudioRun } from '../lib/api/flows';
import { ConversationPage } from './ConversationPage';

const CHAT = '01980000-0000-7000-8000-0000000000c1';

const turn = (n: number, overrides: Partial<StudioRun> = {}): StudioRun => ({
  id: `run-${n}`,
  flow_id: 'crew-1',
  flow_version: 1,
  status: 'succeeded',
  error: null,
  created_at: '2026-07-06T10:00:00',
  started_at: '2026-07-06T10:00:01',
  completed_at: '2026-07-06T10:00:03',
  flow_name: 'Support Crew',
  trigger_type: 'chat',
  step_count: 2,
  tokens_in: 0,
  tokens_out: 0,
  total_cost_usd: 0.01,
  trust_status: 'clean',
  trace_id: '0'.repeat(32),
  output_ref: null,
  conversation_id: CHAT,
  turn: n,
  ...overrides,
});

/** A turn's trace: the lead asked one member, and one check acted. */
const ev = (seq: number, event: string, payload: Record<string, unknown>) => ({
  seq,
  event,
  member: null,
  iteration: 1,
  step_id: event === 'human_message' ? null : 'crew',
  created_at: `2026-07-06T10:00:0${seq}Z`,
  payload,
});
const TRACE = [
  ev(1, 'human_message', { content: 'Where is my order?' }),
  ev(2, 'act', { act_type: 'delegate', target: 'Fact Checker', call_id: 'task-1' }),
  ev(3, 'observe', { summary: 'Shipped.', call_id: 'task-1' }),
  ev(4, 'guardrail', { rule: 'policy' }),
];

/** The plan's done-when: three turns, one failed and one parked. */
const conversation = (overrides: Partial<StudioConversation> = {}): StudioConversation => ({
  conversation_id: CHAT,
  flow_id: 'crew-1',
  flow_name: 'Support Crew',
  created_at: '2026-07-06T09:00:00',
  last_active_at: '2026-07-06T11:00:00',
  end_user_id: null,
  end_user_name: null,
  turn_count: 3,
  failed_turns: 1,
  total_cost_usd: 0.03,
  tokens_in: 12,
  tokens_out: 3,
  turns: [turn(1), turn(2, { status: 'failed' }), turn(3)],
  transcript: [
    { run_id: 'run-1', turn: 1, kind: 'user', text: 'Where is my order?', seq: 1 },
    { run_id: 'run-1', turn: 1, kind: 'answer', text: 'It shipped yesterday.' },
    { run_id: 'run-2', turn: 2, kind: 'user', text: 'Refund it.', seq: 1 },
    {
      run_id: 'run-2',
      turn: 2,
      kind: 'question',
      text: 'Refund $20?',
      seq: 2,
      question_kind: 'approval',
    },
    { run_id: 'run-2', turn: 2, kind: 'user', text: '', seq: 3, decision: 'approve' },
    { run_id: 'run-2', turn: 2, kind: 'error', text: 'The refund tool failed.' },
    { run_id: 'run-3', turn: 3, kind: 'user', text: 'Try again?', seq: 1 },
    { run_id: 'run-3', turn: 3, kind: 'answer', text: 'Refund issued.' },
  ],
  trimmed_run_ids: [],
  next_before_turn: null,
  ...overrides,
});

class FakeEventSource {
  static last: FakeEventSource | null = null;
  listeners = new Map<string, (event: MessageEvent<string>) => void>();
  onerror: (() => void) | null = null;
  constructor(readonly url: string) {
    FakeEventSource.last = this;
  }
  addEventListener(name: string, handler: (event: MessageEvent<string>) => void) {
    this.listeners.set(name, handler);
  }
  close() {}
  emit(name: string, payload: unknown) {
    this.listeners.get(name)?.(new MessageEvent(name, { data: JSON.stringify(payload) }));
  }
}

function stubApi(answer: (url: string) => { status: number; body: unknown }) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const { status, body } = answer(String(input));
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('EventSource', FakeEventSource as unknown as typeof EventSource);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/conversations/${CHAT}`]}>
        <Routes>
          <Route path="/conversations/:id" element={<ConversationPage />} />
          <Route path="/runs/:id" element={<p>run page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('ConversationPage', () => {
  it('reads a whole chat as one transcript, in order, with a marker per turn', async () => {
    stubApi(() => ({ status: 200, body: conversation() }));
    mount();

    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Support Crew');
    expect(screen.getByText('Chat · 3 turns')).toBeInTheDocument();
    expect(screen.getByText('Manual test')).toBeInTheDocument();

    const lines = [
      'Where is my order?',
      'It shipped yesterday.',
      'Refund it.',
      'Refund $20?',
      'The refund tool failed.',
      'Try again?',
      'Refund issued.',
    ].map((text) => screen.getByText(text));
    for (let i = 1; i < lines.length; i += 1) {
      // Each line follows the one before it in the document.
      expect(lines[i - 1].compareDocumentPosition(lines[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.getByText('Approved')).toBeInTheDocument();
    // A question its turn replied to reads as answered, not as still waiting.
    expect(screen.getByText('· Answered').closest('div')).toHaveTextContent(
      'Approval · AnsweredRefund $20?',
    );
    expect(screen.queryByText(/Waiting for/)).toBeNull();

    // Every turn ends on a real Run details button, closed to start with.
    const details = screen.getAllByRole('button', { name: /show run details/ });
    expect(details.map((button) => button.getAttribute('aria-label'))).toEqual([
      'Turn 1, succeeded: show run details',
      'Turn 2, failed: show run details',
      'Turn 3, succeeded: show run details',
    ]);
    expect(details.every((button) => button.getAttribute('aria-expanded') === 'false')).toBe(true);
  });

  it('opens a turn’s run in place, one at a time, with the full page a click on', async () => {
    stubApi((url) => {
      if (url.includes('/events')) return { status: 200, body: { items: TRACE } };
      if (url.includes('/steps')) return { status: 200, body: { items: [] } };
      if (url.includes('/api/runs')) return { status: 200, body: { items: [] } };
      return { status: 200, body: conversation() };
    });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /Turn 2, failed: show/ }));

    const full = await screen.findByRole('link', { name: 'Open full page' });
    expect(full).toHaveAttribute('href', '/runs/run-2');
    expect(screen.getByRole('button', { name: /Turn 2, failed: hide/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    // Opening another turn closes the first.
    fireEvent.click(screen.getByRole('button', { name: /Turn 3, succeeded: show/ }));
    expect(await screen.findByRole('link', { name: 'Open full page' })).toHaveAttribute(
      'href',
      '/runs/run-3',
    );
    expect(screen.getAllByRole('link', { name: 'Open full page' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('link', { name: 'Open full page' }));
    expect(await screen.findByText('run page')).toBeInTheDocument();
  });

  it('opens a turn’s run from the rail, and a second click keeps it open', async () => {
    stubApi((url) => {
      if (url.includes('/events')) return { status: 200, body: { items: TRACE } };
      if (url.includes('/steps')) return { status: 200, body: { items: [] } };
      if (url.includes('/api/runs')) return { status: 200, body: { items: [] } };
      return { status: 200, body: conversation() };
    });
    mount();
    await screen.findByText('Refund issued.');
    const row = screen
      .getAllByRole('link')
      .find((link) => link.getAttribute('href') === '#turn-2') as HTMLElement;

    fireEvent.click(row);
    expect(await screen.findByRole('link', { name: 'Open full page' })).toHaveAttribute('href', '/runs/run-2');
    fireEvent.click(row);
    expect(screen.getByRole('button', { name: /Turn 2, failed: hide/ })).toHaveAttribute('aria-expanded', 'true');
  });

  it('gives each turn a facts strip: who was asked, steps, tokens, time, checks', async () => {
    stubApi((url) => {
      if (url.includes('/events')) return { status: 200, body: { items: TRACE } };
      return {
        status: 200,
        body: conversation({ turns: [turn(1, { tokens_in: 1200, tokens_out: 34 }), turn(2), turn(3)] }),
      };
    });
    mount();
    const facts = await screen.findByRole('list', { name: 'Turn 1 facts' });
    await within(facts).findByText('Asked Fact Checker');
    expect(within(facts).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Asked Fact Checker',
      '2 steps',
      '1,234 tokens',
      '2.0 s',
      '1 check',
      '$0.01',
    ]);
  });

  it('totals every turn in the rail, and lists the turns oldest first', async () => {
    stubApi(() => ({ status: 200, body: conversation() }));
    mount();
    await screen.findByText('Refund issued.');

    expect(screen.getByText('$0.03')).toBeInTheDocument();
    const list = screen
      .getAllByRole('link')
      .filter((link) => link.getAttribute('href')?.startsWith('#turn-'));
    expect(list.map((row) => row.textContent?.split(' · ')[0])).toEqual(['Turn 1', 'Turn 2', 'Turn 3']);
    expect(list.map((row) => row.getAttribute('href'))).toEqual(['#turn-1', '#turn-2', '#turn-3']);
    // Each row says how its turn went, in words, beside the link.
    const failed = list[1].closest('div')?.parentElement as HTMLElement;
    expect(within(failed).getByText('Failed')).toBeInTheDocument();
  });

  it('names the workflow button the way the run page does', async () => {
    stubApi(() => ({ status: 200, body: conversation() }));
    mount();
    expect(await screen.findByRole('button', { name: 'Open workflow' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open in editor' })).toBeNull();
  });

  it('words an unpriced chat the way its run pages do, never free', async () => {
    const unpriced = { total_cost_usd: 0, metered_steps: 2, pinned_steps: 0, unpriced_steps: 2 };
    stubApi(() => ({
      status: 200,
      body: conversation({
        ...unpriced,
        metered_steps: 6,
        unpriced_steps: 6,
        turns: [turn(1, unpriced), turn(2, unpriced), turn(3, unpriced)],
      }),
    }));
    mount();
    await screen.findByText('Refund issued.');

    expect(screen.queryByText(/^free$/i)).toBeNull();
    // The rail's total, and one marker per turn.
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(4);
    const marker = screen.getByRole('list', { name: 'Turn 1 facts' });
    expect(within(marker).getByTitle('2 steps made calls that could not be priced')).toHaveTextContent(
      '—',
    );
  });

  it('says when a turn’s transcript is no longer kept', async () => {
    stubApi(() => ({
      status: 200,
      body: conversation({
        trimmed_run_ids: ['run-1'],
        transcript: conversation().transcript.filter((entry) => entry.turn !== 1),
      }),
    }));
    mount();
    expect(await screen.findByText('Transcript no longer kept for this turn.')).toBeInTheDocument();
  });

  it('loads earlier turns on request', async () => {
    const fetchMock = stubApi((url) =>
      url.includes('before_turn=2')
        ? {
            status: 200,
            body: conversation({
              turns: [turn(1)],
              transcript: [{ run_id: 'run-1', turn: 1, kind: 'user', text: 'First!', seq: 1 }],
            }),
          }
        : {
            status: 200,
            body: conversation({
              turns: [turn(2), turn(3)],
              transcript: [],
              next_before_turn: 2,
            }),
          },
    );
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Load earlier turns' }));

    expect(await screen.findByText('First!')).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes('before_turn=2'))).toBe(
      true,
    );
  });

  it('streams the running turn’s answer as it arrives', async () => {
    stubApi(() => ({
      status: 200,
      body: conversation({ turns: [turn(1), turn(2), turn(3, { status: 'running' })] }),
    }));
    mount();
    await screen.findByText('Refund issued.');

    act(() => {
      FakeEventSource.last?.emit('token', { event: 'token', delta: 'Working', member: null });
      FakeEventSource.last?.emit('token', { event: 'token', delta: ' on it', member: null });
    });

    expect(await screen.findByText(/Working on it/)).toBeInTheDocument();
    expect(FakeEventSource.last?.url).toContain('/api/runs/run-3/stream');
  });

  it('offers Retry from where it failed on a failed latest turn only', async () => {
    // The fixture's failed turn (2) is not the latest: no retry there.
    stubApi(() => ({ status: 200, body: conversation() }));
    const { unmount } = mount();
    expect(await screen.findByText('The refund tool failed.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry from where it failed' })).toBeNull();
    unmount();

    const failedLast = conversation({
      turns: [turn(1), turn(2, { status: 'failed' })],
      transcript: conversation().transcript.filter((entry) => entry.turn !== 3),
    });
    const fetchMock = stubApi((url) =>
      url.endsWith('/retry')
        ? { status: 202, body: { run_id: 'run-3', replay_of_run_id: 'run-2' } }
        : { status: 200, body: failedLast },
    );
    mount();
    const retry = await screen.findByRole('button', { name: 'Retry from where it failed' });
    fireEvent.click(retry);
    await vi.waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `/api/conversations/${CHAT}/turns/run-2/retry`,
        expect.objectContaining({ method: 'POST' }),
      ),
    );
  });

  it('says so when the conversation does not exist', async () => {
    stubApi(() => ({ status: 404, body: { error: { code: 'not_found', message: 'nope' } } }));
    mount();
    expect(await screen.findByText('This conversation doesn’t exist.')).toBeInTheDocument();
    expect(within(document.body).getByRole('link', { name: 'Back to Runs' })).toHaveAttribute(
      'href',
      '/runs',
    );
  });
});

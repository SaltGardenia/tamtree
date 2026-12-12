// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initWidget } from './index';
import type { WidgetConfig } from './types';

const CONFIG: WidgetConfig = {
  widget_id: 'w-1',
  name: 'Shop assistant',
  type: 'chat',
  config: { greeting: 'Hi there!', title: 'Support', mode: 'bubble' },
};

/** A stand-in for the browser `EventSource` (jsdom has none): captures the URL
 * and lets a test drive the SSE stream. */
class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  closed = false;
  private listeners: Record<string, ((event: MessageEvent<string>) => void)[]> = {};
  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }
  addEventListener(name: string, fn: (event: MessageEvent<string>) => void): void {
    (this.listeners[name] ??= []).push(fn);
  }
  close(): void {
    this.closed = true;
  }
  emit(name: string, data: unknown): void {
    const event = { data: JSON.stringify(data) } as MessageEvent<string>;
    for (const fn of this.listeners[name] ?? []) fn(event);
  }
}

/** Route the runtime's four fetches by URL suffix. `config` defaults to the
 *  module-level `CONFIG` (no `transparency` — i.e. the 'minimal' tier). */
function mockApi(config: WidgetConfig = CONFIG): void {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/config')) return json(config);
      if (url.endsWith('/session')) {
        return json({ token: 'vt_test', visitor_id: 'visitor-1', expires_in: 604800 });
      }
      if (url.endsWith('/conversation')) return json({ conversation_id: 'conv-1' });
      if (url.endsWith('/message')) return json({ run_id: 'run-1', token: null });
      if (url.endsWith('/cancel')) return json({ status: 'cancelled' });
      if (url.endsWith('/stream-ticket')) return json({ ticket: 'st_test', expires_in: 60 });
      if (url.endsWith('/upload')) {
        return json({
          id: 'att-1',
          name: 'notes.txt',
          content_type: 'text/plain',
          size: 4,
          key: 'widgets/ws/w-1/visitor-1/att-1',
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    }),
  );
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

async function mountAndOpen(): Promise<HTMLElement> {
  const target = document.createElement('div');
  document.body.appendChild(target);
  await initWidget({ widgetId: 'w-1', apiBase: 'https://api.example.com', target });
  (target.querySelector('.tt-launcher') as HTMLButtonElement).click();
  await Promise.resolve();
  return target;
}

async function typeAndSend(target: HTMLElement, text: string): Promise<void> {
  const input = target.querySelector('.tt-input') as HTMLTextAreaElement;
  input.value = text;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  // Wait for Preact to flush the controlled-input state (the send button
  // enables) before submitting, so the submit handler sees the typed value.
  const send = target.querySelector('.tt-send') as HTMLButtonElement;
  await vi.waitFor(() => expect(send.disabled).toBe(false));
  (target.querySelector('.tt-composer') as HTMLFormElement).dispatchEvent(
    new Event('submit', { bubbles: true, cancelable: true }),
  );
}

async function attachFile(target: HTMLElement, file: File): Promise<void> {
  const input = target.querySelector('.tt-file-input') as HTMLInputElement;
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new Event('change', { bubbles: true }));
  await Promise.resolve();
}

beforeEach(() => {
  MockEventSource.instances = [];
  vi.stubGlobal('EventSource', MockEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = '';
  document.head.innerHTML = '';
});

describe('Widget chat (P8.2)', () => {
  it('sends a message, opens the SSE stream, and renders the streamed reply', async () => {
    mockApi();
    const target = await mountAndOpen();

    await typeAndSend(target, 'Where is my order?');

    // The optimistic user message shows immediately.
    await vi.waitFor(() =>
      expect(target.querySelector('.tt-msg-user')?.textContent).toBe('Where is my order?'),
    );

    // Session → conversation → message → stream all resolved.
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const source = MockEventSource.instances[0];
    expect(source.url).toContain('/v1/widgets/w-1/stream');
    // L4: a one-use stream ticket, never the 7-day session token, in the URL.
    expect(source.url).toContain('ticket=st_test');
    expect(source.url).not.toContain('vt_test');
    expect(source.url).toContain('run_id=run-1');

    source.emit('token', { event: 'token', delta: 'It ships ' });
    source.emit('token', { event: 'token', delta: '**today**.' });
    await vi.waitFor(() => {
      const assistant = target.querySelector('.tt-msg-assistant');
      expect(assistant?.innerHTML).toContain('<strong>today</strong>');
    });

    // Terminal event closes the stream (no reconnect loop on a finished run).
    source.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await vi.waitFor(() => expect(source.closed).toBe(true));
  });

  it('links an answer\'s [n] markers to the sources the run cited', async () => {
    mockApi();
    const target = await mountAndOpen();
    await typeAndSend(target, 'How long do refunds take?');
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const source = MockEventSource.instances[0];

    source.emit('token', { event: 'token', delta: 'Five business days [1].' });
    source.emit('citations', {
      event: 'citations',
      citations: [
        {
          n: 1,
          title: 'Refund policy',
          page: 2,
          uri: 'https://help.example.com/refunds',
          image_ref: 'javascript:alert(1)',
          snippet: 'Refunds are paid within five business days.',
        },
      ],
    });
    await vi.waitFor(() => {
      expect(target.querySelector('.tt-cite')?.getAttribute('title')).toBe('Refund policy, p. 2');
    });
    const sources = target.querySelector('.tt-sources');
    expect(sources?.textContent).toContain('1 source');
    const links = Array.from(sources?.querySelectorAll('a') ?? []);
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['https://help.example.com/refunds']);
    expect(sources?.textContent).toContain('Refunds are paid within five business days.');

    // 5.7: a click on the marker opens that source under the answer.
    (target.querySelector('.tt-cite') as HTMLElement).click();
    await vi.waitFor(() => expect(target.querySelector('.tt-cite-pop')).not.toBeNull());
    const pop = target.querySelector('.tt-cite-pop');
    expect(pop?.textContent).toContain('Refund policy, p. 2');
    expect(pop?.querySelector('a')?.getAttribute('href')).toBe('https://help.example.com/refunds');
  });

  it('shows an error and does not open a stream when the API is unreachable', async () => {
    mockApi();
    (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) => {
      if (url.endsWith('/config')) return json(CONFIG);
      throw new Error('network down');
    });
    const target = await mountAndOpen();

    await typeAndSend(target, 'hello');

    await vi.waitFor(() => expect(target.querySelector('.tt-error')).not.toBeNull());
    expect(MockEventSource.instances).toHaveLength(0);
  });
});

describe('Widget chat midturn message (B6)', () => {
  it('queues a message sent while the assistant is answering, and follows its turn next', async () => {
    mockApi();
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation() as (
      url: string,
      init?: RequestInit,
    ) => Promise<Response>;
    let sent = 0;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/message')) {
        sent += 1;
        return sent === 1
          ? json({ run_id: 'run-1', message_id: 'msg-1', disposition: 'started', token: null })
          : json({ run_id: 'run-2', message_id: 'msg-2', disposition: 'queued', token: null });
      }
      return base(url, init);
    });
    const target = await mountAndOpen();

    await typeAndSend(target, 'Where is my order?');
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const first = MockEventSource.instances[0];
    first.emit('token', { event: 'token', delta: 'Checking' });

    await typeAndSend(target, 'It is ORD-42');
    await vi.waitFor(() => expect(target.querySelector('.tt-queued')?.textContent).toBe('Queued'));
    // Still on the turn that is answering: the reply keeps streaming.
    expect(MockEventSource.instances).toHaveLength(1);
    expect(first.closed).toBe(false);

    first.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(2));
    expect(MockEventSource.instances[1].url).toContain('run_id=run-2');
    await vi.waitFor(() => expect(target.querySelector('.tt-queued')).toBeNull());
    const users = [...target.querySelectorAll('.tt-msg-user')].map((el) => el.textContent);
    expect(users).toEqual(['Where is my order?', 'It is ORD-42']);
  });
});

describe('Widget file upload (P8.7)', () => {
  it('attaches a file, shows a chip, and sends the ref with the next message', async () => {
    mockApi();
    const target = await mountAndOpen();

    await attachFile(target, new File(['note'], 'notes.txt', { type: 'text/plain' }));
    await vi.waitFor(() =>
      expect(target.querySelector('.tt-attachments .tt-file-chip')?.textContent).toContain(
        'notes.txt',
      ),
    );

    await typeAndSend(target, 'here you go');

    // The message body carries the uploaded ref.
    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    const messageCall = fetchMock.mock.calls.find((c) => String(c[0]).endsWith('/message'));
    expect(messageCall).toBeDefined();
    const body = JSON.parse((messageCall![1] as RequestInit).body as string);
    expect(body.attachments[0].key).toBe('widgets/ws/w-1/visitor-1/att-1');

    // The sent user turn shows the file chip, and the composer chip clears.
    await vi.waitFor(() =>
      expect(target.querySelector('.tt-msg-user .tt-file-chip')?.textContent).toContain(
        'notes.txt',
      ),
    );
    expect(target.querySelector('.tt-attachments')).toBeNull();
    // The send also follows its run: let that stream open while EventSource is
    // still stubbed, or it opens after teardown and rejects unhandled.
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
  });

  it('surfaces the server reject reason when an upload fails', async () => {
    mockApi();
    (fetch as unknown as ReturnType<typeof vi.fn>).mockImplementation(async (url: string) => {
      if (url.endsWith('/config')) return json(CONFIG);
      if (url.endsWith('/session')) {
        return json({ token: 'vt_test', visitor_id: 'visitor-1', expires_in: 604800 });
      }
      if (url.endsWith('/conversation')) return json({ conversation_id: 'conv-1' });
      if (url.endsWith('/upload')) {
        return new Response(
          JSON.stringify({ error: { code: 'payload_too_large', message: 'the file is too large' } }),
          { status: 413 },
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    const target = await mountAndOpen();

    await attachFile(target, new File(['x'], 'big.png', { type: 'image/png' }));
    await vi.waitFor(() =>
      expect(target.querySelector('.tt-file-error')?.textContent).toBe('the file is too large'),
    );
    expect(target.querySelector('.tt-file-chip')).toBeNull();
  });
});

describe('Widget expand + new chat (shipped by default)', () => {
  it('toggles the panel into a fullscreen overlay and back', async () => {
    mockApi();
    const target = await mountAndOpen();

    const panel = target.querySelector('.tt-panel') as HTMLElement;
    expect(panel.classList.contains('tt-expanded')).toBe(false);

    const expandButton = target.querySelector('.tt-expand') as HTMLButtonElement;
    expect(expandButton.getAttribute('aria-label')).toBe('Expand');

    expandButton.click();
    await Promise.resolve();
    expect(target.querySelector('.tt-panel')?.classList.contains('tt-expanded')).toBe(true);
    expect(target.querySelector('.tt-expand')?.getAttribute('aria-label')).toBe('Collapse');

    (target.querySelector('.tt-expand') as HTMLButtonElement).click();
    await Promise.resolve();
    expect(target.querySelector('.tt-panel')?.classList.contains('tt-expanded')).toBe(false);
  });

  it('clears the transcript and opens a genuinely new thread on the next message', async () => {
    mockApi();
    const target = await mountAndOpen();

    await typeAndSend(target, 'first question');
    await vi.waitFor(() => expect(target.querySelector('.tt-msg-user')).not.toBeNull());
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    MockEventSource.instances[0].emit('run_complete', { event: 'run_complete', status: 'succeeded' });

    (target.querySelector('.tt-newchat') as HTMLButtonElement).click();
    await Promise.resolve();
    expect(target.querySelector('.tt-msg-user')).toBeNull();
    expect(target.querySelector('.tt-greeting')).not.toBeNull();

    await typeAndSend(target, 'second question, new thread');
    // Wait for the whole session→conversation→message→stream chain to
    // resolve (the optimistic user bubble alone renders before those await).
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(2));

    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    const conversationCalls = fetchMock.mock.calls.filter((c) => String(c[0]).endsWith('/conversation'));
    expect(conversationCalls).toHaveLength(2);
    expect(JSON.parse((conversationCalls[0][1] as RequestInit).body as string)).toEqual({ new: false });
    expect(JSON.parse((conversationCalls[1][1] as RequestInit).body as string)).toEqual({ new: true });
  });
});

describe('Widget shell polish (Phase 1)', () => {
  it('holds the panel mounted in a closing state, then unmounts it', async () => {
    vi.useFakeTimers();
    try {
      mockApi();
      const target = await mountAndOpen();
      expect(target.querySelector('.tt-panel')).not.toBeNull();

      (target.querySelector('.tt-close') as HTMLButtonElement).click();
      await Promise.resolve();
      // Still mounted — this is the window the exit animation plays in.
      const panel = target.querySelector('.tt-panel');
      expect(panel).not.toBeNull();
      expect(panel?.classList.contains('tt-closing')).toBe(true);

      vi.advanceTimersByTime(200);
      await Promise.resolve();
      expect(target.querySelector('.tt-panel')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('reopens immediately when the launcher is clicked mid-close', async () => {
    vi.useFakeTimers();
    try {
      mockApi();
      const target = await mountAndOpen();
      (target.querySelector('.tt-close') as HTMLButtonElement).click();
      await Promise.resolve();
      expect(target.querySelector('.tt-panel')?.classList.contains('tt-closing')).toBe(true);

      (target.querySelector('.tt-launcher') as HTMLButtonElement).click();
      await Promise.resolve();
      expect(target.querySelector('.tt-panel')?.classList.contains('tt-closing')).toBe(false);

      // The cancelled close must not fire later and yank the panel away.
      vi.advanceTimersByTime(500);
      await Promise.resolve();
      expect(target.querySelector('.tt-panel')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('badges the launcher when a turn completes while closed, and clears it on open', async () => {
    mockApi();
    const target = await mountAndOpen();

    await typeAndSend(target, 'are you there?');
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const stream = MockEventSource.instances[0];

    // Completing while the panel is open must not badge anything.
    stream.emit('token', { event: 'token', delta: 'yes' });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await vi.waitFor(() => expect(target.querySelector('.tt-msg-assistant')).not.toBeNull());
    expect(target.querySelector('.tt-unread')).toBeNull();

    // Close, then let a second turn finish behind the visitor's back.
    (target.querySelector('.tt-close') as HTMLButtonElement).click();
    await vi.waitFor(() => expect(target.querySelector('.tt-panel')).toBeNull());

    stream.emit('token', { event: 'token', delta: ' — still here' });
    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await vi.waitFor(() => expect(target.querySelector('.tt-unread')).not.toBeNull());
    expect(target.querySelector('.tt-unread')?.textContent).toBe('1');

    (target.querySelector('.tt-launcher') as HTMLButtonElement).click();
    await vi.waitFor(() => expect(target.querySelector('.tt-panel')).not.toBeNull());
    expect(target.querySelector('.tt-unread')).toBeNull();
  });
});

describe('Widget human-in-the-loop (Phase 2)', () => {
  /** Send a turn and hand back the stream driving it. */
  async function turnInFlight(): Promise<{ target: HTMLElement; stream: MockEventSource }> {
    mockApi();
    const target = await mountAndOpen();
    await typeAndSend(target, 'I need help with an order');
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    return { target, stream: MockEventSource.instances[0] };
  }

  it('answers an input interrupt by tapping a choice', async () => {
    const { target, stream } = await turnInFlight();
    stream.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'input',
      prompt: 'Should I file this as urgent?',
      payload: { choices: ['Yes, urgent', 'No, standard'] },
    });

    await vi.waitFor(() => expect(target.querySelectorAll('.tt-choice')).toHaveLength(2));
    // The question is visible, not hidden behind a typing indicator.
    expect(target.textContent).toContain('Should I file this as urgent?');
    expect(target.querySelector('.tt-typing')).toBeNull();

    (target.querySelectorAll('.tt-choice')[0] as HTMLButtonElement).click();

    // Buttons retire immediately, leaving a record rather than a stale control.
    await vi.waitFor(() => expect(target.querySelector('.tt-choice')).toBeNull());
    expect(target.querySelector('.tt-chosen')?.textContent).toContain('Yes, urgent');

    // And the choice goes out as an ordinary message on the run.
    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    const sent = fetchMock.mock.calls.filter((c) => String(c[0]).endsWith('/message'));
    expect(JSON.parse((sent.at(-1)![1] as RequestInit).body as string).content).toBe('Yes, urgent');
  });

  it('leaves the composer to it when an input interrupt offers no choices', async () => {
    const { target, stream } = await turnInFlight();
    stream.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'input',
      prompt: 'Which order number?',
      payload: null,
    });
    await vi.waitFor(() => expect(target.textContent).toContain('Which order number?'));
    expect(target.querySelector('.tt-choice')).toBeNull();
    expect((target.querySelector('.tt-input') as HTMLTextAreaElement).disabled).toBe(false);
  });

  it('explains an approval wait and never offers to approve it (SEC-F3)', async () => {
    const { target, stream } = await turnInFlight();
    stream.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'approval',
      prompt: 'call refund_customer(order=A-1, amount=500)',
      payload: { tool: 'refund_customer' },
    });

    await vi.waitFor(() => expect(target.querySelector('.tt-notice')).not.toBeNull());
    expect(target.querySelector('.tt-notice')?.textContent).toContain('Checking with our team');

    // The one authority the visitor has here is withdrawing their own request.
    expect(target.querySelector('.tt-cancel')).not.toBeNull();
    // Everything the gate is actually about stays operator-side.
    expect(target.textContent).not.toContain('refund_customer');
    expect(target.querySelector('.tt-choice')).toBeNull();
    const labels = [...target.querySelectorAll('button')].map((b) =>
      `${b.textContent} ${b.getAttribute('aria-label') ?? ''}`.toLowerCase(),
    );
    for (const forbidden of ['approve', 'reject', 'deny', 'allow', 'edit']) {
      expect(labels.some((l) => l.includes(forbidden))).toBe(false);
    }
  });

  it('cancels the visitor’s own run from the approval banner', async () => {
    const { target, stream } = await turnInFlight();
    stream.emit('awaiting_human', {
      event: 'awaiting_human',
      kind: 'approval',
      prompt: 'ok?',
      payload: null,
    });
    await vi.waitFor(() => expect(target.querySelector('.tt-cancel')).not.toBeNull());

    (target.querySelector('.tt-cancel') as HTMLButtonElement).click();

    const fetchMock = fetch as unknown as ReturnType<typeof vi.fn>;
    await vi.waitFor(() => {
      const calls = fetchMock.mock.calls.filter((c) => String(c[0]).endsWith('/cancel'));
      expect(calls).toHaveLength(1);
      const init = calls[0][1] as RequestInit;
      expect(init.method).toBe('POST');
      expect(JSON.parse(init.body as string)).toEqual({ run_id: 'run-1' });
      expect((init.headers as Record<string, string>).authorization).toBe('Bearer vt_test');
    });

    // The banner clears when the cancelled run reports back.
    stream.emit('run_complete', { event: 'run_complete', status: 'cancelled' });
    await vi.waitFor(() => expect(target.querySelector('.tt-notice')).toBeNull());
    expect(target.querySelector('.tt-error')).toBeNull();
  });
});

describe('Widget inline mode', () => {
  it('renders the chat inline with no launcher', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ ...CONFIG, config: { ...CONFIG.config, mode: 'inline' } })),
    );
    const target = document.createElement('div');
    document.body.appendChild(target);
    await initWidget({ widgetId: 'w-1', apiBase: 'https://api.example.com', target });

    expect(target.querySelector('.tt-launcher')).toBeNull();
    expect(target.querySelector('.tt-panel.tt-inline')).not.toBeNull();
    expect(target.querySelector('.tt-composer')).not.toBeNull();
  });
});

describe('Widget "grounded" transparency (Phase 3: T3.1/T3.2/T3.4)', () => {
  const GROUNDED_CONFIG: WidgetConfig = {
    ...CONFIG,
    config: { ...CONFIG.config, transparency: 'grounded' },
  };

  async function turnInFlight(
    config: WidgetConfig,
  ): Promise<{ target: HTMLElement; stream: MockEventSource }> {
    mockApi(config);
    const target = await mountAndOpen();
    await typeAndSend(target, 'What should I do about a headache?');
    await vi.waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    return { target, stream: MockEventSource.instances[0] };
  }

  it('replaces the typing dots with a step line on act, and clears it on observe', async () => {
    const { target, stream } = await turnInFlight(GROUNDED_CONFIG);

    stream.emit('act', { event: 'act', act_type: 'tool', target: 'knowledge_search' });
    await vi.waitFor(() => expect(target.querySelector('.tt-step')).not.toBeNull());
    expect(target.querySelector('.tt-typing')).toBeNull();
    expect(target.querySelector('.tt-step-label')?.textContent).toBe('Using knowledge_search');

    stream.emit('observe', { event: 'observe', iteration: 1, summary: 'found 3 chunks' });
    await vi.waitFor(() => expect(target.querySelector('.tt-step')).toBeNull());
    // Back to the plain typing indicator while the run is still going.
    expect(target.querySelector('.tt-typing')).not.toBeNull();
  });

  it('shows a non-alarming note on a guardrail retract-and-regenerate, cleared by the next turn', async () => {
    const { target, stream } = await turnInFlight(GROUNDED_CONFIG);

    stream.emit('token', { event: 'token', delta: 'Take ibuprofen.' });
    stream.emit('guardrail', {
      event: 'guardrail',
      rule: 'medical-advice',
      action: 'retract-and-regenerate',
      detail: 'unsafe dosage claim',
    });
    await vi.waitFor(() => expect(target.querySelector('.tt-guardrail-notice')).not.toBeNull());
    expect(target.querySelector('.tt-guardrail-notice')?.textContent).toBe(
      'This answer was reviewed and corrected.',
    );
    // The operator-facing detail (rule name, unsafe claim) never reaches the visitor.
    expect(target.textContent).not.toContain('medical-advice');
    expect(target.textContent).not.toContain('unsafe dosage');

    stream.emit('run_complete', { event: 'run_complete', status: 'succeeded' });
    await typeAndSend(target, 'thanks');
    expect(target.querySelector('.tt-guardrail-notice')).toBeNull();
  });

  it('does not show a notice for an ordinary allow decision', async () => {
    const { target, stream } = await turnInFlight(GROUNDED_CONFIG);
    stream.emit('guardrail', {
      event: 'guardrail',
      rule: 'pii-check',
      action: 'allow',
      detail: null,
    });
    await Promise.resolve();
    expect(target.querySelector('.tt-guardrail-notice')).toBeNull();
  });

  it('regression: the default (minimal) tier never renders step or guardrail affordances', async () => {
    const { target, stream } = await turnInFlight(CONFIG); // no transparency set
    stream.emit('act', { event: 'act', act_type: 'tool', target: 'knowledge_search' });
    stream.emit('guardrail', {
      event: 'guardrail',
      rule: 'r1',
      action: 'retract-and-regenerate',
      detail: null,
    });
    await Promise.resolve();
    expect(target.querySelector('.tt-step')).toBeNull();
    expect(target.querySelector('.tt-guardrail-notice')).toBeNull();
    // The generic typing dots still cover the gap, exactly as before Phase 3.
    expect(target.querySelector('.tt-typing')).not.toBeNull();
  });
});

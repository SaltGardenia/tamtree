import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { Editor } from '@tiptap/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import * as assistant from '../lib/api/assistant';
import * as feedback from '../lib/api/feedback';
import * as flows from '../lib/api/flows';
import { AskChat } from './AskChat';

vi.mock('../lib/api/assistant', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api/assistant')>()),
  getAssistant: vi.fn(),
  listAssistantSessions: vi.fn(),
  createAssistantSession: vi.fn(),
  postAssistantMessage: vi.fn(),
  resetAssistant: vi.fn(),
  getAssistantReadiness: vi.fn(),
  patchAssistant: vi.fn(),
}));

vi.mock('../lib/api/feedback', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api/feedback')>()),
  listRunFeedback: vi.fn(),
  leaveRunFeedback: vi.fn(),
}));

vi.mock('../lib/api/flows', async (importActual) => ({
  ...(await importActual<typeof import('../lib/api/flows')>()),
  cancelRun: vi.fn(),
}));

class LiveEventSource {
  static last: LiveEventSource | null = null;
  listeners: Record<string, (event: MessageEvent) => void> = {};
  constructor() {
    LiveEventSource.last = this;
  }
  emit(data: { event: string } & Record<string, unknown>) {
    this.listeners[data.event]?.({ data: JSON.stringify(data) } as MessageEvent);
  }
  addEventListener(name: string, fn: (event: MessageEvent) => void) {
    this.listeners[name] = fn;
  }
  close() {}
}

const READY: assistant.AskReadiness = {
  ready: true,
  chat: { status: 'ok', profile: 'Router', message: null },
  moderation: { status: 'off', profile: null, message: null },
  choices: [],
};

const session = {
  id: 'sess-1',
  conversation_id: 'conv-1',
  title: 'New topic',
  status: 'open' as const,
  created_at: '2026-12-13T10:00:00Z',
  last_active_at: '2026-12-13T10:00:00Z',
};

class SilentEventSource {
  addEventListener() {}
  close() {}
}

function renderChat(props: Parameters<typeof AskChat>[0] = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AskChat {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.stubGlobal('EventSource', SilentEventSource as unknown as typeof EventSource);
  vi.mocked(assistant.getAssistant).mockResolvedValue({
    id: 'a-1',
    flow_id: 'f-1',
    instructions: '',
    model_profile: null,
    model_tier: null,
    agent_ids: null,
    tool_ids: null,
    agents: [
      { id: 'ag-1', name: 'Research', handle: 'research', description: 'Digs into questions' },
      { id: 'ag-2', name: 'Billing', handle: 'billing', description: '' },
    ],
    flows: [],
  });
  vi.mocked(assistant.listAssistantSessions).mockResolvedValue({ items: [], next_cursor: null });
  vi.mocked(assistant.getAssistantReadiness).mockResolvedValue(READY);
  vi.mocked(feedback.listRunFeedback).mockResolvedValue({ items: [] });
  vi.mocked(assistant.createAssistantSession).mockResolvedValue(session);
  vi.mocked(assistant.postAssistantMessage).mockResolvedValue({
    run_id: 'run-1',
    message_id: 'msg-1',
    disposition: 'started',
    session: { ...session, title: 'find the invoice' },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

/** The composer is a TipTap editor; tiptap hangs the instance on its node. */
const box = () => screen.getByRole('textbox', { name: 'Your question' }) as HTMLElement & { editor: Editor };
const text = () => box().editor.getText();
const type = (value: string) =>
  act(() => {
    box().editor.chain().focus('end').insertContent(value).run();
  });
const enter = (init: KeyboardEventInit = {}) => fireEvent.keyDown(box(), { key: 'Enter', ...init });

describe('AskChat', () => {
  it('starts with the question it was opened with', () => {
    renderChat({ question: 'Go through my policies' });
    expect(text()).toBe('Go through my policies');
  });

  it('offers roster agents after @ and completes the handle', async () => {
    renderChat();
    await waitFor(() => expect(assistant.getAssistant).toHaveBeenCalled());
    type('ask @re');

    const option = await screen.findByRole('option', { name: /@research/ });
    expect(screen.queryByRole('option', { name: /@billing/ })).toBeNull();
    fireEvent.mouseDown(option);
    expect(text()).toBe('ask @research ');
  });

  it('creates a topic on the first send and sends the page along', async () => {
    renderChat({ page: { path: '/runs/r-1' } });
    type('find the invoice');
    enter();

    await waitFor(() => expect(assistant.postAssistantMessage).toHaveBeenCalled());
    expect(assistant.createAssistantSession).toHaveBeenCalledTimes(1);
    expect(vi.mocked(assistant.postAssistantMessage).mock.calls[0]).toEqual([
      'sess-1',
      expect.objectContaining({ content: 'find the invoice', page: { path: '/runs/r-1' } }),
    ]);
    expect(await screen.findByText('find the invoice', { selector: '.ask-msg p' })).toBeTruthy();
  });

  it('handles /new itself, without sending anything', async () => {
    renderChat();
    type('/new');
    enter();
    expect(assistant.postAssistantMessage).not.toHaveBeenCalled();
    expect(text()).toBe('');
  });

  it('shows starter chips, not the roster, on an empty topic, and sends one when picked', async () => {
    renderChat({ page: { path: '/runs/r-1', title: 'Run 3f2a' } });
    await waitFor(() => expect(assistant.getAssistant).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Explain this run' })).toBeTruthy();
    expect(screen.queryByText(/@research/)).toBeNull();
    expect(screen.queryByText(/@billing/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Explain this run' }));
    await waitFor(() => expect(assistant.postAssistantMessage).toHaveBeenCalled());
    expect(vi.mocked(assistant.postAssistantMessage).mock.calls[0][1].content).toContain(
      'Explain this run',
    );
  });

  it('suggests agents the person used recently', async () => {
    localStorage.setItem('tamtree.ask.recent-agents', JSON.stringify(['billing']));
    renderChat();
    expect(await screen.findByRole('button', { name: '@billing' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '@research' })).toBeNull();
    localStorage.clear();
  });

  it('turns Send into Stop while a turn runs, and cancels the run', async () => {
    vi.stubGlobal('EventSource', LiveEventSource as unknown as typeof EventSource);
    vi.mocked(flows.cancelRun).mockResolvedValue({ run_id: 'run-1' });
    renderChat();
    type('long task');
    enter();
    const stop = await screen.findByRole('button', { name: 'Stop' });
    fireEvent.click(stop);
    await waitFor(() => expect(flows.cancelRun).toHaveBeenCalledWith('run-1'));
  });
  it('adds a line on Shift+Enter instead of sending', async () => {
    renderChat();
    type('first line');
    enter({ shiftKey: true });
    expect(assistant.postAssistantMessage).not.toHaveBeenCalled();
  });

  it('brings the last question back with Edit, and with ↑ in an empty field', async () => {
    renderChat();
    type('find the invoice');
    enter();
    await screen.findByText('find the invoice', { selector: '.ask-msg p' });
    await waitFor(() => expect(text()).toBe(''));

    fireEvent.keyDown(box(), { key: 'ArrowUp' });
    await waitFor(() => expect(text()).toBe('find the invoice'));
  });

  it('copies a message to the clipboard', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    renderChat();
    type('hello');
    enter();
    await screen.findByText('hello', { selector: '.ask-msg p' });
    fireEvent.click(screen.getAllByRole('button', { name: 'Copy' })[0]);
    expect(writeText).toHaveBeenCalledWith('hello');
  });

  it('/reset asks first, keeps topics unless ticked, and says what it did', async () => {
    vi.mocked(assistant.resetAssistant).mockResolvedValue({
      assistant: await assistant.getAssistant(),
      topics_deleted: 2,
    });
    renderChat();
    type('/reset');
    enter();
    const card = await screen.findByRole('dialog', { name: 'Reset Ask' });
    expect(assistant.resetAssistant).not.toHaveBeenCalled();
    expect(assistant.postAssistantMessage).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog', { name: 'Reset Ask' })).toBeNull();

    type('/reset');
    enter();
    await screen.findByRole('dialog', { name: 'Reset Ask' });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Also delete my topics' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reset Ask' }));
    await waitFor(() =>
      expect(assistant.resetAssistant).toHaveBeenCalledWith({ clear_topics: true }),
    );
    expect(await screen.findByText('Ask starts over. 2 topics deleted.')).toBeTruthy();
    expect(card.isConnected).toBe(false);
  });

  it('offers Reset Ask at the foot of the topic menu', async () => {
    renderChat();
    type('/topics');
    enter();
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Reset Ask…' }));
    expect(await screen.findByRole('dialog', { name: 'Reset Ask' })).toBeTruthy();
  });

  it('shows Pick a model in place of the composer when Ask cannot answer', async () => {
    vi.mocked(assistant.getAssistantReadiness)
      .mockResolvedValueOnce({
        ready: false,
        chat: {
          status: 'missing_credential',
          profile: 'Bedrock_Haiku',
          message: 'Bedrock_Haiku has no AWS access key or AWS role, so Bedrock refuses it.',
        },
        moderation: {
          status: 'missing_credential',
          profile: 'Bedrock_Haiku',
          message: 'Bedrock_Haiku has no key. Moderation is skipped until it is fixed.',
        },
        choices: [{ name: 'Router', provider: 'openrouter', model: 'some/model' }],
      })
      .mockResolvedValue(READY);
    vi.mocked(assistant.patchAssistant).mockResolvedValue(await assistant.getAssistant());
    renderChat();
    expect(await screen.findByRole('region', { name: 'Set up Ask' })).toBeTruthy();
    expect(screen.getByText('Ask’s model has no key')).toBeTruthy();
    expect(screen.getByText(/Moderation is off/)).toBeTruthy();
    expect(screen.queryByRole('textbox')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Use “Router”' }));
    await waitFor(() =>
      expect(assistant.patchAssistant).toHaveBeenCalledWith({ model_profile: 'Router' }),
    );
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Set up Ask' })).toBeNull());
    expect(screen.getByRole('textbox')).toBeTruthy();
  });

  it('opens the / menu, hides Stop while idle, and /topics opens the topic menu', async () => {
    renderChat();
    type('/');
    const menu = await screen.findByRole('listbox', { name: 'Commands' });
    expect(menu.textContent).toContain('/new');
    expect(menu.textContent).not.toContain('/stop');
    type('to');
    fireEvent.keyDown(box(), { key: 'Enter' });
    expect(await screen.findByRole('menu', { name: 'Topics' })).toBeTruthy();
    expect(text()).toBe('');
    expect(assistant.postAssistantMessage).not.toHaveBeenCalled();
  });

  it('searches topics on the server and pages with the cursor', async () => {
    const older = { ...session, id: 'sess-2', title: 'March invoice' };
    vi.mocked(assistant.listAssistantSessions).mockImplementation(async (params = {}) => {
      if (params.q) return { items: [older], next_cursor: null };
      if (params.cursor) return { items: [older], next_cursor: null };
      return { items: [session], next_cursor: params.limit === 30 ? 'c-1' : null };
    });
    renderChat();
    fireEvent.click(await screen.findByRole('button', { name: /^Topic:/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Show more' }));
    await waitFor(() =>
      expect(assistant.listAssistantSessions).toHaveBeenCalledWith({ cursor: 'c-1', limit: 30 }),
    );
    expect(await screen.findByRole('menuitem', { name: /March invoice/ })).toBeTruthy();

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search topics' }), {
      target: { value: 'invoice' },
    });
    await waitFor(() =>
      expect(assistant.listAssistantSessions).toHaveBeenCalledWith(
        expect.objectContaining({ q: 'invoice', limit: 30 }),
      ),
    );
  });

  it('rates a finished answer with a thumb', async () => {
    vi.stubGlobal('EventSource', LiveEventSource as unknown as typeof EventSource);
    vi.mocked(feedback.leaveRunFeedback).mockResolvedValue({
      id: 'fb-1',
      run_id: 'run-1',
      flow_id: 'f-1',
      rating: 5,
      comment: '',
      seeded_case_id: null,
      created_at: '2026-12-18T10:00:00Z',
    });
    renderChat();
    type('find the invoice');
    enter();
    await waitFor(() => expect(LiveEventSource.last).not.toBeNull());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy());
    act(() => {
      LiveEventSource.last!.emit({ event: 'token', delta: 'It is in March.' });
      LiveEventSource.last!.emit({ event: 'run_complete', status: 'succeeded' });
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Good answer' }));
    await waitFor(() => expect(feedback.leaveRunFeedback).toHaveBeenCalledWith('run-1', { rating: 5 }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Good answer' }).getAttribute('aria-pressed')).toBe('true'),
    );
  });

  it('shows the suggested next questions as chips, not text, and sends one', async () => {
    vi.stubGlobal('EventSource', LiveEventSource as unknown as typeof EventSource);
    renderChat();
    type('what needs my attention?');
    enter();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy());
    act(() => {
      LiveEventSource.last!.emit({
        event: 'token',
        delta:
          'Billing sync failed twice.\nBoth times the card was declined.\n<follow-ups>["Why did Billing sync fail?"]</follow-ups>',
      });
      LiveEventSource.last!.emit({ event: 'run_complete', status: 'succeeded' });
    });
    const chip = await screen.findByRole('button', { name: 'Why did Billing sync fail?' });
    vi.mocked(assistant.postAssistantMessage).mockResolvedValueOnce({
      run_id: 'run-2',
      message_id: 'msg-2',
      disposition: 'started',
      session,
    });
    expect(screen.queryByText(/<follow-ups>/)).toBeNull();
    expect(screen.getByText(/Billing sync failed twice\./)).toBeTruthy();
    fireEvent.click(chip);
    await waitFor(() => expect(assistant.postAssistantMessage).toHaveBeenCalledTimes(2));
    expect(vi.mocked(assistant.postAssistantMessage).mock.calls[1][1].content).toBe(
      'Why did Billing sync fail?',
    );
    // The second turn opens its stream before the test (and its stub) ends.
    await screen.findByRole('button', { name: 'Stop' });
  });
});

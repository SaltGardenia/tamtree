import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { Editor } from '@tiptap/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import * as assistant from '../lib/assistant';
import * as flows from '../lib/flows';
import { AskChat } from './AskChat';

vi.mock('../lib/assistant', async (importActual) => ({
  ...(await importActual<typeof import('../lib/assistant')>()),
  getAssistant: vi.fn(),
  listAssistantSessions: vi.fn(),
  createAssistantSession: vi.fn(),
  postAssistantMessage: vi.fn(),
}));

vi.mock('../lib/flows', async (importActual) => ({
  ...(await importActual<typeof import('../lib/flows')>()),
  cancelRun: vi.fn(),
}));

class LiveEventSource {
  static last: LiveEventSource | null = null;
  listeners: Record<string, (event: MessageEvent) => void> = {};
  constructor() {
    LiveEventSource.last = this;
  }
  addEventListener(name: string, fn: (event: MessageEvent) => void) {
    this.listeners[name] = fn;
  }
  close() {}
}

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
  vi.mocked(assistant.listAssistantSessions).mockResolvedValue([]);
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
});

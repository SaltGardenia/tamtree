import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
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

const box = () => screen.getByRole('textbox', { name: 'Your question' }) as HTMLTextAreaElement;

describe('AskChat', () => {
  it('starts with the question it was opened with', () => {
    renderChat({ question: 'Go through my policies' });
    expect(box().value).toBe('Go through my policies');
  });

  it('offers roster agents after @ and completes the handle', async () => {
    renderChat();
    await waitFor(() => expect(assistant.getAssistant).toHaveBeenCalled());
    fireEvent.change(box(), { target: { value: 'ask @re', selectionStart: 7 } });

    const option = await screen.findByRole('option', { name: /@research/ });
    expect(screen.queryByRole('option', { name: /@billing/ })).toBeNull();
    fireEvent.mouseDown(option);
    expect(box().value).toBe('ask @research ');
  });

  it('creates a topic on the first send and sends the page along', async () => {
    renderChat({ page: { path: '/runs/r-1' } });
    fireEvent.change(box(), { target: { value: 'find the invoice' } });
    fireEvent.keyDown(box(), { key: 'Enter' });

    await waitFor(() => expect(assistant.postAssistantMessage).toHaveBeenCalled());
    expect(assistant.createAssistantSession).toHaveBeenCalledTimes(1);
    expect(vi.mocked(assistant.postAssistantMessage).mock.calls[0]).toEqual([
      'sess-1',
      expect.objectContaining({ content: 'find the invoice', page: { path: '/runs/r-1' } }),
    ]);
    expect(await screen.findByText('find the invoice')).toBeTruthy();
  });

  it('handles /new itself, without sending anything', async () => {
    renderChat();
    fireEvent.change(box(), { target: { value: '/new' } });
    fireEvent.keyDown(box(), { key: 'Enter' });
    expect(assistant.postAssistantMessage).not.toHaveBeenCalled();
    expect(box().value).toBe('');
  });

  it('shows starter cards, not the roster, on an empty topic', async () => {
    renderChat({ page: { path: '/runs/r-1', title: 'Run 3f2a' } });
    await waitFor(() => expect(assistant.getAssistant).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Explain this run' })).toBeTruthy();
    expect(screen.queryByText(/@research/)).toBeNull();
    expect(screen.queryByText(/@billing/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Explain this run' }));
    expect(box().value).toContain('Explain this run');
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
    fireEvent.change(box(), { target: { value: 'long task' } });
    fireEvent.keyDown(box(), { key: 'Enter' });
    const stop = await screen.findByRole('button', { name: 'Stop' });
    fireEvent.click(stop);
    await waitFor(() => expect(flows.cancelRun).toHaveBeenCalledWith('run-1'));
  });
});

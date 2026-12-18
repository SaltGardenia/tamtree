import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, renderHook, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import * as tools from '../../lib/api/tools';
import type { Tool } from '../../lib/api/tools';
import { applyRunEvent, newRunProgress, type ChatItem } from '../run/run';
import { ChatMessageList } from './ChatBubbles';
import { toolIdsIn, useToolNames, withToolNames } from './tool-names';

vi.mock('../../lib/api/tools', async (importActual) => ({
  ...(await importActual<typeof import('../../lib/api/tools')>()),
  listTools: vi.fn(),
}));

const LOOKUP = '0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';

const delegate = { event: 'act', iteration: 1, act_type: 'delegate', target: 'Order Lookup', call_id: 'call-task' };
const memberAct = {
  event: 'act',
  iteration: 1,
  act_type: 'tool',
  target: LOOKUP,
  member: 'Order Lookup',
  delegation_id: 'call-task',
  call_id: 'call-fetch',
};
const madeUp = { ...memberAct, target: 'web_fetch', call_id: 'call-2' };
const play = (events: object[]): ChatItem[] =>
  events.reduce(applyRunEvent, newRunProgress('run-1')).messages;

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

afterEach(() => vi.clearAllMocks());

describe('tool names', () => {
  it('collects only uuid targets of tool calls', () => {
    expect(toolIdsIn(play([delegate, memberAct, madeUp]))).toEqual([LOOKUP]);
  });

  it('swaps a known id for its name and leaves an unknown target as it is', () => {
    const items = withToolNames(play([delegate, memberAct, madeUp]), new Map([[LOOKUP, 'lookup_order']]));
    const targets = items.flatMap((item) => (item.type === 'act' ? [item.target] : []));
    expect(targets).toEqual(['Order Lookup', 'lookup_order', 'web_fetch']);
  });

  it("names Ask's own tools by what they do", () => {
    const items = play([{ ...madeUp, target: 'ask_needs_attention' }]);
    const [act] = withToolNames(items, new Map());
    expect(act.type === 'act' && act.target).toBe('attention check');
  });

  it('fetches the names of the ids it saw, and the activity line shows the name', async () => {
    vi.mocked(tools.listTools).mockResolvedValue({
      items: [{ id: LOOKUP, name: 'lookup_order' } as Tool],
      total: 1,
    });
    const items = play([delegate, memberAct]);
    const { result } = renderHook(() => useToolNames(items), { wrapper });
    await waitFor(() =>
      expect(result.current.some((item) => item.type === 'act' && item.target === 'lookup_order')).toBe(true),
    );
    expect(tools.listTools).toHaveBeenCalledWith(undefined, { ids: [LOOKUP] });
    render(<ChatMessageList items={result.current} />);
    expect(screen.getByText(/Order Lookup is calling/)).toBeInTheDocument();
    expect(screen.getByText('lookup_order')).toBeInTheDocument();
    expect(screen.queryByText(LOOKUP)).toBeNull();
  });

  it('asks for nothing when no tool was called by id', () => {
    const items = play([delegate, madeUp]);
    renderHook(() => useToolNames(items), { wrapper });
    expect(tools.listTools).not.toHaveBeenCalled();
  });
});

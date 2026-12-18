import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { usePinned } from './pinned';

const USER = {
  id: 'u1',
  email: 'a@example.com',
  name: 'A',
  workspace_id: 'ws-1',
  workspace_name: 'Acme',
  role: 'admin',
};

function stubApi() {
  const fetchMock = vi.fn().mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify(USER), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(kind = 'agents') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => usePinned(kind), { wrapper });
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

// `toggle`/`prune` are no-ops until the session query resolves the
// workspace id (`key` is null until then) — retry the action inside
// `waitFor` rather than assuming a single `act()` lands after mount.
async function toggleUntil(result: { current: ReturnType<typeof usePinned> }, id: string, want: boolean) {
  await waitFor(() => {
    act(() => result.current.toggle(id));
    expect(result.current.pinned.has(id)).toBe(want);
  });
}

describe('usePinned', () => {
  it('starts empty and toggling an id persists it under a workspace+kind key', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.pinned.size).toBe(0));

    await toggleUntil(result, 'agent-1', true);

    expect(JSON.parse(localStorage.getItem('tamtree:pinned:ws-1:agents')!)).toEqual(['agent-1']);
  });

  it('toggling a pinned id again unpins it', async () => {
    stubApi();
    const { result } = mount();

    await toggleUntil(result, 'agent-1', true);
    act(() => result.current.toggle('agent-1'));
    await waitFor(() => expect(result.current.pinned.has('agent-1')).toBe(false));
  });

  it('reads pins already in localStorage for this workspace and kind on mount', async () => {
    localStorage.setItem('tamtree:pinned:ws-1:agents', JSON.stringify(['agent-9']));
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.pinned.has('agent-9')).toBe(true));
  });

  it('keeps different kinds under separate keys', async () => {
    stubApi();
    const { result } = mount('flows');

    await toggleUntil(result, 'flow-1', true);

    expect(localStorage.getItem('tamtree:pinned:ws-1:flows')).toContain('flow-1');
    expect(localStorage.getItem('tamtree:pinned:ws-1:agents')).toBeNull();
  });

  it('prune drops ids that no longer match anything valid', async () => {
    localStorage.setItem('tamtree:pinned:ws-1:agents', JSON.stringify(['keep', 'gone']));
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.pinned.size).toBe(2));

    await waitFor(() => {
      act(() => result.current.prune(['keep']));
      expect(Array.from(result.current.pinned)).toEqual(['keep']);
    });
    expect(JSON.parse(localStorage.getItem('tamtree:pinned:ws-1:agents')!)).toEqual(['keep']);
  });

  it('degrades to no pins, never throws, when localStorage is unavailable', async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.pinned.size).toBe(0));

    expect(() => act(() => result.current.toggle('agent-1'))).not.toThrow();

    getItemSpy.mockRestore();
    setItemSpy.mockRestore();
  });
});

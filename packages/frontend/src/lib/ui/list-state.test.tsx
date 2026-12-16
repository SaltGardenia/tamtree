import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { type ListStateSchema, useListState } from './list-state';

const USER = {
  id: 'u1',
  email: 'a@example.com',
  name: 'A',
  workspace_id: 'ws-1',
  workspace_name: 'Acme',
  role: 'admin',
};

const STORAGE_KEY = 'tamtree:list-sort:ws-1:flows';

type Key = 'name' | 'updated' | 'runs';
type Filter = 'status' | 'tab';

const SCHEMA: ListStateSchema<Key, Filter> = {
  sort: {
    keys: { name: 'asc', updated: 'desc', runs: 'desc' },
    default: { key: 'updated', direction: 'desc' },
  },
  filters: {
    status: { default: '', values: ['', 'draft', 'published'] },
    tab: { default: 'all' },
  },
};

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify(USER), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      ),
    ),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function mount(url: string | string[] = '/flows') {
  const entries = Array.isArray(url) ? url : [url];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
  return renderHook(
    () => ({ state: useListState('flows', SCHEMA), location: useLocation(), navigate: useNavigate() }),
    { wrapper },
  );
}

const query = (result: { current: { location: { search: string } } }) =>
  new URLSearchParams(result.current.location.search);

describe('useListState', () => {
  it('reads defaults from a bare URL', () => {
    const { result } = mount();
    const { state } = result.current;
    expect(state.search).toBe('');
    expect(state.sort).toEqual({ key: 'updated', direction: 'desc' });
    expect(state.sortIsDefault).toBe(true);
    expect(state.filters).toEqual({ status: '', tab: 'all' });
    expect(state.page).toBe(1);
    expect(state.filtersActive).toBe(false);
  });

  it('reads every value from the URL', () => {
    const { result } = mount('/flows?q=inv&sort=name&status=draft&tab=stale&page=3');
    const { state } = result.current;
    expect(state.search).toBe('inv');
    expect(state.sort).toEqual({ key: 'name', direction: 'asc' });
    expect(state.filters).toEqual({ status: 'draft', tab: 'stale' });
    expect(state.page).toBe(3);
    expect(state.activeFilterCount).toBe(2);
    expect(state.filtersActive).toBe(true);
  });

  it('ignores invalid values instead of breaking', () => {
    const { result } = mount('/flows?sort=-cost&status=bogus&page=-2');
    const { state } = result.current;
    expect(state.sort).toEqual({ key: 'updated', direction: 'desc' });
    expect(state.filters.status).toBe('');
    expect(state.page).toBe(1);
  });

  it('writes non-default values and leaves defaults out', () => {
    const { result } = mount();
    act(() => result.current.state.setFilter('status', 'draft'));
    expect(query(result).get('status')).toBe('draft');
    act(() => result.current.state.setFilter('status', ''));
    expect(query(result).has('status')).toBe(false);
    act(() => result.current.state.setSearch('abc'));
    expect(query(result).get('q')).toBe('abc');
    act(() => result.current.state.setSearch(''));
    expect(query(result).has('q')).toBe(false);
  });

  it('sets several filters in one history entry', () => {
    const { result } = mount(['/home', '/flows?status=draft']);
    act(() => result.current.state.setFilters({ status: '', tab: 'stale' }));
    expect(query(result).has('status')).toBe(false);
    expect(query(result).get('tab')).toBe('stale');
    act(() => result.current.navigate(-1));
    expect(query(result).get('status')).toBe('draft');
    expect(query(result).has('tab')).toBe(false);
  });

  it('goes back to page 1 when search, a filter or the sort changes', () => {
    const { result } = mount('/flows?page=4');
    act(() => result.current.state.setFilter('tab', 'stale'));
    expect(query(result).has('page')).toBe(false);

    act(() => result.current.state.setPage(2));
    expect(query(result).get('page')).toBe('2');
    act(() => result.current.state.setSearch('x'));
    expect(query(result).has('page')).toBe(false);

    act(() => result.current.state.setPage(2));
    act(() => result.current.state.toggleSort('name'));
    expect(query(result).has('page')).toBe(false);
  });

  it('toggles a header: natural direction first, then flips', () => {
    const { result } = mount();
    act(() => result.current.state.toggleSort('name'));
    expect(query(result).get('sort')).toBe('name');
    act(() => result.current.state.toggleSort('name'));
    expect(query(result).get('sort')).toBe('-name');
    act(() => result.current.state.toggleSort('runs'));
    expect(query(result).get('sort')).toBe('-runs');
  });

  it('leaves the default sort out of the URL', () => {
    const { result } = mount('/flows?sort=name');
    act(() => result.current.state.setSort({ key: 'updated', direction: 'desc' }));
    expect(query(result).has('sort')).toBe(false);
  });

  it('clears search and filters but keeps the sort', () => {
    const { result } = mount('/flows?q=x&status=draft&tab=stale&sort=name&page=2');
    act(() => result.current.state.clearFilters());
    const params = query(result);
    expect([...params.keys()]).toEqual(['sort']);
    expect(params.get('sort')).toBe('name');
  });

  it('can keep named filters while clearing the rest, in one write', () => {
    const { result } = mount('/flows?q=x&status=draft&tab=stale&sort=name&page=2');
    act(() => result.current.state.clearFiltersExcept(['tab']));
    const params = query(result);
    expect(Object.fromEntries(params)).toEqual({ tab: 'stale', sort: 'name' });
  });

  it('remembers the last sort per workspace and list', async () => {
    const { result } = mount();
    await waitFor(() => {
      act(() => result.current.state.setSort({ key: 'runs', direction: 'asc' }));
      expect(localStorage.getItem(STORAGE_KEY)).toBe('runs');
    });
  });

  it('opens a bare URL in the remembered sort, but the URL wins', async () => {
    localStorage.setItem(STORAGE_KEY, '-name');
    const bare = mount();
    await waitFor(() => expect(bare.result.current.state.sort).toEqual({ key: 'name', direction: 'desc' }));
    expect(bare.result.current.state.sortIsDefault).toBe(false);

    const linked = mount('/flows?sort=runs');
    await waitFor(() => expect(linked.result.current.state.sort).toEqual({ key: 'runs', direction: 'asc' }));
  });

  it('ignores a remembered sort that is no longer a valid key', async () => {
    localStorage.setItem(STORAGE_KEY, '-cost');
    const { result } = mount();
    // Let the session land so the stored value is actually consulted.
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    expect(result.current.state.sort).toEqual({ key: 'updated', direction: 'desc' });
  });

  it('pushes history for filters, replaces it for typing', () => {
    const { result } = mount(['/home', '/flows']);
    act(() => result.current.state.setSearch('a'));
    act(() => result.current.state.setSearch('ab'));
    act(() => result.current.state.setFilter('status', 'draft'));

    // Back undoes the filter (a push) and keeps the typed search…
    act(() => result.current.navigate(-1));
    expect(result.current.location.pathname).toBe('/flows');
    expect(query(result).get('q')).toBe('ab');
    expect(query(result).has('status')).toBe(false);

    // …and one more Back leaves the page: the keystrokes added no entries.
    act(() => result.current.navigate(-1));
    expect(result.current.location.pathname).toBe('/home');
  });
});

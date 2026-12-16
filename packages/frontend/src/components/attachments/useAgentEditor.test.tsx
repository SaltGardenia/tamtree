import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Agent } from '../../lib/api/agents';
import { useAgentEditor } from './useAgentEditor';

const AGENT: Agent = {
  id: 'a1',
  name: 'Support Lead',
  description: null,
  version: 2,
  instructions: 'Help customers.',
  model_profile_id: 'mp1',
  model_profile_name: 'Claude Sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: [],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: null,
  skill_version_ids: [],
  tool_ids: ['t1'],
  knowledge_base_ids: [],
  tools: [],
  skills: [],
  knowledge: [],
  created_at: '',
  updated_at: '',
};

function stubApi() {
  const fetchMock = vi.fn().mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify(AGENT), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { ...renderHook(() => useAgentEditor('a1'), { wrapper }), invalidate };
}

afterEach(() => vi.unstubAllGlobals());

describe('useAgentEditor', () => {
  it('loads the agent into the form', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());
    expect(result.current.form!.instructions).toBe('Help customers.');
    expect(result.current.dirty).toBe(false);
  });

  it('sets and toggles fields, tracking dirtiness', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() => result.current.set('instructions', 'Be brief.'));
    expect(result.current.form!.instructions).toBe('Be brief.');
    expect(result.current.dirty).toBe(true);

    act(() => result.current.toggle('tool_ids')('t2'));
    expect(result.current.form!.tool_ids).toEqual(['t1', 't2']);

    act(() => result.current.toggle('tool_ids')('t2'));
    expect(result.current.form!.tool_ids).toEqual(['t1']);
  });

  it('saves the form as a PATCH and invalidates the keys the canvas reads', async () => {
    const fetchMock = stubApi();
    const { result, invalidate } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() => result.current.set('instructions', 'Be brief.'));
    act(() => result.current.save.mutate());
    await waitFor(() => expect(result.current.save.isSuccess).toBe(true));

    const patch = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'PATCH');
    expect(String(patch![0])).toBe('/api/agents/a1');
    const sent = JSON.parse(String((patch![1] as RequestInit).body));
    expect(sent.instructions).toBe('Be brief.');
    // The version the form was loaded from, so a concurrent save is refused
    // (409) instead of being silently reverted by this one.
    expect(sent.expected_version).toBe(2);

    // `['agent', id]` is the key the canvas read-through strip fetches on, so
    // this invalidation is what refreshes the tiles after a drawer save.
    const keys = invalidate.mock.calls.map(([arg]) => JSON.stringify(arg?.queryKey));
    expect(keys).toContain(JSON.stringify(['agent', 'a1']));
    expect(keys).toContain(JSON.stringify(['agents']));
  });

  it('attaches a picker’s options, remembering their names for the new rows', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() =>
      result.current.attach('tool_ids', [
        { id: 't2', name: 'Issue refunds', detail: 'Refund a charge.' },
      ]),
    );
    expect(result.current.form!.tool_ids).toEqual(['t1', 't2']);
    // The name comes with the pick — the server summary for it only arrives on
    // the next load, and the row has to render now.
    expect(result.current.picked.get('t2')).toMatchObject({ id: 't2', name: 'Issue refunds' });
    expect(result.current.dirty).toBe(true);
  });

  it('keeps a pick’s MCP server on the new row, so it groups under it right away', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() =>
      result.current.attach('tool_ids', [
        { id: 't2', name: 'run_model', groupId: 'm1', groupLabel: 'Fal.ai MCP' },
      ]),
    );
    // Dropping these put every fresh pick in AttachmentSection's nameless
    // bucket — a server's worth of tools headed "Other" until a reload.
    expect(result.current.picked.get('t2')).toMatchObject({
      groupId: 'm1',
      groupLabel: 'Fal.ai MCP',
    });
  });

  it('never attaches the same id twice', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() => result.current.attach('tool_ids', [{ id: 't1', name: 'Look up orders' }]));
    expect(result.current.form!.tool_ids).toEqual(['t1']);
    expect(result.current.dirty).toBe(false);
  });

  it('discards edits back to the loaded agent', async () => {
    stubApi();
    const { result } = mount();
    await waitFor(() => expect(result.current.form).toBeTruthy());

    act(() => result.current.set('instructions', 'Be brief.'));
    act(() => result.current.toggle('tool_ids')('t1'));
    expect(result.current.dirty).toBe(true);

    act(() => result.current.discard());
    expect(result.current.form!.instructions).toBe('Help customers.');
    expect(result.current.form!.tool_ids).toEqual(['t1']);
    expect(result.current.dirty).toBe(false);
  });

  it('does not fetch when disabled', () => {
    const fetchMock = stubApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    renderHook(() => useAgentEditor('a1', false), { wrapper });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

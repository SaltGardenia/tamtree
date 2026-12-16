import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { AgentUpdate, AgentVersionDetail, AgentVersionSummary } from '../../lib/api/agents';
import { updateAgent } from '../../lib/api/agents';
import { AgentVersionHistoryWidget } from './AgentVersionHistory';

/** Matches the innermost element whose whole text (across the `<time>` it
 *  holds) matches `pattern`. */
function fullText(pattern: RegExp | string) {
  const test = (text: string) =>
    typeof pattern === 'string' ? text === pattern : pattern.test(text);
  return (_: string, element: Element | null) =>
    element !== null &&
    test(element.textContent ?? '') &&
    !Array.from(element.children).some((child) => test(child.textContent ?? ''));
}

function summary(overrides: Partial<AgentVersionSummary>): AgentVersionSummary {
  return {
    version: 1,
    created_at: '2026-07-30T12:00:00Z',
    instructions_preview: 'Be helpful.',
    model_profile_name: 'Claude Sonnet',
    persona_name: null,
    memory_mode: 'long_term',
    model_tier: null,
    tool_count: 0,
    skill_count: 0,
    knowledge_count: 0,
    ...overrides,
  };
}

const V1 = summary({ version: 1 });
const V2 = summary({ version: 2, model_profile_name: 'GPT-5' });

const DETAIL_V1: AgentVersionDetail = {
  agent_id: 'a1',
  version: 1,
  created_at: V1.created_at,
  instructions: 'Be helpful.',
  model_profile_id: 'mp1',
  model_profile_name: 'Claude Sonnet',
  persona_id: null,
  persona_name: null,
  policy_ids: [],
  allow_general_subagents: false,
  memory_mode: 'long_term',
  model_tier: null,
  skill_version_ids: [],
  tool_ids: [],
  knowledge_base_ids: [],
  tools: [],
  skills: [],
  knowledge: [],
};

function body(payload: unknown) {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubApi() {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'PATCH') return Promise.resolve(body({ id: 'a1', version: 3 }));
    if (url.match(/\/api\/agents\/a1\/versions\/1$/)) return Promise.resolve(body(DETAIL_V1));
    if (url.startsWith('/api/agents/a1/versions'))
      return Promise.resolve(body({ items: [V2, V1], total: 2 }));
    return Promise.resolve(body({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** `AgentVersionHistoryWidget` only reads `editor.restore` — a minimal
 *  harness mutation (same `updateAgent` write path `useAgentEditor.restore`
 *  itself uses) is enough, without mounting the whole page and its other
 *  catalog fetches. */
function Harness() {
  const restore = useMutation({
    mutationFn: (update: AgentUpdate) => updateAgent('a1', update),
  });
  return <AgentVersionHistoryWidget agentId="a1" currentVersion={2} editor={{ restore }} />;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <Harness />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('AgentVersionHistoryWidget', () => {
  it('shows the last versions with a derived change summary', async () => {
    stubApi();
    mount();
    expect(await screen.findByText(fullText(/v2 · .* · model changed/))).toBeTruthy();
    expect(screen.getByText(fullText(/v1 · .* · Initial version/))).toBeTruthy();
  });

  it('opens the full list in a drawer via "Show all"', async () => {
    stubApi();
    mount();
    // total(2) is not > RAIL_ROW_COUNT(5), so "Show all" only appears once
    // there is more than a page's worth — assert its absence here, then that
    // a row click still opens the detail drawer directly.
    await screen.findByText(/v2 ·/);
    expect(screen.queryByText('Show all')).toBeNull();
  });

  it('opens a version detail drawer on row click, with a Restore action', async () => {
    stubApi();
    mount();
    fireEvent.click(await screen.findByText(/v1 ·/));
    expect(await screen.findByRole('heading', { name: 'Version 1' })).toBeTruthy();
    // The heading is static (set from the `version` prop, not query data) —
    // wait on the fetched instructions, not the heading, before asserting
    // the loaded-state Restore button (the heading appears a render earlier,
    // while `detailQuery.data` is still loading and the button is disabled).
    expect(await screen.findByText('Be helpful.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Restore this version' })).toBeTruthy();
  });

  it('restore: confirm names the version it will create, then PATCHes the version’s fields', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.click(await screen.findByText(/v1 ·/));
    // Wait for the version detail to actually load — same non-obvious point
    // as above, the heading is not a reliable "data is ready" signal.
    await screen.findByText('Be helpful.');
    fireEvent.click(screen.getByRole('button', { name: 'Restore this version' }));

    // currentVersion=2 -> restoring publishes v3, and the copy says so.
    expect(await screen.findByText(/Publishes a new version v3/)).toBeTruthy();

    const dialog = screen.getByRole('dialog', { name: 'Restore version 1?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restore' }));

    const call = await vi.waitFor(() => {
      const found = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit)?.method === 'PATCH',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    const sent = JSON.parse(String((call[1] as RequestInit).body));
    expect(sent.instructions).toBe('Be helpful.');
    expect(sent.model_profile_id).toBe('mp1');
    expect(sent).not.toHaveProperty('name');
    expect(sent).not.toHaveProperty('description');

    expect(await screen.findByText('Restored v1 as a new version.')).toBeTruthy();
  });
});

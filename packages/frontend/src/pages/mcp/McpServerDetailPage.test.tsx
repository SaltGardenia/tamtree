import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';

import type { McpServerRollup, McpServerRollupItem } from '../../lib/mcp/mcp-rollup';
import type { McpServer, McpServerUsageAgent, Tool } from '../../lib/api/tools';
import { McpServerDetailPage } from './McpServerDetailPage';
import { HeaderHarness } from '../../test/header-harness';
import { withPermissions } from '../../test/permissions';

const SERVER_ID = '01980000-0000-7000-8000-000000000009';

const server = (overrides: Partial<McpServer> = {}): McpServer => ({
  id: SERVER_ID,
  name: 'CRM tools',
  url: 'https://mcp.example.com/mcp',
  status: 'healthy',
  description: '',
  last_sync_at: '2026-07-31T10:00:00Z',
  last_error: null,
  tool_count: 2,
  auth_type: 'none',
  credential_id: null,
  auth_status: 'public',
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

const tool = (overrides: Partial<Tool> = {}): Tool => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'search_issues',
  description: 'Search issues in the tracker',
  kind: 'mcp_external',
  side_effecting: false,
  review_status: 'approved',
  mcp_server_id: SERVER_ID,
  mcp_server_name: 'CRM tools',
  endpoint: null,
  entrypoint: null,
  flow_id: null,
  input_schema: {},
  egress_allowlist: [],
  spec: { id: '01980000-0000-7000-8000-000000000001', kind: 'mcp_external', side_effecting: false },
  annotations: {},
  ...overrides,
});

function rollup(items: McpServerRollupItem[]): McpServerRollup {
  return {
    window_days: 7,
    totals: {
      servers_total: items.length,
      servers_healthy: items.length,
      servers_attention: 0,
      tools_total: items.reduce((sum, i) => sum + i.tool_count, 0),
      needs_review_total: items.reduce((sum, i) => sum + i.needs_review_count, 0),
      calls: items.reduce((sum, i) => sum + i.calls, 0),
    },
    items,
  };
}

const rollupItem = (overrides: Partial<McpServerRollupItem> = {}): McpServerRollupItem => ({
  server_id: SERVER_ID,
  tool_count: 2,
  needs_review_count: 0,
  side_effecting_count: 0,
  agents_using: 0,
  calls: 0,
  calls_by_day: [0, 0, 0, 0, 0, 0, 0],
  last_call_at: null,
  ...overrides,
});

function stubApi({
  serverData,
  tools = [],
  usage = [],
  rollupData,
  role = 'admin',
  serverStatus = 200,
  credentials = [],
  syncOk = true,
  failToolIds = [],
}: {
  serverData?: McpServer;
  tools?: Tool[];
  usage?: McpServerUsageAgent[];
  rollupData?: McpServerRollup;
  role?: string;
  serverStatus?: number;
  credentials?: { id: string; name: string; type: string }[];
  syncOk?: boolean;
  /** Tool ids whose PATCH (bulk mark-read-only) fails with a 500 — for
   *  exercising the partial-failure retry path. */
  failToolIds?: string[];
}) {
  const json = (body: unknown, status = 200) =>
    Promise.resolve(
      new Response(body === null ? null : JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith('/api/auth/me')) {
      return json(withPermissions({ id: 'u1', email: 'a@b.c', name: 'A', workspace_id: 'w', workspace_name: 'W', role }));
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+\/usage$/)) {
      return json({ items: usage });
    }
    if (url.includes('/api/mcp-servers/rollup')) {
      return json(rollupData ?? rollup(serverData ? [rollupItem({ tool_count: serverData.tool_count })] : []));
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+\/sync$/) && init?.method === 'POST') {
      return syncOk
        ? json({ created: 0, updated: 0, pending_review: 0, total: 0 })
        : json({ code: 'internal', message: 'sync failed' }, 500);
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+$/) && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body)) as { description?: string; credential_id?: string | null };
      if ('credential_id' in body) {
        return json({
          ...(serverData ?? server()),
          credential_id: body.credential_id,
          auth_status: body.credential_id ? 'linked' : 'public',
        });
      }
      return json({ ...(serverData ?? server()), description: body.description });
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+$/) && init?.method === 'DELETE') {
      return json(null, 204);
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+$/)) {
      return serverData ? json(serverData, serverStatus) : json({ code: 'not_found', message: 'nope' }, 404);
    }
    if (url.match(/\/api\/tools\/[^/]+$/) && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body)) as { side_effecting: boolean };
      const target = tools.find((t) => url.endsWith(t.id));
      if (target && failToolIds.includes(target.id)) {
        return json({ code: 'internal', message: 'patch failed' }, 500);
      }
      return json({ ...(target ?? tool()), side_effecting: body.side_effecting });
    }
    if (url.includes('/api/tools')) return json({ items: tools, total: tools.length });
    if (url.startsWith('/api/credentials')) {
      return json({ items: credentials.map((c) => ({ ...c, has_secret: true, created_at: '', updated_at: '' })) });
    }
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[`/tools/servers/${SERVER_ID}`]}>
          <HeaderHarness>
            <Routes>
              <Route path="/tools/servers/:id" element={<McpServerDetailPage />} />
              <Route path="/tools" element={<p>Tools list</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

// Radix DropdownMenu (the overflow action menu) opens on pointerdown, not
// click — same trap ToolsPage.test.tsx documents.
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('McpServerDetailPage', () => {
  it('loads the server into the hero and About section', async () => {
    stubApi({ serverData: server({ description: 'Reads and writes tickets.' }) });
    mount();
    expect(await screen.findByRole('heading', { level: 1, name: /CRM tools/ })).toBeTruthy();
    expect(screen.getByText('Reads and writes tickets.')).toBeTruthy();
    expect(screen.getByText('https://mcp.example.com/mcp')).toBeTruthy();
  });

  it('shows a skeleton while loading, then an error with Retry on failure', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/auth/me')) return Promise.resolve(new Response(null, { status: 401 }));
      return Promise.resolve(new Response(JSON.stringify({ code: 'not_found', message: 'x' }), { status: 404 }));
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();
    expect(await screen.findByText("Couldn’t load this server.")).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('groups tools by risk — Read-only, Asks a person, Changed — paused', async () => {
    stubApi({
      serverData: server({ tool_count: 3 }),
      tools: [
        tool({ id: 't-read', name: 'read_ticket', side_effecting: false, review_status: 'approved' }),
        tool({ id: 't-write', name: 'send_email', side_effecting: true, review_status: 'approved' }),
        tool({ id: 't-drift', name: 'delete_record', side_effecting: true, review_status: 'pending_review' }),
      ],
    });
    mount();
    expect(await screen.findByText('read_ticket')).toBeTruthy();
    // "Read-only · 1" and "Asks a person · 1" each match both the filter
    // chip and the group header — assert both render rather than picking one.
    expect(screen.getAllByText('Read-only · 1')).toHaveLength(2);
    expect(screen.getAllByText('Asks a person · 1')).toHaveLength(2);
    expect(screen.getByText('Changed — paused · 1')).toBeTruthy();
    expect(screen.getByText('send_email')).toBeTruthy();
    expect(screen.getByText('delete_record')).toBeTruthy();
  });

  it('shows the pending-review notice with the count of changed tools', async () => {
    stubApi({
      serverData: server({ status: 'pending_review', tool_count: 1 }),
      tools: [tool({ id: 't-drift', name: 'delete_record', review_status: 'pending_review' })],
    });
    mount();
    expect(await screen.findByText('1 tool changed and need your review.')).toBeTruthy();
    expect(screen.getByText(/Agents can.t use them until an admin re-approves the server\./)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Approve changes' })).toBeTruthy();
  });

  it('still surfaces the notice and Approve changes when a tool needs review but the server itself reads healthy', async () => {
    // `mcp_sync.py` keeps `server.status` and each tool's `review_status` in
    // lockstep on every real sync — but nothing at the data layer enforces
    // that, and seed/fixture data can (and does, via
    // scripts/seed_agent_ui_scale.py) produce a server that reads "healthy"
    // with a tool still pending review. The action to resolve it must stay
    // reachable regardless of which signal is stale.
    stubApi({
      serverData: server({ status: 'healthy', tool_count: 1 }),
      tools: [tool({ id: 't-drift', name: 'delete_record', review_status: 'pending_review' })],
    });
    mount();
    expect(await screen.findByText('1 tool changed and need your review.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Approve changes' })).toBeTruthy();
  });

  it('the notice\'s Review action isolates and scrolls to the Changed group, for when there are 20+ tools', async () => {
    const scrollSpy = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {});
    stubApi({
      serverData: server({ status: 'pending_review', tool_count: 2 }),
      tools: [
        tool({ id: 't-read', name: 'read_ticket', side_effecting: false, review_status: 'approved' }),
        tool({ id: 't-drift', name: 'delete_record', review_status: 'pending_review' }),
      ],
    });
    mount();
    expect(await screen.findByText('read_ticket')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Review' }));

    // The risk filter switches to "Changed" — the approved, read-only tool
    // drops out of view and the changed one stays, without the reader
    // having to find and click the filter chip themselves.
    await waitFor(() => expect(screen.queryByText('read_ticket')).toBeNull());
    expect(screen.getByText('delete_record')).toBeTruthy();
    await waitFor(() => expect(scrollSpy).toHaveBeenCalled());

    scrollSpy.mockRestore();
  });

  it('marks a tool read-only from its expanded row via PATCH', async () => {
    const t = tool({ id: 't-write', name: 'send_email', side_effecting: true });
    const fetchMock = stubApi({ serverData: server({ tool_count: 1 }), tools: [t] });
    mount();
    const row = await screen.findByText('send_email');
    fireEvent.click(row);
    const toggle = await screen.findByRole('switch');
    fireEvent.click(toggle);
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          (call: unknown[]) =>
            String(call[0]).endsWith(`/api/tools/${t.id}`) &&
            (call[1] as RequestInit | undefined)?.method === 'PATCH',
        ),
      ).toBe(true),
    );
  });

  it('edits the hero description inline and saves it, showing the sticky bar only while dirty', async () => {
    stubApi({ serverData: server({ description: 'Old text' }) });
    mount();
    const lede = await screen.findByText('Old text');
    fireEvent.click(lede);
    const input = screen.getByLabelText('Description');
    fireEvent.change(input, { target: { value: 'New text' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(await screen.findByText('You have unsaved changes.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByText('You have unsaved changes.')).toBeNull());
  });

  it('confirms before leaving with an unsaved description edit', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    stubApi({ serverData: server({ description: 'Old text' }) });
    mount();
    const lede = await screen.findByText('Old text');
    fireEvent.click(lede);
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'New text' } });
    fireEvent.keyDown(screen.getByLabelText('Description'), { key: 'Enter' });
    await screen.findByText('You have unsaved changes.');

    fireEvent.click(screen.getByRole('link', { name: 'Tools & MCP' }));
    expect(confirmSpy).toHaveBeenCalled();
    expect(screen.queryByText('Tools list')).toBeNull();
    confirmSpy.mockRestore();
  });

  describe('rail', () => {
    it('shows an empty state rather than zeroes when no agent uses this server', async () => {
      stubApi({ serverData: server(), usage: [] });
      mount();
      await screen.findByRole('heading', { level: 1, name: /CRM tools/ });
      expect(await screen.findByText('Not used by any agent yet')).toBeTruthy();
    });

    it('lists agents using this server, linking to each', async () => {
      stubApi({
        serverData: server(),
        usage: [{ agent_id: 'a1', name: 'Support Lead' }],
      });
      mount();
      const link = await screen.findByRole('link', { name: 'Support Lead' });
      expect(link.getAttribute('href')).toBe('/agents/a1');
    });

    it('shows measured call activity from the rollup item', async () => {
      stubApi({
        serverData: server(),
        rollupData: rollup([rollupItem({ calls: 12, calls_by_day: [0, 0, 0, 0, 0, 0, 12], last_call_at: '2026-08-01T00:00:00Z' })]),
      });
      mount();
      expect(await screen.findByText('12')).toBeTruthy();
    });
  });

  describe('credential linking', () => {
    it('warns when the server lost its credential and jumps to Authentication', async () => {
      const scrollSpy = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {});
      stubApi({ serverData: server({ credential_id: null, auth_status: 'unlinked', auth_type: 'bearer' }) });
      mount();
      expect(
        await screen.findByText('This server lost its credential and is making unauthenticated calls.'),
      ).toBeTruthy();
      expect(screen.getByText('Lost its credential — see Authentication.')).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: 'Link a credential' }));
      expect(scrollSpy).toHaveBeenCalled();
      scrollSpy.mockRestore();
    });

    it('links a credential from the Authentication section and triggers a sync', async () => {
      const fetchMock = stubApi({
        serverData: server({ credential_id: null, auth_status: 'unlinked', auth_type: 'bearer' }),
        credentials: [{ id: 'cred-1', name: 'Fal.ai API Key', type: 'bearer' }],
      });
      mount();
      const trigger = await screen.findByRole('combobox', { name: 'Credential' });
      fireEvent.keyDown(trigger, { key: 'ArrowDown' });
      fireEvent.click(await screen.findByRole('option', { name: 'Fal.ai API Key (bearer)' }));

      await waitFor(() =>
        expect(
          fetchMock.mock.calls.some((call: unknown[]) => {
            const init = call[1] as RequestInit | undefined;
            return (
              String(call[0]).match(/\/api\/mcp-servers\/[^/]+$/) &&
              init?.method === 'PATCH' &&
              JSON.parse(String(init.body)).credential_id === 'cred-1'
            );
          }),
        ).toBe(true),
      );
      await waitFor(() =>
        expect(
          fetchMock.mock.calls.some((call: unknown[]) => {
            const init = call[1] as RequestInit | undefined;
            return String(call[0]).endsWith('/sync') && init?.method === 'POST';
          }),
        ).toBe(true),
      );
      expect(await screen.findByText('Credential linked and synced.')).toBeTruthy();
    });

    it('confirms the link even when the follow-up sync fails', async () => {
      stubApi({
        serverData: server({ credential_id: null, auth_status: 'unlinked', auth_type: 'bearer' }),
        credentials: [{ id: 'cred-1', name: 'Fal.ai API Key', type: 'bearer' }],
        syncOk: false,
      });
      mount();
      const trigger = await screen.findByRole('combobox', { name: 'Credential' });
      fireEvent.keyDown(trigger, { key: 'ArrowDown' });
      fireEvent.click(await screen.findByRole('option', { name: 'Fal.ai API Key (bearer)' }));

      expect(
        await screen.findByText('Credential linked, but the sync failed — try Sync from the header.'),
      ).toBeTruthy();
    });

    it('hides the credential picker for a non-governing role', async () => {
      stubApi({
        serverData: server({ auth_type: 'bearer', credential_id: null, auth_status: 'unlinked' }),
        role: 'member',
      });
      mount();
      await screen.findByRole('heading', { level: 1, name: /CRM tools/ });
      expect(screen.queryByRole('combobox', { name: 'Credential' })).toBeNull();
    });

    it('deep-links "Manage in Credentials" to the linked credential’s row', async () => {
      stubApi({ serverData: server({ credential_id: 'cred-9', auth_status: 'linked', auth_type: 'bearer' }) });
      mount();
      const link = await screen.findByRole('link', { name: 'Manage in Credentials' });
      expect(link.getAttribute('href')).toBe('/credentials?id=cred-9');
    });
  });

  describe('disconnect', () => {
    it('requires typing the server name when agents currently use it', async () => {
      stubApi({ serverData: server(), usage: [{ agent_id: 'a1', name: 'Support Lead' }] });
      mount();
      openMenu(await screen.findByLabelText('More actions for CRM tools'));
      fireEvent.click(await screen.findByText('Disconnect'));

      const dialog = await screen.findByRole('dialog');
      const confirmButton = within(dialog).getByRole('button', { name: 'Disconnect' });
      expect(confirmButton).toBeDisabled();
      fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'CRM tools' } });
      expect(confirmButton).not.toBeDisabled();
    });
  });

  describe('bulk mark read-only', () => {
    const toolA = tool({
      id: 't-read-a',
      name: 'read_ticket',
      description: 'Reads a ticket by id',
      side_effecting: true,
      review_status: 'approved',
      annotations: { readOnlyHint: true },
    });
    const toolB = tool({
      id: 't-read-b',
      name: 'read_project',
      description: 'Reads a project by id',
      side_effecting: true,
      review_status: 'approved',
      annotations: { readOnlyHint: true },
    });

    it('PATCHes exactly the listed tool ids with side_effecting: false, and the body names the tools rather than only counting them', async () => {
      const fetchMock = stubApi({ serverData: server({ tool_count: 2 }), tools: [toolA, toolB] });
      mount();

      fireEvent.click(await screen.findByRole('button', { name: 'Mark these 2 read-only' }));

      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).getByText('Mark 2 tools read-only?')).toBeTruthy();
      // Names every tool being accepted, not a bare count.
      expect(within(dialog).getByText('read_ticket')).toBeTruthy();
      expect(within(dialog).getByText('read_project')).toBeTruthy();

      fireEvent.click(within(dialog).getByRole('button', { name: 'Mark them read-only' }));

      await waitFor(() => {
        const patched = fetchMock.mock.calls.filter(
          (call: unknown[]) => (call[1] as RequestInit | undefined)?.method === 'PATCH' && String(call[0]).includes('/api/tools/'),
        );
        expect(patched).toHaveLength(2);
        for (const call of patched) {
          const body = JSON.parse(String((call[1] as RequestInit).body));
          expect(body).toEqual({ side_effecting: false });
        }
      });

      // All succeeded: the dialog closes and a success toast lands.
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(await screen.findByText('Marked 2 tools read-only.')).toBeTruthy();
    });

    it('a partial failure keeps the dialog open, names the failed tool, and leaves the succeeded one applied', async () => {
      const fetchMock = stubApi({
        serverData: server({ tool_count: 2 }),
        tools: [toolA, toolB],
        failToolIds: [toolB.id],
      });
      mount();

      fireEvent.click(await screen.findByRole('button', { name: 'Mark these 2 read-only' }));
      const dialog = await screen.findByRole('dialog');
      fireEvent.click(within(dialog).getByRole('button', { name: 'Mark them read-only' }));

      // The dialog stays open — the human must never be left guessing which
      // of the two landed — and names the one that failed.
      await waitFor(() => expect(within(dialog).getByText('Didn’t apply.')).toBeTruthy());
      expect(within(dialog).getByText('read_project')).toBeTruthy();
      const retryButton = await screen.findByRole('button', { name: 'Retry the one that failed' });
      expect(retryButton).toBeTruthy();

      // The successful PATCH (toolA) really happened — the run didn't abort
      // on toolB's failure.
      const succeededPatch = fetchMock.mock.calls.find(
        (call: unknown[]) =>
          String(call[0]).endsWith(`/api/tools/${toolA.id}`) && (call[1] as RequestInit | undefined)?.method === 'PATCH',
      );
      expect(succeededPatch).toBeTruthy();

      // Retrying only re-attempts the tool that failed, not the whole set.
      fetchMock.mockClear();
      fireEvent.click(retryButton);
      await waitFor(() => {
        const patched = fetchMock.mock.calls.filter(
          (call: unknown[]) => (call[1] as RequestInit | undefined)?.method === 'PATCH' && String(call[0]).includes('/api/tools/'),
        );
        expect(patched).toHaveLength(1);
        expect(String(patched[0][0])).toContain(toolB.id);
      });
    });
  });
});

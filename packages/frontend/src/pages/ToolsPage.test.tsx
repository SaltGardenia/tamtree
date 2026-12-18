import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';

import { Link, MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../components/ui';

import type { McpServerRollup, McpServerRollupItem } from '../lib/mcp/mcp-rollup';
import type { McpServer, Tool } from '../lib/api/tools';
import { McpServerNewPage } from './mcp/McpServerNewPage';
import { ToolsPage } from './ToolsPage';
import { HeaderHarness } from '../test/header-harness';
import { withPermissions } from '../test/permissions';

// Radix Tabs switches on mousedown, not click.
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

// Radix DropdownMenu (FilterChip's dropdown shape, and the card's row-action
// Menu) opens on pointerdown, not click.
function openMenu(trigger: HTMLElement) {
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' });
}

// CountChip renders its count in a nested <span>, so the label text is split
// across sibling nodes — match on the element's full normalized textContent.
function chipText(target: string) {
  return (_content: string, element: Element | null) =>
    element?.tagName === 'SPAN' &&
    element?.textContent?.replace(/\s+/g, ' ').trim() === target;
}

const server = (overrides: Partial<McpServer> = {}): McpServer => ({
  id: '01980000-0000-7000-8000-000000000009',
  name: 'CRM tools',
  url: 'https://mcp.example.com/mcp',
  status: 'healthy',
  description: '',
  last_sync_at: '2026-07-31T10:00:00Z',
  last_error: null,
  tool_count: 3,
  auth_type: 'none',
  credential_id: null,
  auth_status: 'public',
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

const rollupItem = (overrides: Partial<McpServerRollupItem> = {}): McpServerRollupItem => ({
  server_id: '01980000-0000-7000-8000-000000000009',
  tool_count: 3,
  needs_review_count: 0,
  side_effecting_count: 0,
  agents_using: 0,
  calls: 0,
  calls_by_day: [0, 0, 0, 0, 0, 0, 0],
  last_call_at: null,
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

const tool = (overrides: Partial<Tool> = {}): Tool => ({
  id: '01980000-0000-7000-8000-000000000001',
  name: 'search_issues',
  description: 'Search issues in the tracker',
  kind: 'mcp_external',
  side_effecting: false,
  review_status: 'approved',
  mcp_server_id: null,
  mcp_server_name: null,
  endpoint: null,
  entrypoint: null,
  flow_id: null,
  input_schema: {},
  egress_allowlist: [],
  spec: { id: '01980000-0000-7000-8000-000000000001', kind: 'mcp_external', side_effecting: false },
  annotations: {},
  ...overrides,
});

function stubApi({
  servers = [],
  rollupData,
  tools = [],
  role = 'admin',
}: {
  servers?: McpServer[];
  rollupData?: McpServerRollup;
  tools?: Tool[];
  role?: string;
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
    if (url.includes('/api/mcp-servers/rollup')) {
      return json(rollupData ?? rollup(servers.map((s) => rollupItem({ server_id: s.id, tool_count: s.tool_count }))));
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+\/sync$/) && init?.method === 'POST') {
      return json({ created: 0, updated: 1, pending_review: 0, total: 1 });
    }
    if (url.match(/\/api\/mcp-servers\/[^/]+\/approve$/) && init?.method === 'POST') {
      return json({ created: 0, updated: 0, pending_review: 0, total: 0 });
    }
    if (init?.method === 'DELETE') return json(null, 204);
    if (url.endsWith('/api/mcp-servers') && init?.method === 'POST') {
      return json(server({ id: 'new', name: 'New server' }), 201);
    }
    if (url.endsWith('/api/mcp-servers')) return json({ items: servers });
    if (url.includes('/api/tools')) return json({ items: tools });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Prints the current path, so a test can assert where a button navigated to
 *  without mounting the destination page and its whole query surface. */
function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/tools']}>
          <HeaderHarness>
            <LocationProbe />
            <ToolsPage />
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/* The fixtures were synced on 2026-07-31; without a fixed clock every server
   ages past the 30-day "not synced" line and lands in the attention queue. */
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date('2026-08-01T00:00:00Z'));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('ToolsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi({ servers: [server({})] });
    mount();
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('lists MCP servers as cards with their key facts', async () => {
    stubApi({
      servers: [
        server({}),
        server({ id: 's2', name: 'Weather API', tool_count: 5, auth_type: 'oauth2' }),
      ],
    });
    mount();
    expect(await screen.findByText('CRM tools')).toBeTruthy();
    expect(screen.getByText('Weather API')).toBeTruthy();
    expect(screen.getByText('OAuth')).toBeTruthy();
    // CountChip splits the count and label across sibling nodes.
    expect(screen.getByText(chipText('3 tools'))).toBeTruthy();
    expect(screen.getByText(chipText('5 tools'))).toBeTruthy();
  });

  it('shows the onboarding empty state with a connect action, and keeps All tools reachable', async () => {
    stubApi({ servers: [], tools: [tool({ name: 'built_in_search', mcp_server_id: null })] });
    mount();
    expect(await screen.findByText('No MCP servers yet.')).toBeTruthy();

    selectTab(/All tools/);
    expect(await screen.findByText('built_in_search')).toBeTruthy();
  });

  /* The listing no longer connects anything — the header primary, the empty
     state's button and the grid's connect tile all route to
     `/tools/servers/new`, whose form is covered by `McpServerNewPage.test.tsx`.
     What matters here is that none of them writes. */
  it('routes to /tools/servers/new from the header action without posting', async () => {
    const fetchMock = stubApi({ servers: [] });
    mount();
    await screen.findByText('No MCP servers yet.');

    fireEvent.click(screen.getByRole('button', { name: 'Connect MCP server' }));

    expect(await screen.findByTestId('location')).toHaveTextContent('/tools/servers/new');
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'POST'),
    ).toBe(false);
  });

  it('routes to /tools/servers/new from the onboarding empty state', async () => {
    stubApi({ servers: [] });
    mount();

    fireEvent.click(await screen.findByRole('button', { name: 'Connect your first MCP server' }));

    expect(await screen.findByTestId('location')).toHaveTextContent('/tools/servers/new');
  });

  it('transitions from the onboarding empty state to a populated grid after a first connect, without a reload', async () => {
    /* The journey now spans two routes — `/tools` → `/tools/servers/new` →
       the new server — so this test mounts both real pages and walks it. What
       it still asserts is the same thing it always did: coming back to the
       listing shows the server because the create invalidated the query, not
       because a fixture said so. Hence the mutable `servers`. */
    let servers: McpServer[] = [];
    const json = (body: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
      );
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith('/api/auth/me')) {
        return json(withPermissions({ id: 'u1', email: 'a@b.c', name: 'A', workspace_id: 'w', workspace_name: 'W', role: 'admin' }));
      }
      if (url.includes('/api/mcp-servers/rollup')) {
        return json(rollup(servers.map((s) => rollupItem({ server_id: s.id, tool_count: s.tool_count }))));
      }
      if (url.endsWith('/api/mcp-servers') && init?.method === 'POST') {
        /* Not `id: 'new'` — that id would send the journey right back to
           `/tools/servers/new`, which is the create route. */
        servers = [server({ id: 'connected-1', name: 'New server', tool_count: 0 })];
        return json(servers[0], 201);
      }
      if (url.match(/\/api\/mcp-servers\/[^/]+\/sync$/) && init?.method === 'POST') {
        servers = [{ ...servers[0], tool_count: 2 }];
        return json({ created: 2, updated: 0, pending_review: 0, total: 2 });
      }
      if (url.endsWith('/api/mcp-servers')) return json({ items: servers });
      if (url.includes('/api/tools')) return json({ items: [] });
      return json({ items: [] });
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/tools']}>
            <HeaderHarness>
              <Routes>
                <Route path="/tools" element={<ToolsPage />} />
                <Route path="/tools/servers/new" element={<McpServerNewPage />} />
                {/* Standing in for the server's own page, which is not what
                    this test is about — only that the journey arrives there
                    and that the listing behind it has been invalidated. */}
                <Route
                  path="/tools/servers/:id"
                  element={<Link to="/tools">back to the listing</Link>}
                />
              </Routes>
            </HeaderHarness>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('No MCP servers yet.');

    fireEvent.click(screen.getByRole('button', { name: 'Connect MCP server' }));
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'New server' } });
    fireEvent.change(screen.getByLabelText('Server URL'), {
      target: { value: 'https://mcp.example.com/mcp' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    fireEvent.click(await screen.findByRole('link', { name: 'back to the listing' }));

    expect(await screen.findByText('New server')).toBeTruthy();
    expect(screen.queryByText('No MCP servers yet.')).toBeNull();
  });

  it('shows skeleton cards while the server list is still loading, never a zeroed strip', async () => {
    let resolveServers!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      resolveServers = resolve;
    });
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/auth/me')) return Promise.resolve(new Response(null, { status: 401 }));
      if (url.includes('/api/mcp-servers/rollup')) {
        return Promise.resolve(
          new Response(JSON.stringify(rollup([])), { status: 200, headers: { 'Content-Type': 'application/json' } }),
        );
      }
      if (url.includes('/api/tools')) {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
        );
      }
      return pending;
    });
    vi.stubGlobal('fetch', fetchMock);

    const { container } = mount();
    expect(container.querySelectorAll('.skeleton').length).toBeGreaterThan(0);
    expect(screen.queryByText('CRM tools')).toBeNull();
    expect(screen.queryByText('0')).toBeNull();

    resolveServers(
      new Response(JSON.stringify({ items: [server({})] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    expect(await screen.findByText('CRM tools')).toBeTruthy();
  });

  it('degrades the stat strip to — when the rollup fetch fails, without blanking the list', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/auth/me')) return Promise.resolve(new Response(null, { status: 401 }));
      if (url.includes('/api/mcp-servers/rollup')) return Promise.resolve(new Response(null, { status: 500 }));
      if (url.endsWith('/api/mcp-servers')) {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [server({})] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
      );
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();

    expect(await screen.findByText('CRM tools')).toBeTruthy();
    // The rollup query retries once (about a second), then says so with one Retry.
    expect(
      await screen.findByText('Couldn’t load these numbers.', { exact: false }, { timeout: 3000 }),
    ).toBeTruthy();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  // The description slot is omitted entirely for a server
  // with none, rather than filled with "No description yet" filler.
  it('omits the description slot for a server with an empty description', async () => {
    stubApi({ servers: [server({ description: '' })] });
    mount();
    expect(await screen.findByText('CRM tools')).toBeTruthy();
    expect(screen.queryByText('No description yet')).toBeNull();
  });

  it('searches servers by name', async () => {
    stubApi({ servers: [server({ name: 'CRM tools' }), server({ id: 's2', name: 'Weather API' })] });
    mount();
    await screen.findByText('CRM tools');
    fireEvent.change(screen.getByLabelText('Search servers'), { target: { value: 'weather' } });
    expect(screen.queryByText('CRM tools')).toBeNull();
    expect(screen.getByText('Weather API')).toBeTruthy();
  });

  it('filters by the Needs review tab and shows the attention queue', async () => {
    stubApi({
      servers: [server({ id: 's1', name: 'Healthy server' }), server({ id: 's2', name: 'Drifted server', status: 'pending_review' })],
      rollupData: rollup([
        rollupItem({ server_id: 's1' }),
        rollupItem({ server_id: 's2', needs_review_count: 2 }),
      ]),
    });
    mount();
    expect(await screen.findByText('Needs your attention')).toBeTruthy();
    expect(screen.getByText('2 tools have changed')).toBeTruthy();

    selectTab(/Needs review/);
    // "Drifted server" now appears twice: once in the still-visible attention
    // queue, once as the filtered result card.
    expect(screen.getAllByText('Drifted server').length).toBeGreaterThan(0);
    expect(screen.queryByText('Healthy server')).toBeNull();
  });

  it('has no attention queue when nothing needs attention', async () => {
    stubApi({ servers: [server({})] });
    mount();
    await screen.findByText('CRM tools');
    expect(screen.queryByText('Needs your attention')).toBeNull();
  });

  it('shows the All tools tab with Read-only and "Asks a person" risk indicators', async () => {
    stubApi({
      servers: [server({})],
      tools: [
        tool({ id: 't1', name: 'search_crm', side_effecting: false }),
        tool({ id: 't2', name: 'issue_refund', side_effecting: true }),
      ],
    });
    mount();
    await screen.findByText('CRM tools');
    selectTab(/All tools/);

    expect(await screen.findByText('search_crm')).toBeTruthy();
    expect(screen.getByText('issue_refund')).toBeTruthy();
    const table = screen.getByRole('table');
    expect(within(table).getByText('Read-only')).toBeTruthy();
    expect(within(table).getByText('Asks a person first')).toBeTruthy();
    // The banned word never labels a tool row.
    expect(screen.queryByText(/needs approval/i)).toBeNull();
  });

  it('opens the tool inspector drawer from the All tools table', async () => {
    stubApi({
      servers: [],
      tools: [tool({ id: 't1', name: 'search_crm' })],
    });
    mount();
    await screen.findByText('No MCP servers yet.');
    selectTab(/All tools/);
    fireEvent.click(await screen.findByText('search_crm'));
    expect(await screen.findByText('Test this tool')).toBeTruthy();
  });

  it('toggles between cards and table views, listing the same servers', async () => {
    stubApi({ servers: [server({ name: 'CRM tools' })] });
    mount();
    await screen.findByText('CRM tools');

    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(screen.getByRole('table')).toBeTruthy();
    expect(within(screen.getByRole('table')).getByText('CRM tools')).toBeTruthy();

    fireEvent.click(screen.getByRole('radio', { name: 'Cards' }));
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.getByText('CRM tools')).toBeTruthy();
  });

  it('pins a server from the card menu and keeps it pinned across a remount', async () => {
    stubApi({
      servers: [server({ id: 's1', name: 'Alpha' }), server({ id: 's2', name: 'Zeta' })],
    });
    const { unmount } = mount();
    await screen.findByText('Alpha');

    openMenu(screen.getByRole('button', { name: 'Actions for Zeta' }));
    fireEvent.click(await screen.findByText('Pin'));
    expect(await screen.findByLabelText('Unpin Zeta')).toBeTruthy();

    unmount();
    stubApi({
      servers: [server({ id: 's1', name: 'Alpha' }), server({ id: 's2', name: 'Zeta' })],
    });
    mount();
    expect(await screen.findByLabelText('Unpin Zeta')).toBeTruthy();
  });

  it('disconnects a server only after confirming', async () => {
    const fetchMock = stubApi({ servers: [server({ name: 'CRM tools' })] });
    mount();
    await screen.findByText('CRM tools');

    openMenu(screen.getByRole('button', { name: 'Actions for CRM tools' }));
    fireEvent.click(await screen.findByText('Disconnect'));
    expect(await screen.findByText('Disconnect “CRM tools”?')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
    await vi.waitFor(() => {
      const call = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'DELETE');
      expect(call).toBeTruthy();
    });
  });

  it('shows a distinct empty-filter state with a working Clear filters', async () => {
    stubApi({ servers: [server({ name: 'CRM tools' })] });
    mount();
    await screen.findByText('CRM tools');
    fireEvent.change(screen.getByLabelText('Search servers'), { target: { value: 'nothing matches this' } });
    expect(await screen.findByText('No servers match “nothing matches this”.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByText('CRM tools')).toBeTruthy();
  });
});

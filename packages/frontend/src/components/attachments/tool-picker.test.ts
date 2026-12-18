import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { McpServer, Tool } from '../../lib/api/tools';
import { BUILT_IN_GROUP_ID, TOOL_PICKER_LIMIT, toolPickerAdapter } from './tool-picker';

vi.mock('../../lib/api/tools', () => ({
  listTools: vi.fn(),
  listMcpServers: vi.fn(),
}));

const { listTools, listMcpServers } = await import('../../lib/api/tools');
const mockListTools = vi.mocked(listTools);
const mockListMcpServers = vi.mocked(listMcpServers);

const tool = (over: Partial<Tool> = {}): Tool =>
  ({
    id: 't1',
    name: 'Issue refunds',
    description: 'Refund a charge.',
    kind: 'mcp_external',
    side_effecting: true,
    review_status: 'approved',
    mcp_server_id: 'm1',
    mcp_server_name: 'Stripe',
    endpoint: null,
    entrypoint: null,
    flow_id: null,
    input_schema: {},
    egress_allowlist: [],
    annotations: {},
    ...over,
  }) as Tool;

const server = (over: Partial<McpServer> = {}): McpServer =>
  ({
    id: 'm1',
    name: 'Stripe',
    url: 'https://mcp.stripe.test',
    status: 'healthy',
    last_sync_at: null,
    last_error: null,
    tool_count: 8,
    auth_type: 'none',
    credential_id: null,
    created_at: '',
    updated_at: '',
    ...over,
  }) as McpServer;

beforeEach(() => vi.clearAllMocks());

describe('toolPickerAdapter search', () => {
  it('searches approved tools server-side, capped', async () => {
    mockListTools.mockResolvedValue({ items: [tool()], total: 137 });
    const query = toolPickerAdapter().search('refund');
    expect(query.queryKey).toEqual(['tools', 'picker', 'search', 'refund']);

    const result = await query.queryFn();
    expect(mockListTools).toHaveBeenCalledWith('approved', {
      q: 'refund',
      limit: TOOL_PICKER_LIMIT,
    });
    // `total` comes from the server, so the cap notice can be honest.
    expect(result.total).toBe(137);
    expect(result.options[0]).toMatchObject({
      id: 't1',
      name: 'Issue refunds',
      detail: 'Refund a charge. · via Stripe',
      badge: { label: '✋ Approval required', tone: 'warn' },
    });
  });

  it('never offers a tool the save would refuse', () => {
    mockListTools.mockResolvedValue({ items: [], total: 0 });
    void toolPickerAdapter().search('x').queryFn();
    expect(mockListTools.mock.calls[0]?.[0]).toBe('approved');
  });
});

describe('toolPickerAdapter browse groups', () => {
  it('builds one group per server plus Built-in, in two requests', async () => {
    mockListMcpServers.mockResolvedValue({
      items: [server(), server({ id: 'm2', name: 'GitHub', tool_count: 1, status: 'error' })],
    });
    mockListTools.mockResolvedValue({ items: [tool({ mcp_server_id: null })], total: 4 });

    const groups = await toolPickerAdapter().groups!().queryFn();
    expect(mockListTools).toHaveBeenCalledTimes(1);
    expect(groups).toEqual([
      {
        id: 'm1',
        label: 'Stripe',
        detail: '8 tools',
        status: { label: 'Connected', tone: 'good' },
        total: 8,
        attachedCount: 0,
      },
      {
        id: 'm2',
        label: 'GitHub',
        detail: '1 tool',
        status: { label: 'Not connecting', tone: 'danger' },
        total: 1,
        attachedCount: 0,
      },
      { id: BUILT_IN_GROUP_ID, label: 'Built-in', detail: '4 tools', total: 4, attachedCount: 0 },
    ]);
  });

  it('carries the group id on every option, so staging survives search/browse/group boundaries', async () => {
    mockListTools.mockResolvedValue({
      items: [tool({ id: 't1', mcp_server_id: 'm1' }), tool({ id: 't2', mcp_server_id: null })],
      total: 2,
    });
    const result = await toolPickerAdapter().groupContents!('m1').queryFn();
    expect(result.options[0]).toMatchObject({ id: 't1', groupId: 'm1' });
    expect(result.options[1]).toMatchObject({ id: 't2', groupId: BUILT_IN_GROUP_ID });
  });

  it('counts already-attached tools per group from data the caller already has, no fetch', async () => {
    mockListMcpServers.mockResolvedValue({
      items: [server(), server({ id: 'm2', name: 'GitHub', tool_count: 1, status: 'error' })],
    });
    mockListTools.mockResolvedValue({ items: [], total: 0 });

    const groups = await toolPickerAdapter(['m1', 'm1', null]).groups!().queryFn();
    expect(groups.find((g) => g.id === 'm1')?.attachedCount).toBe(2);
    expect(groups.find((g) => g.id === 'm2')?.attachedCount).toBe(0);
    // Called with mcp_server_id ids only — no extra request to compute this.
    expect(mockListTools).toHaveBeenCalledTimes(1);
  });

  it('explains a pending-review server instead of just its tool count, and links to its approval page', async () => {
    mockListMcpServers.mockResolvedValue({
      items: [server({ id: 'm3', name: 'Notion', status: 'pending_review', tool_count: 5 })],
    });
    mockListTools.mockResolvedValue({ items: [], total: 0 });

    const groups = await toolPickerAdapter().groups!().queryFn();
    expect(groups[0]).toMatchObject({
      id: 'm3',
      detail: 'Some tools pending approval',
      status: { label: 'Review changes', tone: 'warn' },
      statusHref: '/tools/servers/m3',
    });
  });

  it('sorts connected servers before ones that need attention', async () => {
    mockListMcpServers.mockResolvedValue({
      items: [
        server({ id: 'm2', name: 'GitHub', status: 'error' }),
        server({ id: 'm3', name: 'Notion', status: 'pending_review' }),
        server({ id: 'm1', name: 'Stripe', status: 'healthy' }),
      ],
    });
    mockListTools.mockResolvedValue({ items: [], total: 0 });

    const groups = await toolPickerAdapter().groups!().queryFn();
    expect(groups.map((group) => group.id)).toEqual(['m1', 'm3', 'm2']);
  });

  it('omits the Built-in group when every tool comes from a server', async () => {
    mockListMcpServers.mockResolvedValue({ items: [server()] });
    mockListTools.mockResolvedValue({ items: [], total: 0 });
    const groups = await toolPickerAdapter().groups!().queryFn();
    expect(groups.map((group) => group.id)).toEqual(['m1']);
  });

  it('asks the server for one group at a time', async () => {
    mockListTools.mockResolvedValue({ items: [tool()], total: 1 });
    const query = toolPickerAdapter().groupContents!('m1');
    expect(query.queryKey).toEqual(['tools', 'picker', 'group', 'm1']);
    await query.queryFn();
    expect(mockListTools).toHaveBeenCalledWith('approved', {
      mcpServerId: 'm1',
      limit: TOOL_PICKER_LIMIT,
    });
  });

  it('reads the Built-in group through the server’s own "no server" filter', async () => {
    mockListTools.mockResolvedValue({ items: [tool({ mcp_server_id: null })], total: 1 });
    await toolPickerAdapter().groupContents!(BUILT_IN_GROUP_ID).queryFn();
    expect(mockListTools).toHaveBeenCalledWith('approved', {
      mcpServerId: 'none',
      limit: TOOL_PICKER_LIMIT,
    });
  });
});

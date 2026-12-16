import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { McpServer } from '../../lib/api/tools';
import { ConnectMcpServerDrawer } from './ConnectMcpServerDrawer';

const server = (overrides: Partial<McpServer>): McpServer => ({
  id: 'server-1',
  name: 'CRM tools',
  url: 'https://mcp.example.com/mcp',
  status: 'healthy',
  description: '',
  last_sync_at: null,
  last_error: null,
  tool_count: 0,
  auth_type: 'none',
  credential_id: null,
  auth_status: 'public',
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi({
  authorizeUrl,
  syncResult = { created: 3, updated: 1, pending_review: 1, total: 4 },
}: {
  authorizeUrl?: string;
  syncResult?: { created: number; updated: number; pending_review: number; total: number };
} = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/sync')) {
      return Promise.resolve(
        new Response(JSON.stringify(syncResult), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (init?.method === 'POST') {
      return Promise.resolve(
        new Response(
          JSON.stringify(server(authorizeUrl ? { authorize_url: authorizeUrl } : {})),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    }
    return Promise.resolve(new Response(JSON.stringify({ items: [] }), { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onConnected = vi.fn();
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ConnectMcpServerDrawer isOpen onClose={onClose} onConnected={onConnected} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { onConnected, onClose };
}

beforeEach(() => {
  vi.stubGlobal('open', vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('ConnectMcpServerDrawer', () => {
  it('auto-syncs a non-OAuth server on connect and calls onConnected with its id', async () => {
    stubApi();
    const { onConnected } = mount();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'CRM tools' } });
    fireEvent.change(screen.getByLabelText('Server URL'), {
      target: { value: 'https://mcp.example.com/mcp' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    expect(await screen.findByText(/Synced — 3 new/)).toBeTruthy();
    expect(onConnected).toHaveBeenCalledWith('server-1');
    expect(window.open).not.toHaveBeenCalled();
  });

  it('opens OAuth in a new tab (never navigates the app away) and shows a Sync retry state', async () => {
    stubApi({ authorizeUrl: 'https://provider.example.com/authorize' });
    mount();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'CRM tools' } });
    fireEvent.change(screen.getByLabelText('Server URL'), {
      target: { value: 'https://mcp.example.com/mcp' },
    });
    fireEvent.change(screen.getByLabelText('Authentication'), {
      target: { value: 'oauth2' },
    });
    fireEvent.change(screen.getByLabelText('Client ID'), { target: { value: 'client' } });
    fireEvent.change(screen.getByLabelText('Client secret'), { target: { value: 'secret' } });
    fireEvent.change(screen.getByLabelText('Authorize URL'), {
      target: { value: 'https://provider.example.com/authorize' },
    });
    fireEvent.change(screen.getByLabelText('Token URL'), {
      target: { value: 'https://provider.example.com/token' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save & sign in' }));

    expect(await screen.findByText(/Finish signing in/)).toBeTruthy();
    expect(window.open).toHaveBeenCalledWith(
      'https://provider.example.com/authorize',
      '_blank',
      'noopener,noreferrer',
    );

    // Retry: clicking Sync completes the flow.
    fireEvent.click(screen.getByRole('button', { name: 'Sync' }));
    expect(await screen.findByText(/Synced — 3 new/)).toBeTruthy();
  });

  it('resets to a clean form on the next open after Done', async () => {
    stubApi();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onConnected = vi.fn();
    const onClose = vi.fn();
    const { rerender } = render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ConnectMcpServerDrawer isOpen onClose={onClose} onConnected={onConnected} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'CRM tools' } });
    fireEvent.change(screen.getByLabelText('Server URL'), {
      target: { value: 'https://mcp.example.com/mcp' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));
    await screen.findByText(/Synced — 3 new/);

    rerender(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ConnectMcpServerDrawer isOpen={false} onClose={onClose} onConnected={onConnected} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    rerender(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ConnectMcpServerDrawer isOpen onClose={onClose} onConnected={onConnected} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByLabelText('Name')).toHaveValue('');
    expect(screen.queryByText(/Synced —/)).toBeNull();
  });
});

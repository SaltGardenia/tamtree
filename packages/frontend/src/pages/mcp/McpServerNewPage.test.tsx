import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';
import type { McpServer } from '../../lib/api/tools';
import { McpServerNewPage } from './McpServerNewPage';

const server = (overrides: Partial<McpServer> = {}): McpServer => ({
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

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi({
  authorizeUrl,
  syncFails = false,
}: { authorizeUrl?: string; syncFails?: boolean } = {}) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/sync')) {
      return syncFails
        ? json({ error: { code: 'internal', message: 'unreachable' } }, 502)
        : json({ created: 3, updated: 1, pending_review: 1, total: 4 });
    }
    if (init?.method === 'POST') {
      return json(server(authorizeUrl ? { authorize_url: authorizeUrl } : {}), 201);
    }
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidateSpy = vi.spyOn(client, 'invalidateQueries');
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/tools/servers/new']}>
          <HeaderHarness>
            <LocationProbe />
            <McpServerNewPage />
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { invalidateSpy };
}

function fillForm() {
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'CRM tools' } });
  fireEvent.change(screen.getByLabelText('Server URL'), {
    target: { value: 'https://mcp.example.com/mcp' },
  });
}

beforeEach(() => {
  vi.stubGlobal('open', vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('McpServerNewPage', () => {
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', () => {
    stubApi();
    mount();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  /* Disabled rather than absent, same as every other create page: a primary
     that appears once you type is one you cannot find before you type. */
  it('keeps the primary disabled until a name and a URL are in', () => {
    stubApi();
    mount();
    const connect = screen.getByRole('button', { name: 'Connect & sync' });
    expect(connect).toBeDisabled();

    fillForm();
    expect(connect).toBeEnabled();
  });

  it('creates a non-OAuth server, syncs it, and lands on the server’s page', async () => {
    const fetchMock = stubApi();
    const { invalidateSpy } = mount();
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/tools/servers/server-1'),
    );
    expect(
      fetchMock.mock.calls.some(([url, init]) =>
        String(url).includes('/sync') && (init as RequestInit | undefined)?.method === 'POST',
      ),
    ).toBe(true);
    // The listing behind it is stale from the moment the server exists.
    expect(invalidateSpy.mock.calls.map((call) => call[0]?.queryKey)).toContainEqual([
      'mcp-servers',
    ]);
  });

  /* The sign-in opens in a **tab**, not as a full-page redirect: the OAuth
     callback lands on `/credentials?oauth=connected`, so redirecting the window
     would strand a server that has never synced. */
  it('opens the OAuth sign-in in a new tab and waits on the page for the sync', async () => {
    stubApi({ authorizeUrl: 'https://vendor.example.com/authorize' });
    mount();
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    expect(await screen.findByText(/Finish signing in to CRM tools/)).toBeInTheDocument();
    expect(window.open).toHaveBeenCalledWith(
      'https://vendor.example.com/authorize',
      '_blank',
      'noopener,noreferrer',
    );
    expect(screen.getByTestId('location')).toHaveTextContent('/tools/servers/new');

    fireEvent.click(screen.getByRole('button', { name: 'Sync tools' }));
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/tools/servers/server-1'),
    );
  });

  it('keeps a created-but-unsynced server reachable when the sync fails', async () => {
    stubApi({ syncFails: true });
    mount();
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    expect(await screen.findByText(/but its tools didn’t sync/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry sync' })).toBeEnabled();

    fireEvent.click(screen.getByRole('button', { name: 'Open the server' }));
    expect(screen.getByTestId('location')).toHaveTextContent('/tools/servers/server-1');
  });

  it('surfaces a create failure on the page rather than navigating away', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) =>
        init?.method === 'POST'
          ? json({ error: { code: 'validation_error', message: 'url must be https' } }, 422)
          : json({ items: [] }),
      ),
    );
    mount();
    fillForm();
    fireEvent.click(screen.getByRole('button', { name: 'Connect & sync' }));

    expect(await screen.findByText('url must be https')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/tools/servers/new');
  });

  it('asks for the chosen auth type’s fields', async () => {
    // Radix Select drives itself with pointer capture + scrollIntoView, neither
    // of which jsdom implements — stub them so the dropdown can open.
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};

    stubApi();
    mount();
    expect(screen.queryByLabelText('Token')).not.toBeInTheDocument();

    fireEvent.pointerDown(screen.getByLabelText('Method'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Bearer token' }));

    expect(screen.getByLabelText('Token')).toBeInTheDocument();
  });
});

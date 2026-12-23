import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Target } from '../../lib/api/targets';
import { permissionsFor } from '../../test/permissions';
import { TargetsPage } from './TargetsPage';

const target = (overrides: Partial<Target>): Target => ({
  id: '01980000-0000-7000-8000-000000000001',
  kind: 'domain',
  value: 'example.com',
  include_subdomains: false,
  method: 'dns',
  state: 'pending',
  failures: 0,
  last_error: null,
  verified_at: null,
  last_checked_at: null,
  intrusive: false,
  pacing: 'gentle',
  instructions: { location: 'example.com', content: 'tamtree-verify=tok123' },
  created_at: '2026-12-23T10:00:00Z',
  updated_at: '2026-12-23T10:00:00Z',
  ...overrides,
});

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  );
}

function stubApi(items: Target[], created?: Target) {
  let posted = false;
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (init?.method === 'POST' && url.endsWith('/verify')) {
      return json({ ...items[0], state: 'verified', verified_at: '2026-12-23T11:00:00Z' });
    }
    if (init?.method === 'POST') {
      posted = true;
      return json(created ?? items[0], 201);
    }
    return json({ items: posted && created ? [...items, created] : items });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(role: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(['session'], {
    id: 'u1',
    workspace_id: 'w1',
    role,
    permissions: permissionsFor(role),
  });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/targets']}>
          <TargetsPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

function body(call: unknown[]): unknown {
  const init = call[1] as RequestInit | undefined;
  return init?.body ? JSON.parse(String(init.body)) : undefined;
}

afterEach(() => vi.unstubAllGlobals());

describe('TargetsPage', () => {
  it('lists targets with their status and how they were proved', async () => {
    stubApi([
      target({}),
      target({
        id: '01980000-0000-7000-8000-000000000002',
        kind: 'url',
        value: 'https://shop.example.com/app',
        method: 'http',
        state: 'lapsed',
      }),
    ]);
    mount('admin');
    const table = await screen.findByRole('table');
    expect(within(table).getByText('example.com')).toBeInTheDocument();
    expect(within(table).getByText('Not verified')).toBeInTheDocument();
    expect(within(table).getByText('Lapsed')).toBeInTheDocument();
    expect(within(table).getByText('Web file')).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('shows an empty state with a way to add the first one', async () => {
    stubApi([]);
    mount('admin');
    expect(await screen.findByText('No targets yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add your first target' }));
    expect(screen.getByLabelText('Domain or address')).toBeInTheDocument();
  });

  it('adds a domain with its subdomains and opens it to show the record to add', async () => {
    const created = target({ id: 'new', value: 'acme.test', include_subdomains: true });
    const fetchMock = stubApi([], created);
    mount('admin');
    await screen.findByText('No targets yet.');
    fireEvent.click(screen.getByRole('button', { name: 'Add target' }));
    fireEvent.change(screen.getByLabelText('Domain or address'), {
      target: { value: 'acme.test' },
    });
    fireEvent.click(screen.getByRole('switch', { name: /Include subdomains/ }));
    fireEvent.submit(screen.getByLabelText('Domain or address').closest('form') as HTMLFormElement);

    await waitFor(() =>
      expect(fetchMock.mock.calls.some((call) => (call[1] as RequestInit)?.method === 'POST')).toBe(true),
    );
    const post = fetchMock.mock.calls.find((call) => (call[1] as RequestInit)?.method === 'POST');
    expect(body(post as unknown[])).toEqual({
      kind: 'domain',
      value: 'acme.test',
      method: 'dns',
      include_subdomains: true,
    });
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('tamtree-verify=tok123')).toBeInTheDocument();
    expect(within(dialog).getByText('Add this TXT record')).toBeInTheDocument();
  });

  it('offers subdomains only for a domain proved by DNS', async () => {
    stubApi([]);
    mount('admin');
    await screen.findByText('No targets yet.');
    fireEvent.click(screen.getByRole('button', { name: 'Add target' }));
    const input = screen.getByLabelText('Domain or address');
    fireEvent.change(input, { target: { value: 'https://acme.test/app' } });
    expect(screen.queryByRole('switch', { name: /Include subdomains/ })).toBeNull();
    fireEvent.change(input, { target: { value: 'acme.test' } });
    fireEvent.click(screen.getByRole('radio', { name: /Web file/ }));
    expect(screen.queryByRole('switch', { name: /Include subdomains/ })).toBeNull();
  });

  it('verifies from the row without opening it', async () => {
    const fetchMock = stubApi([target({})]);
    mount('admin');
    await screen.findByRole('table');
    fireEvent.click(screen.getByRole('button', { name: 'Verify example.com' }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some((call) => String(call[0]).endsWith('/verify'))).toBe(true),
    );
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('removes a target only after confirming', async () => {
    const fetchMock = stubApi([target({})]);
    mount('admin');
    await screen.findByRole('table');
    fireEvent.click(screen.getByRole('button', { name: 'Remove example.com' }));
    expect(fetchMock.mock.calls.some((call) => (call[1] as RequestInit)?.method === 'DELETE')).toBe(false);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove target' }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some((call) => (call[1] as RequestInit)?.method === 'DELETE')).toBe(true),
    );
  });

  it('shows a lapsed target as refused, with the reason', async () => {
    stubApi([target({ state: 'lapsed', failures: 2, last_error: 'No TXT records on example.com.' })]);
    mount('admin');
    fireEvent.click(await screen.findByText('example.com'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Steps refuse this target/)).toBeInTheDocument();
    expect(within(dialog).getByText(/No TXT records on example.com/)).toBeInTheDocument();
  });

  it('lets a member see targets but not change them', async () => {
    stubApi([target({})]);
    mount('editor');
    await screen.findByRole('table');
    expect(screen.queryByRole('button', { name: 'Add target' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Verify example.com' })).toBeNull();
    fireEvent.click(screen.getByText('example.com'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('switch', { name: /Allow intrusive scans/ })).toBeDisabled();
    expect(within(dialog).queryByRole('button', { name: 'Verify' })).toBeNull();
  });
});

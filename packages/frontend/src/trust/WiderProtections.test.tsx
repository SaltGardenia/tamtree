import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { EvalSuite } from '../lib/api/evals';
import { WiderProtections } from './WiderProtections';
import { withPermissions } from '../test/permissions';

const suite = (overrides: Partial<EvalSuite> & { id: string }): EvalSuite => ({
  name: 'Suite',
  description: '',
  judge_profile_name: null,
  case_count: 0,
  kind: 'standard',
  ...overrides,
});

interface Stub {
  role?: string;
  suites?: EvalSuite[];
  egress?: { restricted: boolean; allowed_hosts: string[]; allow_full: boolean };
}

function json(body: unknown) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi(stub: Stub = {}) {
  const { role = 'admin', suites = [], egress = { restricted: false, allowed_hosts: [], allow_full: false } } =
    stub;
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.startsWith('/api/auth/me')) {
      return json(withPermissions({ id: 'u1', email: 'a@example.com', name: 'Admin', workspace_id: 'w1', workspace_name: 'Acme', role }));
    }
    if (url.startsWith('/api/eval-suites')) return json({ items: suites });
    if (url.startsWith('/api/code-egress-policy')) {
      return json({ ...egress, updated_at: null, updated_by: null });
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
      <MemoryRouter initialEntries={['/trust']}>
        <WiderProtections />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('WiderProtections', () => {
  it('names how many test suites can gate publishing, without claiming which flow', async () => {
    stubApi({ suites: [suite({ id: 's1', case_count: 3 }), suite({ id: 's2', case_count: 0 })] });
    mount();

    expect(
      await screen.findByText(/1 test suite has cases and can gate a flow.s publish\./),
    ).toBeTruthy();
    expect(screen.getByText('Evals →').getAttribute('href')).toBe('/evals');
  });

  it('says honestly when no suite has cases yet', async () => {
    stubApi({ suites: [] });
    mount();
    expect(
      await screen.findByText('No test suites with cases yet — an empty suite gates nothing.'),
    ).toBeTruthy();
  });

  it('shows the code egress allowlist for an admin', async () => {
    stubApi({ egress: { restricted: true, allowed_hosts: ['a.com', 'b.com'], allow_full: false } });
    mount();
    expect(await screen.findByText('2 websites allowed.')).toBeTruthy();
    expect(screen.getByText('Settings →').getAttribute('href')).toBe('/settings');
  });

  it('shows unrestricted access honestly, not as a false sense of a locked-down default', async () => {
    stubApi({ egress: { restricted: false, allowed_hosts: [], allow_full: false } });
    mount();
    expect(await screen.findByText('Not restricted — Code nodes can reach any website.')).toBeTruthy();
  });

  it('hides the code egress detail from a non-admin and never asks the admin-only route', async () => {
    const fetchMock = stubApi({ role: 'editor' });
    mount();

    expect(await screen.findByText('Only workspace admins can see this.')).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/code-egress-policy')),
    ).toBe(false);
  });
});

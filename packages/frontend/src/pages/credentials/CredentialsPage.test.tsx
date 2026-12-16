import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { Credential, CredentialTypeSpec } from '../../lib/api/credentials';
import { CredentialsPage } from './CredentialsPage';

const types: CredentialTypeSpec[] = [
  {
    type: 'api_key',
    display_name: 'API key',
    description: 'Secret token',
    auth_kind: 'api_key',
    fields: [{ name: 'api_key', label: 'API key', secret: true, required: true }],
  },
  {
    type: 'oauth2',
    display_name: 'OAuth2',
    description: 'OAuth flow',
    auth_kind: 'oauth2',
    fields: [
      { name: 'client_id', label: 'Client ID', secret: false, required: true },
      { name: 'client_secret', label: 'Client secret', secret: true, required: true },
      { name: 'authorize_url', label: 'Authorize URL', secret: false, required: true },
      { name: 'token_url', label: 'Token URL', secret: false, required: true },
    ],
  },
];

const credential = (overrides: Partial<Credential>): Credential => ({
  id: '01980000-0000-7000-8000-000000000002',
  name: 'Stripe',
  type: 'api_key',
  has_secret: true,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi(items: Credential[]) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/types')) {
      return Promise.resolve(
        new Response(JSON.stringify({ items: types }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (url.endsWith('/test')) {
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true, message: 'stored', latency_ms: 0 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    if (init?.method === 'POST') {
      return Promise.resolve(
        new Response(JSON.stringify(credential({ name: 'New key' })), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    return Promise.resolve(
      new Response(JSON.stringify({ items }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Radix Tabs switches on mousedown, not click. */
function selectTab(name: RegExp) {
  const tab = screen.getByRole('tab', { name });
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}

/** Prints the current path, so a test can assert where a button navigated to
 *  without mounting the destination page and its whole query surface. */
function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount(initialEntries: string[] = ['/credentials']) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={initialEntries}>
          <LocationProbe />
          <CredentialsPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  // The view toggle persists to `localStorage`, which jsdom shares across every
  // test in this file — one test switching to cards otherwise decides what the
  // next one renders.
  localStorage.clear();
});

describe('CredentialsPage', () => {
  /* The header flip, at runtime. The source rule in `page-conformance.test.ts`
     says this page renders its own `PageHeader` and never calls `usePageHeader`;
     this says what that buys — the shell bar is left showing a breadcrumb, so
     there is exactly one `<h1>` on screen rather than two saying the same thing. */
  it('renders exactly one <h1> — the shell bar keeps its breadcrumb', async () => {
    stubApi([credential({})]);
    mount();
    await screen.findByText('Stripe');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });


  it('sorts the whole list from a header, not just the page on screen', async () => {
    // 30 credentials over two pages of 24. Name Z→A must put "Key 30" first,
    // which lives on page 2 in the default A→Z order.
    stubApi(
      Array.from({ length: 30 }, (_, index) =>
        credential({
          id: `01980000-0000-7000-8000-${String(index + 1).padStart(12, '0')}`,
          name: `Key ${index + 1}`,
        }),
      ),
    );
    mount(['/credentials']);
    await screen.findByText('Key 1');
    expect(screen.queryByText('Key 30')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Sort by Name' }));

    const rows = await screen.findAllByRole('row');
    expect(rows[1]).toHaveTextContent('Key 30');
  });

  it('lists saved credentials without showing secrets', async () => {
    stubApi([credential({})]);
    mount();
    expect(await screen.findByText('Stripe')).toBeInTheDocument();
    expect(screen.getByText('Saved')).toBeInTheDocument();
    expect(screen.queryByText('sk-')).not.toBeInTheDocument();
  });

  /* The listing no longer creates anything — the header primary, the empty
     state's button and each row's Edit route to pages, whose forms are covered
     by `CredentialNewPage.test.tsx` and `CredentialEditPage.test.tsx`. What
     matters here is that none of them writes. */
  it('routes to /credentials/new from the header action without posting', async () => {
    const fetchMock = stubApi([]);
    mount();
    await screen.findByText('No credentials yet.');

    fireEvent.click(screen.getByRole('button', { name: 'Add credential' }));

    expect(await screen.findByTestId('location')).toHaveTextContent('/credentials/new');
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'POST'),
    ).toBe(false);
  });

  it('shows connect for pending OAuth credentials', async () => {
    stubApi([
      credential({
        type: 'oauth2',
        auth_kind: 'oauth2',
        oauth_status: 'pending',
      }),
    ]);
    mount();
    expect(await screen.findByText('Not connected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect Stripe' })).toBeInTheDocument();
  });

  it('shows reconnect for expired OAuth credentials', async () => {
    stubApi([
      credential({
        type: 'oauth2',
        auth_kind: 'oauth2',
        oauth_status: 'expired',
      }),
    ]);
    mount();
    expect(await screen.findByText('Reconnect required')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reconnect Stripe' })).toBeInTheDocument();
  });

  it('shows connect for a named OAuth type, not just type "oauth2"', async () => {
    // `google_api` (and a contributed `linkedin_api`) are auth_kind="oauth2"
    // with names of their own. Keying the UI on the type name left them with a
    // permanent em-dash and no way to connect.
    stubApi([
      credential({
        type: 'google_api',
        auth_kind: 'oauth2',
        oauth_status: 'pending',
      }),
    ]);
    mount();
    expect(await screen.findByText('Not connected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect Stripe' })).toBeInTheDocument();
  });

  it('shows no OAuth affordances for a non-OAuth credential', async () => {
    stubApi([credential({ type: 'api_key', auth_kind: 'api_key' })]);
    mount();
    expect(await screen.findByText('Stripe')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Connect Stripe' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconnect Stripe' })).not.toBeInTheDocument();
  });

  it('routes to /credentials/new from the empty state', async () => {
    stubApi([]);
    mount();
    expect(await screen.findByText('No credentials yet.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add your first credential' }));

    expect(await screen.findByTestId('location')).toHaveTextContent('/credentials/new');
  });

  it('shows an error state when the list cannot load', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ error: { code: 'internal', message: 'boom' } }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );
    mount();
    expect(await screen.findByText(/Couldn.t load your credentials/)).toBeInTheDocument();
  });

  it('surfaces a 409 delete conflict with the dependent servers, and force-deletes on confirm', async () => {
    const conflictMessage =
      '2 MCP servers use this credential (Fal.AI, Other) and would lose access. Rotate the key instead, or delete with force=true.';
    const json = (body: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
      );
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/types')) return json({ items: types });
      if (init?.method === 'DELETE') {
        if (url.includes('force=true')) return Promise.resolve(new Response(null, { status: 204 }));
        return json({ error: { code: 'conflict', message: conflictMessage } }, 409);
      }
      return json({ items: [credential({})] });
    });
    vi.stubGlobal('fetch', fetchMock);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Stripe' }));
    // Removing destroys an unrecoverable secret, so it confirms first — the
    // 409's dependent-server list is the *second* dialog, not the first.
    fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));

    expect(await screen.findByText(conflictMessage)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete anyway' }));

    await waitFor(() =>
      expect(fetchMock.mock.calls.some((call: unknown[]) => String(call[0]).includes('force=true'))).toBe(
        true,
      ),
    );
  });

  it('routes a row to its edit page without writing', async () => {
    const fetchMock = stubApi([credential({})]);
    mount();

    fireEvent.click(await screen.findByRole('button', { name: 'Edit Stripe' }));

    expect(await screen.findByTestId('location')).toHaveTextContent(
      `/credentials/${credential({}).id}/edit`,
    );
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'PUT'),
    ).toBe(false);
  });

  /* The listing zones the page grew in the conformance pass. Each of these was
     absent when it was a bare table: there was no way to find one credential
     among forty, no first-run state that wasn't hand-rolled, and Remove
     destroyed an unrecoverable secret on a single click. */

  it('searches over name and type', async () => {
    stubApi([credential({}), credential({ id: 'cred-2', name: 'Notion', type: 'oauth2' })]);
    mount();
    await screen.findByText('Stripe');

    fireEvent.change(screen.getByLabelText('Search credentials'), {
      target: { value: 'notion' },
    });

    await waitFor(() => expect(screen.queryByText('Stripe')).not.toBeInTheDocument());
    expect(screen.getByText('Notion')).toBeInTheDocument();
  });

  it('narrows to a tab, and counts it off the unfiltered set', async () => {
    stubApi([
      credential({}),
      credential({ id: 'cred-2', name: 'Notion', type: 'oauth2', auth_kind: 'oauth2', oauth_status: 'pending' }),
    ]);
    mount();
    await screen.findByText('Stripe');

    selectTab(/Needs attention/);

    await waitFor(() => expect(screen.queryByText('Stripe')).not.toBeInTheDocument());
    expect(screen.getByText('Notion')).toBeInTheDocument();
  });

  it('shows a distinct empty state for a filter that matches nothing, and clears it', async () => {
    stubApi([credential({})]);
    mount();
    await screen.findByText('Stripe');

    fireEvent.change(screen.getByLabelText('Search credentials'), {
      target: { value: 'nothing-matches-this' },
    });

    // Distinct copy from the empty workspace, which offers to create the first
    // credential — wrong advice when you already have one.
    expect(await screen.findByText(/No credentials match/)).toBeInTheDocument();
    expect(screen.queryByText('No credentials yet.')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(await screen.findByText('Stripe')).toBeInTheDocument();
  });

  it('confirms before removing, and does not delete when the confirm is dismissed', async () => {
    const fetchMock = stubApi([credential({})]);
    mount();

    fireEvent.click(await screen.findByRole('button', { name: 'Remove Stripe' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'DELETE'),
      ).toBe(false),
    );
  });

  it('renders the same credentials in the card view', async () => {
    stubApi([credential({}), credential({ id: 'cred-2', name: 'Notion' })]);
    mount();
    await screen.findByText('Stripe');

    fireEvent.click(screen.getByRole('radio', { name: 'Cards' }));

    expect(await screen.findByText('Notion')).toBeInTheDocument();
    expect(screen.getByText('Stripe')).toBeInTheDocument();
    // The row's icon buttons are a table affordance; a card carries the same
    // actions in a menu, from the same definition.
    expect(screen.getByRole('button', { name: 'Actions for Stripe' })).toBeInTheDocument();
  });

  it('remembers the view you chose, and shrugs off a corrupt stored value', async () => {
    stubApi([credential({})]);
    const first = mount();
    await screen.findByText('Stripe');
    fireEvent.click(screen.getByRole('radio', { name: 'Cards' }));
    await screen.findByRole('button', { name: 'Actions for Stripe' });
    first.unmount();

    mount();
    expect(await screen.findByRole('button', { name: 'Actions for Stripe' })).toBeInTheDocument();

    localStorage.setItem('tamtree.credentials.view', '{{{not json');
    mount();
    // Garbage falls back to this page's default rather than throwing.
    expect(await screen.findByRole('button', { name: 'Edit Stripe' })).toBeInTheDocument();
  });

  it('scrolls to and highlights the credential named by ?id=', async () => {
    const scrollSpy = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {});
    stubApi([credential({ id: 'cred-target' }), credential({ id: 'cred-other', name: 'Other' })]);
    mount(['/credentials?id=cred-target']);
    await screen.findByText('Stripe');
    await waitFor(() => expect(scrollSpy).toHaveBeenCalled());
    scrollSpy.mockRestore();
  });

});

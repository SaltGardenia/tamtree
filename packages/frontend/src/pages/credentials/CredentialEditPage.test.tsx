import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';
import type { Credential, CredentialTypeSpec } from '../../lib/api/credentials';
import { CredentialEditPage } from './CredentialEditPage';

const types: CredentialTypeSpec[] = [
  {
    type: 'api_key',
    display_name: 'API key',
    description: 'Secret token',
    auth_kind: 'api_key',
    fields: [
      { name: 'api_key', label: 'API key', secret: true, required: true },
      { name: 'header_name', label: 'Header name', secret: false, required: false },
    ],
  },
  {
    type: 'aws_role',
    display_name: 'AWS role',
    description: 'A role in your AWS account',
    auth_kind: 'api_key',
    fields: [
      { name: 'role_arn', label: 'Role ARN', secret: false, masked: true, required: true },
      { name: 'external_id', label: 'External ID', secret: false, required: true, generated: true },
      { name: 'region', label: 'Default region', secret: false, required: false },
      { name: 'purpose', label: 'What the role is for', secret: false, required: false },
    ],
    setup: [
      { id: 'region', title: 'Region', stage: 'create', fields: ['region'], blocks: [] },
      {
        id: 'create-role',
        title: 'Create the role in AWS',
        stage: 'setup',
        fields: [],
        blocks: [],
        provider: 'aws_role',
        choice: {
          legend: 'What the role is for',
          default: 'functions',
          field: 'purpose',
          options: [
            { value: 'functions', label: 'Lambda functions', description: '' },
            { value: 'bedrock', label: 'Bedrock models', description: '' },
          ],
        },
        done_when: 'never',
      },
      {
        id: 'connect',
        title: 'Connect the role',
        stage: 'setup',
        fields: ['role_arn'],
        blocks: [],
        provider: 'aws_role',
        done_when: 'fields',
      },
      {
        id: 'test',
        title: 'Test the connection',
        stage: 'setup',
        fields: [],
        blocks: [],
        action: 'test',
        done_when: 'never',
      },
    ],
  },
];

const stored: Credential = {
  id: 'cred-1',
  name: 'Stripe',
  type: 'api_key',
  auth_kind: 'api_key',
  has_secret: true,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
};

function json(body: unknown, status = 200) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi(items: Credential[] = [stored], probeMessage = 'connected') {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/types')) return json({ items: types });
    if (url.endsWith('/fields')) {
      return json([
        { name: 'api_key', stored: true, preview: null },
        { name: 'header_name', stored: true, preview: 'X-Key' },
      ]);
    }
    if (url.endsWith('/test')) return json({ ok: true, message: probeMessage, latency_ms: 42 });
    if (init?.method === 'PUT') return json({ ...stored, name: 'Stripe live' });
    if (init?.method === 'PATCH') return json(stored);
    return json({ items });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location">{`${location.pathname}${location.search}`}</span>;
}

function mount(id = 'cred-1', search = '') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[`/credentials/${id}/edit${search}`]}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/credentials/:id/edit" element={<CredentialEditPage />} />
              <Route path="/credentials" element={<span>the listing</span>} />
              <Route path="/models/new" element={<span>the model form</span>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const role: Credential = {
  ...stored,
  id: 'cred-role',
  name: 'AWS prod',
  type: 'aws_role',
  setup_pending: 'connect',
};

/** An AWS role half set up: guidance per step, and a merge-save that finishes it. */
function stubRoleApi(storedArn = false, purpose: string | null = null) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/types')) return json({ items: types });
    if (url.includes('/setup/create-role')) {
      return json([
        {
          kind: 'command',
          label: 'CLI command',
          value: 'aws cloudformation deploy --region <region> --profile <profile>',
          placeholders: ['<region>', '<profile>'],
        },
      ]);
    }
    if (url.includes('/setup/')) return json([]);
    if (url.endsWith('/fields')) {
      return json([
        { name: 'role_arn', stored: storedArn, preview: storedArn ? '••••••••ions' : null },
        { name: 'region', stored: storedArn, preview: storedArn ? 'us-east-1' : null },
        { name: 'purpose', stored: purpose !== null, preview: purpose },
      ]);
    }
    if (init?.method === 'PATCH') return json({ ...role, setup_pending: null });
    return json({ items: [role] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CredentialEditPage', () => {
  it('renders exactly one <h1> — the record’s name', async () => {
    stubApi();
    mount();
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Stripe');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('never shows the stored secret — the field starts empty, shown saved as dots', async () => {
    stubApi();
    mount();
    const key = await screen.findByLabelText('API key');
    expect(key).toHaveValue('');
    await waitFor(() => expect(key).toHaveAttribute('placeholder', '••••••••••••'));
    expect(screen.getByText('Saved — shown masked. Type a new value to replace it.')).toBeInTheDocument();
    // A plain field shows what is stored.
    expect(screen.getByLabelText('Header name')).toHaveValue('X-Key');
  });

  /* Renaming alone must not touch the secret: `PUT` replaces the whole blob,
     so sending `data` here would wipe a key nobody can retype. */
  it('sends only the name when the secret section is untouched', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Stripe live' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PUT',
      );
      expect(put).toBeDefined();
      expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({ name: 'Stripe live' });
    });
  });

  it('goes back to the page that asked for the connection, with it chosen', async () => {
    stubApi();
    mount('cred-1', '?purpose=bedrock&return_to=%2Fmodels%2Fnew');
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Stripe live' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('the model form')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/models/new?connection=cred-1');
  });

  it('ignores a return_to that leaves the app', async () => {
    stubApi();
    mount('cred-1', '?return_to=%2F%2Fevil.example');
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Stripe live' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('the listing')).toBeTruthy();
  });

  /* Every field change merges: a new key goes alone, and the stored header
     name stays — nothing has to be retyped to replace one value. */
  it('replaces the secret in place, sending only what changed', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.change(await screen.findByLabelText('API key'), { target: { value: 'sk-new' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PATCH',
      );
      expect(patch).toBeDefined();
      expect(String(patch![0])).toContain('/api/credentials/cred-1/data');
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        data: { api_key: 'sk-new' },
      });
    });
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'PUT'),
    ).toBe(false);
  });

  it('changes one plain field without touching the secret', async () => {
    const fetchMock = stubApi();
    mount();
    const header = await screen.findByLabelText('Header name');
    await waitFor(() => expect(header).toHaveValue('X-Key'));
    fireEvent.change(header, { target: { value: 'X-Api-Key' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PATCH',
      );
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        data: { header_name: 'X-Api-Key' },
      });
    });
  });

  it('shows the unsaved-changes bar with a Discard that resets the form', async () => {
    stubApi();
    mount();
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Renamed' } });
    expect(screen.getByRole('region', { name: 'Unsaved changes' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));

    expect(screen.getByLabelText('Name')).toHaveValue('Stripe');
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();
  });

  it('reports a test result in the rail', async () => {
    stubApi();
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText('Working')).toBeInTheDocument();
    expect(screen.getByText('42 ms')).toBeInTheDocument();
    expect(screen.queryByText('connected')).not.toBeInTheDocument();
  });

  /* An AWS keys Test says whose keys they are; "Working" alone hid that. */
  it('shows what a passing test found out', async () => {
    stubApi([stored], 'connected as arn:aws:iam::123456789012:user/ci');
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText('Working')).toBeInTheDocument();
    expect(screen.getByText('connected as arn:aws:iam::123456789012:user/ci')).toBeInTheDocument();
  });

  /* Deleted in another tab, or a stale bookmark — a real state for a page whose
     record comes out of the listing's cache, and not one to spin on forever. */
  it('says so when the credential no longer exists', async () => {
    stubApi([]);
    mount('gone');
    expect(await screen.findByText('That credential no longer exists.')).toBeInTheDocument();
  });

  /* Credential setup: the steps render in order, through the same
     component every type uses, and say where the credential stands. */
  it('shows an AWS role’s setup steps in order, with the next one marked', async () => {
    stubRoleApi();
    mount('cred-role');
    const first = await screen.findByText('1 · Create the role in AWS');
    const second = screen.getByText('2 · Connect the role');
    const third = screen.getByText('3 · Test the connection');
    expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(second.compareDocumentPosition(third) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText('Next')).toBeInTheDocument();
    expect(screen.getByText('Setup not finished')).toBeInTheDocument();
    // No secret to replace: the role's fields belong to its connect step.
    expect(screen.queryByRole('heading', { name: 'Secret' })).not.toBeInTheDocument();
  });

  it('asks for a step’s guidance with the link’s preset choice', async () => {
    const fetchMock = stubRoleApi();
    mount('cred-role', '?step=create-role&choice=bedrock');
    expect(await screen.findByText(/Replace/)).toHaveTextContent(
      'Replace <region> and <profile> before running it.',
    );
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).endsWith('/setup/create-role?choice=bedrock')),
    ).toBe(true);
    expect(screen.getByRole('radio', { name: /Bedrock models/ })).toBeChecked();
  });

  /* Step 2's "where to find the ARN" names a stack, and the stack's name
     follows the purpose picked in step 1. */
  it('asks for a later step’s guidance with the choice an earlier step made', async () => {
    const fetchMock = stubRoleApi();
    mount('cred-role');
    const asked = (suffix: string) =>
      fetchMock.mock.calls.some(([url]) => String(url).endsWith(suffix));
    await waitFor(() => expect(asked('/setup/connect?choice=functions')).toBe(true));
    fireEvent.click(await screen.findByRole('radio', { name: /Bedrock models/ }));
    await waitFor(() => expect(asked('/setup/connect?choice=bedrock')).toBe(true));
  });

  /* The purpose is the connection's, not the page's: a reload must not send
     someone who made a Bedrock role back to the Lambda template. */
  describe('a choice stored in a field', () => {
    const patches = (fetchMock: ReturnType<typeof stubRoleApi>) =>
      fetchMock.mock.calls
        .filter(([, init]) => (init as RequestInit | undefined)?.method === 'PATCH')
        .map(([, init]) => JSON.parse(String((init as RequestInit).body)) as unknown);

    it('opens on what the credential has stored, in both steps', async () => {
      const fetchMock = stubRoleApi(false, 'bedrock');
      mount('cred-role');
      await waitFor(() =>
        expect(screen.getByRole('radio', { name: /Bedrock models/ })).toBeChecked(),
      );
      const asked = (suffix: string) =>
        fetchMock.mock.calls.some(([url]) => String(url).endsWith(suffix));
      await waitFor(() => expect(asked('/setup/create-role?choice=bedrock')).toBe(true));
      expect(asked('/setup/connect?choice=bedrock')).toBe(true);
      expect(patches(fetchMock)).toEqual([]);
    });

    it('saves a pick at once, and drops the link’s preset', async () => {
      const fetchMock = stubRoleApi(false, 'bedrock');
      mount('cred-role', '?step=create-role&choice=bedrock');
      fireEvent.click(await screen.findByRole('radio', { name: /Lambda functions/ }));
      await waitFor(() => expect(patches(fetchMock)).toEqual([{ data: { purpose: 'functions' } }]));
      expect(screen.getByRole('radio', { name: /Lambda functions/ })).toBeChecked();
      expect(screen.getByTestId('location').textContent).toBe(
        '/credentials/cred-role/edit?step=create-role',
      );
    });

    it('records the link’s preset with the next save, and never a default', async () => {
      const fetchMock = stubRoleApi();
      mount('cred-role', '?step=create-role&choice=bedrock');
      fireEvent.change(await screen.findByLabelText('Role ARN'), {
        target: { value: 'arn:aws:iam::123456789012:role/tamtree-bedrock' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
      await waitFor(() =>
        expect(patches(fetchMock)).toEqual([
          {
            data: {
              purpose: 'bedrock',
              role_arn: 'arn:aws:iam::123456789012:role/tamtree-bedrock',
            },
          },
        ]),
      );
    });
  });

  /* A setup step merges: `PUT` would replace the blob and lose the External ID
     and anything an earlier step stored. And the page stays, because Test is
     the next step and it is here. */
  it('saves a setup step by merging its fields, and stays for the test', async () => {
    const fetchMock = stubRoleApi();
    mount('cred-role');
    fireEvent.change(await screen.findByLabelText('Role ARN'), {
      target: { value: 'arn:aws:iam::123456789012:role/tamtree-functions' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PATCH',
      );
      expect(patch).toBeDefined();
      expect(String(patch![0])).toContain('/api/credentials/cred-role/data');
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        data: { role_arn: 'arn:aws:iam::123456789012:role/tamtree-functions' },
      });
    });
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'PUT'),
    ).toBe(false);
    expect(screen.getByTestId('location').textContent).toBe('/credentials/cred-role/edit');
  });

  it('holds Test until the setup is finished', async () => {
    stubRoleApi();
    mount('cred-role');
    await screen.findByText('3 · Test the connection');
    for (const button of screen.getAllByRole('button', { name: 'Test connection' })) {
      expect(button).toBeDisabled();
    }
  });

  /* What a done step saved is shown, not just claimed: the region as itself,
     the Role ARN masked — password-style, with its last four characters. */
  it('shows a done step’s saved region, and its Role ARN masked', async () => {
    const fetchMock = stubRoleApi(true);
    mount('cred-role');
    await waitFor(() => expect(screen.getByLabelText('Default region')).toHaveValue('us-east-1'));
    const arn = screen.getByLabelText('Role ARN');
    expect(arn).toHaveValue('');
    expect(arn).toHaveAttribute('placeholder', '••••••••ions');

    // Changing only the region sends only the region.
    fireEvent.change(screen.getByLabelText('Default region'), { target: { value: 'eu-west-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PATCH',
      );
      expect(patch).toBeDefined();
      expect(JSON.parse(String((patch![1] as RequestInit).body))).toEqual({
        data: { region: 'eu-west-1' },
      });
    });
  });

  it('is not dirty while every field still shows what is stored', async () => {
    stubRoleApi(true);
    mount('cred-role');
    await waitFor(() => expect(screen.getByLabelText('Default region')).toHaveValue('us-east-1'));
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
  });
});

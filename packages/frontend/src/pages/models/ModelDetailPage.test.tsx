import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import type { ModelProfile } from '../../lib/api/models';
import { HeaderHarness } from '../../test/header-harness';
import { ModelDetailPage } from './ModelDetailPage';

const profile = (overrides: Partial<ModelProfile> = {}): ModelProfile => ({
  id: 'p1',
  name: 'Bedrock Haiku',
  provider: 'bedrock',
  model: 'us.anthropic.claude-haiku-4-5',
  params: { aws_region_name: 'us-east-1' },
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** A collection with `p1` at `position`, and a filler ahead of it when that
 *  position is not the head — the rail's badge is about *order*, so a fixture
 *  that only ever holds one member could not tell the two states apart. */
const collection = (name: string, position = 0) => ({
  id: `c-${name}`,
  slug: name.toLowerCase(),
  name,
  description: '',
  builtin: null,
  modality: 'chat',
  members: [
    ...Array.from({ length: position }, (_, index) => ({
      profile_id: `other-${index}`,
      name: `other-${index}`,
      provider: 'openai',
      model: 'gpt-test',
      modality: 'chat',
      position: index,
    })),
    {
      profile_id: 'p1',
      name: 'Bedrock Haiku',
      provider: 'bedrock',
      model: 'us.anthropic.claude-haiku-4-5',
      modality: 'chat',
      position,
    },
  ],
  used_by_agents: 0,
  created_at: '',
  updated_at: '',
});

function stubApi(
  items: ModelProfile[] = [profile()],
  {
    probeDim = null,
    agents = [],
    collections = [],
    credentials = [],
  }: {
    probeDim?: number | null;
    agents?: unknown[];
    collections?: unknown[];
    credentials?: unknown[];
  } = {},
) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/test')) {
      return Promise.resolve(
        body({ ok: true, message: 'connected', latency_ms: 42, dim: probeDim }),
      );
    }
    if (init?.method === 'PUT') return Promise.resolve(body(items[0] ?? profile()));
    if (init?.method === 'DELETE') return Promise.resolve(new Response(null, { status: 204 }));
    if (url.startsWith('/api/agents')) return Promise.resolve(body({ items: agents }));
    /* Explicit, because the catch-all below answers with model *profiles* — and
       a collection whose `members` came back undefined is not a shape the API
       can produce. */
    if (url.startsWith('/api/model-collections')) {
      return Promise.resolve(body({ items: collections }));
    }
    if (url === '/api/credentials') return Promise.resolve(body({ items: credentials }));
    return Promise.resolve(body({ items }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(at = '/models/p1') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[at]}>
          <HeaderHarness>
            <Routes>
              <Route path="/models" element={<p>Listing</p>} />
              <Route path="/models/:id" element={<ModelDetailPage />} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const saveButton = () => screen.getByRole('button', { name: /Save changes|Saving/ });

async function putBody(fetchMock: ReturnType<typeof stubApi>) {
  const call = await vi.waitFor(() => {
    const found = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'PUT');
    expect(found).toBeTruthy();
    return found!;
  });
  return { url: String(call[0]), body: JSON.parse(String((call[1] as RequestInit).body)) };
}

beforeAll(() => {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

const roleConnection = (id: string, name: string) => ({
  id,
  name,
  type: 'aws_role',
  has_secret: true,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
});

const roleBacked = () =>
  profile({ credential: { id: 'cred-role', name: 'Prod AWS role', type: 'aws_role' } });

describe('ModelDetailPage', () => {
  it('renders the record name as the only <h1>', async () => {
    stubApi();
    mount();
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading.textContent).toContain('Bedrock Haiku');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('seeds the form from the profile, credential fields blank', async () => {
    stubApi();
    mount();
    expect(((await screen.findByLabelText('Model')) as HTMLInputElement).value).toBe(
      'us.anthropic.claude-haiku-4-5',
    );
    expect((screen.getByLabelText('AWS region (optional)') as HTMLInputElement).value).toBe(
      'us-east-1',
    );
    expect((screen.getByLabelText('AWS secret access key') as HTMLInputElement).value).toBe('');
  });

  it('PUTs the change and leaves the stored key alone when the fields stay blank', async () => {
    const fetchMock = stubApi();
    mount();
    const model = (await screen.findByLabelText('Model')) as HTMLInputElement;
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(model, { target: { value: 'us.anthropic.claude-haiku-4-5-20251001-v1:0' } });
    expect((saveButton() as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(saveButton());

    const put = await putBody(fetchMock);
    expect(put.url).toContain('/api/models/p1');
    expect(put.body).toEqual({
      name: 'Bedrock Haiku',
      provider: 'bedrock',
      modality: 'chat',
      collection_ids: [],
      model: 'us.anthropic.claude-haiku-4-5-20251001-v1:0',
      params: { aws_region_name: 'us-east-1' },
    });
    // Credential fields left blank → not sent, so the stored key is kept.
    expect(put.body.api_key).toBeUndefined();
    expect(put.body.aws_credential).toBeUndefined();
  });

  it('reopens a role-backed model on its shared connection and keeps it on save', async () => {
    const fetchMock = stubApi([roleBacked()], {
      credentials: [roleConnection('cred-role', 'Prod AWS role')],
    });
    mount();
    expect(await screen.findByText('AWS role · Prod AWS role')).toBeTruthy();
    expect(screen.getByRole('radio', { name: /AWS role/ })).toHaveAttribute('aria-checked', 'true');
    expect(await screen.findByRole('link', { name: 'Prod AWS role' })).toHaveAttribute(
      'href',
      '/credentials/cred-role/edit?step=create-role&choice=bedrock',
    );
    expect(screen.getByText(/Shared: everything using/)).toBeTruthy();
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'us.anthropic.x' } });
    fireEvent.click(saveButton());
    const put = await putBody(fetchMock);
    expect(put.body.connection_id).toBe('cred-role');
    expect(put.body.aws_credential).toBeUndefined();
  });

  it('points a failed test of a role-backed model at its shared connection', async () => {
    const fetchMock = stubApi([roleBacked()], {
      credentials: [roleConnection('cred-role', 'Prod AWS role')],
    });
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/test')) {
        return Promise.resolve(
          body({
            ok: false,
            message: 'Bedrock: the AWS role connection cannot be used: AccessDenied.',
            latency_ms: 0,
            dim: null,
          }),
        );
      }
      if (url === '/api/credentials') {
        return Promise.resolve(body({ items: [roleConnection('cred-role', 'Prod AWS role')] }));
      }
      if (url.startsWith('/api/agents') || url.startsWith('/api/model-collections')) {
        return Promise.resolve(body({ items: [] }));
      }
      return Promise.resolve(body({ items: [roleBacked()] }));
    });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText(/cannot be used: AccessDenied/)).toBeTruthy();
    expect(screen.getByText(/signs in through the shared AWS role connection/)).toBeTruthy();
  });

  it('will not move a role-backed model to access keys without a key pair', async () => {
    stubApi([roleBacked()], { credentials: [roleConnection('cred-role', 'Prod AWS role')] });
    mount();
    fireEvent.click(await screen.findByRole('radio', { name: /Access keys/ }));
    // Dirty, but there is no stored pair for blank fields to keep.
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/needs both an AWS access key ID and a secret/)).toBeTruthy();
  });

  it('comes back from a new connection with it chosen, unsaved', async () => {
    const fetchMock = stubApi([profile()], {
      credentials: [roleConnection('cred-new', 'New AWS role')],
    });
    mount('/models/p1?connection=cred-new');
    expect(await screen.findByRole('link', { name: 'New AWS role' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: /AWS role/ })).toHaveAttribute('aria-checked', 'true');
    expect((saveButton() as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(saveButton());
    const put = await putBody(fetchMock);
    expect(put.body.connection_id).toBe('cred-new');
  });

  it('reopens a keyed gateway keyed, and posts no base_url', async () => {
    const fetchMock = stubApi([
      profile({
        id: 'p1',
        name: 'Router',
        provider: 'openrouter',
        model: 'anthropic/claude-sonnet-4.5',
        params: {},
      }),
    ]);
    mount();
    // The roundtrip matches on `provider`, so a keyed gateway reopens keyed.
    expect(await screen.findByLabelText('API key')).toBeTruthy();
    expect(screen.queryByLabelText('Server address (optional)')).toBeNull();

    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'openai/gpt-5' } });
    fireEvent.click(saveButton());

    const put = await putBody(fetchMock);
    expect(put.body).toEqual({
      name: 'Router',
      provider: 'openrouter',
      modality: 'chat',
      collection_ids: [],
      model: 'openai/gpt-5',
      params: {},
    });
    expect(put.body.api_key).toBeUndefined();
  });

  /* Test connection is a hero secondary and its result lands in the rail: the
     rail is read-only by construction, so the button cannot live there, and the
     measurement has no business in the form. */
  it('reports what a connection test found, and nothing before one is run', async () => {
    stubApi([profile({ modality: 'embedding' })], { probeDim: 768 });
    mount();
    expect(await screen.findByText('Not tested yet — use Test connection above')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Test connection|Testing/ }));
    expect(await screen.findByText('42 ms')).toBeTruthy();
    // The width is the whole reason an embedding probe is worth running: a
    // profile swap that changes it is what the drift guard refuses.
    expect(screen.getByText('768')).toBeTruthy();
  });

  /* The probe runs on a worker against the *stored* credential — the resolver
     re-reads the row and decrypts what `credential_id` points at — so a key
     typed into the form reaches the provider only once it is persisted. Until
     it is, Test connection probes the *previous* key and reports its failure as
     if it were the new key's, which is how an exhausted OpenRouter key kept
     failing a freshly pasted one. */
  it('saves a typed key before it probes, and says so on the button', async () => {
    const fetchMock = stubApi([profile({
        id: 'p1',
        name: 'Router',
        provider: 'openrouter',
        model: 'anthropic/claude-sonnet-4.5',
        params: {},
      })]);
    mount();
    fireEvent.change(await screen.findByLabelText('API key'), {
      target: { value: 'sk-or-v1-new' },
    });

    // The button admits it will commit the form rather than doing it silently.
    fireEvent.click(screen.getByRole('button', { name: /Save & test/ }));

    const put = await putBody(fetchMock);
    expect(put.body.api_key).toBe('sk-or-v1-new');
    expect(await screen.findByText('42 ms')).toBeTruthy();

    // Order is the whole point: persist, then probe.
    const calls = fetchMock.mock.calls.map(
      ([input, init]) => `${(init as RequestInit)?.method ?? 'GET'} ${String(input)}`,
    );
    const saved = calls.findIndex((call) => call.startsWith('PUT'));
    const probed = calls.findIndex((call) => call.endsWith('/test'));
    expect(saved).toBeGreaterThanOrEqual(0);
    expect(probed).toBeGreaterThan(saved);
  });

  it('probes straight away, with no PUT, when nothing is unsaved', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /Test connection|Testing/ }));

    expect(await screen.findByText('42 ms')).toBeTruthy();
    expect(fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'PUT')).toBe(
      false,
    );
  });

  /* Probing anyway would test the stored key and call it a pass — the exact
     confusion this change exists to remove. */
  it('does not probe when the save it needed first failed', async () => {
    const fetchMock = stubApi([profile({
        id: 'p1',
        name: 'Router',
        provider: 'openrouter',
        model: 'anthropic/claude-sonnet-4.5',
        params: {},
      })]);
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'PUT') return Promise.resolve(body({ detail: 'nope' }, 500));
      if (String(input).endsWith('/test')) {
        return Promise.resolve(body({ ok: true, message: 'connected', latency_ms: 42, dim: null }));
      }
      // Same reason `stubApi` splits these out: the catch-all answers with
      // model *profiles*, and a collection with no `members` is not a shape
      // the API can return.
      if (String(input).startsWith('/api/agents')) return Promise.resolve(body({ items: [] }));
      if (String(input).startsWith('/api/model-collections')) {
        return Promise.resolve(body({ items: [] }));
      }
      return Promise.resolve(body({ items: [profile({
        id: 'p1',
        name: 'Router',
        provider: 'openrouter',
        model: 'anthropic/claude-sonnet-4.5',
        params: {},
      })] }));
    });
    mount();
    fireEvent.change(await screen.findByLabelText('API key'), {
      target: { value: 'sk-or-v1-new' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Save & test/ }));

    expect(await screen.findByText('Could not save this model.')).toBeTruthy();
    expect(fetchMock.mock.calls.some(([input]) => String(input).endsWith('/test'))).toBe(false);
  });

  it('commits the workspace default on the click, not on Save', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.click(await screen.findByLabelText('Use Bedrock Haiku by default'));

    const put = await putBody(fetchMock);
    expect(put.body).toEqual({ is_default: true });
    // Nothing in the form changed, so there is nothing to save.
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
  });

  it('names the agents thinking with this profile', async () => {
    stubApi([profile()], {
      agents: [
        { id: 'a1', name: 'Returns Helper', version: 4, model_profile_id: 'p1' },
        { id: 'a2', name: 'Other', version: 1, model_profile_id: null },
      ],
    });
    mount();
    expect(await screen.findByText('Returns Helper')).toBeTruthy();
    expect(screen.queryByText('Other')).toBeNull();
  });

  it('says so plainly when the record is gone rather than rendering a blank form', async () => {
    stubApi([]);
    mount('/models/missing');
    expect(await screen.findByText('This model no longer exists.')).toBeTruthy();
  });

  it('removes behind a confirm and returns to the listing', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.pointerDown(
      await screen.findByRole('button', { name: 'More actions for Bedrock Haiku' }),
      { button: 0, pointerType: 'mouse' },
    );
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Remove model' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove model' }));

    expect(await screen.findByText('Listing')).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(([, init]) => (init as RequestInit)?.method === 'DELETE'),
    ).toBe(true);
  });

  /* Phase E: membership is editable from the model form, order is not — two
     homes for membership, one home for the default. */
  describe('collections', () => {
    it('names the collection and marks the one this model leads', async () => {
      stubApi([profile()], { collections: [collection('Fast'), collection('Deep', 2)] });
      mount();
      await screen.findByRole('heading', { name: 'Bedrock Haiku' });

      // By link, not by text: "Fast" is also a membership chip in the form.
      const link = await screen.findByRole('link', { name: 'Fast' });
      expect(link).toHaveAttribute('href', '/model-collections/c-Fast');
      expect(await screen.findByText('Default')).toBeInTheDocument();
      // Third of three, 1-based — "Default" already names position 0.
      expect(await screen.findByText('#3 of 3')).toBeInTheDocument();
    });

    it('says so when the model is in none', async () => {
      stubApi([profile()], { collections: [] });
      mount();
      await screen.findByRole('heading', { name: 'Bedrock Haiku' });
      expect(await screen.findByText('Not in any collection')).toBeInTheDocument();
    });

    it('offers only collections that take this model’s kind', async () => {
      stubApi([profile()], {
        collections: [collection('Fast'), { ...collection('Vectors'), modality: 'embedding' }],
      });
      mount();
      await screen.findByRole('heading', { name: 'Bedrock Haiku' });

      const chips = within(await screen.findByRole('group', { name: 'Collections' }));
      expect(chips.getByRole('button', { name: 'Fast' })).toBeInTheDocument();
      expect(chips.queryByRole('button', { name: 'Vectors' })).toBeNull();
    });

    it('sends the set it was given, and never the order', async () => {
      const fetchMock = stubApi([profile({ collection_ids: ['c-Fast'] })], {
        collections: [collection('Fast'), collection('Deep', 2)],
      });
      mount();
      await screen.findByRole('heading', { name: 'Bedrock Haiku' });

      const chips = within(await screen.findByRole('group', { name: 'Collections' }));
      expect(chips.getByRole('button', { name: 'Fast' })).toHaveAttribute('aria-pressed', 'true');
      fireEvent.click(chips.getByRole('button', { name: 'Deep' }));
      fireEvent.click(saveButton());

      const { body: sent } = await putBody(fetchMock);
      expect(sent.collection_ids).toEqual(['c-Fast', 'c-Deep']);
      // Membership only — position is the collection page's to write.
      expect(sent).not.toHaveProperty('members');
    });
  });
});

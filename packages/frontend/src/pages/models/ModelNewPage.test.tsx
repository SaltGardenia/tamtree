import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';
import { ModelNewPage } from './ModelNewPage';

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const ROLE_CONNECTION = {
  id: 'cred-role',
  name: 'Prod AWS role',
  type: 'aws_role',
  has_secret: true,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
};

function stubApi() {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input) === '/api/models') {
      return Promise.resolve(body({ id: 'm-new', name: 'Fast drafts' }, 201));
    }
    if (String(input) === '/api/credentials') {
      return Promise.resolve(body({ items: [ROLE_CONNECTION] }));
    }
    return Promise.resolve(body({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location">{location.pathname + location.search}</span>;
}

function mount(entry = '/models/new') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[entry]}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/models/new" element={<ModelNewPage />} />
              <Route path="/models/:id" element={<p>Detail page</p>} />
              <Route path="/credentials/new" element={<p>New credential</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const addButton = () => screen.getByRole('button', { name: /Add model|Adding/ });

async function postBody(fetchMock: ReturnType<typeof stubApi>) {
  const call = await vi.waitFor(() => {
    const found = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'POST');
    expect(found).toBeTruthy();
    return found!;
  });
  return JSON.parse(String((call[1] as RequestInit).body));
}

beforeAll(() => {
  // Radix Select drives itself with pointer capture + scrollIntoView, neither
  // of which jsdom implements — stub them so the dropdown can open.
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

describe('ModelNewPage', () => {
  it('renders exactly one <h1>', () => {
    stubApi();
    mount();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('disables the primary until there is a name and a model id', () => {
    stubApi();
    mount();
    expect((addButton() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Fast drafts' } });
    expect((addButton() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'claude-haiku-4-5' } });
    expect((addButton() as HTMLButtonElement).disabled).toBe(false);
  });

  it('posts a keyed profile and lands on its detail page', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Fast drafts' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'claude-haiku-4-5' } });
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'sk-ant-secret' } });
    fireEvent.click(addButton());

    expect(await postBody(fetchMock)).toEqual({
      name: 'Fast drafts',
      provider: 'anthropic',
      modality: 'chat',
      collection_ids: [],
      model: 'claude-haiku-4-5',
      params: {},
      api_key: 'sk-ant-secret',
    });
    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/models/m-new');
  });

  it('will not add a Bedrock profile without the workspace’s own AWS key pair', async () => {
    stubApi();
    mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Bedrock (AWS)' }));
    fireEvent.click(screen.getByRole('radio', { name: /Access keys/ }));

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Bedrock Claude' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'anthropic.claude' } });
    fireEvent.change(screen.getByLabelText('AWS region (optional)'), {
      target: { value: 'us-east-1' },
    });
    // No fallback to the AI worker's AWS identity: a region alone is not enough.
    expect((addButton() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('AWS access key ID'), { target: { value: 'AKIATEST' } });
    expect((addButton() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('AWS secret access key'), {
      target: { value: 'shhh-secret' },
    });
    expect((addButton() as HTMLButtonElement).disabled).toBe(false);
  });

  it('sends per-workspace AWS keys as aws_credential, params region-only', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Bedrock (AWS)' }));
    fireEvent.click(screen.getByRole('radio', { name: /Access keys/ }));

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Bedrock BYO' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'anthropic.claude' } });
    fireEvent.change(screen.getByLabelText('AWS access key ID'), {
      target: { value: 'AKIATEST' },
    });
    fireEvent.change(screen.getByLabelText('AWS secret access key'), {
      target: { value: 'shhh-secret' },
    });
    fireEvent.change(screen.getByLabelText('AWS region (optional)'), {
      target: { value: 'us-east-1' },
    });
    fireEvent.click(addButton());

    const posted = await postBody(fetchMock);
    expect(posted).toEqual({
      name: 'Bedrock BYO',
      provider: 'bedrock',
      modality: 'chat',
      collection_ids: [],
      model: 'anthropic.claude',
      params: { aws_region_name: 'us-east-1' },
      aws_credential: {
        aws_access_key_id: 'AKIATEST',
        aws_secret_access_key: 'shhh-secret',
        aws_region_name: 'us-east-1',
      },
    });
    expect(posted.api_key).toBeUndefined();
  });

  it('signs a Bedrock model in through an AWS role connection by default', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Bedrock (AWS)' }));
    expect(screen.getByRole('radio', { name: /AWS role/ })).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByLabelText('AWS access key ID')).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Bedrock via role' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'anthropic.claude' } });
    // A role path with no connection chosen has nothing to sign in with.
    expect((addButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.pointerDown(screen.getByLabelText('AWS role connection'), {
      button: 0,
      pointerType: 'mouse',
    });
    fireEvent.click(await screen.findByRole('option', { name: 'Prod AWS role' }));
    // Shared, and says so, linking to the connection's setup.
    expect(screen.getByRole('link', { name: 'Prod AWS role' })).toHaveAttribute(
      'href',
      '/credentials/cred-role/edit?step=create-role&choice=bedrock',
    );
    fireEvent.click(addButton());

    const posted = await postBody(fetchMock);
    expect(posted.connection_id).toBe('cred-role');
    expect(posted.aws_credential).toBeUndefined();
    expect(posted.api_key).toBeUndefined();
  });

  it('parks the form on "Create new" and picks it up with the new connection', async () => {
    stubApi();
    const first = mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Bedrock (AWS)' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Parked' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'anthropic.claude' } });
    const create = screen.getByRole('link', { name: 'Create new AWS role connection' });
    expect(create).toHaveAttribute(
      'href',
      '/credentials/new?type=aws_role&choice=bedrock&return_to=%2Fmodels%2Fnew',
    );
    fireEvent.click(create);
    expect(await screen.findByText('New credential')).toBeTruthy();
    first.unmount();

    mount('/models/new?connection=cred-role');
    expect(((await screen.findByLabelText('Name')) as HTMLInputElement).value).toBe('Parked');
    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('anthropic.claude');
    expect(await screen.findByRole('link', { name: 'Prod AWS role' })).toBeTruthy();
    expect((addButton() as HTMLButtonElement).disabled).toBe(false);
    await vi.waitFor(() =>
      expect(screen.getByTestId('location').textContent).toBe('/models/new'),
    );
  });

  it('creates an OpenRouter profile with a key and a vendor/model id', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'OpenRouter' }));

    // A keyed gateway: API key, and no Server address to fill in (LiteLLM knows
    // OpenRouter's endpoint).
    expect(screen.getByLabelText('API key')).toBeTruthy();
    expect(screen.queryByLabelText('Server address (optional)')).toBeNull();
    expect((screen.getByLabelText('Model') as HTMLInputElement).placeholder).toContain(
      'anthropic/claude-sonnet-4.5',
    );

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Router' } });
    fireEvent.change(screen.getByLabelText('Model'), {
      target: { value: 'anthropic/claude-sonnet-4.5' },
    });
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'sk-or-secret' } });
    fireEvent.click(addButton());

    const posted = await postBody(fetchMock);
    expect(posted).toEqual({
      name: 'Router',
      provider: 'openrouter',
      // (migration 0076): every profile says what it is *for*.
      modality: 'chat',
      collection_ids: [],
      model: 'anthropic/claude-sonnet-4.5',
      params: {},
      api_key: 'sk-or-secret',
    });
    // No baked-in endpoint: LiteLLM's default `https://openrouter.ai/api/v1`.
    expect(posted.params.base_url).toBeUndefined();
  });

  it('offers a server address only where the provider has no key of its own', async () => {
    // ⚠️ Merge decision (2026-08-03): an earlier version rendered this for keyed providers
    // too, so a hosted OpenAI-compatible *embedding* endpoint could take a key
    // and an address together. Main kept them exclusive and main wins,
    // so that combination is no longer reachable from this form — it is still
    // reachable through the API, which sets no allowlist on `provider`.
    stubApi();
    mount();

    // Default provider is keyed: key, no address.
    expect(screen.getByLabelText('API key')).toBeTruthy();
    expect(screen.queryByLabelText('Server address (optional)')).toBeNull();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'Ollama (local)' }));
    expect(screen.getByLabelText('Server address (optional)')).toBeTruthy();
    expect(screen.queryByLabelText('API key')).toBeNull();
  });

  /* Nothing measured yet, so nothing is reported as a figure. What the
     form has already been told — the modality — is shown for real. */
  it('renders the detail rail in its empty state', () => {
    stubApi();
    mount();
    expect(screen.getByText('Testable once the profile is saved')).toBeTruthy();
    expect(screen.getByText('Attach it to an agent once it exists')).toBeTruthy();
    // The modality is already knowable, so the rail reports it for real — the
    // form's Select says it too, hence `getAllByText`.
    expect(screen.getAllByText('Chat').length).toBeGreaterThan(0);
  });
});

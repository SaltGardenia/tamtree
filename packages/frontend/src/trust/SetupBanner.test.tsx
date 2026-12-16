import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ModelProfile } from '../lib/api/models';
import { SetupBanner } from './SetupBanner';

const profile = (overrides: Partial<ModelProfile> & { id: string; name: string }): ModelProfile => ({
  provider: 'openai',
  model: 'gpt-4o',
  params: {},
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  ...overrides,
});

function json(body: unknown) {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }),
  );
}

function stubApi({
  judge = null as string | null,
  models = [] as ModelProfile[],
} = {}) {
  let current = judge;
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (method === 'PUT' && url.includes('/judge-profile')) {
      const body = JSON.parse(String(init?.body)) as { profile_name: string | null };
      current = body.profile_name;
      return json({ profile_name: current });
    }
    if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: current });
    if (url.startsWith('/api/models')) return json({ items: models });
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SetupBanner />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('SetupBanner', () => {
  it('renders nothing once a judge is already set', async () => {
    stubApi({ judge: 'gpt-4o-default' });
    mount();

    await waitFor(() => expect(screen.queryByText(/isn.t set up yet/)).toBeNull());
  });

  it('offers a one-click default when no judge is set', async () => {
    stubApi({
      judge: null,
      models: [profile({ id: 'm1', name: 'gpt-4o-default', is_default: true })],
    });
    mount();

    expect(await screen.findByText(/isn.t set up yet/)).toBeTruthy();
    const useButton = await screen.findByRole('button', { name: /Use.*gpt-4o-default/ });
    fireEvent.click(useButton);

    await waitFor(() => expect(screen.queryByText(/isn.t set up yet/)).toBeNull());
  });

  it('lets you choose another profile when there is no default', async () => {
    stubApi({
      judge: null,
      models: [profile({ id: 'm1', name: 'claude' }), profile({ id: 'm2', name: 'gpt-4o' })],
    });
    mount();

    expect(await screen.findByRole('button', { name: /Choose another/ })).toBeTruthy();
  });

  it('points at /models when there are no profiles at all', async () => {
    stubApi({ judge: null, models: [] });
    mount();

    expect(await screen.findByRole('link', { name: 'Add a model profile →' })).toBeTruthy();
  });

  // A failed judge-profile fetch must not be read as "no judge set" —
  // one may well be configured and this would misreport it.
  it('shows a distinct error, not the "not set up" banner, when the judge query itself fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('boom', { status: 500 })),
    );
    mount();

    expect(await screen.findByText(/Couldn.t check your AI reviewer setup/)).toBeTruthy();
    expect(screen.queryByText(/isn.t set up yet/)).toBeNull();
  });
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ModelProfile } from '../lib/api/models';
import { UnusableJudgeBanner } from './UnusableJudgeBanner';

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
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/guardrails/judge-profile')) return json({ profile_name: judge });
      if (url.startsWith('/api/models')) return json({ items: models });
      return json({ items: [] });
    }),
  );
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <UnusableJudgeBanner />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('UnusableJudgeBanner', () => {
  it('renders nothing when no judge is set — that is SetupBanner’s case', async () => {
    stubApi({ judge: null });
    mount();

    await waitFor(() => expect(screen.queryByText(/is a test model/)).toBeNull());
  });

  it('renders nothing when the set judge is a real, resolvable model', async () => {
    stubApi({
      judge: 'gpt-4o-default',
      models: [profile({ id: 'm1', name: 'gpt-4o-default', provider: 'openai' })],
    });
    mount();

    await waitFor(() => expect(screen.queryByText(/can.t actually review/)).toBeNull());
  });

  it('warns when the set judge is a FakeModel profile', async () => {
    stubApi({
      judge: 'FakeModel (dev)',
      models: [profile({ id: 'm1', name: 'FakeModel (dev)', provider: 'fake' })],
    });
    mount();

    expect(await screen.findByText(/is a test model — it can.t actually review replies/)).toBeTruthy();
    expect(await screen.findByRole('link', { name: 'Change reviewer model →' })).toBeTruthy();
  });

  it('warns with distinct copy when the set judge profile has been deleted', async () => {
    stubApi({ judge: 'deleted-profile', models: [] });
    mount();

    expect(await screen.findByText(/"deleted-profile", no longer exists/)).toBeTruthy();
  });

  it('stays quiet on a failed fetch, the same lesson as SetupBanner', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('boom', { status: 500 })));
    mount();

    await waitFor(() => expect(screen.queryByText(/is a test model/)).toBeNull());
  });
});

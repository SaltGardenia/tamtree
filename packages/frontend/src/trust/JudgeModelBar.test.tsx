import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ModelProfile } from '../lib/api/models';
import { JudgeModelBar } from './JudgeModelBar';

const profile = (overrides: Partial<ModelProfile> & { id: string; name: string }): ModelProfile => ({
  provider: 'anthropic',
  model: 'claude-sonnet-4-20250514',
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
      <JudgeModelBar />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('JudgeModelBar', () => {
  it('shows the profile name plus provider and model once a judge is set', async () => {
    stubApi({
      judge: 'Support Judge',
      models: [profile({ id: 'm1', name: 'Support Judge' })],
    });
    mount();

    expect(await screen.findByText('Support Judge')).toBeTruthy();
    expect(await screen.findByText(/Anthropic · claude-sonnet-4-20250514/)).toBeTruthy();
  });

  it('says no reviewer is set, without crashing, when the judge is unconfigured', async () => {
    stubApi({ judge: null, models: [] });
    mount();

    expect(await screen.findByText('no reviewer set')).toBeTruthy();
  });

  it('falls back to the raw profile name when it no longer matches any model profile', async () => {
    stubApi({ judge: 'deleted-profile', models: [] });
    mount();

    expect(await screen.findByText('deleted-profile')).toBeTruthy();
  });

  it('lets you pick a different judge and persists it', async () => {
    stubApi({
      judge: 'Support Judge',
      models: [
        profile({ id: 'm1', name: 'Support Judge' }),
        profile({ id: 'm2', name: 'Fast Classifier', provider: 'openai', model: 'gpt-4o' }),
      ],
    });
    mount();

    await screen.findByText('Support Judge');
    fireEvent.click(screen.getByRole('button', { name: 'Change reviewer model' }));

    fireEvent.click(screen.getByRole('combobox'));
    fireEvent.click(await screen.findByText('Fast Classifier'));

    await waitFor(() => expect(screen.getByText('Fast Classifier')).toBeTruthy());
    expect(await screen.findByText(/OpenAI · gpt-4o/)).toBeTruthy();
  });

  it('stays silent on a failed judge-profile fetch rather than misreporting "no reviewer"', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('boom', { status: 500 })));
    const { container } = mount();

    await waitFor(() => expect(container.textContent).toBe(''));
  });
});

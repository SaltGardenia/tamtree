import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ModelProfile } from '../../lib/api/models';
import { NewModelProfileDrawer } from './NewModelProfileDrawer';

const profile = (overrides: Partial<ModelProfile>): ModelProfile => ({
  id: 'new-profile',
  name: 'Fast drafts',
  provider: 'anthropic',
  model: 'claude-sonnet-5',
  params: {},
  is_default: false,
  has_credential: true,
  modality: 'chat',
  collection_ids: [],
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi() {
  const fetchMock = vi.fn().mockImplementation((_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      return Promise.resolve(
        new Response(JSON.stringify(profile({})), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    }
    return Promise.resolve(new Response(JSON.stringify({ items: [] }), { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onCreated = vi.fn();
  const onClose = vi.fn();
  const invalidateSpy = vi.spyOn(client, 'invalidateQueries');
  render(
    <QueryClientProvider client={client}>
      {/* The drawer links to Model collections — it says, before you press
          Create, that models made here join none. */}
      <MemoryRouter>
        <NewModelProfileDrawer isOpen onClose={onClose} onCreated={onCreated} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { onCreated, onClose, invalidateSpy };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('NewModelProfileDrawer', () => {
  it('creates a model profile, invalidates both the models and model-profiles caches, and calls onCreated', async () => {
    stubApi();
    const { onCreated, invalidateSpy } = mount();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Fast drafts' } });
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'claude-sonnet-5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await vi.waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({ id: 'new-profile', name: 'Fast drafts' });

    // The query-key gotcha this drawer exists to fix: the agent page's Select
    // reads ['models'], not ['model-profiles'] (ModelsPage's own key) - both
    // must be invalidated or the new profile never shows up where it matters.
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(['models']);
    expect(invalidatedKeys).toContainEqual(['model-profiles']);
  });

  it('creates an OpenRouter profile with a key and no endpoint of its own', async () => {
    // Radix Select drives itself with pointer capture + scrollIntoView, neither
    // of which jsdom implements — stub them so the dropdown can open.
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};

    const fetchMock = stubApi();
    const { onCreated } = mount();

    fireEvent.pointerDown(screen.getByLabelText('Provider'), { button: 0, pointerType: 'mouse' });
    fireEvent.click(await screen.findByRole('option', { name: 'OpenRouter' }));

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Router' } });
    fireEvent.change(screen.getByLabelText('Model'), {
      target: { value: 'anthropic/claude-sonnet-4.5' },
    });
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'sk-or-secret' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await vi.waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    const post = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'POST');
    const body = JSON.parse(String((post![1] as RequestInit).body));
    expect(body).toEqual({
      name: 'Router',
      provider: 'openrouter',
      // (migration 0076): every profile says what it is *for*, so a
      // create posts it. Main's OpenRouter tests predate the field.
      modality: 'chat',
      model: 'anthropic/claude-sonnet-4.5',
      params: {},
      api_key: 'sk-or-secret',
    });
    // Nothing baked in: LiteLLM's default `https://openrouter.ai/api/v1` is used.
    expect(body.params.base_url).toBeUndefined();
  });

  it('disables Create until name and model are both filled', () => {
    stubApi();
    mount();
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
  });
});

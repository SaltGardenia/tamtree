import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Persona } from '../../lib/api/personas';
import { NewPersonaDrawer } from './NewPersonaDrawer';

const persona = (overrides: Partial<Persona>): Persona => ({
  id: 'new-persona',
  name: 'Sales voice',
  content_md: 'Be upbeat and direct.',
  version: 1,
  created_at: '2026-07-07T10:00:00',
  updated_at: '2026-07-07T10:00:00',
  ...overrides,
});

function stubApi() {
  const fetchMock = vi.fn().mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify(persona({})), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount(props: Partial<Parameters<typeof NewPersonaDrawer>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onCreated = vi.fn();
  const onClose = vi.fn();
  const utils = render(
    <QueryClientProvider client={client}>
      <NewPersonaDrawer isOpen onClose={onClose} onCreated={onCreated} {...props} />
    </QueryClientProvider>,
  );
  return { ...utils, onCreated, onClose, client };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('NewPersonaDrawer', () => {
  it('creates a persona and calls onCreated with it', async () => {
    const fetchMock = stubApi();
    const { onCreated } = mount();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales voice' } });
    fireEvent.change(screen.getByLabelText('Persona text'), {
      target: { value: 'Be upbeat and direct.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create persona' }));

    await vi.waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onCreated.mock.calls[0][0]).toMatchObject({ id: 'new-persona', name: 'Sales voice' });

    const post = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'POST');
    expect(post).toBeTruthy();
  });

  it('disables the submit button until both fields are filled', () => {
    stubApi();
    mount();
    expect(screen.getByRole('button', { name: 'Create persona' })).toBeDisabled();
  });
});

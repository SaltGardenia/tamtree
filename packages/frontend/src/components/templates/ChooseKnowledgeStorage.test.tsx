import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ChooseKnowledgeStorage } from './ChooseKnowledgeStorage';

afterEach(() => vi.unstubAllGlobals());

const kb = (id: string, name: string, backing: string | null) => ({
  id,
  name,
  status: 'active',
  backing,
  document_count: 0,
  chunk_count: 0,
});

function mount(kbIds: string[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            items: [
              kb('kb-new', 'Documents', null),
              kb('kb-bound', 'Policies', 'vector_store'),
              kb('kb-other', 'Unrelated', null),
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    ),
  );
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ChooseKnowledgeStorage kbIds={kbIds} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ChooseKnowledgeStorage (5.7)', () => {
  it('asks only about installed bases that have no storage', async () => {
    mount(['kb-new', 'kb-bound']);
    expect(await screen.findByText(/Choose where “Documents” lives/)).toBeTruthy();
    expect(screen.queryByText(/Policies/)).toBeNull();
    expect(screen.queryByText(/Unrelated/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Choose storage' })).toBeTruthy();
  });

  it('says nothing when every installed base has a home', async () => {
    const { container } = mount(['kb-bound']);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(container.textContent).toBe('');
  });
});

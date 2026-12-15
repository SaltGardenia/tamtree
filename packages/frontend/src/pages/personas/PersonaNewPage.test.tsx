import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';
import { PersonaNewPage } from './PersonaNewPage';

function body(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubApi() {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST' && String(input) === '/api/personas') {
      return Promise.resolve(body({ id: 'p-new', name: 'Sales voice' }, 201));
    }
    return Promise.resolve(body({ items: [] }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/personas/new']}>
          <HeaderHarness>
            <LocationProbe />
            <Routes>
              <Route path="/personas/new" element={<PersonaNewPage />} />
              <Route path="/personas/:id" element={<p>Detail page</p>} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const createButton = () => screen.getByRole('button', { name: /Create persona|Creating/ });

afterEach(() => vi.unstubAllGlobals());

describe('PersonaNewPage', () => {
  /* One `<h1>`: the shell bar is a breadcrumb because the page sets `back`, so
     "New persona" is the only heading at that level. */
  it('renders exactly one <h1>', () => {
    stubApi();
    mount();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('disables the primary until the form is complete, rather than hiding it', () => {
    stubApi();
    mount();
    expect((createButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales voice' } });
    // A name alone is not a persona — the text is what agents are given.
    expect((createButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText('Persona text'), {
      target: { value: 'Be upbeat and helpful.' },
    });
    expect((createButton() as HTMLButtonElement).disabled).toBe(false);
  });

  it('posts the persona and lands on its detail page', async () => {
    const fetchMock = stubApi();
    mount();

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sales voice' } });
    fireEvent.change(screen.getByLabelText('Persona text'), {
      target: { value: 'Be upbeat and helpful.' },
    });
    fireEvent.click(createButton());

    expect(await screen.findByText('Detail page')).toBeTruthy();
    expect(screen.getByTestId('location').textContent).toBe('/personas/p-new');

    const post = fetchMock.mock.calls.find(([, init]) => (init as RequestInit)?.method === 'POST');
    expect(JSON.parse(String((post![1] as RequestInit).body))).toEqual({
      name: 'Sales voice',
      content_md: 'Be upbeat and helpful.',
    });
  });

  /* The rail is the detail page's rail with every body an empty state —
     never a fabricated "v0" or "0 agents". */
  it('renders the detail rail in its empty state', () => {
    stubApi();
    mount();
    expect(screen.getByText('Creating this persona writes version 1')).toBeTruthy();
    expect(screen.getByText('Attach it to an agent once it exists')).toBeTruthy();
  });
});

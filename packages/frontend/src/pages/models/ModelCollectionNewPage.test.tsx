/**
 * The create page. Its whole reason for existing is the two permanent fields,
 * so that is what this covers: the identifier is previewed before it is minted,
 * and the purpose is a decision made here or not at all.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { ModelCollectionNewPage, previewSlug } from './ModelCollectionNewPage';

vi.mock('../../layouts/AppShell', () => ({
  usePageHeader: () => undefined,
  useLeaveGuard: () => undefined,
}));

function stubApi() {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async (input, init) => {
      const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (init?.method === 'POST' && path === '/api/model-collections') {
        return json({ id: 'c-new', slug: 'cheap-and-fast', name: 'Cheap and fast' }, 201);
      }
      return json({ items: [] });
    },
  );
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
        <MemoryRouter initialEntries={['/model-collections/new']}>
          <LocationProbe />
          <Routes>
            <Route path="/model-collections/new" element={<ModelCollectionNewPage />} />
            <Route path="/model-collections/:id" element={<p>Collection page</p>} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('previewSlug', () => {
  it('mirrors the server: lowercase, alnum runs joined by a dash', () => {
    expect(previewSlug('Cheap & Fast!')).toBe('cheap-fast');
    expect(previewSlug('  Drafts  ')).toBe('drafts');
  });

  it('never returns something the slug CHECK would reject', () => {
    // The pattern needs a first *and* a last character, so one char is invalid.
    expect(previewSlug('A')).toBe('a-collection');
    expect(previewSlug('日本語')).toBe('collection');
    expect(previewSlug('!!!')).toBe('collection');
  });
});

describe('ModelCollectionNewPage', () => {
  it('shows the identifier it is about to mint, and says it is permanent', async () => {
    stubApi();
    mount();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Cheap & Fast!' } });
    expect(await screen.findByText('cheap-fast')).toBeTruthy();
    expect(screen.getByText(/made from the name and then permanent/i)).toBeTruthy();
  });

  it('cannot be submitted without a name, rather than hiding the button', async () => {
    stubApi();
    mount();
    const create = screen.getByRole('button', { name: /create collection/i });
    expect(create).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Drafts' } });
    await waitFor(() => expect(create).toBeEnabled());
  });

  it('sends the purpose, because it cannot be changed afterwards', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Vectors' } });
    fireEvent.click(screen.getByRole('radio', { name: /embeddings/i }));
    fireEvent.click(screen.getByRole('button', { name: /create collection/i }));
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
        name: 'Vectors',
        modality: 'embedding',
      });
    });
  });

  it('lands on the new collection, where its models are configured', async () => {
    stubApi();
    mount();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Cheap and fast' } });
    fireEvent.click(screen.getByRole('button', { name: /create collection/i }));
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent('/model-collections/c-new'),
    );
  });
});

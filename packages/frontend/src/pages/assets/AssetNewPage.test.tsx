/**
 * The upload test ported from `AssetsPage.test.tsx` when the drop target became
 * a page, plus what only a page can have: a counted primary and a rail that
 * reports the batch.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToastProvider } from '../../components/ui';
import { HeaderHarness } from '../../test/header-harness';
import { AssetNewPage } from './AssetNewPage';
import { withPermissions } from '../../test/permissions';

function stubApi(role = 'editor', uploadStatus = 201) {
  const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const json = (payload: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    if (url.endsWith('/api/auth/me')) {
      return json(withPermissions({
        id: 'u1',
        email: 'e@x.io',
        name: 'Ed',
        workspace_id: 'w1',
        workspace_name: 'Acme',
        role,
      }));
    }
    if (url.endsWith('/api/assets') && init?.method === 'POST') {
      return json(
        uploadStatus === 201
          ? { id: 'a1', name: 'note.txt' }
          : { error: { code: 'too_large', message: 'That file is too big.' } },
        uploadStatus,
      );
    }
    return json({ items: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/assets/new']}>
          <HeaderHarness>
            <Routes>
              <Route path="/assets" element={<p>Listing</p>} />
              <Route path="/assets/new" element={<AssetNewPage />} />
            </Routes>
          </HeaderHarness>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const chooseFiles = (...files: File[]) =>
  fireEvent.change(screen.getByLabelText('Choose files to upload'), { target: { files } });

afterEach(() => vi.unstubAllGlobals());

describe('AssetNewPage', () => {
  it('renders exactly one <h1>', async () => {
    stubApi();
    mount();
    expect(await screen.findByRole('heading', { level: 1, name: 'Upload files' })).toBeTruthy();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('counts the batch in the primary, and disables it with nothing chosen', async () => {
    stubApi();
    mount();
    const button = () => screen.getByRole('button', { name: /Upload/ });
    expect((button() as HTMLButtonElement).disabled).toBe(true);

    chooseFiles(
      new File(['a'], 'one.txt', { type: 'text/plain' }),
      new File(['b'], 'two.txt', { type: 'text/plain' }),
    );
    expect(screen.getByRole('button', { name: 'Upload 2' })).toBeTruthy();
  });

  it('uploads a chosen file as multipart form data, with the batch tags', async () => {
    const fetchMock = stubApi();
    mount();
    fireEvent.change(screen.getByLabelText('Tags for these files'), {
      target: { value: 'brand, hero' },
    });
    chooseFiles(new File(['hello'], 'note.txt', { type: 'text/plain' }));
    fireEvent.click(screen.getByRole('button', { name: /Upload 1/ }));

    const post = await vi.waitFor(() => {
      const hit = fetchMock.mock.calls.find(
        ([u, init]) => String(u).endsWith('/api/assets') && (init as RequestInit)?.method === 'POST',
      );
      if (!hit) throw new Error('no POST yet');
      return hit;
    });
    const body = (post[1] as RequestInit).body as FormData;
    expect(body instanceof FormData).toBe(true);
    expect(body.get('tags')).toBe('brand, hero');
  });

  /* The counts are real counts of real files. Nothing chosen is an empty
     state, not a zero. */
  it('reports the batch in the rail', async () => {
    stubApi();
    mount();
    expect(screen.getByText('No files chosen yet')).toBeTruthy();

    chooseFiles(new File(['a'], 'one.txt', { type: 'text/plain' }));
    const rail = screen.getByRole('heading', { name: 'Selected' }).closest('section')!;
    expect(within(rail).getByText('Files')).toBeTruthy();
    expect(within(rail).getByText('Uploaded')).toBeTruthy();
    // Everything this page makes is an upload, and that is knowable up front.
    expect(screen.getByText('Where it came from')).toBeTruthy();
  });

  it('offers Done only once something has landed', async () => {
    stubApi();
    mount();
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull();

    chooseFiles(new File(['hello'], 'note.txt', { type: 'text/plain' }));
    fireEvent.click(screen.getByRole('button', { name: /Upload 1/ }));
    expect(await screen.findByRole('button', { name: 'Done' })).toBeTruthy();
  });

  it('keeps a failed file on its own row rather than failing the batch', async () => {
    stubApi('editor', 413);
    mount();
    chooseFiles(new File(['hello'], 'note.txt', { type: 'text/plain' }));
    fireEvent.click(screen.getByRole('button', { name: /Upload 1/ }));
    expect(await screen.findByText('That file is too big.')).toBeTruthy();
  });

  /* The UI never offers an action the authz matrix would reject. A
     viewer reaching this URL directly gets a plain sentence, not a drop target
     that would 403. */
  it('tells a viewer plainly that they cannot upload', async () => {
    stubApi('viewer');
    mount();
    expect(await screen.findByText('You can’t upload to this workspace.')).toBeTruthy();
    expect(screen.queryByLabelText('Choose files to upload')).toBeNull();
  });
});
